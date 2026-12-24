from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from .activity import active_at_end
from .models import SessionObservation

SPEC_RE = re.compile(r"(?:\$specswarm\b|\brun\s+specswarm\b)", re.IGNORECASE)
CLAIM_RE = re.compile(r"(?:claim|report)\s*[:=]\s*(.+)", re.IGNORECASE)
EVIDENCE_RE = re.compile(r"https?://[^\s)]+", re.IGNORECASE)
GOAL_COMPLETE_RE = re.compile(r"(?:PK:GOAL_COMPLETE_REQUEST|\bgoal\s+(?:is\s+)?complete\b)", re.IGNORECASE)
# The marker is only a routing envelope.  A PASS is not authoritative without
# the exact immutable receipt locator emitted by the independent reviewer.
# Keep the locator optional at parse time so adverse/legacy markers remain
# observable; the service rejects PASS envelopes that omit it.
REVIEW_RESULT_RE = re.compile(
    r"PK:REVIEW_RESULT\s+run_id=(\S+)\s+verdict=(PASS|PARTIAL|FAIL|BLOCKED)\s+"
    r"open_items=(\d+)(?:\s+receipt_locator=(\S+))?",
    re.IGNORECASE,
)
ATTACH_RE = re.compile(r"Plotkeeper-Run-ID\s*:\s*([A-Za-z0-9_-]+)", re.IGNORECASE)


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(_text(item) for item in value)
    if isinstance(value, dict):
        return "\n".join(_text(v) for v in value.values())
    return ""


def _payload(obj: dict[str, Any]) -> dict[str, Any]:
    payload = obj.get("payload")
    return payload if isinstance(payload, dict) else {}


def _meta(obj: dict[str, Any]) -> tuple[str | None, str | None, str | None, str | None]:
    p = _payload(obj)
    # ``payload.id`` on ordinary message records is a message id, not a new
    # session id. Only session metadata may establish/replace the session id.
    sid = (p.get("id") if obj.get("type") == "session_meta" else None) or p.get("session_id") or obj.get("session_id")
    parent = (p.get("parent_session_id") or p.get("parent_id") or
              p.get("parent_thread_id") or p.get("parentThreadId"))
    # Codex may materialize one root task as multiple session files (for
    # example, after a worktree handoff). Prefer a task/thread identity and
    # then a message identity over the per-file session id.
    canonical = _canonical_id(p)
    return (str(sid) if sid else None, str(parent) if parent else None,
            str(p.get("cwd")) if p.get("cwd") else None, canonical)


def _canonical_id(payload: dict[str, Any]) -> str | None:
    for key in ("root_task_id", "rootTaskId", "task_id", "taskId", "conversation_id", "conversationId", "thread_id", "threadId"):
        value = payload.get(key)
        if value:
            return f"task:{value}"
    return None


def _task_id(payload: dict[str, Any], *, allow_session_id: bool = False) -> str | None:
    """Return a stable Codex task/thread identity when one is exposed."""
    for key in ("root_task_id", "rootTaskId", "task_id", "taskId", "thread_id", "threadId",
                "conversation_id", "conversationId", "session_id", "sessionId"):
        value = payload.get(key)
        if value and isinstance(value, (str, int)):
            return str(value)
    if allow_session_id and payload.get("id"):
        return str(payload["id"])
    return None


def _task_label(payload: dict[str, Any]) -> str | None:
    for key in ("title", "name", "task_title", "taskTitle", "thread_title", "threadTitle", "label"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())
    return None


def _is_user_specswarm(obj: dict[str, Any]) -> bool:
    p = _payload(obj)
    if p.get("role") != "user":
        return False
    content = p.get("content")
    return bool(SPEC_RE.search(_text(content)))


def _event_flags(obj: dict[str, Any]) -> tuple[bool, bool]:
    p = _payload(obj)
    text = _text(p)
    typ = str(p.get("type", ""))
    complete = typ in {"task_complete", "turn_complete"} or "task_complete" in text.lower()
    idle = typ in {"idle", "root_idle"} or "root idle" in text.lower()
    return complete, idle


@dataclass
class _Parsed:
    session_id: str
    path: str
    cwd: str | None
    parent: str | None
    root: bool
    canonical_root_id: str | None = None
    task_id: str | None = None
    task_label: str | None = None
    invoked: bool = False
    complete: bool = False
    idle: bool = False
    goal_complete: bool = False
    review_results: list[dict[str, Any]] | None = None
    attach_run_ids: list[str] | None = None
    claims: list[dict[str, Any]] | None = None
    reports: list[dict[str, Any]] | None = None
    evidence: list[str] | None = None
    timestamp: str | None = None


def parse_session(path: str | os.PathLike[str], data: Iterable[str], *, delta_only: bool = False,
                  metadata: dict[str, Any] | None = None,
                  accept_event: Callable[[str], bool] | None = None) -> SessionObservation | None:
    """Parse JSONL without ever writing to the source file.

    ``metadata`` is read from the stable session_meta line when only a byte delta
    is supplied. Malformed/partial lines are ignored so a writer can be tailed.
    """
    path = str(path)
    sid = str((metadata or {}).get("session_id") or (metadata or {}).get("id") or "")
    parent = ((metadata or {}).get("parent_session_id") or (metadata or {}).get("parent_id") or
              (metadata or {}).get("parent_thread_id") or (metadata or {}).get("parentThreadId"))
    cwd = (metadata or {}).get("cwd")
    canonical_root_id = _canonical_id(metadata or {})
    parsed: _Parsed | None = None
    for raw in data:
        try:
            obj = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if not isinstance(obj, dict):
            continue
        msid, mparent, mcwd, mcanonical = _meta(obj)
        if msid:
            sid = msid
        if mparent:
            parent = mparent
        if mcwd:
            cwd = mcwd
        if mcanonical:
            canonical_root_id = mcanonical
        task_id = (_task_id(_payload(obj), allow_session_id=obj.get("type") == "session_meta") or
                   (parsed.task_id if parsed else _task_id(metadata or {}, allow_session_id=True)))
        task_label = _task_label(_payload(obj)) or (parsed.task_label if parsed else _task_label(metadata or {}))
        if not sid:
            continue
        if parsed is None:
            parsed = _Parsed(sid, path, cwd, parent, not bool(parent), canonical_root_id=canonical_root_id,
                             task_id=task_id, task_label=task_label,
                             claims=[], reports=[], evidence=[], review_results=[], attach_run_ids=[])
        parsed.cwd = cwd
        parsed.parent = parent
        parsed.root = not bool(parent)
        parsed.canonical_root_id = canonical_root_id or parsed.canonical_root_id
        parsed.task_id = task_id or parsed.task_id
        parsed.task_label = task_label or parsed.task_label
        invoked = _is_user_specswarm(obj)
        complete, idle = _event_flags(obj)
        parsed.timestamp = obj.get("timestamp") or parsed.timestamp
        p = _payload(obj)
        text = _text(p.get("content") if p.get("role") else p)
        goal = p.get("role") == "assistant" and GOAL_COMPLETE_RE.search(text)
        reviews = list(REVIEW_RESULT_RE.finditer(text))
        attachments = ATTACH_RE.findall(text)
        match = CLAIM_RE.search(text)
        report = str(p.get("type", "")).lower() in {"report", "agent_report"} or "report:" in text.lower()
        if (accept_event is not None and
                (invoked or complete or idle or goal or reviews or attachments or match or report)
                and not accept_event(raw)):
            continue
        parsed.invoked = parsed.invoked or invoked
        parsed.complete = parsed.complete or complete
        parsed.idle = parsed.idle or idle
        if goal:
            parsed.goal_complete = True
        for result in reviews:
            marker = {
                "run_id": result.group(1),
                "verdict": result.group(2).upper(),
                "open_items": int(result.group(3)),
                "timestamp": obj.get("timestamp"),
            }
            if result.group(4):
                marker["receipt_locator"] = result.group(4)
            parsed.review_results.append(marker)
        parsed.attach_run_ids.extend(attachments)
        if match:
            parsed.claims.append({"text": match.group(1).strip(), "timestamp": obj.get("timestamp")})
        if report:
            parsed.reports.append({"text": text.strip(), "timestamp": obj.get("timestamp")})
        parsed.evidence.extend(EVIDENCE_RE.findall(text))
    if parsed is None or not sid:
        return None
    return SessionObservation(
        session_id=parsed.session_id, path=parsed.path, cwd=parsed.cwd,
        canonical_root_id=parsed.canonical_root_id or f"session:{parsed.session_id}",
        task_id=parsed.task_id,
        task_label=parsed.task_label,
        parent_session_id=parsed.parent, is_root=parsed.root,
        invoked_specswarm=parsed.invoked, root_complete=parsed.complete,
        root_idle=parsed.idle, goal_complete_requested=parsed.goal_complete,
        review_results=parsed.review_results or [], claims=parsed.claims or [],
        attach_run_ids=list(dict.fromkeys(parsed.attach_run_ids or [])),
        reports=parsed.reports or [], evidence_links=parsed.evidence or [],
        last_timestamp=parsed.timestamp,
    )


def _file_signature(stat: os.stat_result) -> tuple[int, int, int, int, int]:
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


@dataclass
class _ScanState:
    signature: tuple[int, int, int, int, int]
    offset: int
    head_digest: bytes | None = None
    observed_start: int = 0
    observed_digest: Any = None
    tail_digest: bytes | None = None
    events: dict[str, int] | None = None
    locked_session: str | None = None


class SessionScanner:
    """Byte-watermarked scanner for Codex session JSONL files."""

    def __init__(self, root: str | os.PathLike[str], watermark_get, watermark_set):
        self.root = Path(root)
        self._get = watermark_get
        self._set = watermark_set
        self._files: dict[str, _ScanState] = {}

        owner = getattr(watermark_get, '__self__', None)
        self._checkpoint = (getattr(owner, 'scan_checkpoint', None)
                            if owner is getattr(watermark_set, '__self__', None) else None)

    @staticmethod
    def _boundary(handle, end):
        # Check only the trailing fragment, in bounded blocks. Do not parse history.
        while end:
            start = max(0, end - 65536)
            handle.seek(start)
            block = handle.read(end - start)
            if len(block) != end - start:
                raise OSError('Transcript changed during activation')
            newline = block.rfind(b'\n')
            if newline >= 0:
                return start + newline + 1
            end = start
        return 0

    def _save(self, key, state):
        if self._checkpoint:
            self._set(key, state.offset, checkpoint=[state.signature, state.observed_start,
                      state.head_digest.hex() if state.head_digest else None,
                      state.observed_digest.hexdigest() if state.observed_digest else None,
                      state.events or {}, state.locked_session])
        else:
            self._set(key, state.offset)
        self._files[key] = state

    @staticmethod
    def _tail(handle, start, end):
        # A larger file is not necessarily an append. Check a bounded overlap
        # without re-reading the entire transcript on every poll.
        size = min(4096, end - start)
        handle.seek(end - size)
        data = bytearray(size)
        if handle.readinto(data) != size:
            raise OSError('Transcript changed while checking overlap')
        return hashlib.sha256(data).digest()

    def initialize(self, lookup_session=None) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        for path in self.root.rglob('*.jsonl'):
            # The registry and filesystem do not share a transaction. Bracket
            # a custom lookup with file observations. A replacement DURING the
            # lookup needs a fresh registration, not A's id with B's size.
            # Once sampled, never relabel this fence on a later open.
            initial_session = None
            changed_during_lookup = False
            try:
                match = re.fullmatch(
                    r'rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-'
                    r'([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.jsonl', path.name, re.I)
                if self._checkpoint and lookup_session and not match:
                    before = _file_signature(os.stat(path))
                    initial_session = lookup_session(path)
                    signature = _file_signature(path.stat())
                    changed_during_lookup = before != signature
                else:
                    if self._checkpoint and match:
                        initial_session = match[1].lower()
                    signature = _file_signature(path.stat())
            except FileNotFoundError:
                continue
            end = signature[2]
            activation_head = None
            if self._checkpoint:
                try:
                    with path.open('rb') as handle:
                        opened = _file_signature(os.fstat(handle.fileno()))
                        # Bind identity to the initial observation, not to the
                        # file that happens to exist after reading its tail.
                        # If the file changes, leave the original size provisional
                        # and resolve the boundary on the first stable scan.
                        if (opened[:4] == signature[:4] and end and
                                _file_signature(path.stat()) == signature):
                            head = handle.readline(end)
                            if _file_signature(os.fstat(handle.fileno()))[:4] == opened[:4]:
                                if head.endswith(b'\n'):
                                    activation_head = hashlib.sha256(head).digest()
                                    boundary = self._boundary(handle, end)
                                    if (_file_signature(os.fstat(handle.fileno()))[:4] == opened[:4]
                                            and _file_signature(path.stat()) == signature):
                                        end = boundary
                                elif len(head) == end:
                                    # No complete record existed at activation.
                                    end = 0
                except OSError:
                    # Keep the original activation fence even when temporarily
                    # locked. First successful scan resolves its partial line.
                    pass
            if changed_during_lookup:
                # Read the sampled header BEFORE consulting the registry again.
                # If the registry straddled a switch, the header digest alone
                # binds this offset to the correct side. Neither a later append
                # nor a second lookup can relabel that history as new work.
                refreshed = lookup_session(path)
                if refreshed != initial_session:
                    if activation_head is not None:
                        initial_session = None
                    else:
                        try:
                            after = _file_signature(path.stat())
                        except FileNotFoundError:
                            after = None
                        if after and (after == signature or
                                      before[:2] != signature[:2] == after[:2]):
                            initial_session = refreshed
                        elif after and signature[:2] == after[:2]:
                            # Locked, conflicting identities and no stable
                            # sample: keep the fence rather than guess.
                            initial_session = None
            # Keep both observations. The registration catches a switch
            # before the first read; the header catches a switch during the
            # boundary read, even if timestamps match and the registry has
            # already advanced. Neither must overwrite the other.
            locked_session = initial_session if end else None
            self._save(str(path), _ScanState(signature, end, activation_head, observed_start=end,
                                             locked_session=locked_session))

    def scan(self) -> list[SessionObservation]:
        found: list[SessionObservation] = []
        if not self.root.exists():
            return found
        for path in self.root.rglob('*.jsonl'):
            try:
                key = str(path)
                signature = _file_signature(path.stat())
                previous = self._files.get(key)
                # Activation alone is not a completed scan. Same-tick Windows
                # rewrites can preserve every stat field. Check the header once
                # before enabling the quiet-file fast path, just as on restart.
                provisional = self._checkpoint and previous and previous.observed_digest is None
                if previous and previous.signature == signature and not provisional:
                    continue
                saved = None
                if previous:
                    offset = previous.offset
                elif self._checkpoint:
                    offset, saved = self._checkpoint(key)
                else:
                    offset = int(self._get(key) or 0)
                with path.open('rb') as handle:
                    # Use the opened file, not the stale directory observation.
                    signature = _file_signature(path.stat())
                    if _file_signature(os.fstat(handle.fileno()))[:4] != signature[:4]:
                        continue
                    size = signature[2]
                    head = handle.readline()
                    # Empty or partially copied headers cannot establish identity.
                    # Do not replace a real checkpoint with a temporary digest.
                    if not head.endswith(b'\n'):
                        continue
                    head_digest = hashlib.sha256(head).digest()
                    prior = previous.signature if previous else tuple(saved[0]) if saved else None
                    old_head = previous.head_digest if previous else (
                        bytes.fromhex(saved[2]) if saved and saved[2] else None)
                    # Atomic save/restore may replace the file without changing
                    # the session. Keep its activation fence, but revalidate the
                    # observed range on a new file instead of assuming append.
                    replaced = prior is not None and signature[:2] != prior[:2]
                    metadata = {}
                    session_id = None
                    try:
                        obj = json.loads(head.decode("utf-8", "ignore"))
                        if isinstance(obj, dict):
                            metadata = _payload(obj)
                            if obj.get('type') == 'session_meta':
                                session_id = _meta(obj)[0]
                    except (ValueError, UnicodeError):
                        pass
                    # A writer may truncate and refill the existing file. Compare
                    # session identity on the first readable head, not just on
                    # an inode change (timestamps may also be preserved).
                    if prior and offset:
                        identity = previous.locked_session if previous else saved[5] if len(saved) > 5 else None
                        if identity and session_id:
                            if identity.casefold() != session_id.casefold():
                                offset = 0
                        elif old_head is None and signature != prior:
                            logging.getLogger(__name__).warning(
                                'Locked transcript changed before identity was available; '
                                'preserving history. Repeat any missed request in a new session.')
                    if old_head is not None and old_head != head_digest:
                        offset = 0
                    elif size < offset:
                        # A same-session copy can pause on ANY row boundary,
                        # including just after the metadata. Never shrink the
                        # original fence: a refill below it may be old commands.
                        # A distinct session has already reset offset above.
                        fence = previous.observed_start if previous else saved[1] if saved else 0
                        if size < fence:
                            continue
                        offset = self._boundary(handle, fence)
                    elif offset and (not old_head or provisional or (saved and saved[3] is None)):
                        # A complete activation header can survive an interrupted
                        # tail read. Re-align the provisional end before parsing.
                        offset = self._boundary(handle, offset)
                    # Restore the observed range once after restart. Exclude the
                    # activation prefix and keep normal appends incremental.
                    # Pre-checkpoint ledgers only know their aligned watermark.
                    # Never include that historical prefix in replay comparisons.
                    start = previous.observed_start if previous else saved[1] if saved else offset
                    start = min(offset, start)
                    observed = hashlib.sha256()
                    if offset and previous and not replaced and previous.observed_digest is not None and size > prior[2]:
                        if (previous.tail_digest is not None and
                                self._tail(handle, start, offset) != previous.tail_digest):
                            offset = start
                        else:
                            observed = previous.observed_digest.copy()
                    elif offset > start:
                        handle.seek(start)
                        while handle.tell() < offset:
                            block = handle.read(min(65536, offset - handle.tell()))
                            if not block:
                                raise OSError('Transcript changed during comparison')
                            observed.update(block)
                        expected = (previous.observed_digest.hexdigest()
                                    if previous and previous.observed_digest is not None
                                    else saved[3] if saved else None)
                        if expected and observed.hexdigest() != expected:
                            offset, observed = start, hashlib.sha256()
                    # Re-reading a changed range must not repeat earlier effects.
                    # Count only event-bearing records, never ordinary transport
                    # text. Identical new occurrences still count individually.
                    prior_events = ((previous.events or {}) if previous else
                                    saved[4] if saved and len(saved) > 4 else {})
                    if old_head != head_digest:
                        prior_events = {}
                    replay = offset == start
                    events = {} if replay else prior_events.copy()

                    def accept_event(raw):
                        fingerprint = hashlib.sha256(raw.encode('utf-8')).hexdigest()
                        count = events.get(fingerprint, 0) + 1
                        events[fingerprint] = count
                        return count > prior_events.get(fingerprint, 0)

                    handle.seek(offset)
                    consumed_offset = offset

                    def complete_lines():
                        nonlocal consumed_offset
                        while raw := handle.readline():
                            if not raw.endswith(b"\n"):
                                break
                            observed.update(raw)
                            consumed_offset = handle.tell()
                            yield raw.decode("utf-8", "ignore")

                    obs = parse_session(path, complete_lines(), delta_only=offset > 0, metadata=metadata,
                                        accept_event=accept_event)
                    tail = self._tail(handle, start, consumed_offset)
                    # A same-signature in-place rewrite can mix A's buffered
                    # header with B's events. Confirm through a fresh buffer
                    # before publishing either observations or a checkpoint.
                    # A mismatch retries from the untouched state next poll.
                    with path.open('rb') as current:
                        if current.readline(len(head)) != head:
                            continue
                    if (_file_signature(os.fstat(handle.fileno()))[:4] != signature[:4]
                            or _file_signature(path.stat()) != signature):
                        continue
                self._save(key, _ScanState(signature, consumed_offset, head_digest, start, observed, tail, events))
                if obs:
                    found.append(obs)
            except (OSError, UnicodeError):
                continue
        return found


class ThreadCatalog:
    """Read-only bridge to Codex's local thread registry.

    The catalog is advisory: Plotkeeper never writes this database. A missing
    or unreadable transcript is treated as unavailable liveness, while an
    explicitly bound Plotkeeper run can still be inspected from its own ledger.
    """

    TERMINAL_TYPES = {"task_complete", "turn_complete", "turn_aborted"}

    def __init__(self, path: str | os.PathLike[str] | None = None,
                 sessions_root: str | os.PathLike[str] | None = None,
                 session_index_path: str | os.PathLike[str] | None = None):
        self.path = Path(path) if path is not None else Path.home() / ".codex" / "state_5.sqlite"
        self.sessions_root = Path(sessions_root) if sessions_root is not None else Path.home() / ".codex" / "sessions"
        self.session_index_path = Path(session_index_path) if session_index_path is not None else Path.home() / ".codex" / "session_index.jsonl"
        self._metadata_cache: dict[str, dict[str, Any] | None] = {}
        self._active_cache: dict[str, tuple[Path, tuple[int, ...], bool]] = {}
        self._title_cache: tuple[tuple[int, int, int, int, int], dict[str, str]] | None = None

    @property
    def available(self) -> bool:
        return self.path.is_file()

    def locked_session(self, path: Path) -> str | None:
        """Read-only fallback sampled before activation stats a nonstandard rollout."""
        if not self.available:
            return None
        try:
            db = sqlite3.connect(self.path.absolute().as_uri() + '?mode=ro', uri=True, timeout=0.1)
            try:
                rows = db.execute('SELECT id FROM threads WHERE rollout_path=? LIMIT 2',
                                  (os.path.abspath(path),)).fetchall()
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            return None
        return str(rows[0][0]) if len(rows) == 1 and rows[0][0] else None

    def metadata(self, session_id: str) -> dict[str, Any] | None:
        titles = self._thread_titles()
        cached = self._metadata_cache.get(session_id)
        if cached is not None:
            result = dict(cached)
            result["task_label"] = titles.get(session_id) or self._label(result)
            self._metadata_cache[session_id] = result
            return result
        if not self.available:
            return None
        try:
            db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
            db.row_factory = sqlite3.Row
            # Codex's registry schema gained thread_source after older
            # installations were already in use. Discover columns read-only
            # and select the field only when it exists; older fixtures remain
            # valid and receive a neutral None value.
            columns = {str(item[1]) for item in db.execute("PRAGMA table_info(threads)")}
            base = ("id", "title", "name", "first_user_message", "preview",
                    "agent_path", "cwd", "rollout_path")
            selected = [column for column in base if column in columns]
            if "thread_source" in columns:
                selected.append("thread_source")
            if "id" not in selected:
                row = None
            else:
                row = db.execute(
                    f"SELECT {', '.join(selected)} FROM threads WHERE id=?", (session_id,)
                ).fetchone()
            db.close()
        except (OSError, sqlite3.Error):
            row = None
        if row is None:
            title = titles.get(session_id)
            if not title:
                return None
            return {
                "id": session_id,
                "title": title,
                "name": None,
                "first_user_message": None,
                "preview": None,
                "agent_path": None,
                "cwd": None,
                "rollout_path": None,
                "thread_source": None,
                "task_label": title,
                "project_name": "Unknown project",
            }
        result = dict(row)
        result.setdefault("thread_source", None)
        result["task_label"] = titles.get(session_id) or self._label(result)
        result["project_name"] = self._project_name(result.get("cwd"))
        self._metadata_cache[session_id] = result
        return result

    def _thread_titles(self) -> dict[str, str]:
        try:
            signature = _file_signature(self.session_index_path.stat())
        except OSError:
            self._title_cache = None
            return {}
        cached = self._title_cache
        if cached and cached[0] == signature:
            return cached[1]
        titles: dict[str, str] = {}
        try:
            with self.session_index_path.open("r", encoding="utf-8", errors="ignore") as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict):
                        continue
                    session_id = row.get("id")
                    title = row.get("thread_name")
                    if isinstance(session_id, str) and isinstance(title, str) and title.strip():
                        titles[session_id] = " ".join(title.split())
        except OSError:
            return {}
        self._title_cache = (signature, titles)
        return titles

    @staticmethod
    def _project_name(cwd: str | None) -> str:
        if not cwd:
            return "Plotkeeper run"
        value = str(cwd).replace("\\\\?\\", "")
        name = Path(value).name
        if "\\" in value:
            name = value.rstrip("\\/").rsplit("\\", 1)[-1]
        return name or value

    @staticmethod
    def _label(row: dict[str, Any]) -> str:
        for key in ("title", "name", "first_user_message", "preview"):
            value = row.get(key)
            if isinstance(value, str) and value.strip():
                collapsed = " ".join(value.split())
                if collapsed.startswith("<codex_delegation>"):
                    # Delegation payloads are instructions, not user-facing
                    # task names. Prefer the stable task ID over inventing a
                    # title from arbitrary prompt text.
                    return f"Task {row.get('id')}"
                return collapsed
        return str(row.get("id") or "Unknown task")

    def _rollout_path(self, session_id: str, metadata: dict[str, Any] | None) -> Path | None:
        raw = metadata.get("rollout_path") if metadata else None
        if raw:
            value = str(raw).replace("\\\\?\\", "")
            path = Path(value)
            if path.is_file():
                return path
        if self.sessions_root.is_dir():
            matches = sorted(self.sessions_root.rglob(f"*{session_id}.jsonl"))
            if matches:
                return matches[-1]
        return None

    def verified_history(self, session_id: str, cwd: str) -> Path | None:
        """Locate readable original history by session_meta identity, not its filename."""
        metadata = self.metadata(session_id)
        raw = metadata.get("rollout_path") if metadata else None
        from itertools import chain
        candidates = [Path(str(raw).replace("\\\\?\\", ""))] if raw else []
        # Do not enumerate every session before checking a verified direct path.
        fallback = self.sessions_root.rglob("*.jsonl") if self.sessions_root.is_dir() else ()
        # Windows session metadata can use an 8.3 profile path while the
        # validated run cwd is expanded (e.g. RUNNER~1 vs runneradmin).
        # Compare actual existing directories, not two spellings of one cwd.
        normalize = lambda value: os.path.normcase(str(Path(str(value).replace("\\\\?\\", "")).resolve(strict=True)))
        for path in chain(candidates, fallback):
            try:
                with path.open("r", encoding="utf-8") as handle:
                    obj = json.loads(handle.readline())
                if not isinstance(obj, dict):
                    continue
                payload = _payload(obj)
                if (obj.get("type") == "session_meta" and
                        str(payload.get("id") or payload.get("session_id") or "") == session_id and
                        payload.get("cwd") and normalize(payload["cwd"]) == normalize(cwd) and
                        not any(payload.get(key) for key in ("parent_session_id", "parent_id", "parent_thread_id", "parentThreadId"))):
                    return path.resolve(strict=True)
            except (OSError, ValueError, UnicodeError, RuntimeError):
                continue
        return None

    def is_active(self, session_id: str) -> bool:
        """Return True only when no terminal event follows the latest turn."""
        metadata = self.metadata(session_id)
        path = self._rollout_path(session_id, metadata)
        if path is None:
            return False
        try:
            # Reopen on a concurrent append or rotation; only cache stable reads.
            for _ in range(3):
                signature = _file_signature(path.stat())
                cached = self._active_cache.get(session_id)
                if cached and cached[:2] == (path, signature):
                    return cached[2]
                with path.open("rb") as handle:
                    # On Windows path stat and fstat may disagree on ctime (file
                    # creation vs. change time). Compare like fields across APIs;
                    # the path-to-path check below still compares all five.
                    descriptor = _file_signature(os.fstat(handle.fileno()))
                    if descriptor[:4] != signature[:4]:
                        continue
                    active = active_at_end(handle, signature[2], self.TERMINAL_TYPES)
                if _file_signature(path.stat()) != signature:
                    continue
                self._active_cache[session_id] = (path, signature, active)
                return active
        except OSError:
            return False
        return False
