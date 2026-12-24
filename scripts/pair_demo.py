"""Work with a fresh synthetic ledger only. Does not start the dashboard service."""
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    if sys.version_info < (3, 11):
        sys.exit('Plotkeeper needs Python 3.11 or newer.')
    sys.path.insert(0, str(ROOT))
    from examples.demo import build_demo
    from plotkeeper.pair import BoardPair
    print('In Workbench 0.3.9 register this folder, then open its Plotkeeper board:')
    print(ROOT)
    project = input('Paste the Workbench project ID: ').strip()
    try:
        with tempfile.TemporaryDirectory(dir=ROOT, prefix='.pair-demo-') as directory:
            runtime = Path(directory) / 'fixture'
            service, run = build_demo(runtime, 0)
            service.close_db()
            with BoardPair(runtime / 'plotkeeper.sqlite3', run, project, ROOT, titles=True) as pair:
                print('Sample only. Titles allowed. Ctrl+C revokes; expires in 15 minutes.')
                print('Paste the entire private code in Workbench. Do not share it:')
                print(pair.code, flush=True)
                pair.serve()
    except KeyboardInterrupt:
        pass
