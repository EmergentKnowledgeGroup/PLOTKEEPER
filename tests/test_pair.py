import hmac
import json
import secrets
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from plotkeeper import Ledger
from plotkeeper.pair import BoardPair


class PairTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name).resolve()
        self.db = self.root / 'qa.sqlite'
        self.ledger = Ledger(self.db)
        self.addCleanup(self.ledger.close_db)
        self.run_id = self.ledger.enroll('synthetic', str(self.root), 'demo').run_id
        self.ledger.replace_tasks(self.run_id, [dict(task_id='1', title='Top secret', status='completed')])
        self.ledger.add_report(self.run_id, 'report', 'Never return me')
        self.pair = BoardPair(self.db, self.run_id, 'Studio', self.root)
        self.addCleanup(self.pair.server_close)
        thread = threading.Thread(target=self.pair.serve)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.pair.revoked.set)

    def ask(self, *, project='Studio', run=None, path=None, titles=False, key=None, replay=None):
        pair = self.pair
        with socket.create_connection(pair.server_address, timeout=2) as sock:
            with sock.makefile('rb') as stream:
                hello = stream.read(32)
                scope = f'PK2\0{pair.server_address[1]}\0{run or self.run_id}\0{project}\0{path or self.root}\0'.encode()
                data = bytes([titles]) + secrets.token_bytes(32)
                tag = hmac.digest(key or pair.secret, scope + hello + data, 'sha256')
                self.last = data + tag
                sock.sendall(replay or self.last)
                response = stream.read()
        if not response:
            return None
        self.assertEqual(response[:32], hmac.digest(pair.secret, b'board\0' + tag + response[32:], 'sha256'))
        self.assertNotIn(b'Never return me', response)
        return json.loads(response[32:])

    def test_counts_titles_and_no_writes(self):
        before = self.ledger.db.execute('pragma data_version').fetchone()[0]
        self.assertEqual(self.ask()['completed'], 1)
        self.assertEqual(self.ask(titles=True)['tasks'], [])
        self.pair.titles = True
        self.assertEqual(self.ask()['tasks'], [])
        self.assertEqual(self.ask(titles=True)['tasks'][0]['title'], 'Top secret')
        self.assertEqual(before, self.ledger.db.execute('pragma data_version').fetchone()[0])

    def test_scope_replay(self):
        self.assertTrue(self.ask())
        self.assertIsNone(self.ask(replay=self.last))
        for kwargs in [dict(project='studio'), dict(run='a'*32), dict(path='other'), dict(key=bytes(32))]:
            self.assertIsNone(self.ask(**kwargs))

    def test_changed_session(self):
        with self.ledger.db as db:
            db.execute("update runs set root_session_id='other'")
        self.assertIsNone(self.ask())

    def test_closed_run(self):
        with self.ledger.db as db:
            db.execute("update runs set state='CLOSED'")
        self.assertIsNone(self.ask())

    def test_revoke_during_query(self):
        read = self.pair._check_identity
        def after(titles):
            body = read(titles)
            self.pair.revoked.set()
            return body
        self.pair._check_identity = after
        self.assertIsNone(self.ask())

    def test_expiry_closes_listener(self):
        self.pair.deadline = time.monotonic() - 1
        self.assertTrue(self.pair.revoked.wait(2))
        self.assertFalse(self.pair.active())

    def test_wrong_folder_or_missing_db(self):
        with self.assertRaises(ValueError):
            BoardPair(self.db, self.run_id, 'Studio', self.root.parent)
        with self.assertRaises(OSError):
            BoardPair(self.root / 'missing', self.run_id, 'Studio', self.root)
        self.assertFalse((self.root / 'missing').exists())
