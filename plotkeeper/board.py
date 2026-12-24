"""Versioned read-only Workbench projection. No dependency on the desktop client."""
from __future__ import annotations

import re
from sqlite3 import Connection
from typing import Any


# One SELECT gives the counters and the optional first page a common snapshot.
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
    SELECT ordinal, substr(title,1,160) AS label, substr(status,1,32) AS task_state
      FROM tasks WHERE run_id=:id AND :show=1
     ORDER BY ordinal LIMIT 50
)
SELECT summary.*, page.* FROM summary LEFT JOIN page ON summary.state != 'CLOSED'
 ORDER BY page.ordinal
"""


def snapshot(db: Connection, run_id: str, view: str) -> tuple[int, dict[str, Any]]:
    if view not in ('counts', 'tasks') or not re.fullmatch('[a-f0-9]{32}', run_id):
        return 404, {'error': 'not_found'}
    rows = db.execute(_QUERY, {'id': run_id, 'show': int(view == 'tasks')}).fetchall()
    if not rows:
        return 404, {'error': 'not_found'}
    run = rows[0]
    if run['state'] == 'CLOSED':
        return 410, {'error': 'run_closed'}
    check_in = 'none'
    if run['requested']:
        check_in = 'acknowledged' if run['acknowledged'] else 'pending'
    tasks = [{'position': row['ordinal'] + 1, 'title': row['label'], 'status': row['task_state']}
             for row in rows if row['ordinal'] is not None]
    return 200, {
        'schema': 'plotkeeper.board.v1', 'run_id': run_id, 'state': run['state'],
        'launch': run['launch'], 'check_in': check_in, 'children': run['children'],
        'completed': run['done'], 'total': run['total'], 'view': view, 'tasks': tasks,
    }
