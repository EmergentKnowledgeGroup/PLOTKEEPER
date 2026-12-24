"""Reproducible synthetic ledger and liveness probes; never start a watcher or worker."""
import json
import statistics
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from plotkeeper.service import PlotkeeperService


def timed(operation, db, n=21):
    samples = []
    queries = []
    db.set_trace_callback(queries.append)
    operation()
    db.set_trace_callback(None)
    for _ in range(n):
        start = time.perf_counter_ns()
        operation()
        samples.append((time.perf_counter_ns() - start) / 1e6)
    return dict(ms_median=round(statistics.median(samples), 4),
                ms_p95=round(sorted(samples)[int(.95*n)], 4), queries=len(queries), n=n)


def main(root):
    svc = PlotkeeperService(ledger_path=root/'db', sessions_root=root/'sessions',
                             codex_state_path=root/'missing', session_index_path=root/'index')
    ledger = svc.ledger
    db = ledger.db
    with db:
        db.executemany('INSERT INTO runs(run_id,root_session_id,root_key,state,dashboard_url,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                       ((f'{i:032x}', f's{i}', f'k{i}', 'OPEN' if i < 300 else 'CLOSED', '', str(i), str(i)) for i in range(3000)))
        db.executemany('INSERT INTO children VALUES(?,?)', ((f'{i:032x}', f'child{i}') for i in range(3000)))
        db.executemany('INSERT INTO reports(run_id,kind,text,created_at) VALUES(?,?,?,?)',
                       ((f'{i%3000:032x}', 'report', 'r'*100, 'now') for i in range(30000)))
    def tick():
        with patch.object(svc._stop, 'wait', side_effect=[False, True]):
            svc.watch_forever()
        assert not svc.events_since()[1]
    result = {'idle_tick': timed(tick, db), 'active_list': timed(lambda:ledger.list_runs(True), db),
              'one_run': timed(lambda:ledger.get('0'*32), db),
              'reports': timed(lambda:ledger.reports('0'*32), db),
              'missing_checkin': timed(lambda:ledger.has_report_kind('0'*32,'check-in-request'), db)}
    path = root/'sessions'/'s0.jsonl'
    path.write_bytes((b'{"type":"message","body":"'+b'x'*300+b'"}\n')*25000)
    (root/'index').write_text('{"id":"s0","thread_name":"sample"}\n')
    result['initial_bytes'] = path.stat().st_size
    assert svc.thread_catalog.is_active('s0')
    def append():
        with path.open('ab') as f:
            f.write(b'{"type":"event_msg","payload":{"type":"task_started"}}\n')
        assert svc.thread_catalog.is_active('s0')
    result['append_liveness'] = timed(append, db)
    svc.close_db()
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as folder:
        main(Path(folder))
