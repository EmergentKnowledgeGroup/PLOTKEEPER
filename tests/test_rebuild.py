"""No real sessions, services, registry or reviewers are required."""
import io
import itertools
import json
import os
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest import mock

from plotkeeper import Ledger, PlotkeeperService
from plotkeeper.activity import active_at_end, reverse_records
from plotkeeper.sessions import ThreadCatalog


class Activity(unittest.TestCase):
    def test_block_boundaries(self):
        for size in (1, 2, 31, 128, 1024, 65536):
            data = ('\n \nabc\r\n' + '東京'*400 + '\nend').encode()
            records = list(reverse_records(io.BytesIO(data), len(data), size))
            self.assertEqual(records, [b'end', ('東京'*400).encode(), b'abc\r'])

    def test_equivalent_to_forward_state_machine(self):
        terminal = ThreadCatalog.TERMINAL_TYPES
        tokens = ('turn_aborted', 'turn_complete', 'task_complete', 'token_count',
                  'task_started', 'user', 'function_call', 'message')
        for sequence in itertools.product(tokens, repeat=4):
            lines = []
            active = True
            for typ in sequence:
                if typ in terminal:
                    active = False
                elif typ not in ('token_count', 'message'):
                    active = True
                obj = {'type': 'event_msg', 'payload': {'type': typ}}
                if typ in ('message', 'function_call'):
                    obj = {'type': typ}
                if typ == 'user':
                    obj = {'role': typ}
                lines.append(json.dumps(obj).encode())
            data = b'\r\n'.join(lines)
            self.assertEqual(active_at_end(io.BytesIO(data), len(data), terminal), active, sequence)

    def test_reads_one_block_for_decisive_tail(self):
        data = b'metadata\n'*200000 + b'{"type":"event_msg","payload":{"type":"turn_complete"}}\n'
        stream = io.BytesIO(data)
        with mock.patch.object(stream, 'read', wraps=stream.read) as read:
            self.assertFalse(active_at_end(stream, len(data), ThreadCatalog.TERMINAL_TYPES))
            read.assert_called_once_with(65536)

    def test_rotation_truncation_and_fixed_timestamp_growth(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 's.jsonl'
            catalog = ThreadCatalog(root/'missing', root, root/'titles')
            path.write_bytes(b'metadata\n')
            stamp = path.stat().st_mtime_ns
            self.assertTrue(catalog.is_active('s'))
            with path.open('ab') as f:
                f.write(b'{"type":"event_msg","payload":{"type":"task_complete"}}\n')
            os.utime(path, ns=(stamp, stamp))
            self.assertFalse(catalog.is_active('s'))
            replacement = root / 'replacement'
            replacement.write_bytes(b'x'*path.stat().st_size)
            os.utime(replacement, ns=(stamp, stamp))
            replacement.replace(path)
            self.assertTrue(catalog.is_active('s'))
            path.write_bytes(b'')
            self.assertFalse(catalog.is_active('s'))


class Rebuild(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.svc = PlotkeeperService(ledger_path=self.root/'db', sessions_root=self.root/'sessions',
                                      codex_state_path=self.root/'missing', session_index_path=self.root/'titles')
        self.addCleanup(self.svc.close_db)
        self.db = self.svc.ledger
        self.rid = self.db.enroll('SECRET-root', str(self.root), 'SECRET-url').run_id

    def test_single_snapshot_list_matches_exact(self):
        for i in range(15):
            rid = self.db.enroll('sid'+str(i), None, '').run_id
            for child in reversed(range(i)):
                self.db.attach_child(rid, str(child))
        with self.db.db:
            self.db.db.execute("UPDATE runs SET state='CLOSED' WHERE run_id=?", (self.rid,))
        self.db.enroll('SECRET-root', None, '')
        for active in (False, True):
            statements = []
            self.db.db.set_trace_callback(statements.append)
            runs = self.db.list_runs(active)
            self.db.db.set_trace_callback(None)
            self.assertEqual(len(statements), 1)
            self.assertEqual(len(runs), 17 - int(active))
            self.assertEqual(runs, [self.db.get(r.run_id) for r in runs])

    def test_watcher_no_spurious_work_or_retries(self):
        self.assertEqual(self.db.watch_candidates(), [])
        self.db.mark_review_required(self.rid)
        self.assertEqual(self.db.watch_candidates(), [(self.rid, 'REVIEW_REQUIRED')])
        token, _ = self.db.claim_launch(self.rid, 'review', owner_pid=11, owner_created='a')
        self.assertEqual(self.db.watch_candidates(), [(self.rid, 'REVIEW_PENDING')])
        self.db.finish_launch(token, returncode=23)
        self.assertEqual(self.db.watch_candidates(), [])
        token, _ = self.db.claim_launch(self.rid, 'review', owner_pid=11, owner_created='a', retry=True)
        self.db.finish_launch(token, returncode=None, diagnostic='launch_identity_unknown')
        self.assertEqual(self.db.watch_candidates(), [])
        self.assertEqual(self.svc.retry_review(self.rid, runner=lambda *a, **k: self.fail())['error'], 'launch_identity_unknown')

    def test_cross_connection_claim_and_reopen(self):
        self.db.mark_review_required(self.rid)
        other = Ledger(self.db.path)
        self.addCleanup(other.close_db)
        barrier = threading.Barrier(2)
        results = []
        def claim(db):
            barrier.wait(3)
            results.append(db.claim_launch(self.rid, 'review', owner_pid=1, owner_created='a'))
        threads = [threading.Thread(target=claim, args=(db,)) for db in (self.db, other)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        self.assertEqual(len(results), 2)
        self.assertEqual(sum(bool(token) for token, _ in results), 1)
        self.assertIn((None, 'root_launch_active'), results)

    def test_board_redaction_and_closure(self):
        rid = self.rid
        self.db.attach_child(rid, 'SECRET-child')
        self.db.add_report(rid, 'check-in-request', 'SECRET-content', evidence=['SECRET-evidence'])
        self.db.replace_tasks(rid, [dict(task_id=f'SECRET-{i}', title='title'*40, owner='SECRET-owner',
                                        source='SECRET-path', status='completed' if i < 15 else 'pending') for i in range(75)])
        with mock.patch.object(self.svc.thread_catalog, 'metadata', side_effect=AssertionError):
            for mode in ('counts', 'tasks'):
                changes = self.db.db.total_changes
                status, board = self.db.board_snapshot(rid, mode)
                self.assertEqual(self.db.db.total_changes, changes)
                self.assertEqual(status, 200)
                self.assertNotIn('SECRET', json.dumps(board))
                self.assertEqual((board['total'], board['completed'], board['children'], board['check_in']), (75, 15, 1, 'pending'))
                self.assertEqual(len(board['tasks']), 50 if mode == 'tasks' else 0)
                if mode == 'tasks':
                    self.assertEqual(len(board['tasks'][0]['title']), 160)
                else:
                    self.assertNotIn('titletitle', json.dumps(board))
        with self.db.db:
            self.db.db.execute("UPDATE runs SET state='CLOSED'")
        self.assertEqual(self.db.board_snapshot(rid, 'tasks'), (410, {'error': 'run_closed'}))

    def test_board_loopback_protocol(self):
        with self.assertRaises(ValueError):
            self.svc.serve('0.0.0.0', 0, workbench_view='counts')
        for mode in ('off', 'counts', 'tasks'):
            server = self.svc.serve(port=0, workbench_view=mode)
            thread = threading.Thread(target=server.serve_forever, args=(.01,))
            thread.start()
            try:
                def get(path, **headers):
                    conn = HTTPConnection('127.0.0.1', server.server_port, timeout=3)
                    try:
                        conn.request('GET', '/api/board/' + path, headers=headers)
                        response = conn.getresponse()
                        self.assertIsNone(response.getheader('Access-Control-Allow-Origin'))
                        self.assertEqual(response.getheader('Cache-Control'), 'no-store')
                        return response.status, json.loads(response.read())
                    finally:
                        conn.close()
                header = {'X-Plotkeeper-View':'1'}
                code, payload = get(self.rid, **header)
                if mode != 'off':
                    self.assertEqual(payload['view'], 'counts')
                    self.assertEqual(get(self.rid, **header, **{'X-Plotkeeper-Fields': 'raw'})[0], 400)
                    code, payload = get(self.rid, **header, **{'X-Plotkeeper-Fields': 'tasks'})
                if mode == 'off':
                    self.assertEqual(code, 404)
                    continue
                self.assertEqual((code, payload['run_id'], payload['view']), (200, self.rid, mode))
                self.assertEqual(get(self.rid)[0], 403)
                self.assertEqual(get(self.rid, Origin='null', **header)[0], 403)
                self.assertEqual(get(self.rid, Host='example.org', **header)[0], 403)
                for suffix in ('', self.rid+'?x=1', '0'*32, self.rid+'/extra'):
                    self.assertEqual(get(suffix, **header)[0], 404)
            finally:
                server.shutdown()
                thread.join(3)
                server.server_close()

    def test_dashboard_single_statement_with_live_child_and_check_in(self):
        db = self.db
        for n in range(30):
            rid = db.enroll('parent'+str(n), None, '').run_id
            db.attach_child(rid, 'child'+str(n))
            if n % 2:
                db.replace_tasks(rid, [dict(task_id='t', title='Test')])
            if n % 3:
                db.add_report(rid, 'check-in-request', '')
                if n % 5:
                    db.add_report(rid, 'check-in-acknowledged', '')
        db.mark_review_required(self.rid)
        token, _ = db.claim_launch(self.rid, 'review', owner_pid=11, owner_created='x')
        db.finish_launch(token, returncode=1)
        with mock.patch.object(self.svc.thread_catalog, 'metadata', return_value={'title':'sample'}), \
                mock.patch.object(self.svc.thread_catalog, 'is_active', side_effect=lambda s:not s.startswith('parent')):
            reference = [self.svc._run_payload(r) for r in self.svc._interactive_runs()]
            statements = []
            db.db.set_trace_callback(statements.append)
            try:
                self.assertEqual(self.svc.dashboard_inventory(), reference)
            finally:
                db.db.set_trace_callback(None)
        self.assertEqual(len(reference), 31)
        self.assertEqual(len(statements), 1)

    def test_no_replay_after_touch_and_malformed_json_values(self):
        path = self.root / 'sessions' / 'touch.jsonl'
        path.write_text('{"type":"session_meta","payload":{"id":"SECRET-root"}}\n'
                        'null\n[1]\n{"type":"message","payload":{"role":"assistant","content":"report: test"}}\n')
        self.svc.poll_once()
        reports = self.db.reports(self.rid)
        self.assertTrue(reports)
        os.utime(path, (path.stat().st_atime, path.stat().st_mtime+2))
        self.svc.poll_once()
        self.assertEqual(reports, self.db.reports(self.rid))

    def test_watcher_and_manual_poll_serialize(self):
        entered, release = threading.Event(), threading.Event()
        def wait():
            entered.set()
            release.wait(3)
            return []
        with mock.patch.object(self.svc.scanner, 'scan', side_effect=wait) as scan:
            first = threading.Thread(target=self.svc.poll_once)
            second = threading.Thread(target=self.svc.poll_once)
            first.start()
            self.assertTrue(entered.wait(2))
            second.start()
            second.join(.05)
            try:
                self.assertEqual(scan.call_count, 1)
            finally:
                release.set()
                first.join(2)
                second.join(2)
            self.assertEqual(scan.call_count, 2)

    def test_cross_origin_post_and_board_write_rejected(self):
        with self.svc.serve(port=0, workbench_view='tasks') as server:
            thread = threading.Thread(target=server.serve_forever, args=(.01,))
            thread.start()
            try:
                calls = [('/api/runs/'+self.rid+'/check-in', {'Origin':'null'}, 403),
                         ('/api/board/'+self.rid, {}, 405)]
                for path, headers, expected in calls:
                    conn = HTTPConnection('127.0.0.1', server.server_port, timeout=3)
                    try:
                        conn.request('POST', path, b'{}', headers)
                        self.assertEqual(conn.getresponse().status, expected)
                    finally:
                        conn.close()
                # A request body can arrive in a separate TCP packet. An early
                # server close on Windows can turn a 403/405 into WinError 10053.
                for path, headers, expected in calls:
                    conn = HTTPConnection('127.0.0.1', server.server_port, timeout=3)
                    try:
                        conn.putrequest('POST', path)
                        for key, value in headers.items():
                            conn.putheader(key, value)
                        conn.putheader('Content-Length', '2')
                        conn.endheaders()
                        threading.Event().wait(.02)
                        conn.send(b'{}')
                        response = conn.getresponse()
                        self.assertEqual(response.status, expected)
                        self.assertIn('error', json.loads(response.read()))
                    finally:
                        conn.close()
                self.assertFalse(self.db.reports(self.rid))
            finally:
                server.shutdown()
                thread.join(3)

    def test_root_session_identity_when_child_active(self):
        self.db.attach_child(self.rid, 'child')
        catalog = self.svc.thread_catalog
        with mock.patch.object(catalog, 'metadata', side_effect=lambda sid: {'id': sid, 'task_label': 'label:'+sid}), \
                mock.patch.object(catalog, 'is_active', side_effect=lambda sid: sid == 'child'), \
                self.svc.serve(port=0) as server:
            thread = threading.Thread(target=server.serve_forever, args=(.01,))
            thread.start()
            conn = HTTPConnection('127.0.0.1', server.server_port, timeout=3)
            try:
                conn.request('GET', '/api/runs/'+self.rid)
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                data = json.loads(response.read())
                self.assertEqual(data['run']['bound_session_id'], 'child')
                root = data['sessions'][0]
                self.assertEqual((root['session_id'],root['task_id'],root['task_label']),
                                 ('SECRET-root','SECRET-root','label:SECRET-root'))
            finally:
                conn.close()
                server.shutdown()
                thread.join(3)
