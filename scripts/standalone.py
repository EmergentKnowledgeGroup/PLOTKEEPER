"""Source launcher, run by Plotkeeper.cmd in isolated Python mode."""
from pathlib import Path
import sys

if __name__ == '__main__':
    if sys.version_info < (3, 11):
        sys.exit('Plotkeeper needs Python 3.11 or newer.')
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from plotkeeper.cli import main
    sys.exit(main(['view', *sys.argv[1:]]))
