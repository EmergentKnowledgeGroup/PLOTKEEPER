"""Exercise actual abrupt process exits on disposable databases only."""
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from plotkeeper.ledger import Ledger

LEGACY = '''
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY, root_session_id text not null unique,
    state TEXT NOT NULL, cwd TEXT, dashboard_url TEXT NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, review_injected_at TEXT,
    review_receipt TEXT, closed_at TEXT);
INSERT INTO runs VALUES ('old','root','CLOSED',NULL,'local','a','b',NULL,'{"fixture":1}','b');
CREATE TABLE children(run_id TEXT NOT NULL REFERENCES runs(run_id), session_id TEXT NOT NULL,
                      PRIMARY KEY(run_id,session_id));
INSERT INTO children VALUES ('old','child');
'''
CRASH = '''
import os, sqlite3, sys
from plotkeeper.ledger import Ledger
original = sqlite3.connect
class Interrupt(sqlite3.Connection):
    def execute(self, statement, *args):
        result = super().execute(statement, *args)
        if statement.startswith(sys.argv[2]):
            os._exit(71)
        return result
sqlite3.connect = lambda *a, **kw: original(*a, factory=Interrupt, **kw)
Ledger(sys.argv[1])
'''


class Migration(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'ledger.sqlite'
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(LEGACY)

    def check_upgrade(self):
        for _ in range(2):
            ledger = Ledger(self.path)
            try:
                self.assertEqual(ledger.get('old').children, ('child',))
                self.assertEqual(ledger.db.execute('SELECT review_receipt FROM runs').fetchone()[0], '{"fixture":1}')
                self.assertEqual(ledger.db.execute('PRAGMA foreign_key_check').fetchall(), [])
                self.assertEqual(ledger.db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            finally:
                ledger.close_db()

    def test_abrupt_exit_at_every_step(self):
        for step in ('ALTER TABLE runs RENAME', 'CREATE TABLE runs (', 'INSERT INTO runs(',
                     'DROP TABLE runs_legacy_migration', 'CREATE UNIQUE INDEX runs_active_root_unique',
                     'CREATE INDEX IF NOT EXISTS runs_state'):
            with self.subTest(step=step):
                result = subprocess.run([sys.executable, '-B', '-S', '-c', CRASH, str(self.path), step],
                                        cwd=Path(__file__).resolve().parents[1], timeout=15)
                self.assertEqual(result.returncode, 71)
                with closing(sqlite3.connect(self.path)) as db:
                    self.assertEqual(db.execute('SELECT review_receipt FROM runs').fetchall(), [('{"fixture":1}',)])
                    self.assertNotIn('root_key', {r[1] for r in db.execute('PRAGMA table_info(runs)')})
                    self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE name LIKE 'runs%'").fetchall(), [('runs',)])
        self.check_upgrade()

    def test_recover_previous_rename(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript('PRAGMA legacy_alter_table=ON; ALTER TABLE runs RENAME TO runs_legacy_migration;')
        self.check_upgrade()

    def test_refuse_conflicting_histories(self):
        self.check_upgrade()
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript('CREATE TABLE runs_legacy_migration AS SELECT * FROM runs; '
                             "UPDATE runs SET review_receipt='new';")
        with self.assertRaises(sqlite3.IntegrityError):
            Ledger(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT review_receipt FROM runs').fetchall(), [('new',)])
            self.assertEqual(db.execute('SELECT review_receipt FROM runs_legacy_migration').fetchall(), [('{"fixture":1}',)])

    def test_refuse_dropping_unrecognized_payload(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("ALTER TABLE runs ADD COLUMN extra TEXT DEFAULT 'keep';")
        with self.assertRaises(sqlite3.IntegrityError):
            Ledger(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT extra FROM runs').fetchall(), [('keep',)])

    def test_refuse_dropping_custom_trigger(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript('CREATE TRIGGER custom AFTER UPDATE ON runs BEGIN SELECT 1; END;')
        with self.assertRaises(sqlite3.IntegrityError):
            Ledger(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT tbl_name FROM sqlite_master WHERE name='custom'").fetchone(), ('runs',))

    def test_recover_empty_replacement_after_recreation(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript('PRAGMA legacy_alter_table=ON; ALTER TABLE runs RENAME TO runs_legacy_migration; '
                             'CREATE TABLE runs AS SELECT *, NULL AS root_key, NULL AS predecessor_run_id '
                             'FROM runs_legacy_migration LIMIT 0;')
        self.check_upgrade()

    def test_copy_rolls_back_on_duplicate_active_roots(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("ALTER TABLE runs ADD COLUMN root_key TEXT; "
                             "UPDATE runs SET state='ACTIVE',root_key='same'; "
                             "INSERT INTO runs VALUES ('two','second','ACTIVE',NULL,'local','a','b',NULL,NULL,NULL,'same');")
        with self.assertRaises(sqlite3.IntegrityError):
            Ledger(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT root_key FROM runs').fetchall(), [('same',), ('same',)])
            self.assertNotIn('predecessor_run_id', {r[1] for r in db.execute('PRAGMA table_info(runs)')})

    def test_refuse_custom_index(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript('CREATE INDEX custom ON runs(cwd);')
        with self.assertRaises(sqlite3.IntegrityError):
            Ledger(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT tbl_name FROM sqlite_master WHERE name='custom'").fetchone(), ('runs',))

    def test_detect_unique_session_by_metadata(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript('ALTER TABLE runs ADD COLUMN root_key TEXT; '
                             'ALTER TABLE runs ADD COLUMN predecessor_run_id TEXT;')
        self.check_upgrade()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO runs(run_id, root_session_id, state, dashboard_url, created_at, updated_at) "
                       "VALUES('next', 'root', 'ACTIVE', 'local', 'c', 'c')")


class RollbackRehearsal(unittest.TestCase):
    def test_online_backup_upgrade_restore_into_empty_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, clone, restored = [Path(tmp) / n for n in ('fixture', 'upgrade', 'rollback')]
            with closing(sqlite3.connect(source)) as live:
                live.execute('pragma journal_mode=WAL')
                live.executescript(LEGACY)
                with live:
                    live.execute("insert into children values ('old','committed-in-wal')")
                before = list(live.iterdump())
                with closing(sqlite3.connect(clone)) as copy:
                    live.backup(copy)
                upgrade = Ledger(clone)
                try:
                    self.assertEqual(upgrade.db.execute('select count(*) from children').fetchone()[0], 2)
                    self.assertEqual(upgrade.db.execute('pragma foreign_key_check').fetchall(), [])
                    self.assertEqual(upgrade.db.execute('pragma integrity_check').fetchone()[0], 'ok')
                finally:
                    upgrade.close_db()
                self.assertEqual(before, list(live.iterdump()))
                with closing(sqlite3.connect(restored)) as fallback:
                    live.backup(fallback)
                    self.assertEqual(list(fallback.iterdump()), before)
                    self.assertEqual(fallback.execute('pragma integrity_check').fetchone(), ('ok',))
