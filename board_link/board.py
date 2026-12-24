"""Versioned read-only Workbench projection. No dependency on the desktop client."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from sqlite3 import Connection
from typing import Any


# One SELECT gives the counters and the optional page a common snapshot.
# Never read transcript, report body, launch arguments, paths or receipt data.
_QUERY = """
WITH summary AS (
    SELECT r.run_id, r.state, l.status AS launch,
           (SELECT count(*) FROM children WHERE run_id=r.run_id) AS children,
           (SELECT count(*) FROM tasks WHERE run_id=r.run_id) AS total,
           (SELECT count(*) FROM tasks WHERE run_id=r.run_id AND lower(status)='completed') AS done,
           EXISTS (SELECT 1 FROM reports WHERE run_id=r.run_id AND kind='check-in-request') AS requested,
           EXISTS (SELECT 1 FROM reports WHERE run_id=r.run_id AND kind='check-in-acknowledged') AS acknowledged
      FROM runs r LEFT JOIN root_launches l ON r.root_key=l.root_key AND r.run_id=l.run_id
     WHERE r.run_id=:id AND trim(r.root_session_id) != '' AND substr(r.root_session_id,1,4) != 'msg_'
), page AS (
    SELECT task_id, ordinal, substr(title,1,160) AS label, substr(status,1,32) AS task_state
      FROM tasks WHERE run_id=:id AND :show=1
     ORDER BY ordinal LIMIT 50 OFFSET :start
)
SELECT summary.*, page.* FROM summary LEFT JOIN page ON summary.state != 'CLOSED'
 ORDER BY page.ordinal
"""


class StalePage(ValueError):
    """The board no longer has a page at this previously valid offset."""


def snapshot(db: Connection, run_id: str, view: str, key: bytes, start: int = 0) -> tuple[int, dict[str, Any]]:
    if view not in ('counts', 'tasks') or not re.fullmatch('[a-f0-9]{32}', run_id):
        return 404, {'error': 'not_found'}
    if start < 0 or start % 50 or start >= 10000 or (start and view != 'tasks'):
        raise ValueError('Invalid page')
    rows = db.execute(_QUERY, {'id': run_id, 'show': int(view == 'tasks'), 'start': start}).fetchall()
    if not rows:
        return 404, {'error': 'not_found'}
    run = rows[0]
    if run['state'] == 'CLOSED':
        return 410, {'error': 'run_closed'}
    check_in = 'none'
    if run['requested']:
        check_in = 'acknowledged' if run['acknowledged'] else 'pending'
    if start and start >= run['total']:
        raise StalePage('Refresh the board')
    tasks = []
    # The same read transaction covers summary, page and the whole projection tag.
    # Keyed tags prevent offline guessing of titles from a captured tag.
    revision = hmac.new(key, b'projection-v2\0', 'sha256')
    revision.update(json.dumps(list(run)[:8], ensure_ascii=True).encode())
    if view == 'tasks':
        if run['total'] > 10000:
            raise ValueError('Counts only for large boards')
        for index, row in enumerate(db.execute(
            'SELECT ordinal,task_id,substr(title,1,160),substr(status,1,32) FROM tasks '
            'WHERE run_id=? ORDER BY ordinal', (run_id,)
        )):
            if row[0] != index or not row[1] or len(row[1]) > 1024:
                raise ValueError('Invalid task')
            revision.update(json.dumps(tuple(row)).encode() + b'\n')
        for row in rows:
            if row['ordinal'] is None:
                continue
            # This references a source slot, not enduring identity after a plan rewrite.
            ref = hashlib.sha256((run_id + '\0' + row['task_id']).encode()).hexdigest()
            tasks.append(dict(position=row['ordinal'] + 1, ref=ref,
                              title=row['label'], status=row['task_state']))
    return 200, {
        'schema': 'plotkeeper.board.v2', 'run_id': run_id, 'state': run['state'],
        'launch': run['launch'], 'check_in': check_in, 'children': run['children'],
        'completed': run['done'], 'total': run['total'], 'view': view, 'tasks': tasks,
        'offset': start, 'revision': revision.hexdigest(),
    }
