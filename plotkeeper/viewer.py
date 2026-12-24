"""Standalone, read-only checklist viewer. No CLI integration or persistent state."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import secrets
import stat
from tempfile import TemporaryDirectory
import webbrowser

from . import checklist
from .service import PlotkeeperService

MAX_BYTES = 2 * 1024 * 1024
MAX_TASKS = 5000
_SAMPLE = '- [x] Open the local board\n- [x] Check progress\n- [ ] Filter a task\n- [ ] Open your own checklist'


def _regular_entry(path: Path):
    # Short Windows names and '..' change spelling when resolved. Check
    # components directly instead, including parents traversed before '..'.
    for part in (*reversed(path.parents), path):
        entry = part.lstat()
        if (stat.S_ISLNK(entry.st_mode) or
                getattr(entry, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError('Use a regular file, not a link.')
    if not stat.S_ISREG(entry.st_mode):
        raise ValueError('Use a regular file, not a link.')
    return entry


class ChecklistView:
    """Publish a whole snapshot, or keep the last good one with an explicit warning."""

    def __init__(self, paths: list[str]):
        self.paths = [Path(p).absolute() for p in paths]
        if len(paths) > 16 or len({os.path.normcase(os.path.normpath(p)) for p in self.paths}) != len(paths):
            raise ValueError('Choose up to 16 distinct checklists.')
        self.key = secrets.token_urlsafe(32)
        self.warning = None
        self._digest = None
        self.label = self.paths[0].name if self.paths else 'Sample checklist'
        if len(paths) > 1:
            self.label += f' + {len(paths)-1} more'

    def read(self) -> list[tuple[Path, bytes]]:
        if not self.paths:
            return [(Path('Getting started.md'), _SAMPLE.encode())]
        remaining = MAX_BYTES
        files = []
        identities = set()
        for path in self.paths:
            if path.suffix.lower() not in ('.md', '.markdown', '.txt'):
                raise ValueError('Select a Markdown or plain text checklist.')
            entry = _regular_entry(path)
            with path.open('rb') as f:
                before = os.fstat(f.fileno())
                if not os.path.samestat(before, entry):
                    raise ValueError('Checklist was replaced during open.')
                identity = (before.st_dev, before.st_ino)
                if identity in identities:
                    raise ValueError('Choose distinct checklists, not aliases of one file.')
                identities.add(identity)
                data = f.read(remaining + 1)
                after = os.fstat(f.fileno())
            if len(data) > remaining:
                raise ValueError('Checklists exceed the combined 2 MiB limit.')
            if (not os.path.samestat(before, _regular_entry(path)) or len(data) != before.st_size
                    or before.st_mtime_ns != after.st_mtime_ns or after.st_size != len(data)):
                raise ValueError('File is changing; retry shortly.')
            remaining -= len(data)
            files.append((Path(path.name), data))
        return files

    def refresh(self, ledger, run_id: str) -> None:
        try:
            files = self.read()
            digest = tuple(hashlib.sha256(data).digest() for _, data in files)
            if self._digest != digest:
                tasks = []
                for name, data in files:
                    page = checklist.parse(data.decode('utf-8-sig'), name, len(tasks))
                    if not page:
                        raise ValueError('No checklist rows in a file.')
                    tasks.extend(page)
                    if len(tasks) > MAX_TASKS:
                        raise ValueError('Maximum 5,000 tasks per board.')
                if not ledger.replace_tasks(run_id, tasks):
                    raise ValueError('Board closed.')
                self._digest = digest
            self.warning = None
        except (ValueError, OSError) as error:
            if self._digest is None:
                raise ValueError('Use readable UTF-8 checklists with task rows (2 MiB / 5,000 tasks max).') from error
            self.warning = 'File unavailable or invalid. Showing the last good snapshot.'


def launch(paths: list[str], *, open_browser: bool = True) -> int:
    view = ChecklistView(paths)
    # No access to a configured Plotkeeper ledger, connector or Codex home.
    with TemporaryDirectory(prefix='plotkeeper-view-') as tmp:
        root = Path(tmp)
        service = PlotkeeperService(ledger_path=':memory:', sessions_root=root,
                                    codex_state_path=root/'none', session_index_path=root/'index')
        try:
            run = service.ledger.enroll('local-checklist', 'Local', 'http://127.0.0.1')
            view.refresh(service.ledger, run.run_id)
            service.viewer = view
            with service.serve(port=0, read_only=True) as server:
                service.dashboard_url = f'http://127.0.0.1:{server.server_port}'
                url = f'{service.dashboard_url}/?run_id={run.run_id}#view={view.key}'
                print('Plotkeeper · read-only. Keep this private link local. Ctrl+C stops the viewer.', flush=True)
                print(url, flush=True)
                if open_browser:
                    webbrowser.open(url)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
        finally:
            service.close_db()
    return 0


def viewer_payload(view, service, path):
    """Restrict this listener to one in-memory run. Do not consult session metadata."""
    with service._poll_lock:
        run = service.ledger.list_runs(True)[0]
        rid = run.run_id
        summary = dict(run_id=rid, task_label=view.label, project_name='Local', state='read only')
        if path == '/api/runs':
            return [summary], 200
        if path != '/api/runs/' + rid:
            return {'error': 'not_found'}, 404
        view.refresh(service.ledger, rid)
        tasks = service.ledger.tasks(rid)
        summary['updated_at'] = service.ledger.get(rid).updated_at
        return {'run': summary, 'tasks': tasks, 'warning': view.warning, 'read_only': True}, 200
