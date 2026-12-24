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


class ScannerRecovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / 'rollout.jsonl'
        self.meta = b'{"type":"session_meta","payload":{"id":"fixture"}}\n'
        self.row = b'{"type":"response_item","payload":{"type":"message","role":"user","content":[{"type":"input_text","text":"$specswarm"}]}}\n'
        self.quiet = self.row.replace(b'$specswarm', b'ordinary12')
        self.db = Ledger(self.root / 'fixture.db')
        self.addCleanup(self.db.close_db)

    def scanner(self):
        from plotkeeper.sessions import SessionScanner
        return SessionScanner(self.root, self.db.watermark, self.db.set_watermark)

    def test_header_truncated_between_activation_reads(self):
        # Force the boundary read and header read into different I/O buffers.
        original = self.meta + b' ' * 70000 + self.row
        for cut in (0, 11, len(self.meta) - 1):
            for restart in (False, True):
                with self.subTest(cut=cut, restart=restart):
                    self.path.write_bytes(original)
                    scanner = self.scanner()
                    boundary = scanner._boundary

                    def interrupt(handle, end):
                        offset = boundary(handle, end)
                        self.path.write_bytes(self.meta[:cut])
                        return offset

                    with mock.patch.object(scanner, '_boundary', interrupt):
                        scanner.initialize()
                    self.assertEqual(self.path.stat().st_size, cut)
                    if restart:
                        scanner = self.scanner()
                    self.path.write_bytes(original)
                    self.assertFalse(any(o.invoked_specswarm for o in scanner.scan()))
                    with self.path.open('ab') as stream:
                        stream.write(self.row)
                    self.assertEqual([o.invoked_specswarm for o in scanner.scan()], [True])
                    self.assertEqual(self.scanner().scan(), [])

    def test_replacement_during_activation_never_inherits_old_offset(self):
        original = self.meta + self.quiet * 600
        replacement = self.meta.replace(b'fixture', b'another')
        for cut in (len(replacement), len(original)):
            for restart in (False, True):
                with self.subTest(cut=cut, restart=restart):
                    self.path.write_bytes(original)
                    scanner = self.scanner()
                    boundary = scanner._boundary
                    data = replacement + self.row + self.quiet * 599

                    def replace(handle, end):
                        offset = boundary(handle, end)
                        self.path.write_bytes(data[:cut])
                        return offset

                    with mock.patch.object(scanner, '_boundary', replace):
                        # The registry already follows the replacement.
                        scanner.initialize(lambda path: 'another')
                    self.assertEqual(self.path.stat().st_size, cut)
                    if restart:
                        scanner = self.scanner()
                    with self.path.open('ab') as stream:
                        if cut == len(replacement):
                            stream.write(self.row)
                    seen = scanner.scan()
                    self.assertEqual([o.session_id for o in seen if o.invoked_specswarm], ['another'])
                    self.assertEqual(self.scanner().scan(), [])

    def test_same_tick_rotation_during_boundary_read(self):
        from plotkeeper import sessions
        for restart in (False, True):
            with self.subTest(restart=restart):
                history = self.meta + self.quiet * 600
                replacement = self.meta.replace(b'fixture', b'another') + self.row + self.quiet * 599
                self.assertEqual(len(history), len(replacement))
                self.path.write_bytes(history)
                stamp = sessions._file_signature(self.path.stat())
                scanner = self.scanner()
                boundary = scanner._boundary

                def replace(handle, end):
                    offset = boundary(handle, end)
                    self.path.write_bytes(replacement)
                    return offset

                with mock.patch.object(sessions, '_file_signature', return_value=stamp), \
                        mock.patch.object(scanner, '_boundary', replace):
                    scanner.initialize(lambda _: 'another')
                if restart:
                    scanner = self.scanner()
                self.assertEqual([o.session_id for o in scanner.scan() if o.invoked_specswarm], ['another'])
                self.assertEqual(self.scanner().scan(), [])

    def test_first_scan_does_not_mix_header_and_events(self):
        from plotkeeper import sessions
        for restart in (False, True):
            for count in (1, 1000):
                with self.subTest(restart=restart, count=count):
                    prefix = self.quiet * count
                    self.path.write_bytes(self.meta + prefix)
                    scanner = self.scanner()
                    scanner.initialize(lambda _: 'fixture')
                    with self.path.open('ab') as stream:
                        stream.write(self.quiet)
                    if restart:
                        scanner = self.scanner()
                    stamp = sessions._file_signature(self.path.stat())
                    replacement = self.meta.replace(b'fixture', b'another') + prefix + self.row
                    self.assertEqual(len(replacement), stamp[2])
                    boundary = scanner._boundary

                    def replace(handle, end):
                        self.path.write_bytes(replacement)
                        return boundary(handle, end)

                    with mock.patch.object(sessions, '_file_signature', return_value=stamp):
                        with mock.patch.object(scanner, '_boundary', replace):
                            first = scanner.scan()
                        self.assertEqual(self.path.read_bytes(), replacement)
                        seen = first + scanner.scan()
                    self.assertEqual([o.session_id for o in seen if o.invoked_specswarm], ['another'])
                    self.assertEqual(self.scanner().scan(), [])

    def test_first_poll_checks_identity_even_when_file_stats_match(self):
        from plotkeeper import sessions
        self.path.write_bytes(self.meta + self.quiet)
        original = sessions._file_signature(self.path.stat())
        scanner = self.scanner()
        scanner.initialize()
        self.path.write_bytes(self.meta.replace(b'fixture', b'another') + self.row)
        self.assertEqual(self.path.stat().st_size, original[2])
        # Model a same-tick Windows rewrite with unchanged creation time.
        with mock.patch.object(sessions, '_file_signature', return_value=original):
            self.assertEqual([o.session_id for o in scanner.scan() if o.invoked_specswarm], ['another'])
            with mock.patch.object(Path, 'open', side_effect=AssertionError('quiet file reopened')):
                self.assertEqual(scanner.scan(), [])
        self.assertEqual(self.scanner().scan(), [])

    def test_partial_record_at_activation(self):
        self.path.write_bytes(self.meta + self.row[:-3])
        s = self.scanner()
        s.initialize()
        self.assertEqual(self.db.watermark(str(self.path)), len(self.meta))
        with self.path.open('ab') as stream:
            stream.write(self.row[-3:])
        self.assertTrue(s.scan()[0].invoked_specswarm)
        self.assertEqual(s.scan(), [])

    def test_rewrite_after_restart(self):
        self.path.write_bytes(self.meta + self.quiet)
        self.scanner().scan()
        s = self.scanner()
        self.assertEqual(s.scan(), [])
        stamp = self.path.stat().st_mtime_ns
        self.path.write_bytes(self.meta + self.row)
        os.utime(self.path, ns=(stamp, stamp + 1000000000))
        self.assertEqual([o.invoked_specswarm for o in s.scan()], [True])
        self.assertEqual(s.scan(), [])

    def test_replacement_before_restart(self):
        self.path.write_bytes(self.meta + self.quiet)
        self.scanner().scan()
        replacement = self.root / 'replacement'
        replacement.write_bytes(self.meta.replace(b'fixture', b'another') + self.row)
        replacement.replace(self.path)
        self.assertEqual([o.session_id for o in self.scanner().scan()], ['another'])
        self.assertEqual(self.scanner().scan(), [])

    def test_replacement_during_open_once(self):
        self.path.write_bytes(self.meta)
        replacement = self.root / 'replacement'
        replacement.write_bytes(self.meta + self.row)
        original = Path.open
        def rotate(path, *args, **kwargs):
            if path == self.path and replacement.exists():
                replacement.replace(path)
            return original(path, *args, **kwargs)
        s = self.scanner()
        with mock.patch.object(Path, 'open', rotate):
            seen = s.scan() + s.scan() + s.scan()
        self.assertEqual([o.invoked_specswarm for o in seen], [True])

    def test_activation_race_never_enrolls_historical_invocation(self):
        original = Path.open
        for fail_open in (False, True):
            with self.subTest(fail_open=fail_open):
                path = self.root / f'start-{fail_open}.jsonl'
                path.write_bytes(self.meta + self.row)
                def change(target, *args, **kwargs):
                    if target == path:
                        if fail_open:
                            raise PermissionError('temporary contention')
                        with original(target, 'ab') as f:
                            f.write(self.quiet)
                    return original(target, *args, **kwargs)
                with mock.patch.object(Path, 'open', change):
                    self.scanner().initialize()
                self.assertEqual(self.db.watermark(str(path)), len(self.meta + self.row))
                with path.open('ab') as f:
                    f.write(self.quiet)
                s = self.scanner()
                self.assertFalse(any(o.invoked_specswarm for o in s.scan()))
                with path.open('ab') as f:
                    f.write(self.row)
                self.assertEqual([o.invoked_specswarm for o in s.scan()], [True])
                self.assertEqual(s.scan(), [])

    def test_growth_with_changed_prior_tail(self):
        self.path.write_bytes(self.meta + self.quiet)
        s = self.scanner()
        s.scan()
        self.path.write_bytes(self.meta + self.row + self.quiet)
        self.assertEqual([o.invoked_specswarm for o in s.scan()], [True])
        self.assertEqual(s.scan(), [])

    def test_rewrite_does_not_duplicate_effects_or_hide_new_copies(self):
        import json
        def line(text):
            return (json.dumps({'payload': {'role': 'user', 'content': text}})+'\n').encode()
        report = line('report: one')
        for n in (0, 150):
            with self.subTest(n=n):
                path = self.root / f'overlap-{n}.jsonl'
                prefix = self.meta + self.row + report
                pad = self.quiet * n
                path.write_bytes(prefix + line('old') + pad + line('claim: after'))
                s = self.scanner()
                first, = s.scan()
                self.assertTrue(first.invoked_specswarm)
                self.assertEqual(len(first.reports), 1)
                path.write_bytes(prefix + line('new') + pad + line('claim: after') + self.quiet)
                for scan in (s.scan(), self.scanner().scan()):
                    self.assertFalse(any(o.claims or o.reports or o.invoked_specswarm for o in scan))
                with path.open('ab') as f:
                    f.write(report)
                new, = self.scanner().scan()
                self.assertEqual(len(new.reports), 1)
                self.assertFalse(new.invoked_specswarm)
                path.write_bytes(prefix + line('different') + pad + line('claim: after') + report * 2)
                changed, = self.scanner().scan()
                self.assertEqual(len(changed.reports), 1)
                # A new report is also a claim (CLAIM_RE). The unchanged
                # explicit claim 'after' must not be returned again.
                self.assertEqual([c['text'] for c in changed.claims], ['one'])
                self.assertFalse(changed.invoked_specswarm)
                self.assertEqual(self.scanner().scan(), [])

    def test_upgrade_preserves_legacy_activation_boundary(self):
        historical = self.meta + self.row + self.quiet
        self.path.write_bytes(historical)
        self.db.set_watermark(str(self.path), len(historical))
        scanner = self.scanner()
        self.assertEqual(scanner.scan(), [])
        self.path.write_bytes(self.meta + self.row + self.quiet.replace(b'ordinary12', b'ordinary34') + self.quiet)
        self.assertFalse(any(o.invoked_specswarm for o in scanner.scan()))
        self.assertEqual(self.db.scan_checkpoint(str(self.path))[1][1], len(historical))
        self.assertEqual(self.scanner().scan(), [])
        with self.path.open('ab') as f:
            f.write(self.row)
        self.assertEqual([o.invoked_specswarm for o in self.scanner().scan()], [True])
        self.assertEqual(self.scanner().scan(), [])

    def test_upgrade_aligns_partial_legacy_boundary(self):
        self.path.write_bytes(self.meta + self.row)
        self.db.set_watermark(str(self.path), len(self.meta + self.row)-3)
        self.assertEqual([o.invoked_specswarm for o in self.scanner().scan()], [True])
        self.assertEqual(self.db.scan_checkpoint(str(self.path))[1][1], len(self.meta))
        self.assertEqual(self.scanner().scan(), [])

    def test_copied_activation_history_is_not_new_work(self):
        from plotkeeper import PlotkeeperService
        for mode in ('identical','ordinary','new_invocation','new_session'):
            with self.subTest(mode=mode):
                root = self.root / mode
                root.mkdir()
                path = root / 'session.jsonl'
                history = self.meta + self.row
                path.write_bytes(history)
                def boot():
                    return PlotkeeperService(ledger_path=root/'db', sessions_root=root,
                        codex_state_path=root/'none', session_index_path=root/'index')
                service = boot()
                try:
                    self.assertEqual(service.poll_once(), [])
                finally:
                    service.close_db()
                replacement = root / 'replacement'
                replacement.write_bytes({'identical': history, 'ordinary': history+self.quiet,
                    'new_invocation': history+self.row,
                    'new_session': history.replace(b'fixture', b'another')}[mode])
                replacement.replace(path)
                service = boot()
                try:
                    expected = ['run_enrolled'] if mode in ('new_invocation','new_session') else []
                    self.assertEqual([e['type'] for e in service.poll_once()], expected)
                    self.assertEqual(service.poll_once(), [])
                    self.assertEqual(service.ledger.watch_candidates(), [])
                finally:
                    service.close_db()

    def test_retry_locked_activation_before_rotation(self):
        self.path.write_bytes(self.meta + self.quiet)
        scanner = self.scanner()
        with mock.patch.object(Path, 'open', side_effect=PermissionError('busy')):
            scanner.initialize()
            self.assertEqual(scanner.scan(), [])
        self.assertEqual(scanner.scan(), [])
        self.assertIsNotNone(self.db.scan_checkpoint(str(self.path))[1][2])
        with mock.patch.object(Path, 'open', side_effect=AssertionError('quiet reopen')):
            self.assertEqual(scanner.scan(), [])
        replacement = self.root / 'new'
        replacement.write_bytes(self.meta.replace(b'fixture', b'another') + self.row)
        replacement.replace(self.path)
        self.assertEqual([o.session_id for o in scanner.scan() if o.invoked_specswarm], ['another'])
        self.assertEqual(self.scanner().scan(), [])

    def test_restore_to_activation_offset_does_not_replay_history(self):
        history = self.meta+self.row
        self.path.write_bytes(history)
        scanner = self.scanner()
        scanner.initialize()
        with self.path.open('ab') as stream:
            stream.write(self.quiet)
        self.assertFalse(any(o.invoked_specswarm for o in scanner.scan()))
        self.path.write_bytes(history)
        self.assertFalse(any(o.invoked_specswarm for o in self.scanner().scan()))
        with self.path.open('ab') as stream:
            stream.write(self.row)
        self.assertEqual([o.invoked_specswarm for o in self.scanner().scan()], [True])

    def test_switch_either_side_of_growing_activation_sample(self):
        for restart in (False, True):
            for early in (False, True):
                for atomic in (False, True):
                    with self.subTest(restart=restart, early=early, atomic=atomic):
                        self.path.write_bytes(self.meta + self.quiet * 3)
                        calls = []

                        def lookup(path):
                            registered = 'another' if calls and early else 'fixture'
                            calls.append(registered)
                            if (len(calls) == 1) == early:
                                new = self.root / 'swap' if atomic else path
                                new.write_bytes(self.meta.replace(b'fixture', b'another') + self.row)
                                if atomic:
                                    new.replace(path)
                            else:
                                with path.open('ab') as stream:
                                    stream.write(self.quiet)
                            return registered

                        scanner = self.scanner()
                        scanner.initialize(lookup)
                        self.assertEqual(len(calls), 2)
                        if restart:
                            scanner = self.scanner()
                        def requests():
                            return [o.session_id for o in scanner.scan() if o.invoked_specswarm]
                        self.assertEqual(requests(), [] if early else ['another'])
                        self.assertEqual(self.scanner().scan(), [])
                        with self.path.open('ab') as stream:
                            stream.write(self.row)
                        self.assertEqual(requests(), ['another'])
                        self.assertEqual(self.scanner().scan(), [])

    def test_registry_observation_fences_indistinguishable_stat(self):
        from plotkeeper import sessions
        # No observable change to size, inode or timestamps across lookup:
        # A was the registered owner sampled, so a subsequent B is new.
        for restart in (False, True):
            with self.subTest(restart=restart):
                self.path.write_bytes(self.meta + self.quiet)
                stamp = sessions._file_signature(self.path.stat())
                def rotate(path):
                    path.write_bytes(self.meta.replace(b'fixture', b'another') + self.row)
                    return 'fixture'
                scanner = self.scanner()
                with mock.patch.object(sessions, '_file_signature', return_value=stamp):
                    scanner.initialize(rotate)
                self.assertEqual(self.path.stat().st_size, stamp[2])
                if restart:
                    scanner = self.scanner()
                self.assertEqual([o.session_id for o in scanner.scan() if o.invoked_specswarm], ['another'])
                self.assertEqual(self.scanner().scan(), [])

    def test_busy_registry_keeps_session_across_appends_and_rotation(self):
        for restart in (False, True):
            for copy in (False, True):
                with self.subTest(restart=restart, copy=copy):
                    self.path.write_bytes(self.meta + self.row + self.quiet * 8)
                    scanner = self.scanner()

                    def observe(path):
                        with path.open('ab') as stream:
                            stream.write(self.quiet)
                        return 'fixture'

                    scanner.initialize(observe)
                    self.assertEqual(self.db.scan_checkpoint(str(self.path))[1][5], 'fixture')
                    other = self.root / 'swap'
                    other.write_bytes(self.path.read_bytes() if copy else
                                      self.meta.replace(b'fixture', b'another') + self.row)
                    other.replace(self.path)
                    if restart:
                        scanner = self.scanner()
                    self.assertEqual([o.session_id for o in scanner.scan() if o.invoked_specswarm],
                                     [] if copy else ['another'])
                    self.assertEqual(self.scanner().scan(), [])

    def test_registry_switch_before_stat_with_locked_replacement(self):
        old_stat = Path.stat
        for restart in (False, True):
            with self.subTest(restart=restart):
                self.path.write_bytes(self.meta)
                other = self.root / 'swap'
                other.write_bytes(self.meta.replace(b'fixture', b'another') + self.row)

                def replace(path, *args, **kwargs):
                    if path == self.path and other.exists():
                        other.replace(path)
                    return old_stat(path, *args, **kwargs)

                scanner = self.scanner()
                with mock.patch.object(Path, 'stat', replace), mock.patch.object(
                        Path, 'open', side_effect=PermissionError('locked')):
                    scanner.initialize(lambda _: 'fixture' if other.exists() else 'another')
                if restart:
                    scanner = self.scanner()
                self.assertFalse(any(o.invoked_specswarm for o in scanner.scan()))
                with self.path.open('ab') as stream:
                    stream.write(self.row)
                self.assertEqual([o.session_id for o in scanner.scan() if o.invoked_specswarm], ['another'])
                self.assertEqual(self.scanner().scan(), [])

    def test_same_tick_switch_after_stat_before_header(self):
        from plotkeeper import sessions
        old_open = Path.open
        for restart in (False, True):
            for copy in (False, True):
                with self.subTest(restart=restart, copy=copy):
                    history = self.meta + (self.row if copy else self.quiet)
                    self.path.write_bytes(history)
                    stamp = sessions._file_signature(self.path.stat())
                    changed = history if copy else self.meta.replace(b'fixture', b'another') + self.row
                    self.assertEqual(len(changed), len(history))

                    def rotate(path, *args, **kwargs):
                        if path == self.path:
                            with old_open(path, 'wb') as stream:
                                stream.write(changed)
                        return old_open(path, *args, **kwargs)

                    scanner = self.scanner()
                    with mock.patch.object(sessions, '_file_signature', return_value=stamp), \
                            mock.patch.object(Path, 'open', rotate):
                        scanner.initialize(lambda _: 'fixture')
                    if restart:
                        scanner = self.scanner()
                    self.assertEqual([o.session_id for o in scanner.scan() if o.invoked_specswarm],
                                     [] if copy else ['another'])
                    self.assertEqual(self.scanner().scan(), [])

    def test_same_tick_switch_followed_by_boundary_append(self):
        from plotkeeper import sessions
        old_open = Path.open
        for restart in (False, True):
            for copy in (False, True):
                with self.subTest(restart=restart, copy=copy):
                    history = self.meta + (self.row if copy else self.quiet)
                    self.path.write_bytes(history)
                    stamp = sessions._file_signature(self.path.stat())
                    changed = history if copy else self.meta.replace(b'fixture', b'another') + self.row
                    self.assertEqual(len(changed), len(history))

                    def rotate(path, *args, **kwargs):
                        if path == self.path:
                            with old_open(path, 'wb') as stream:
                                stream.write(changed)
                        return old_open(path, *args, **kwargs)

                    scanner = self.scanner()
                    # The replacement can also grow while its tail is read.
                    # Model a stable creation time, not a frozen size.
                    signature = sessions._file_signature
                    boundary = scanner._boundary

                    def append_during_read(handle, end):
                        offset = boundary(handle, end)
                        with old_open(self.path, 'ab') as stream:
                            stream.write(self.quiet)
                        return offset

                    def same_tick(stat):
                        return signature(stat)[:3] + stamp[3:]

                    with mock.patch.object(sessions, '_file_signature', same_tick), \
                            mock.patch.object(Path, 'open', rotate), \
                            mock.patch.object(scanner, '_boundary', append_during_read):
                        scanner.initialize(lambda _: 'fixture')
                    if restart:
                        scanner = self.scanner()
                    self.assertEqual([o.session_id for o in scanner.scan() if o.invoked_specswarm],
                                     [] if copy else ['another'])
                    self.assertEqual(self.scanner().scan(), [])

    def test_registry_change_between_stat_and_open(self):
        import sqlite3
        registry = self.root / 'threads.sqlite'
        catalog = ThreadCatalog(registry, self.root)
        db = sqlite3.connect(registry)
        self.addCleanup(db.close)
        db.execute('CREATE TABLE threads(id TEXT,rollout_path TEXT)')
        db.execute('INSERT INTO threads VALUES(?,?)', ('fixture', str(self.path)))
        original = Path.open
        for restart in (False, True):
            for copy in (False, True):
                with self.subTest(restart=restart, copy=copy):
                    db.execute("UPDATE threads SET id='fixture'")
                    db.commit()
                    history = self.meta + self.row + self.quiet
                    self.path.write_bytes(history)
                    other = self.root / 'swap'
                    other.write_bytes(history if copy else self.meta.replace(b'fixture', b'another') + self.row)

                    def rotate(path, *args, **kwargs):
                        if path == self.path and other.exists():
                            other.replace(path)
                            if not copy:
                                db.execute("UPDATE threads SET id='another'")
                                db.commit()
                        return original(path, *args, **kwargs)

                    scanner = self.scanner()
                    with mock.patch.object(Path, 'open', rotate):
                        scanner.initialize(catalog.locked_session)
                    if restart:
                        scanner = self.scanner()
                    self.assertEqual([o.session_id for o in scanner.scan() if o.invoked_specswarm],
                                     [] if copy else ['another'])
                    self.assertEqual(self.scanner().scan(), [])

    def test_replaced_before_first_read_uses_activation_registry_not_current_registry(self):
        import sqlite3
        from plotkeeper import PlotkeeperService
        registry = self.root / 'threads.sqlite'
        def boot():
            service = PlotkeeperService(ledger_path=self.root / 'service.db', sessions_root=self.root,
                                         codex_state_path=registry, session_index_path=self.root / 'index')
            self.addCleanup(service.close_db)
            return service
        self.path.write_bytes(self.meta + self.quiet)
        db = sqlite3.connect(registry)
        self.addCleanup(db.close)
        with db:
            db.execute('CREATE TABLE threads(id TEXT,rollout_path TEXT)')
            db.execute('INSERT INTO threads VALUES(?,?)', ('fixture',str(self.path)))
        with mock.patch.object(Path, 'open', side_effect=PermissionError('busy')):
            boot().close_db()
        with db:
            db.execute("UPDATE threads SET id='another'")
        replacement = self.root / 'new'
        replacement.write_bytes(self.meta.replace(b'fixture',b'another') + self.row)
        replacement.replace(self.path)
        service = boot()
        self.assertEqual([e['session_id'] for e in service.poll_once() if e['type']=='run_enrolled'], ['another'])
        self.assertEqual(service.poll_once(), [])

    def test_locked_rollout_identity_before_first_poll(self):
        sid = b'0191f831-af09-7200-b9c9-006dcf120001'
        other = sid[:-1]+b'2'
        meta = self.meta.replace(b'fixture', sid)
        path = self.root / ('rollout-2026-11-01T12-13-14-' + sid.decode() + '.jsonl')
        for original, new, want in [(meta+self.row, meta+self.row+self.quiet, []),
                                    (meta+self.quiet, meta.replace(sid,other)+self.row, [other.decode()])]:
            path.write_bytes(original)
            with mock.patch.object(Path, 'open', side_effect=PermissionError('busy')):
                self.scanner().initialize()
            replacement = self.root / 'new'
            replacement.write_bytes(new)
            replacement.replace(path)
            self.assertEqual([o.session_id for o in self.scanner().scan() if o.invoked_specswarm], want)
            self.assertEqual(self.scanner().scan(), [])

    def test_unidentifiable_locked_copy_warns_instead_of_replaying(self):
        self.path.write_bytes(self.meta+self.row)
        with mock.patch.object(Path, 'open', side_effect=PermissionError('busy')):
            self.scanner().initialize()
        replacement = self.root / 'copy'
        replacement.write_bytes(self.meta+self.row+self.quiet)
        replacement.replace(self.path)
        with self.assertLogs('plotkeeper.sessions', level='WARNING') as logs:
            self.assertFalse(any(o.invoked_specswarm for o in self.scanner().scan()))
        self.assertIn('preserving history', logs.output[0])
        with self.path.open('ab') as stream:
            stream.write(self.row)
        self.assertEqual([o.invoked_specswarm for o in self.scanner().scan()], [True])

    def test_locked_rollout_rewritten_in_place_before_unlock(self):
        original = b'0191f831-af09-7200-b9c9-006dcf120001'
        other = original[:-1] + b'2'
        meta = self.meta.replace(b'fixture', original)
        path = self.root / ('rollout-2026-11-01T12-13-14-' + original.decode() + '.jsonl')
        for delta in (-1, 0, 1):
            for restart in (False, True):
                with self.subTest(delta=delta, restart=restart):
                    path.write_bytes(meta + self.quiet * 2)
                    before = path.stat()
                    scanner = self.scanner()
                    with mock.patch.object(Path, 'open', side_effect=PermissionError('busy')):
                        scanner.initialize()
                    path.write_bytes(meta.replace(original, other) + self.row + self.quiet * (1 + delta))
                    self.assertEqual(before.st_ino, path.stat().st_ino)
                    if restart:
                        scanner = self.scanner()
                    self.assertEqual([o.session_id for o in scanner.scan() if o.invoked_specswarm], [other.decode()])
                    self.assertEqual(self.scanner().scan(), [])

    def test_locked_rollout_rewritten_copy_keeps_history_fenced(self):
        sid = b'0191f831-af09-7200-b9c9-006dcf120001'
        path = self.root / ('rollout-2026-11-01T12-13-14-' + sid.decode() + '.jsonl')
        history = self.meta.replace(b'fixture', sid) + self.row
        path.write_bytes(history + self.quiet)
        with mock.patch.object(Path, 'open', side_effect=PermissionError('busy')):
            self.scanner().initialize()
        path.write_bytes(history)
        self.assertFalse(any(o.invoked_specswarm for o in self.scanner().scan()))
        # Bytes refilling a shortened, initially unreadable history cannot
        # be proven new. Only the request beyond the original fence is new.
        self.assertEqual(len(self.row), len(self.quiet))
        with path.open('ab') as f:
            f.write(self.row)
        self.assertFalse(any(o.invoked_specswarm for o in self.scanner().scan()))
        with path.open('ab') as f:
            f.write(self.row)
        self.assertEqual([o.invoked_specswarm for o in self.scanner().scan()], [True])

    def test_relative_root_retains_registered_identity(self):
        import sqlite3
        from plotkeeper.sessions import SessionScanner
        # Directory is under the test working drive, including Windows CI.
        with tempfile.TemporaryDirectory(dir='.') as directory:
            root = Path(os.path.relpath(directory))
            path = root / 'anonymous.jsonl'
            path.write_bytes(self.meta + self.quiet)
            database = self.root / 'reg.db'
            db = sqlite3.connect(database)
            try:
                with db:
                    db.execute('CREATE TABLE threads(id TEXT,rollout_path TEXT)')
                    db.execute('INSERT INTO threads VALUES(?,?)', ('fixture',str(path.absolute())))
            finally:
                db.close()
            scanner = SessionScanner(root, self.db.watermark, self.db.set_watermark)
            with mock.patch.object(Path, 'open', side_effect=PermissionError('busy')):
                scanner.initialize(ThreadCatalog(database, root).locked_session)
            replacement = root / 'replacement'
            replacement.write_bytes(self.meta.replace(b'fixture', b'another') + self.row)
            replacement.replace(path)
            self.assertEqual([o.session_id for o in scanner.scan() if o.invoked_specswarm], ['another'])
            self.assertEqual(scanner.scan(), [])

    def test_incomplete_copy_preserves_original_fence_until_identity_is_known(self):
        sid = b'0191f831-af09-7200-b9c9-006dcf120001'
        path = self.root / ('rollout-2026-11-01T12-13-14-' + sid.decode() + '.jsonl')
        meta = self.meta.replace(b'fixture', sid)
        for locked in (True, False):
            for different in (False, True):
                for cut in (0, 11, len(meta)-1, len(meta), len(meta)+10):
                    with self.subTest(locked=locked, different=different, cut=cut):
                        path.write_bytes(meta + self.row)
                        scanner = self.scanner()
                        if locked:
                            with mock.patch.object(Path, 'open', side_effect=PermissionError('busy')):
                                scanner.initialize()
                        else:
                            scanner.initialize()
                        new_id = sid[:-1]+b'2' if different else sid
                        data = meta.replace(sid, new_id)+self.row
                        path.write_bytes(data[:cut])
                        self.assertFalse(any(o.invoked_specswarm for o in scanner.scan()))
                        with path.open('ab') as out:
                            out.write(data[cut:])
                        seen = [o.session_id for o in self.scanner().scan() if o.invoked_specswarm]
                        self.assertEqual(seen, [new_id.decode()] if different else [])
                        self.assertEqual(self.scanner().scan(), [])
                        with path.open('ab') as out:
                            out.write(self.row)
                        self.assertEqual([o.session_id for o in self.scanner().scan() if o.invoked_specswarm], [new_id.decode()])
