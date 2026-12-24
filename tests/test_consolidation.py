"""Release regressions against synthetic local data, never a live profile."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from plotkeeper import Ledger
from plotkeeper.sessions import ThreadCatalog
from plotkeeper.viewer import ChecklistView


class Consolidation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_aliases_cannot_duplicate_tasks(self):
        path = self.root / 'plan.md'
        path.write_text('- [ ] once', encoding='utf-8')
        alias = self.root / 'other.md'
        os.link(path, alias)
        with self.assertRaisesRegex(ValueError, 'distinct'):
            ChecklistView([str(path), str(alias)]).read()

    def test_concurrent_session_change_retried_before_caching(self):
        path = self.root / 'log.jsonl'
        path.write_bytes(b'{}\n')
        a, b = (1, 2, 3, 4, 5), (1, 2, 4, 5, 6)
        for signatures in ([a,b,b,b,b], [a,a,b,b,b,b], [a,b]*3):
            catalog = ThreadCatalog(self.root / 'none', self.root, self.root / 'index')
            with mock.patch.object(catalog, 'metadata', return_value={}), \
                    mock.patch.object(catalog, '_rollout_path', return_value=path), \
                    mock.patch('plotkeeper.sessions._file_signature', side_effect=signatures), \
                    mock.patch('plotkeeper.sessions.active_at_end', return_value=True):
                expected = signatures != [a,b]*3
                self.assertEqual(catalog.is_active('test'), expected)
                self.assertEqual('test' in catalog._active_cache, expected)

    def test_shrinking_board_keeps_selection(self):
        try:
            from board_link.desktop import Desk
        except ImportError as error:
            if error.name not in ('tkinter', '_tkinter'):
                raise
            self.skipTest('Tk not installed')
        path = self.root / 'db.sqlite'
        ledger = Ledger(path)
        self.addCleanup(ledger.close_db)
        rid = ledger.enroll('synthetic',str(self.root),'demo').run_id
        tasks = [dict(task_id=str(i), title=str(i), status='pending') for i in range(123)]
        ledger.replace_tasks(rid,tasks)
        desk = mock.MagicMock(file=path, key=b'k'*32, offset=0)
        desk.current.return_value = rid, str(self.root)
        Desk.view(desk,0)
        Desk.view(desk,50)
        self.assertEqual(desk.offset,50)
        ledger.replace_tasks(rid,tasks[:60])
        Desk.view(desk,50)
        self.assertEqual(desk.offset,0)
        desk.select.assert_not_called()
        desk.refresh.configure.assert_called_with(state='normal')
        desk.page.configure.assert_called_with(text='Board changed · back to start')
        desk.current.side_effect = ValueError('Reopen ledger')
        Desk.view(desk,50)
        desk.select.assert_called_once_with(clear=True)

    def test_launchers_probe_before_dispatch(self):
        for name in ('Plotkeeper.cmd', 'PairDemo.cmd', 'Board Link.cmd'):
            script = (Path(__file__).resolve().parents[1] / name).read_text(encoding='utf-8')
            probe, tail = script.split('if errorlevel 1 goto python')
            self.assertIn('sys.version_info', probe)
            if name == 'Board Link.cmd':
                self.assertIn('tkinter', probe)
            self.assertLess(tail.index('goto done'),tail.index(':python'))
            self.assertIn('python.exe -I -B -S',tail)
