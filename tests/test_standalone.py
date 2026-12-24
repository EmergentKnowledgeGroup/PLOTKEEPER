from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase, mock
import json
import sqlite3

from plotkeeper.service import PlotkeeperService
from plotkeeper.viewer import ChecklistView
from plotkeeper.review_runner import scoped_review_args, ReviewToolsUnavailable


class Standalone(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.file = root / 'My plan.md'
        self.file.write_text('- [x] first\n~~~\n- [ ] hidden\n~~~\n- [ ] second', encoding='utf-8')
        self.s = PlotkeeperService(ledger_path=':memory:', sessions_root=root/'no-sessions',
                                   codex_state_path=root/'none', session_index_path=root/'index')
        self.addCleanup(self.s.close_db)
        self.db = self.s.ledger
        self.rid = self.db.enroll('root', 'project', 'http://127.0.0.1').run_id
        self.v = ChecklistView([str(self.file)])
        self.v.refresh(self.db, self.rid)

    def test_refresh_retains_last_good_then_recovers(self):
        before = self.db.tasks(self.rid)
        self.assertEqual([t['status'] for t in before], ['completed', 'pending'])
        self.file.unlink()
        self.v.refresh(self.db, self.rid)
        self.assertTrue(self.v.warning)
        self.assertEqual(before, self.db.tasks(self.rid))
        for payload in [b'', b'\xff', b'x' * (2 * 1024 * 1024 + 1)]:
            self.file.write_bytes(payload)
            self.v.refresh(self.db, self.rid)
            self.assertTrue(self.v.warning)
            self.assertEqual(before, self.db.tasks(self.rid))
        self.file.write_text('- [ ] updated', encoding='utf-8')
        self.v.refresh(self.db, self.rid)
        self.assertIsNone(self.v.warning)
        self.assertEqual(self.db.tasks(self.rid)[0]['title'], 'updated')

    def test_invalid_contract_and_missing_file_preserve_plan(self):
        before = self.db.tasks(self.rid)
        self.file.write_text('1. new', encoding='utf-8')
        self.assertFalse(self.s.sync_plan(self.rid, [str(self.file)], str(self.file))['ok'])
        self.assertFalse(self.s.sync_plan(self.rid, [str(self.file), 'missing'])['ok'])
        self.assertEqual(self.db.tasks(self.rid), before)
        with mock.patch.object(self.db, '_write_contract', side_effect=sqlite3.OperationalError('full')):
            with self.assertRaises(sqlite3.OperationalError):
                self.db.replace_tasks(self.rid, [], contract=('path', {}))
        self.assertEqual(self.db.tasks(self.rid), before)

    def test_explicit_optional_proxy_only(self):
        args = ['codex.exe', 'exec', 'fixture']
        with mock.patch.dict('os.environ', {'PLOTKEEPER_LAZY_MCP_ROOT': ''}):
            self.assertEqual(scoped_review_args(args), args)
            with self.assertRaises(ReviewToolsUnavailable):
                scoped_review_args(args, lazy_root=Path('relative'))

    @contextmanager
    def server(self):
        with self.s.serve(port=0, read_only=True) as server:
            t = Thread(target=server.serve_forever, args=(0.02,))
            t.start()
            try:
                def request(method, path, headers=None, status=200):
                    c = HTTPConnection('127.0.0.1', server.server_port, timeout=3)
                    try:
                        c.request(method, path, headers=headers or {})
                        r = c.getresponse()
                        self.assertEqual(r.status, status)
                        return r.read()
                    finally:
                        c.close()
                yield request
            finally:
                server.shutdown()
                t.join()

    def test_viewer_is_private_and_read_only(self):
        self.s.viewer = self.v
        with self.assertRaises(ValueError):
            self.s.serve(port=0)
        with self.server() as call:
            headers = {'X-Plotkeeper-Viewer': self.v.key}
            self.assertIn(b'data-mode="checklist"', call('GET', '/'))
            call('GET', '/api/runs', status=403)
            call('GET', '/api/runs', {'X-Plotkeeper-Viewer':'bad'}, 403)
            call('GET', '/api/runs', {**headers, 'Host':'other'}, 403)
            call('GET', '/api/current', headers, 404)
            call('GET', '/api/board/'+self.rid, headers, 404)
            run = json.loads(call('GET', '/api/runs', headers))[0]
            data = call('GET', '/api/runs/'+run['run_id'], headers)
            self.assertEqual(len(json.loads(data)['tasks']), 2)
            self.assertNotIn(str(self.file.parent).encode(), data)
            self.assertNotIn(self.v.key.encode(), data)
            call('POST', '/api/runs/'+self.rid+'/inject-review', headers, 405)

    def test_demo_refuses_every_action(self):
        with self.server() as call:
            self.assertIn(b'data-mode="demo"', call('GET', '/'))
            for path in ['poll', 'open-browser', 'runs/'+self.rid+'/check-in', 'runs/'+self.rid+'/retry-review']:
                call('POST', '/api/'+path, status=405)

    def test_parent_spelling_and_duplicate(self):
        child = self.file.parent / 'child'
        child.mkdir()
        alias = child / '..' / self.file.name
        self.assertEqual(ChecklistView([str(alias)]).read(), self.v.read())
        with self.assertRaises(ValueError):
            ChecklistView([str(self.file), str(alias)])

    def test_linked_file_and_directory_rejected(self):
        direct = self.file.parent / 'alias.md'
        folder = self.file.parent / 'alias'
        try:
            direct.symlink_to(self.file)
            folder.symlink_to(self.file.parent, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        for path in (direct, folder / self.file.name):
            with self.assertRaises(ValueError):
                ChecklistView([str(path)]).read()

    def test_duplicate_or_incorrect_files(self):
        with self.assertRaises(ValueError):
            ChecklistView([str(self.file)]*2)
        with self.assertRaises(ValueError):
            ChecklistView(['not_markdown.exe']).read()
