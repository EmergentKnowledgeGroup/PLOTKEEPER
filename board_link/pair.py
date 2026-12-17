"""Explicit, short-lived Workbench board. No service configuration or writes."""
from __future__ import annotations

from contextlib import closing
import hmac
import json
import os
import re
import secrets
import socket
import socketserver
import sqlite3
import threading
import time
from pathlib import Path

from .board import snapshot


def _read(sock: socket.socket, size: int, end: float) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        left = end - time.monotonic()
        if left <= 0:
            raise TimeoutError
        sock.settimeout(left)
        part = sock.recv(size - len(buf))
        if not part:
            raise EOFError
        buf.extend(part)
    return bytes(buf)


def _folder(path: str) -> Path:
    root = Path(path)
    if not root.is_absolute() or str(root).startswith('\\\\'):
        raise ValueError('Expected a local absolute folder')
    root = root.resolve(strict=True)
    if not root.is_dir() or str(root).startswith('\\\\'):
        raise ValueError('Expected a local project directory')
    return root


class BoardPair(socketserver.TCPServer):
    """Only one serial, bounded request at a time. Revoke by closing the process."""
    def __init__(self, ledger: Path, run: str, project: str, folder: Path,
                 *, titles: bool = False, seconds: int = 900):
        if not re.fullmatch('[a-f0-9]{32}', run) or not 1 <= seconds <= 900:
            raise ValueError('Invalid run or expiry')
        if not project.isprintable() or not 1 <= len(project.encode()) <= 768:
            raise ValueError('Invalid Workbench project ID')
        if not ledger.is_absolute() or str(ledger).startswith('\\\\'):
            raise ValueError('Local ledger required')
        self.run, self.project, self.titles = run, project, titles
        self.folder = _folder(str(folder))
        self.ledger = ledger.resolve(strict=True)
        if not self.ledger.is_file() or str(self.ledger).startswith('\\\\'):
            raise ValueError('Invalid ledger')
        self.original = self.ledger.stat()
        self.directory = self.folder.stat()
        self.identity = None
        self._check_identity()
        self.secret = secrets.token_bytes(32)
        self.revoked = threading.Event()
        self.deadline = time.monotonic() + seconds
        # Stay inside the dynamic range even on systems with lower ephemeral ports.
        for _ in range(24):
            try:
                super().__init__(('127.0.0.1', 49152 + secrets.randbelow(16384)), _Handler)
                break
            except OSError:
                continue
        else:
            raise OSError('No available local pairing port')
        self.timeout = .25

    @classmethod
    def from_selection(cls, ledger: Path, stamp: os.stat_result, item: tuple,
                       project: str, *, titles: bool = False) -> BoardPair:
        """Bind the displayed enrollment without assuming canonical spelling in SQLite."""
        run, cwd, _, session, root, created = item
        # __init__ compares resolved folders. Separately check the original, raw
        # enrollment against the selected row to catch changes while issuing.
        pair = cls(ledger, run, project, _folder(cwd), titles=titles)
        if pair.identity != (session, root, created, cwd) or not os.path.samestat(pair.original, stamp):
            pair.server_close()
            raise ValueError('Scope changed')
        return pair

    @property
    def code(self) -> str:
        return f'PK3.{self.server_address[1]}.{self.run}.{self.secret.hex()}'

    def _check_identity(self, titles: bool | None = None, start: int = 0) -> bytes:
        # Never instantiate Ledger here: its constructor can migrate a database.
        if not os.path.samestat(self.ledger.stat(), self.original) or not os.path.samestat(self.folder.stat(), self.directory):
            raise ValueError('Replaced ledger or folder')
        with closing(sqlite3.connect(self.ledger.as_uri() + '?mode=ro', uri=True, timeout=.25)) as db:
            db.row_factory = sqlite3.Row
            end = time.monotonic() + .6
            db.set_progress_handler(lambda: int(time.monotonic() > end), 1000)
            db.executescript('PRAGMA trusted_schema=OFF; PRAGMA query_only=ON; BEGIN;')
            row = db.execute('''SELECT root_session_id, root_key, created_at, cwd FROM runs
                    WHERE run_id=? AND state IN ('OPEN','REVIEW_REQUIRED','REVIEW_PENDING','REVIEWED')
                    AND closed_at IS NULL''', (self.run,)).fetchone()
            if not row or not row[0].strip() or row[0].startswith('msg_') or not row[3]:
                raise ValueError('Run unavailable')
            if str(_folder(row[3])) != str(self.folder) or self.identity not in (None, tuple(row)):
                raise ValueError('Enrolled project or run changed')
            if titles is None:
                self.identity = tuple(row)
                return b''
            status, result = snapshot(db, self.run, 'tasks' if titles and self.titles else 'counts', self.secret, start)
            if status != 200:
                raise ValueError('Run unavailable')
            return json.dumps(result, separators=(',', ':')).encode()

    def active(self) -> bool:
        return not self.revoked.is_set() and time.monotonic() < self.deadline

    def serve(self) -> None:
        try:
            while self.active():
                self.handle_request()
        finally:
            self.revoked.set()
            self.server_close()

    def exchange(self, sock: socket.socket) -> None:
        sock.settimeout(.5)
        nonce = secrets.token_bytes(32)
        sock.sendall(nonce)
        data = _read(sock, 65, min(time.monotonic() + 1, self.deadline))
        if data[0] not in (0, 1):
            return
        scope = f'PK3\0{self.server_address[1]}\0{self.run}\0{self.project}\0{self.folder}\0'.encode()
        expected = hmac.digest(self.secret, scope + nonce + data[:33], 'sha256')
        if not self.active() or not hmac.compare_digest(expected, data[33:]):
            return
        body = self._check_identity(bool(data[0]), int.from_bytes(data[1:5], 'big'))
        if not os.path.samestat(self.ledger.stat(), self.original) or not os.path.samestat(self.folder.stat(), self.directory):
            return
        if self.active() and len(body) <= 131072:
            tag = hmac.digest(self.secret, b'board\0' + expected + body, 'sha256')
            sock.settimeout(.5)
            sock.sendall(tag + body)


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            self.server.exchange(self.request)
        except (OSError, EOFError, ValueError, TypeError, sqlite3.Error):
            # No request logging, diagnostic oracle or fallback to a different run.
            return
