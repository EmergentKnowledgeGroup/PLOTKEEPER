from __future__ import annotations

import json
import hashlib
import os
import sqlite3
import subprocess
import sys
import threading
import uuid
from itertools import groupby
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from . import board
from .models import Run, RunState


_PACKAGE = Path(__file__).resolve().parent
_SKILLS = _PACKAGE / "_validators"
# Source checkout only. Never search other installations for missing resources.
if not _SKILLS.exists() and (_PACKAGE.parent / 'pyproject.toml').is_file():
    _SKILLS = _PACKAGE.parent / "integrations" / "codex" / "bundled" / "skills"
REVIEW_VALIDATOR_PATH = _SKILLS / "production-goal-review" / "scripts" / "validate_review_receipt.py"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Ledger:
    """Small transactional SQLite ledger; session files remain read-only inputs."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA busy_timeout=3000")
            self.db.execute("PRAGMA journal_mode=WAL")
            self._schema()
        except BaseException:
            self.db.close()
            raise

    def _schema(self) -> None:
        with self.db:
            # executescript implicitly commits a pending transaction, so BEGIN
            # must be inside the script. The connection context commits only
            # after migration and creation of all uniqueness guards succeed.
            self.db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS watermarks (
                    path TEXT PRIMARY KEY, byte_offset INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    root_session_id TEXT NOT NULL,
                    root_key TEXT,
                    predecessor_run_id TEXT,
                    state TEXT NOT NULL,
                    cwd TEXT,
                    dashboard_url TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    review_injected_at TEXT,
                    review_receipt TEXT,
                    closed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS children (
                    run_id TEXT NOT NULL, session_id TEXT NOT NULL,
                    PRIMARY KEY(run_id, session_id),
                    FOREIGN KEY(run_id) REFERENCES runs(run_id)
                );
                CREATE TABLE IF NOT EXISTS reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL, session_id TEXT,
                    kind TEXT NOT NULL, text TEXT NOT NULL,
                    evidence TEXT, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tasks (
                    run_id TEXT NOT NULL, task_id TEXT NOT NULL, title TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending', owner TEXT,
                    parent_task_id TEXT, workstream TEXT, source TEXT,
                    ordinal INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(run_id, task_id)
                );
                CREATE TABLE IF NOT EXISTS goal_contracts (
                    run_id TEXT PRIMARY KEY, contract_id TEXT NOT NULL,
                    path TEXT NOT NULL, status TEXT NOT NULL,
                    user_goal TEXT NOT NULL, contract_hash TEXT,
                    baseline_sha TEXT, payload TEXT NOT NULL,
                    synced_at TEXT NOT NULL,
                    FOREIGN KEY(run_id) REFERENCES runs(run_id)
                );
                CREATE TABLE IF NOT EXISTS root_launches (
                    root_key TEXT PRIMARY KEY, run_id TEXT NOT NULL,
                    token TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
                    owner_pid INTEGER NOT NULL, owner_created TEXT,
                    worker_pid INTEGER, worker_created TEXT,
                    started_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    returncode INTEGER, diagnostic TEXT
                );
            """)
            self._recover_interrupted_rename()
            self._migrate_runs_schema()
            # Cover ordered per-run history as well as narrow kind probes. These
            # additive indexes are safe on pre-existing ledgers after migration.
            for statement in (
                'CREATE INDEX IF NOT EXISTS reports_run_id ON reports(run_id, id)',
                'CREATE INDEX IF NOT EXISTS reports_run_kind ON reports(run_id, kind)',
                'CREATE INDEX IF NOT EXISTS children_session ON children(session_id, run_id)',
                'CREATE INDEX IF NOT EXISTS runs_session ON runs(root_session_id, created_at)',
                'CREATE INDEX IF NOT EXISTS runs_previous ON runs(predecessor_run_id, created_at)',
                'CREATE INDEX IF NOT EXISTS tasks_order ON tasks(run_id, ordinal)',
                'CREATE INDEX IF NOT EXISTS launches_run ON root_launches(run_id)',
                'CREATE INDEX IF NOT EXISTS launches_status ON root_launches(status, root_key)',
                'CREATE INDEX IF NOT EXISTS runs_state ON runs(state, created_at)',
            ):
                self.db.execute(statement)

    def _check_rebuild_shape(self, table: str, *, replacement: bool = False) -> None:
        # The copy below understands only these payloads. Never silently strip
        # extensions, generated values, custom triggers or foreign indexes.
        required = {'run_id', 'root_session_id', 'state', 'cwd', 'dashboard_url',
                    'created_at', 'updated_at', 'review_injected_at', 'review_receipt', 'closed_at'}
        known = required | {'root_key', 'predecessor_run_id'}
        fields = list(self.db.execute('SELECT name, hidden, pk FROM pragma_table_xinfo(?)', (table,)))
        columns = {row[0] for row in fields}
        recognized = {'runs_root_key_unique', 'runs_root_key_idx', 'runs_active_root_unique',
                      'runs_session', 'runs_previous', 'runs_state'}
        indexes = {r[0] for r in self.db.execute(
            "SELECT name FROM pragma_index_list(?) WHERE origin='c'", (table,))}
        if (not required <= columns <= known or any(r[1] for r in fields)
                or (not replacement and [r[0] for r in fields if r[2]] != ['run_id'])
                or (replacement and columns != known) or indexes - recognized
                or self.db.execute("SELECT 1 FROM sqlite_master WHERE tbl_name=? AND type='trigger'",
                                   (table,)).fetchone()):
            raise sqlite3.IntegrityError(f'Unsupported {table} schema; preserve the ledger for manual review.')

    def _recover_interrupted_rename(self) -> None:
        """Earlier builds could commit the rename before the copy began.

        Bootstrap above creates an empty runs table if the old process died
        immediately after rename. Never guess between two populated histories.
        """
        if not self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs_legacy_migration'"
        ).fetchone():
            return
        self._check_rebuild_shape('runs_legacy_migration')
        self._check_rebuild_shape('runs', replacement=True)
        if self.db.execute('SELECT 1 FROM runs LIMIT 1').fetchone():
            raise sqlite3.IntegrityError(
                'Ambiguous interrupted ledger migration. Preserve both tables and restore a verified backup.')
        self.db.execute('DROP TABLE runs')
        self.db.execute('ALTER TABLE runs_legacy_migration RENAME TO runs')

    def _migrate_runs_schema(self) -> None:
        """Upgrade pre-successor ledgers without rewriting their payloads.

        The original table declared ``root_session_id UNIQUE`` and also had a
        globally unique ``root_key`` index.  Both constraints made a closed
        run impossible to follow up.  Rebuild only that table (SQLite cannot
        drop an inline UNIQUE constraint), copying every historical value and
        leaving all dependent tables untouched.
        """
        columns = {str(row[1]) for row in self.db.execute("PRAGMA table_info(runs)")}
        # SQLite's index metadata is stable across SQL formatting differences.
        unique_session = any(
            [col[0] for col in self.db.execute('SELECT name FROM pragma_index_info(?)', (idx[0],))]
            == ['root_session_id']
            for idx in self.db.execute(
                'SELECT name FROM pragma_index_list(?) WHERE "unique"=1 AND partial=0', ('runs',))
        )
        if unique_session or not {'root_key', 'predecessor_run_id'} <= columns:
            self._check_rebuild_shape('runs')
            old_columns = columns
            # SQLite normally rewrites dependent FOREIGN KEY declarations
            # during ALTER TABLE ... RENAME.  Keep every dependent table
            # pointing at the canonical ``runs`` table while its rows table
            # is rebuilt; this avoids orphaning children/contracts.
            self.db.execute("PRAGMA legacy_alter_table=ON")
            self.db.execute("ALTER TABLE runs RENAME TO runs_legacy_migration")
            self.db.execute("""CREATE TABLE runs (
                run_id TEXT PRIMARY KEY,
                root_session_id TEXT NOT NULL,
                root_key TEXT,
                predecessor_run_id TEXT,
                state TEXT NOT NULL,
                cwd TEXT,
                dashboard_url TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                review_injected_at TEXT,
                review_receipt TEXT,
                closed_at TEXT
            )""")
            def old_expr(name: str, fallback: str) -> str:
                return name if name in old_columns else fallback
            self.db.execute(f"""INSERT INTO runs(
                run_id,root_session_id,root_key,predecessor_run_id,state,cwd,
                dashboard_url,created_at,updated_at,review_injected_at,
                review_receipt,closed_at)
                SELECT run_id,root_session_id,
                       {old_expr('root_key', 'root_session_id')},
                       {old_expr('predecessor_run_id', 'NULL')},
                       state,cwd,dashboard_url,created_at,updated_at,
                       review_injected_at,review_receipt,closed_at
                  FROM runs_legacy_migration""")
            self.db.execute("DROP TABLE runs_legacy_migration")
            self.db.execute("PRAGMA legacy_alter_table=OFF")
        # A legacy unique index survives table rebuilds only when explicitly
        # recreated; remove it defensively for ledgers migrated in place.
        self.db.execute("DROP INDEX IF EXISTS runs_root_key_unique")
        self.db.execute("UPDATE runs SET root_key=root_session_id WHERE root_key IS NULL OR root_key='' ")
        self.db.execute("CREATE INDEX IF NOT EXISTS runs_root_key_idx ON runs(root_key)")
        expected = "CREATE UNIQUE INDEX runs_active_root_unique ON runs(root_key) WHERE state != 'CLOSED'"
        existing = self.db.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name='runs_active_root_unique'"
        ).fetchone()
        if not existing or existing[0] != expected:
            self.db.execute("DROP INDEX IF EXISTS runs_active_root_unique")
            self.db.execute(expected)

    def get_meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self.db:
            self.db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def watermark(self, path: str) -> int:
        row = self.db.execute("SELECT byte_offset FROM watermarks WHERE path=?", (path,)).fetchone()
        return int(row[0]) if row else 0

    def scan_checkpoint(self, path: str):
        row = self.db.execute(
            "SELECT w.byte_offset,m.value FROM watermarks w LEFT JOIN meta m "
            "ON m.key='scanner-v1:' || w.path WHERE w.path=?", (path,)).fetchone()
        return (int(row[0]), json.loads(row[1]) if row[1] else None) if row else (0, None)

    def set_watermark(self, path: str, offset: int, *, checkpoint=None) -> None:
        # Identity and byte position must survive restart as one transaction.
        with self._lock, self.db:
            self.db.execute("INSERT INTO watermarks(path,byte_offset) VALUES(?,?) ON CONFLICT(path) DO UPDATE SET byte_offset=excluded.byte_offset", (path, max(0, int(offset))))
            key = 'scanner-v1:' + path
            if checkpoint is None:
                self.db.execute('DELETE FROM meta WHERE key=?', (key,))
            else:
                self.db.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',
                                (key, json.dumps(checkpoint)))

    @staticmethod
    def valid_root_session_id(session_id: str | None) -> bool:
        """Reject the historical ``msg_`` parser artifact at enrollment time."""
        return bool(session_id and str(session_id).strip() and not str(session_id).startswith("msg_"))

    def enroll(self, root_session_id: str, cwd: str | None, dashboard_url: str,
               canonical_root_id: str | None = None) -> Run | None:
        if not self.valid_root_session_id(root_session_id):
            return None
        root_key = canonical_root_id or f"session:{root_session_id}"
        with self._lock, self.db:
            # Enrollment is idempotent while the canonical task is active.
            # Closed rows are historical predecessors, never candidates for
            # reopening or mutation.
            row = self.db.execute(
                "SELECT * FROM runs WHERE root_key=? AND state != ? ORDER BY created_at DESC LIMIT 1",
                (root_key, RunState.CLOSED.value),
            ).fetchone()
            if row:
                return self._row(row)
            predecessor = self.db.execute(
                "SELECT * FROM runs WHERE root_key=? AND state=? ORDER BY closed_at DESC, updated_at DESC, created_at DESC LIMIT 1",
                (root_key, RunState.CLOSED.value),
            ).fetchone()
            stamp = now_iso()
            run_id = uuid.uuid4().hex
            try:
                self.db.execute("INSERT INTO runs(run_id,root_session_id,root_key,predecessor_run_id,state,cwd,dashboard_url,created_at,updated_at,review_injected_at,review_receipt,closed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                                (run_id, root_session_id, root_key,
                                 predecessor["run_id"] if predecessor else None,
                                 RunState.OPEN.value, cwd, dashboard_url, stamp, stamp, None, None, None))
            except sqlite3.IntegrityError:
                # Another process may have won the active-root race between
                # our read and insert.  Return that winner, never create a
                # second active successor and never touch the predecessor.
                winner = self.db.execute(
                    "SELECT * FROM runs WHERE root_key=? AND state != ? ORDER BY created_at DESC LIMIT 1",
                    (root_key, RunState.CLOSED.value),
                ).fetchone()
                if winner:
                    return self._row(winner)
                raise
            return self.get(run_id)  # type: ignore[return-value]

    def get(self, run_id: str) -> Run | None:
        row = self.db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return self._row(row) if row else None

    def by_root(self, session_id: str, *, active_only: bool = False) -> Run | None:
        query = "SELECT * FROM runs WHERE root_session_id=?"
        params: tuple[Any, ...] = (session_id,)
        if active_only:
            query += " AND state != ?"
            params += (RunState.CLOSED.value,)
        query += " ORDER BY (state != 'CLOSED') DESC, created_at DESC LIMIT 1"
        row = self.db.execute(query, params).fetchone()
        return self._row(row) if row else None

    def by_session(self, session_id: str, *, active_only: bool = False) -> list[Run]:
        """Return exact root/child matches without cwd or project inference."""
        query = (
            "SELECT r.* FROM runs r WHERE r.root_session_id=? "
            "UNION ALL SELECT r.* FROM runs r JOIN children c ON c.run_id=r.run_id WHERE c.session_id=?"
        )
        params: tuple[Any, ...] = (session_id, session_id)
        rows = list(self.db.execute(query, params))
        runs_by_id: dict[str, Run] = {}
        for row in rows:
            runs_by_id.setdefault(row["run_id"], self._row(row))
        runs = list(runs_by_id.values())
        if active_only:
            runs = [run for run in runs if run.state != RunState.CLOSED]
        return runs

    def by_canonical_root(self, canonical_root_id: str, *, active_only: bool = False) -> Run | None:
        query = "SELECT * FROM runs WHERE root_key=?"
        params: tuple[Any, ...] = (canonical_root_id,)
        if active_only:
            query += " AND state != ?"
            params += (RunState.CLOSED.value,)
        query += " ORDER BY (state != 'CLOSED') DESC, created_at DESC LIMIT 1"
        row = self.db.execute(query, params).fetchone()
        return self._row(row) if row else None

    def list_runs(self, active_only: bool = False) -> list[Run]:
        return [run for run, _ in self._read_runs(active_only, dashboard=False)]

    def dashboard_runs(self) -> list[tuple[Run, dict[str, Any]]]:
        return self._read_runs(True, dashboard=True)

    def _read_runs(self, active_only: bool, *, dashboard: bool) -> list[tuple[Run, dict[str, Any]]]:
        # One statement, one snapshot. Avoid a query per child/successor and
        # keep compatibility with SQLite builds without the JSON extension.
        where = "WHERE r.state != 'CLOSED'" if active_only else ""
        fields, joins = '', ''
        if dashboard:
            fields = """l.kind, l.status, l.started_at, l.updated_at AS launch_updated, l.returncode, l.diagnostic,
                EXISTS(SELECT 1 FROM reports WHERE run_id=r.run_id AND kind='check-in-request') requested,
                EXISTS(SELECT 1 FROM reports WHERE run_id=r.run_id AND kind='check-in-acknowledged') acknowledged,
                EXISTS(SELECT 1 FROM tasks WHERE run_id=r.run_id) has_tasks,"""
            joins = 'LEFT JOIN root_launches l ON l.root_key=r.root_key AND l.run_id=r.run_id'
        query = f"""SELECT r.*, c.session_id AS child, {fields}
                     (SELECT run_id FROM runs WHERE predecessor_run_id=r.run_id
                        ORDER BY created_at, rowid LIMIT 1) AS successor
                     FROM runs r LEFT JOIN children c ON c.run_id=r.run_id {joins}
                     {where} ORDER BY r.created_at DESC, r.rowid, c.session_id"""
        with self._lock:
            rows = self.db.execute(query)
            result = []
            for _, group in groupby(rows, key=lambda r: r['run_id']):
                first = next(group)
                children = () if first['child'] is None else (first['child'], *(r['child'] for r in group))
                extra = {}
                if dashboard:
                    launch = None
                    if first['kind']:
                        launch = {k: first[k] for k in ('kind', 'status', 'started_at', 'returncode', 'diagnostic')}
                        launch['updated_at'] = first['launch_updated']
                    extra = dict(launch=launch, requested=first['requested'], acknowledged=first['acknowledged'],
                                 has_tasks=first['has_tasks'])
                result.append((self._materialize(first, children, first['successor']), extra))
            return result

    def watch_candidates(self) -> list[tuple[str, str]]:
        """Advisory work list only. claim_launch still rechecks inside its CAS.

        Reconcile in-flight launches even when a successor owns the root.
        Never spin on failures that require human retry or identity proof.
        """
        with self._lock:
            rows = self.db.execute("""
                SELECT r.run_id, r.state, r.created_at FROM runs r
                JOIN root_launches l ON l.root_key=r.root_key
                WHERE l.status IN ('STARTING','RUNNING') AND r.state != 'CLOSED'
                UNION ALL
                SELECT r.run_id, r.state, r.created_at FROM runs r
                WHERE r.state='REVIEW_REQUIRED' AND NOT EXISTS (
                    SELECT 1 FROM root_launches l WHERE l.root_key=r.root_key AND (
                        l.status IN ('STARTING','RUNNING') OR
                        (l.status='FAILED' AND (l.run_id=r.run_id OR l.diagnostic='launch_identity_unknown'))
                    )
                ) ORDER BY created_at DESC
            """)
            return [(row[0], row[1]) for row in rows]

    def board_snapshot(self, run_id: str, view: str) -> tuple[int, dict[str, Any]]:
        with self._lock:
            return board.snapshot(self.db, run_id, view)

    def has_tasks(self, run_id: str) -> bool:
        with self._lock:
            return self.db.execute('SELECT 1 FROM tasks WHERE run_id=? LIMIT 1', (run_id,)).fetchone() is not None

    def attach_child(self, run_id: str, session_id: str) -> None:
        with self._lock, self.db:
            state = self.db.execute("SELECT state FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if not state or state[0] == RunState.CLOSED.value:
                return
            self.db.execute("INSERT OR IGNORE INTO children(run_id,session_id) VALUES(?,?)", (run_id, session_id))

    def add_report(self, run_id: str, kind: str, text: str, *, session_id: str | None = None, evidence: Iterable[str] = ()) -> int:
        with self._lock, self.db:
            state = self.db.execute("SELECT state FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if not state or state[0] == RunState.CLOSED.value:
                return 0
            cur = self.db.execute("INSERT INTO reports(run_id,session_id,kind,text,evidence,created_at) VALUES(?,?,?,?,?,?)", (run_id, session_id, kind, text, json.dumps(list(evidence)), now_iso()))
            self.db.execute("UPDATE runs SET updated_at=? WHERE run_id=?", (now_iso(), run_id))
            return int(cur.lastrowid)

    def reports(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM reports WHERE run_id=? ORDER BY id", (run_id,))
        return [dict(row) for row in rows]

    def has_report_kind(self, run_id: str, kind: str) -> bool:
        return self.db.execute("SELECT 1 FROM reports WHERE run_id=? AND kind=? LIMIT 1", (run_id, kind)).fetchone() is not None

    def replace_tasks(self, run_id: str, tasks: list[dict[str, Any]], *, contract=None) -> bool:
        with self._lock, self.db:
            state = self.db.execute("SELECT state FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if not state or state[0] == RunState.CLOSED.value:
                return False
            self.db.execute("DELETE FROM tasks WHERE run_id=?", (run_id,))
            for i, task in enumerate(tasks):
                self.db.execute("INSERT INTO tasks(run_id,task_id,title,status,owner,parent_task_id,workstream,source,ordinal) VALUES(?,?,?,?,?,?,?,?,?)",
                    (run_id, task["task_id"], task["title"], task.get("status", "pending"), task.get("owner"), task.get("parent_task_id"), task.get("workstream"), task.get("source"), i))
            self.db.execute("UPDATE runs SET updated_at=? WHERE run_id=?", (now_iso(), run_id))

            if contract:
                self._write_contract(run_id, *contract)
            return True

    def tasks(self, run_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute("SELECT * FROM tasks WHERE run_id=? ORDER BY ordinal", (run_id,))]

    def set_goal_contract(self, run_id: str, path: str, payload: dict[str, Any]) -> None:
        with self._lock, self.db:
            state = self.db.execute("SELECT state FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if not state or state[0] == RunState.CLOSED.value:
                return
            self._write_contract(run_id, path, payload)
            self.db.execute("UPDATE runs SET updated_at=? WHERE run_id=?", (now_iso(), run_id))

    def _write_contract(self, run_id: str, path: str, payload: dict[str, Any]) -> None:
        baseline = payload.get("baseline") if isinstance(payload.get("baseline"), dict) else {}
        self.db.execute(
            """INSERT INTO goal_contracts(run_id,contract_id,path,status,user_goal,contract_hash,baseline_sha,payload,synced_at)
               VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(run_id) DO UPDATE SET contract_id=excluded.contract_id,path=excluded.path,
               status=excluded.status,user_goal=excluded.user_goal,contract_hash=excluded.contract_hash,
               baseline_sha=excluded.baseline_sha,payload=excluded.payload,synced_at=excluded.synced_at""",
            (run_id, str(payload.get("id", "unknown")), path, str(payload.get("status", "unknown")),
             str(payload.get("user_goal", "Goal not recorded")), payload.get("contract_hash"),
             baseline.get("sha"), json.dumps(payload, sort_keys=True), now_iso()),
        )

    def goal_contract(self, run_id: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM goal_contracts WHERE run_id=?", (run_id,)).fetchone()
        if not row:
            return None
        result = dict(row)
        result["payload"] = json.loads(result["payload"])
        return result

    def mark_review_pending(self, run_id: str) -> bool:
        with self._lock, self.db:
            row = self.db.execute("SELECT state FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if not row or row[0] == RunState.CLOSED.value:
                return False
            self.db.execute("UPDATE runs SET state=?,updated_at=?,review_injected_at=? WHERE run_id=?", (RunState.REVIEW_PENDING.value, now_iso(), now_iso(), run_id))
            return True

    def launch(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.db.execute('SELECT * FROM root_launches WHERE run_id=?', (run_id,)).fetchone()
            return dict(row) if row else None

    def root_launch(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.db.execute(
                'SELECT l.* FROM root_launches l JOIN runs r ON l.root_key=r.root_key WHERE r.run_id=?',
                (run_id,),
            ).fetchone()
            return dict(row) if row else None

    def claim_launch(self, run_id: str, kind: str, *, owner_pid: int,
                     owner_created: str | None, retry: bool = False) -> tuple[str | None, str | None]:
        """Cross-thread/process CAS. No spawn occurs before this commit.

        Launch state is intentionally separate from the existing review gate.
        Old pending runs acquire no invented worker identity or new authority.
        """
        with self._lock:
            try:
                self.db.execute('BEGIN IMMEDIATE')
                run = self.db.execute('SELECT * FROM runs WHERE run_id=?', (run_id,)).fetchone()
                error = None
                if not run or run['state'] == RunState.CLOSED.value:
                    error = 'run_not_open'
                else:
                    flight = self.db.execute('SELECT * FROM root_launches WHERE root_key=?', (run['root_key'],)).fetchone()
                    if flight and flight['status'] in ('STARTING', 'RUNNING'):
                        error = 'root_launch_active'
                    elif flight and flight['status'] == 'FAILED' and flight['diagnostic'] == 'launch_identity_unknown':
                        error = 'launch_identity_unknown'
                    elif flight and flight['status'] == 'FAILED' and flight['run_id'] == run_id and (not retry or flight['kind'] != kind):
                        error = 'launch_failed_retry_required'
                    elif retry and kind == 'review' and not (flight and flight['run_id'] == run_id and flight['kind'] == kind and flight['status'] == 'FAILED'):
                        error = 'review_not_failed'
                    elif run['state'] == RunState.REVIEW_PENDING.value:
                        error = 'review_already_pending'
                    elif kind == 'review' and run['state'] != RunState.REVIEW_REQUIRED.value:
                        error = 'root_not_complete'
                if error:
                    self.db.rollback()
                    return None, error
                token, stamp = str(uuid.uuid4()), now_iso()
                self.db.execute('''INSERT INTO root_launches
                    (root_key,run_id,token,kind,status,owner_pid,owner_created,started_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(root_key) DO UPDATE SET
                    run_id=excluded.run_id,token=excluded.token,kind=excluded.kind,status=excluded.status,
                    owner_pid=excluded.owner_pid,owner_created=excluded.owner_created,
                    worker_pid=NULL,worker_created=NULL,started_at=excluded.started_at,updated_at=excluded.updated_at,
                    returncode=NULL,diagnostic=NULL''',
                    (run['root_key'],run_id,token,kind,'STARTING',owner_pid,owner_created,stamp,stamp))
                if kind == 'review':
                    self.db.execute('UPDATE runs SET state=?,updated_at=?,review_injected_at=? WHERE run_id=?',
                                    (RunState.REVIEW_PENDING.value,stamp,stamp,run_id))
                self.db.commit()
                return token, None
            except Exception:
                self.db.rollback()
                raise

    def launch_started(self, token: str, pid: int, created: str | None) -> None:
        with self._lock, self.db:
            self.db.execute("UPDATE root_launches SET status='RUNNING',worker_pid=?,worker_created=?,updated_at=? WHERE token=? AND status='STARTING'",
                            (pid,created,now_iso(),token))

    def finish_launch(self, token: str, *, returncode: int | None, diagnostic: str | None = None) -> bool:
        with self._lock, self.db:
            row = self.db.execute('SELECT * FROM root_launches WHERE token=?', (token,)).fetchone()
            if not row or row['status'] not in ('STARTING', 'RUNNING'):
                return False
            failed = diagnostic is not None or returncode != 0
            stamp = now_iso()
            changed = self.db.execute("UPDATE root_launches SET status=?,returncode=?,diagnostic=?,updated_at=? WHERE token=? AND status IN ('STARTING','RUNNING')",
                                      ('FAILED' if failed else 'FINISHED',returncode,diagnostic,stamp,token))
            if changed.rowcount != 1:
                return False
            if failed and row['kind'] == 'review':
                self.db.execute('UPDATE runs SET state=?,updated_at=? WHERE run_id=? AND state=? AND review_receipt IS NULL',
                                (RunState.REVIEW_REQUIRED.value,stamp,row['run_id'],RunState.REVIEW_PENDING.value))
            return True

    def mark_review_required(self, run_id: str) -> bool:
        with self._lock, self.db:
            row = self.db.execute("SELECT state FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if not row or row[0] == RunState.CLOSED.value:
                return False
            self.db.execute("UPDATE runs SET state=?,updated_at=? WHERE run_id=?", (RunState.REVIEW_REQUIRED.value, now_iso(), run_id))
            return True

    def record_receipt(self, run_id: str, receipt: dict[str, Any]) -> bool:
        """Reject the pre-revalidation receipt shortcut.

        Kept as a compatibility-shaped method for callers that still import
        it, but deliberately cannot advance a run.  Only ``finalize_review``
        with its ledger-owned canonical validation may persist a receipt.
        """
        return False

    @staticmethod
    def _is_final_review_task(task: sqlite3.Row) -> bool:
        """Return whether a task is the independent review closeout task.

        Task plans are user-owned text, so avoid a task-id or ordinal magic
        value.  The final task must explicitly identify itself as independent
        review/receipt work; a lone arbitrary pending task is not sufficient.
        """
        title = str(task["title"] or "").casefold()
        return "independent" in title and ("review" in title or "receipt" in title)

    def finalize_review(self, run_id: str, receipt_locator: str, *,
                        failure_hook: Callable[[str], None] | None = None) -> bool:
        """Validate and atomically close a run from an exact receipt locator.

        The locator is the only receipt authority accepted here.  Direct
        callers cannot provide a prevalidated dictionary: this boundary reads
        the run-bound contract and repository, invokes the bundled canonical
        validator, then performs validation, final-task transition, receipt
        persistence, and closure in one SQLite transaction. ``failure_hook``
        is a narrow test seam; production uses the bundled subprocess
        invocation and no failure hook.
        """
        if not isinstance(receipt_locator, (str, Path)) or not str(receipt_locator).strip():
            return False
        with self._lock:
            try:
                self.db.execute("BEGIN IMMEDIATE")
                row = self.db.execute(
                    "SELECT state,review_receipt,cwd FROM runs WHERE run_id=?", (run_id,)
                ).fetchone()
                if not row or row[0] != RunState.REVIEW_PENDING.value or row[1] is not None:
                    self.db.rollback()
                    return False
                contract_row = self.db.execute(
                    "SELECT path FROM goal_contracts WHERE run_id=?", (run_id,)
                ).fetchone()
                contract_path = Path(str(contract_row[0])) if contract_row and contract_row[0] else None
                repo_root = Path(str(row[2])) if row[2] else None
                if not contract_path or not contract_path.is_file() or not repo_root or not repo_root.is_dir():
                    self.db.rollback()
                    return False
                receipt_path = Path(str(receipt_locator).strip())
                if not receipt_path.is_absolute():
                    receipt_path = repo_root / receipt_path
                receipt_path = receipt_path.resolve(strict=True)
                receipt_bytes = receipt_path.read_bytes()
                receipt = json.loads(receipt_bytes.decode("utf-8"))
                if not isinstance(receipt, dict) or str(receipt.get("verdict", "")).upper() != "PASS" or receipt.get("phase") != "VALIDATED":
                    self.db.rollback()
                    return False
                canonical_validator = REVIEW_VALIDATOR_PATH
                if not canonical_validator.is_file():
                    self.db.rollback()
                    return False
                args = [
                    sys.executable, str(canonical_validator), str(contract_path),
                    str(receipt_path), "--repo-root", str(repo_root),
                    "--receipt-dir", str(receipt_path.parent),
                ]
                validator_env = os.environ.copy()
                validator_env["PYTHONDONTWRITEBYTECODE"] = "1"
                result = subprocess.run(args, capture_output=True, text=True,
                                        check=False, cwd=str(repo_root), env=validator_env)
                if getattr(result, "returncode", 1) != 0:
                    self.db.rollback()
                    return False
                # The validator reads the receipt independently.  Refuse to
                # persist a snapshot if the locator changed while validation
                # was running; otherwise a valid result could be paired with
                # different metadata at commit time.
                verified_bytes = receipt_path.read_bytes()
                if hashlib.sha256(verified_bytes).digest() != hashlib.sha256(receipt_bytes).digest():
                    self.db.rollback()
                    return False
                tasks = list(self.db.execute(
                    "SELECT * FROM tasks WHERE run_id=? ORDER BY ordinal", (run_id,)
                ))
                pending = [task for task in tasks if str(task["status"]).casefold() != "completed"]
                if len(pending) != 1 or not self._is_final_review_task(pending[0]):
                    self.db.rollback()
                    return False
                task = pending[0]
                changed = self.db.execute(
                    "UPDATE tasks SET status=? WHERE run_id=? AND task_id=? AND status<>?",
                    ("completed", run_id, task["task_id"], "completed"),
                )
                if changed.rowcount != 1:
                    self.db.rollback()
                    return False
                if failure_hook:
                    failure_hook("final_task_completed")
                stamp = now_iso()
                self.db.execute(
                    "UPDATE runs SET state=?,review_receipt=?,closed_at=?,updated_at=? "
                    "WHERE run_id=? AND state=? AND review_receipt IS NULL",
                    (RunState.CLOSED.value, json.dumps(receipt, sort_keys=True), stamp,
                     stamp, run_id, RunState.REVIEW_PENDING.value),
                )
                if self.db.execute("SELECT changes()").fetchone()[0] != 1:
                    self.db.rollback()
                    return False
                if failure_hook:
                    failure_hook("run_closed")
                self.db.commit()
                return True
            except (OSError, ValueError, json.JSONDecodeError, subprocess.SubprocessError):
                self.db.rollback()
                return False
            except Exception:
                self.db.rollback()
                return False

    def close(self, run_id: str) -> bool:
        with self._lock, self.db:
            row = self.db.execute("SELECT state FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if not row or row[0] != RunState.REVIEWED.value:
                return False
            self.db.execute("UPDATE runs SET state=?,closed_at=?,updated_at=? WHERE run_id=?", (RunState.CLOSED.value, now_iso(), now_iso(), run_id))
            return True

    def _row(self, row: sqlite3.Row) -> Run:
        children = tuple(r[0] for r in self.db.execute("SELECT session_id FROM children WHERE run_id=? ORDER BY session_id", (row["run_id"],)))
        successor = self.db.execute(
            "SELECT run_id FROM runs WHERE predecessor_run_id=? ORDER BY created_at LIMIT 1",
            (row["run_id"],),
        ).fetchone()
        return self._materialize(row, children, successor[0] if successor else None)

    @staticmethod
    def _materialize(row: sqlite3.Row, children: tuple[str, ...], successor_id: str | None) -> Run:
        return Run(row["run_id"], row["root_session_id"], RunState(row["state"]), row["cwd"], row["dashboard_url"], row["created_at"], row["updated_at"], row["review_injected_at"], json.loads(row["review_receipt"]) if row["review_receipt"] else None, row["closed_at"], children, row["root_key"], row["predecessor_run_id"], successor_id)

    def close_db(self) -> None:
        self.db.close()
