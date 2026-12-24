from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import re
from urllib.parse import quote
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from .ledger import Ledger
from .browser_launcher import IsolatedBrowserLauncher
from .models import RunState, SessionObservation
from .sessions import SessionScanner, ThreadCatalog


class PlotkeeperService:
    def __init__(self, *, ledger_path: str | os.PathLike[str] = "runtime/plotkeeper.sqlite3",
                 sessions_root: str | os.PathLike[str] = Path.home() / ".codex" / "sessions",
                 dashboard_url: str = "http://127.0.0.1:47831",
                 codex_state_path: str | os.PathLike[str] | None = None,
                 session_index_path: str | os.PathLike[str] | None = None,
                 thread_catalog: ThreadCatalog | None = None,
                 browser_opener: Callable[..., bool] | None = None,
                 profile_root: str | os.PathLike[str] | None = None):
        self.ledger = Ledger(ledger_path)
        self.dashboard_url = dashboard_url.rstrip("/")
        repo_root = Path(profile_root).resolve() if profile_root is not None else Path(ledger_path).resolve().parent.parent
        self.browser_opener = browser_opener or IsolatedBrowserLauncher(repo_root / "runtime" / "plotkeeper-browser-profile")
        self.scanner = SessionScanner(sessions_root, self.ledger.watermark, self.ledger.set_watermark)
        self.thread_catalog = thread_catalog or ThreadCatalog(codex_state_path, sessions_root, session_index_path)
        self._session_identity: dict[str, dict[str, Any]] = {}
        if self.ledger.get_meta("activation_at") is None:
            self.scanner.initialize(getattr(self.thread_catalog, 'locked_session', None))
            self.ledger.set_meta("activation_at", self._now())
        self._events: list[dict[str, Any]] = []
        self.viewer = None
        self._poll_lock = threading.Lock()
        self._event_lock = threading.Lock()
        self._repair_lock = threading.Lock()
        self._repair_inflight: set[str] = set()
        self._stop = threading.Event()

    @staticmethod
    def _now() -> str:
        from .ledger import now_iso
        return now_iso()

    def poll_once(self) -> list[dict[str, Any]]:
        # Manual refresh and the watcher must never consume the same byte range.
        with self._poll_lock:
            return self._poll_once()

    def _poll_once(self) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for obs in self.scanner.scan():
            self._session_identity[obs.session_id] = {
                "task_id": obs.task_id or obs.session_id,
                "task_label": obs.task_label or obs.task_id or obs.session_id,
                "project_name": self._project_name(obs.cwd),
            }
            # Closed roots are historical only.  A follow-up with the same
            # canonical task identity must enroll through ``Ledger.enroll`` so
            # it receives a fresh successor rather than reopening history.
            run = self.ledger.by_root(obs.session_id, active_only=True)
            # A root task can have multiple Codex session files (worktree or
            # message-id variants). Resolve those to the same ledger run before
            # considering enrollment, then retain the variant as a child so
            # its reports/history remain visible.
            if run is None and obs.canonical_root_id:
                run = self.ledger.by_canonical_root(obs.canonical_root_id, active_only=True)
                if run and run.root_session_id != obs.session_id:
                    self.ledger.attach_child(run.run_id, obs.session_id)
                    events.append({"type": "root_variant_attached", "run_id": run.run_id, "session_id": obs.session_id})
            if run is None and obs.attach_run_ids:
                candidate = self.ledger.get(obs.attach_run_ids[-1])
                if candidate and candidate.state != RunState.CLOSED:
                    run = candidate
                    self.ledger.attach_child(run.run_id, obs.session_id)
                    events.append({"type": "session_attached", "run_id": run.run_id, "session_id": obs.session_id})
            if obs.invoked_specswarm and obs.is_root:
                if run is None and self.ledger.valid_root_session_id(obs.session_id):
                    run = self.ledger.enroll(obs.session_id, obs.cwd, self.dashboard_url, obs.canonical_root_id)
                    if run is None:
                        continue
                    event = {"type": "run_enrolled", "run_id": run.run_id, "session_id": obs.session_id}
                    if run.predecessor_run_id:
                        event["predecessor_run_id"] = run.predecessor_run_id
                    events.append(event)
            if run is None and obs.parent_session_id:
                parent = self.ledger.by_root(obs.parent_session_id)
                if parent:
                    run = parent
                    if run.state == RunState.CLOSED:
                        continue
                    self.ledger.attach_child(run.run_id, obs.session_id)
                    events.append({"type": "child_attached", "run_id": run.run_id, "session_id": obs.session_id})
            if run is None:
                continue
            if run.state == RunState.CLOSED:
                continue
            if obs.parent_session_id and obs.session_id != run.root_session_id:
                self.ledger.attach_child(run.run_id, obs.session_id)
            for claim in obs.claims:
                self.ledger.add_report(run.run_id, "claim", claim["text"], session_id=obs.session_id, evidence=obs.evidence_links)
            for report in obs.reports:
                self.ledger.add_report(run.run_id, "report", report["text"], session_id=obs.session_id, evidence=obs.evidence_links)
            if obs.session_id == run.root_session_id and obs.goal_complete_requested and not self.ledger.has_report_kind(run.run_id, "goal_complete"):
                self.ledger.add_report(run.run_id, "goal_complete", "Root agent reported goal complete", session_id=obs.session_id)
            for result in obs.review_results:
                if result["run_id"] == run.run_id and run.state in {RunState.REVIEW_PENDING, RunState.REVIEW_REQUIRED}:
                    envelope = {"terminal": True, "injected": True, **result}
                    outcome = self.record_review_receipt(run.run_id, envelope)
                    if outcome.get("ok"):
                        events.append({"type": "run_closed", "run_id": run.run_id})
            if obs.session_id == run.root_session_id and obs.root_complete and self.ledger.has_report_kind(run.run_id, "goal_complete") and run.state == RunState.OPEN:
                self.ledger.mark_review_required(run.run_id)
                events.append({"type": "review_required", "run_id": run.run_id})
        self._append_events(events)
        return events

    @staticmethod
    def _project_name(cwd: str | None) -> str:
        if not cwd:
            return "Plotkeeper run"
        value = str(cwd).replace("\\\\?\\", "")
        if "\\" in value:
            return value.rstrip("\\/").rsplit("\\", 1)[-1] or value
        return Path(value).name or value

    @staticmethod
    def _same_cwd(left: str | None, right: str | None) -> bool:
        if not left or not right:
            return False
        normalize = lambda value: os.path.normcase(os.path.normpath(str(value).replace("\\\\?\\", "")))
        return normalize(left) == normalize(right)

    @staticmethod
    def _session_ids(run) -> list[str]:
        return list(dict.fromkeys((run.root_session_id, *run.children)))

    @staticmethod
    def _is_subagent(metadata: dict[str, Any] | None) -> bool:
        return bool(metadata and str(metadata.get("thread_source") or "").strip().lower() == "subagent")

    def _active_session_ids(self, run) -> list[str]:
        return list(self._active_sessions(run))

    def _active_sessions(self, run):
        for session_id in self._session_ids(run):
            metadata = self.thread_catalog.metadata(session_id)
            # Nested native subagents are implementation details of their
            # owning task, not separate user-facing run surfaces.
            if (metadata is not None and not self._is_subagent(metadata) and
                    not metadata.get("agent_path") and self.thread_catalog.is_active(session_id)):
                yield session_id

    def _identity(self, run, session_id: str | None = None) -> dict[str, Any]:
        bound_session_id = session_id or next(self._active_sessions(run), run.root_session_id)
        identity = dict(self._session_identity.get(bound_session_id, {}))
        catalog = self.thread_catalog.metadata(bound_session_id)
        if catalog:
            identity.update({key: catalog[key] for key in ("task_label", "project_name", "agent_path") if catalog.get(key)})
            identity["task_id"] = catalog.get("id") or identity.get("task_id") or bound_session_id
        identity.setdefault("task_id", bound_session_id)
        identity.setdefault("task_label", bound_session_id)
        identity.setdefault("project_name", self._project_name(run.cwd))
        return identity

    def _dashboard_url(self, run, session_id: str | None = None) -> str:
        bound_session_id = session_id or next(self._active_sessions(run), run.root_session_id)
        return f"{run.dashboard_url.rstrip('/')}/?run_id={quote(run.run_id)}&session_id={quote(bound_session_id)}"

    def dashboard_inventory(self) -> list[dict[str, Any]]:
        # Finish reading the ledger before doing filesystem I/O. Bind to the
        # same active session we validated, not a second liveness scan.
        result = []
        for run, summary in self.ledger.dashboard_runs():
            if self.ledger.valid_root_session_id(run.root_session_id):
                session = next(self._active_sessions(run), None)
                if session:
                    result.append(self._run_payload(run, session, summary=summary))
        return result

    def _run_payload(self, run, session_id: str | None = None, *, summary=None) -> dict[str, Any]:
        bound_session_id = session_id or next(self._active_sessions(run), run.root_session_id)
        payload = run.to_dict(self._identity(run, bound_session_id))
        payload["bound_session_id"] = bound_session_id
        payload["dashboard_url"] = self._dashboard_url(run, bound_session_id)
        if summary is None:
            requested = self.ledger.has_report_kind(run.run_id, "check-in-request")
            summary = dict(launch=self.ledger.launch(run.run_id), requested=requested,
                           acknowledged=requested and self.ledger.has_report_kind(run.run_id, "check-in-acknowledged"),
                           has_tasks=self.ledger.has_tasks(run.run_id))
        launch = summary['launch']
        if launch:
            payload['review_launch'] = {key: launch[key] for key in
                ('kind', 'status', 'started_at', 'updated_at', 'returncode', 'diagnostic')}
            payload['review_launch']['retry_available'] = (
                launch['kind'] == 'review' and launch['status'] == 'FAILED'
                and launch['diagnostic'] != 'launch_identity_unknown')
        if summary['requested']:
            payload["check_in"] = {
                "status": "acknowledged" if summary["acknowledged"] else "pending",
                "instruction": "Human requested: complete only the current bounded objective, report status/evidence, check in with the human and end the turn. Do not begin another task. Acknowledge through report kind check-in-acknowledged.",
                "delivery": "queued for the existing owner; no background root writer or guaranteed wakeup",
            }
        catalog = self.thread_catalog.metadata(bound_session_id)
        if catalog and catalog.get("thread_source"):
            payload["thread_source"] = str(catalog["thread_source"])
        if not summary['has_tasks']:
            payload["current_task_id"] = "THREAD"
        return payload

    def _tasks_payload(self, run) -> list[dict[str, Any]]:
        tasks = self.ledger.tasks(run.run_id)
        if tasks:
            return tasks
        identity = self._identity(run)
        return [{
            "task_id": "THREAD",
            "title": str(identity.get("task_label") or identity.get("task_id") or run.root_session_id),
            "status": "review_pending" if run.state == RunState.REVIEW_PENDING else "working",
            "owner": "Codex root task",
            "parent_task_id": None,
            "workstream": "Codex task",
            "source": "codex:thread-title",
            "purpose": "Current Codex task; no synchronized SpecSwarm checklist is attached.",
            "summary": "Thread-level fallback only. Sync the locked checklist to show its real workstreams.",
            "ordinal": 0,
        }]

    def _interactive_runs(self) -> list[Any]:
        runs: list[Any] = []
        for run in self.ledger.list_runs(active_only=True):
            # ``msg_`` roots are legacy message ids, not stable task/session
            # locators. Keep the ledger row intact but never expose it here.
            if not self.ledger.valid_root_session_id(run.root_session_id):
                continue
            if not self._active_session_ids(run):
                continue
            runs.append(run)
        return runs

    def resolve_active_run(self, *, run_id: str | None = None,
                           session_id: str | None = None,
                           cwd: str | None = None) -> tuple[Any | None, dict[str, Any] | None]:
        """Resolve one active run, never falling through to a project guess."""
        if run_id and session_id:
            by_run = self.ledger.get(run_id)
            matches = self.ledger.by_session(session_id, active_only=True)
            if not by_run or all(match.run_id != run_id for match in matches):
                return None, {"ok": False, "error": "locator_conflict"}
            metadata = self.thread_catalog.metadata(session_id)
            if self._is_subagent(metadata):
                return None, {"ok": False, "error": "run_subagent"}
            if metadata is not None and not self.thread_catalog.is_active(session_id):
                return None, {"ok": False, "error": "run_inactive"}
            if metadata is None and self.thread_catalog.available and re.fullmatch(r"[0-9a-fA-F-]{20,}", session_id):
                return None, {"ok": False, "error": "run_identity_unavailable"}
        if run_id:
            run = self.ledger.get(run_id)
            if not run:
                return None, {"ok": False, "error": "run_not_found"}
            if run.state.value == RunState.CLOSED.value:
                return None, {"ok": False, "error": "run_closed"}
            if not self.ledger.valid_root_session_id(run.root_session_id):
                return None, {"ok": False, "error": "run_identity_invalid"}
            if self.thread_catalog.available and not self._active_session_ids(run):
                return None, {"ok": False, "error": "run_inactive"}
            return run, None
        if session_id:
            matches = self.ledger.by_session(session_id, active_only=True)
            if len(matches) != 1:
                return None, {"ok": False, "error": "session_ambiguous" if len(matches) > 1 else "session_not_found"}
            if not self.ledger.valid_root_session_id(matches[0].root_session_id):
                return None, {"ok": False, "error": "run_identity_invalid"}
            metadata = self.thread_catalog.metadata(session_id)
            if self._is_subagent(metadata):
                return None, {"ok": False, "error": "run_subagent"}
            if metadata is None and self.thread_catalog.available and re.fullmatch(r"[0-9a-fA-F-]{20,}", session_id):
                return None, {"ok": False, "error": "run_identity_unavailable"}
            if metadata is not None and not self.thread_catalog.is_active(session_id):
                return None, {"ok": False, "error": "run_inactive"}
            return matches[0], None
        runs = self._interactive_runs()
        if cwd:
            matches = [run for run in runs if self._same_cwd(run.cwd, cwd)]
            if len(matches) != 1:
                return None, {"ok": False, "error": "cwd_ambiguous" if len(matches) > 1 else "cwd_not_found", "matches": [self._run_payload(run) for run in matches]}
            return matches[0], None
        if len(runs) != 1:
            return None, {"ok": False, "error": "selection_required" if len(runs) > 1 else "no_active_run", "matches": [self._run_payload(run) for run in runs]}
        return runs[0], None

    def current(self, cwd: str | None = None, *, run_id: str | None = None,
                session_id: str | None = None) -> dict[str, Any]:
        run, error = self.resolve_active_run(run_id=run_id, session_id=session_id, cwd=cwd)
        if error:
            return error
        payload = self._run_payload(run, session_id=session_id)
        return {"ok": True, "run": payload, **payload}

    def inject_review(self, run_id: str, *, runner: Callable[..., Any] | None = None,
                      retry: bool = False) -> dict[str, Any]:
        self._reconcile_launch(run_id)
        run = self.ledger.get(run_id)
        if not run or run.state == RunState.CLOSED:
            return {"ok": False, "error": "run_not_open"}
        if run.state not in {RunState.REVIEW_REQUIRED, RunState.REVIEW_PENDING}:
            return {"ok": False, "error": "root_not_complete"}
        run_cwd = self._validated_run_cwd(run.cwd)
        if run_cwd is None:
            return {"ok": False, "error": "run_cwd_invalid"}
        args = ["codex.exe", "exec", self.review_prompt(run_id), "--json", "--skip-git-repo-check"]
        token, error = self.ledger.claim_launch(run_id, 'review', owner_pid=os.getpid(),
                                                owner_created=self._own_process_identity(), retry=retry)
        if error:
            return {'ok': False, 'error': error}
        try:
            if runner is None:
                result = self._run_codex(args, cwd=str(run_cwd),
                                         on_started=lambda process: self._launch_started(token, process))
            else:
                result = runner(args, cwd=str(run_cwd))
            code = getattr(result, "returncode", result if isinstance(result, int) else 0)
        except Exception as exc:
            diagnostic = self._launch_exception(exc)
            self.ledger.finish_launch(token, returncode=None, diagnostic=diagnostic)
            return {"ok": False, "error": "injection_failed", "detail": diagnostic}
        self.ledger.finish_launch(token, returncode=code,
                                  diagnostic='review_process_exit' if code != 0 else None)
        if code != 0:
            return {"ok": False, "error": "injection_failed", "returncode": code}
        return {"ok": True, "state": RunState.REVIEW_PENDING.value, "run_id": run_id}

    def retry_review(self, run_id: str, *, runner: Callable[..., Any] | None = None) -> dict[str, Any]:
        """Only this explicit action can clear a known failed review launch."""
        return self.inject_review(run_id, runner=runner, retry=True)

    @staticmethod
    def _launch_exception(exc: Exception) -> str:
        # Never persist arbitrary exception/stdout/stderr text: it can contain
        # credentials, prompts and user paths. Codes are sufficient to route
        # a failed executable launch without inventing its root cause.
        if isinstance(exc, FileNotFoundError):
            return 'executable_not_found'
        if isinstance(exc, PermissionError):
            return 'executable_access_denied'
        return 'runner_exception'

    @staticmethod
    def _process_identity(pid: int) -> str | None:
        """Creation identity of a live PID; None means definitively exited.

        Access-denied/unsupported probes raise, never mean that a worker died.
        Native APIs avoid WMI polling and add no third-party dependency.
        """
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
            kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.OpenProcess(0x1000 | 0x100000, False, pid)
            if not handle:
                error = ctypes.get_last_error()
                if error == 87:  # ERROR_INVALID_PARAMETER: no such PID
                    return None
                raise OSError(error, 'Process identity unavailable')
            try:
                wait = kernel.WaitForSingleObject(handle, 0)
                if wait == 0:
                    return None
                if wait != 258:  # WAIT_TIMEOUT: still running
                    raise OSError('Process liveness unavailable')
                times = [wintypes.FILETIME() for _ in range(4)]
                if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
                    raise OSError(ctypes.get_last_error(), 'Process creation time unavailable')
                return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
            finally:
                kernel.CloseHandle(handle)
        proc = Path('/proc') / str(pid) / 'stat'
        try:
            fields = proc.read_text().rsplit(')', 1)[1].split()
            if fields[0] == 'Z':
                return None
            boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
            return boot + ':' + fields[19]
        except FileNotFoundError:
            if Path('/proc').is_dir():
                return None
            raise OSError('Process identity unsupported')

    def _own_process_identity(self) -> str | None:
        try:
            return self._process_identity(os.getpid())
        except OSError:
            return None

    def _launch_started(self, token: str, process: Any) -> None:
        pid = getattr(process, 'pid', None)
        if type(pid) is not int:
            return
        try:
            created = self._process_identity(pid)
        except OSError:
            created = None
        self.ledger.launch_started(token, pid, created)

    def _reconcile_launch(self, run_id: str) -> None:
        launch = self.ledger.root_launch(run_id)
        if not launch or launch['status'] not in ('STARTING', 'RUNNING'):
            return
        # Worker identity takes priority after spawn; a restarted listener may
        # not own the worker but must leave it running and keep the root busy.
        pid = launch['worker_pid'] or launch['owner_pid']
        created = launch['worker_created'] if launch['worker_pid'] else launch['owner_created']
        try:
            actual = self._process_identity(pid)
        except OSError:
            return  # Unable to prove dead: fail closed, never clear the flight.
        if actual is not None and (created is None or actual == created):
            return
        # No persisted child identity after an owner crash leaves a real spawn
        # window. Latch it, but refuse Retry rather than duplicating an orphan.
        diagnostic = 'worker_exit_unobserved' if launch['worker_pid'] and created else 'launch_identity_unknown'
        self.ledger.finish_launch(launch['token'], returncode=None, diagnostic=diagnostic)

    @staticmethod
    def _validated_run_cwd(raw_cwd: str | None) -> Path | None:
        """Resolve only an explicit enrolled directory; never inherit service cwd."""
        if not raw_cwd:
            return None
        path = Path(raw_cwd)
        if not path.is_absolute():
            return None
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        return resolved if resolved.is_dir() else None

    @staticmethod
    def _run_codex(args: list[str], *, cwd: str, on_started: Callable[[Any], None] | None = None):
        from .review_runner import run_review
        return run_review(args, cwd=cwd, on_started=on_started)

    @staticmethod
    def _spawn_codex(args: list[str], *, cwd: str):
        from .review_runner import scoped_review_args
        args = scoped_review_args(args)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=flags, close_fds=True)

    @staticmethod
    def _daemon_reap(result: Any) -> None:
        try:
            result.wait()
        except (OSError, ValueError, subprocess.SubprocessError):
            pass

    @staticmethod
    def _runner_returncode(result: Any) -> int | None:
        """Observe and reap an immediately failed child without blocking."""
        if isinstance(result, int):
            return result
        code = getattr(result, "returncode", 0)
        if code is None:
            poll = getattr(result, "poll", None)
            if callable(poll):
                code = poll()
        if code is None:
            wait = getattr(result, "wait", None)
            if callable(wait):
                threading.Thread(
                    target=PlotkeeperService._daemon_reap,
                    args=(result,),
                    daemon=True,
                    name="plotkeeper-codex-reaper",
                ).start()
            return None
        if code not in (0, None):
            wait = getattr(result, "wait", None)
            if callable(wait):
                try:
                    wait(timeout=0)
                except (OSError, TimeoutError, TypeError, subprocess.TimeoutExpired):
                    pass
        return code

    def review_prompt(self, run_id: str) -> str:
        run = self.ledger.get(run_id)
        contract = self.ledger.goal_contract(run_id)
        contract_ref = (f"contract {contract['contract_id']} at {contract['path']}" if contract else
                        "the original production goal contract (if missing, treat that as an explicit blocker)")
        return (f"Plotkeeper-Run-ID: {run_id}\n"
                f"Independent fresh-session review for original root {run.root_session_id if run else 'unavailable'} "
                f"in enrolled cwd {run.cwd if run else 'unavailable'}. Do not resume, fork, or write the original chat. "
                f"Read exact-run tasks/reports/evidence at {self.dashboard_url}/api/runs/{run_id}. "
                f"Plotkeeper closeout gate for run {run_id}. Invoke $production-goal-review and follow that skill fully. "
                f"Run its independent adversarial review against {contract_ref} AND inspect the entire Plotkeeper run: "
                "every task, child report, blocker, timeline entry, and evidence link. Do not substitute a generic PK review "
                "for the production goal review. Resolve anything still open. End with exactly: "
                f"PK:REVIEW_RESULT run_id={run_id} verdict=<PASS|PARTIAL|FAIL|BLOCKED> open_items=<integer> "
                "receipt_locator=<exact-immutable-receipt-path>")

    def sync_plan(self, run_id: str, paths: list[str], contract_path: str | None = None) -> dict[str, Any]:
        run = self.ledger.get(run_id)
        if not run or run.state == RunState.CLOSED:
            return {"ok": False, "error": "run_closed_or_missing"}
        tasks: list[dict[str, Any]] = []
        from .checklist import parse
        for raw_path in paths:
            path = Path(raw_path)
            try:
                items = parse(path.read_text(encoding='utf-8-sig'), path, len(tasks))
            except (OSError, UnicodeError):
                return {'ok': False, 'error': 'checklist_unreadable'}
            if not items:
                return {'ok': False, 'error': 'checklist_empty'}
            tasks.extend(items)
        if not tasks:
            return {'ok': False, 'error': 'checklist_empty'}
        contract = None
        if contract_path:
            path = Path(contract_path)
            if not path.is_file():
                return {"ok": False, "error": "contract_not_found", "path": str(path)}
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                return {"ok": False, "error": "contract_invalid_json", "detail": str(exc)}
            if not isinstance(payload, dict) or not payload.get("id") or not payload.get("user_goal"):
                return {"ok": False, "error": "contract_missing_required_fields"}
            contract = (str(path.resolve()), payload)
        if not self.ledger.replace_tasks(run_id, tasks, contract=contract):
            return {'ok': False, 'error': 'run_closed_or_missing'}
        if contract:
            contract = self.ledger.goal_contract(run_id)
        return {"ok": True, "count": len(tasks), "contract": contract}

    def request_check_in(self, run_id: str) -> dict[str, Any]:
        run = self.ledger.get(run_id)
        if not run or run.state == RunState.CLOSED:
            return {"ok": False, "error": "run_closed_or_missing"}
        if self.ledger.has_report_kind(run_id, "check-in-request"):
            return {"ok": True, "already_requested": True}
        self.ledger.add_report(run_id, "check-in-request", "Human requested: complete the current objective, report status, and end the turn.")
        return {"ok": True, "queued": True}

    def reconstruct_plan(self, run_id: str, *, runner: Callable[..., Any] | None = None) -> dict[str, Any]:
        """Recover exact root artifacts in an isolated session, never a root writer."""
        self._reconcile_launch(run_id)
        with self._repair_lock:
            run = self.ledger.get(run_id)
            if not run or run.state == RunState.CLOSED:
                return {"ok": False, "error": "run_closed_or_missing"}
            if self.ledger.has_tasks(run_id):
                return {"ok": False, "error": "plan_already_synced"}
            if self.ledger.has_report_kind(run_id, "plan-repair-injected"):
                return {"ok": True, "already_requested": True}
            if run_id in self._repair_inflight:
                return {"ok": True, "already_requested": True}
            run_cwd = self._validated_run_cwd(run.cwd)
            if run_cwd is None:
                return {"ok": False, "error": "run_cwd_invalid"}
            history = self.thread_catalog.verified_history(run.root_session_id, str(run_cwd))
            if history is None:
                return {"ok": False, "error": "root_history_unavailable"}
            prompt = (
                f"Plotkeeper-Run-ID: {run_id}\n"
                f"Original root ID: {run.root_session_id}. Enrolled cwd: {run_cwd}. "
                f"Verified original root history (read-only): {history}. Read this exact history first; "
                "do not resume, fork, or write the original chat. If history cannot be read, stop and report the blocker. "
                f"PLOTKEEPER PLAN RECONSTRUCTION for run {run_id}. Recover this exact task's original SpecSwarm "
                "locked spec, execution checklist, blockerboard, and production goal contract from this task's "
                "own conversation history and repository evidence. Do not guess by filename and do not use artifacts "
                "from another phase or task. Verify artifact identity and hashes where available, then run the installed "
                f"Plotkeeper sync-plan command with --run-id {run_id} for this exact run with the verified files and contract. "
                "Use the installed SpecSwarm plotkeeper_cli.py bridge, which resolves the registered Plotkeeper ledger; "
                f"the authoritative ledger is {self.ledger.path.resolve()}. Do not create a ledger in the enrolled cwd. "
                f"Use {self.dashboard_url}/api/runs/{run_id} for exact-run evidence. Read back the "
                "Plotkeeper task rows and goal contract, correct any mapping errors, and report the exact files, counts, "
                "and verification evidence to the user. Do not implement unrelated application code."
            )
            args = ["codex.exe", "exec", prompt, "--json", "--skip-git-repo-check"]
            runner = runner or self._spawn_codex
            token, error = self.ledger.claim_launch(run_id, 'reconstruction', owner_pid=os.getpid(),
                                                    owner_created=self._own_process_identity(), retry=True)
            if error:
                return {'ok': False, 'error': error}
            self._repair_inflight.add(run_id)
        try:
            result = runner(args, cwd=str(run_cwd))
            self._launch_started(token, result)
            code = result if isinstance(result, int) else getattr(result, 'returncode', 0)
            if code is None:
                code = result.poll()
            if code is None:
                threading.Thread(target=self._finish_reconstruction, args=(token, result), daemon=True,
                                 name='plotkeeper-reconstruction-reaper').start()
            else:
                self._runner_returncode(result)
                self.ledger.finish_launch(token, returncode=code,
                                          diagnostic='reconstruction_process_exit' if code != 0 else None)
            if code not in (0, None):
                return {"ok": False, "error": "reconstruction_injection_failed", "returncode": code}
            self.ledger.add_report(run_id, "plan-repair-injected", "Isolated recovery session requested using verified read-only original root history; reconstruction and sync are not yet confirmed.", evidence=[str(history)])
            return {"ok": True, "queued": True, "run_id": run_id}
        except Exception as exc:
            diagnostic = self._launch_exception(exc)
            self.ledger.finish_launch(token, returncode=None, diagnostic=diagnostic)
            return {"ok": False, "error": "reconstruction_injection_failed", "detail": diagnostic}
        finally:
            with self._repair_lock:
                self._repair_inflight.discard(run_id)

    def _finish_reconstruction(self, token: str, process: Any) -> None:
        try:
            code = process.wait()
            self.ledger.finish_launch(token, returncode=code,
                                      diagnostic='reconstruction_process_exit' if code != 0 else None)
        except Exception:
            # The service may be shutting down; leave identity durable for the
            # next listener to reconcile instead of declaring the child dead.
            return

    def inject_check_in(self, run_id: str, *, runner: Callable[..., Any] | None = None) -> dict[str, Any]:
        run = self.ledger.get(run_id)
        if not run or run.state == RunState.CLOSED:
            return {"ok": False, "error": "run_closed_or_missing"}
        run_cwd = self._validated_run_cwd(run.cwd)
        if run_cwd is None:
            return {"ok": False, "error": "run_cwd_invalid"}
        return self.request_check_in(run_id)

    def record_review_receipt(self, run_id: str, receipt: dict[str, Any]) -> dict[str, Any]:
        run = self.ledger.get(run_id)
        if not run:
            return {"ok": False, "error": "run_not_found"}
        if run.state != RunState.REVIEW_PENDING:
            return {"ok": False, "error": "review_not_pending"}
        verdict = str(receipt.get("verdict", "")).upper()
        try:
            open_items = int(receipt.get("open_items", -1))
        except (TypeError, ValueError):
            open_items = -1
        # Non-PASS results are intentionally adverse.  They stay pending and
        # never get converted into a closeout receipt.
        if verdict != "PASS" or open_items != 0:
            return {"ok": False, "error": "review_not_pass"}
        locator = receipt.get("receipt_locator")
        if not isinstance(locator, str) or not locator.strip():
            return {"ok": False, "error": "receipt_locator_required"}
        ok = self.ledger.finalize_review(run_id, locator)
        return {
            "ok": ok,
            "error": None if ok else "validator_or_atomic_close_failed",
            "run": self.ledger.get(run_id).to_dict() if self.ledger.get(run_id) else None,
        }

    def close(self, run_id: str) -> dict[str, Any]:
        ok = self.ledger.close(run_id)
        return {"ok": ok, "run": self.ledger.get(run_id).to_dict() if self.ledger.get(run_id) else None}

    def report(self, run_id: str, kind: str, text: str, *, evidence: list[str] | None = None) -> dict[str, Any]:
        run = self.ledger.get(run_id)
        if not run or run.state == RunState.CLOSED:
            return {"ok": False, "error": "run_closed_or_missing"}
        report_id = self.ledger.add_report(run_id, kind, text, evidence=evidence or [])
        return {"ok": True, "report_id": report_id}

    def _append_events(self, events: list[dict[str, Any]]) -> None:
        if not events:
            return
        with self._event_lock:
            self._events.extend(events)
            del self._events[:-1000]

    def events_since(self, index: int = 0) -> tuple[int, list[dict[str, Any]]]:
        with self._event_lock:
            return len(self._events), self._events[index:]

    def serve(self, host: str = "127.0.0.1", port: int = 47831, *,
              workbench_view: str = "off", read_only: bool = False) -> ThreadingHTTPServer:
        if self.viewer and (host != '127.0.0.1' or not read_only or workbench_view != 'off'):
            raise ValueError('Checklist viewer requires private read-only mode')
        if workbench_view not in ("off", "counts", "tasks"):
            raise ValueError("unknown board projection")
        if workbench_view != "off" and host != "127.0.0.1":
            raise ValueError("Workbench projection requires IPv4 loopback")
        service = self
        web_root = Path(__file__).resolve().parent / "web"

        class Handler(BaseHTTPRequestHandler):
            def end_headers(self):
                self.send_header('Referrer-Policy', 'no-referrer')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
                super().end_headers()

            def _json(self, body: Any, status: int = 200) -> None:
                raw = json.dumps(body, sort_keys=True).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)

            def _error(self, status: int, detail: str) -> None:
                """Always terminate failures with a non-empty HTTP response.

                Static-file and query parsing failures used to escape the
                handler and leave clients with an empty socket, which made a
                stale dashboard indistinguishable from a dead listener.
                """
                raw = (f"Plotkeeper error {status}: {detail}\n").encode("utf-8", "replace")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    return

            def _body(self) -> dict[str, Any]:
                n = int(self.headers.get("Content-Length", "0"))
                if n < 0 or n > 2 * 1024 * 1024 or self.headers.get('Transfer-Encoding'):
                    raise ValueError('unsupported request body')
                raw = self.rfile.read(n)
                if len(raw) != n:
                    raise ValueError('incomplete body')
                result = json.loads(raw) if n else {}
                if not isinstance(result, dict):
                    raise ValueError('expected object')
                return result

            def do_GET(self) -> None:
                try:
                    self._do_GET()
                except (BrokenPipeError, ConnectionResetError):
                    return
                except Exception:
                    self._error(HTTPStatus.INTERNAL_SERVER_ERROR, 'request failed')

            def _do_GET(self) -> None:
                parsed = urlparse(self.path)
                if service.viewer:
                    import secrets
                    if self.headers.get('Host') != f'127.0.0.1:{self.server.server_port}':
                        self._json({'error': 'bad_host'}, 403)
                        return
                    if parsed.path.startswith('/api/'):
                        key = self.headers.get('X-Plotkeeper-Viewer', '')
                        if not key.isascii() or not secrets.compare_digest(key, service.viewer.key):
                            self._json({'error': 'private_view'}, 403)
                            return
                        from .viewer import viewer_payload
                        self._json(*viewer_payload(service.viewer, service, parsed.path))
                        return
                if parsed.path == "/health":
                    self._json({"ok": True, "service": "plotkeeper"})
                elif parsed.path == "/favicon.ico":
                    self.send_response(HTTPStatus.NO_CONTENT); self.end_headers()
                elif parsed.path in {"/", "/dashboard", "/web/styles.css", "/web/app.js"}:
                    target = web_root / ("index.html" if parsed.path in {"/", "/dashboard"} else parsed.path.rsplit("/", 1)[-1])
                    if not target.is_file():
                        self._error(HTTPStatus.NOT_FOUND, "dashboard asset is unavailable")
                        return
                    raw = target.read_bytes()
                    if read_only and target.name == 'index.html':
                        mode = b'checklist' if service.viewer else b'demo'
                        raw = raw.replace(b'<body>', b'<body data-mode="' + mode + b'">', 1)
                    content_type = "text/html; charset=utf-8" if target.suffix == ".html" else ("text/css; charset=utf-8" if target.suffix == ".css" else "text/javascript; charset=utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                elif parsed.path.startswith("/api/board/"):
                    match = re.fullmatch(r"/api/board/([0-9a-f]{32})", self.path)
                    if not match or workbench_view == "off":
                        self._json({"error": "not_found"}, 404)
                    elif (self.headers.get("Origin") is not None or
                          self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}" or
                          self.headers.get("X-Plotkeeper-View") != "1"):
                        self._json({"error": "native_only"}, 403)
                    elif self.headers.get('X-Plotkeeper-Fields', 'counts') not in ('counts', 'tasks'):
                        self._json({'error': 'bad_view'}, 400)
                    else:
                        # Service policy is a ceiling, not a request to share titles.
                        fields = self.headers.get('X-Plotkeeper-Fields', 'counts')
                        view = fields if workbench_view == 'tasks' else 'counts'
                        status, payload = service.ledger.board_snapshot(match[1], view)
                        self._json(payload, status)
                elif parsed.path == "/api/runs":
                    # Interactive inventory is intentionally active-only. The
                    # ledger remains the source of historical detail, but
                    # closed/legacy rows never enter the chooser.
                    self._json(service.dashboard_inventory())
                elif parsed.path == "/api/current":
                    query = parse_qs(parsed.query)
                    result = service.current(
                        cwd=query.get("cwd", [None])[0],
                        run_id=query.get("run_id", [None])[0],
                        session_id=query.get("session_id", [None])[0],
                    )
                    status = 200 if result.get("ok") else (404 if result.get("error") in {"run_not_found", "session_not_found", "cwd_not_found", "no_active_run", "run_closed", "run_inactive", "run_identity_invalid", "run_identity_unavailable", "run_subagent"} else 409)
                    self._json(result, status)
                elif parsed.path.startswith("/api/runs/"):
                    rid = parsed.path.rsplit("/", 1)[-1]
                    run = service.ledger.get(rid)
                    if run and run.state != RunState.CLOSED:
                        reports = service.ledger.reports(rid)
                        root_identity = service._identity(run, run.root_session_id)
                        sessions = [{"session_id": run.root_session_id, "status": run.state.value,
                                     "task_id": root_identity.get("task_id"),
                                     "agent_path": root_identity.get("agent_path"),
                                     "task_label": root_identity.get("task_label")}]
                        sessions.extend({"session_id": sid, "status": "observed", "task_id": sid,
                                         "task_label": sid} for sid in run.children)
                        events = [{"kind": item["kind"], "text": item["text"], "timestamp": item["created_at"], "session_id": item["session_id"], "evidence": json.loads(item["evidence"] or "[]")} for item in reports]
                        self._json({"run": service._run_payload(run), "contract": service.ledger.goal_contract(rid), "reports": reports, "tasks": service._tasks_payload(run), "events": events, "sessions": sessions})
                    elif run and run.state == RunState.CLOSED:
                        self._json({"error": "run_closed"}, 410)
                    else:
                        self._json({"error": "not_found"}, 404)
                elif parsed.path == "/api/events":
                    idx = int(parse_qs(parsed.query).get("since", ["0"])[0])
                    _, events = service.events_since(idx)
                    raw = "".join(f"data: {json.dumps(event)}\n\n" for event in events).encode()
                    self.send_response(HTTPStatus.OK); self.send_header("Content-Type", "text/event-stream"); self.send_header("Cache-Control", "no-cache"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
                else:
                    self._json({"error": "not_found"}, 404)

            def do_POST(self) -> None:
                try:
                    self._do_POST()
                except (BrokenPipeError, ConnectionResetError):
                    return
                except Exception:
                    self._error(HTTPStatus.INTERNAL_SERVER_ERROR, 'request failed')

            def _reject_post(self, reason: str, status: int) -> None:
                # Windows may reset an HTTP/1.0 connection with unread input,
                # losing the rejection. Discard a small, unambiguously framed
                # body without interpreting it. Never wait indefinitely.
                self.close_connection = True
                lengths = self.headers.get_all('Content-Length', [])
                if (len(lengths) == 1 and 'Transfer-Encoding' not in self.headers
                        and 'Expect' not in self.headers and re.fullmatch(r'[0-9]{1,5}', lengths[0])):
                    remaining = int(lengths[0])
                    deadline = time.monotonic() + 0.25
                    timeout = self.connection.gettimeout()
                    try:
                        while 0 < remaining <= 65536:
                            budget = deadline - time.monotonic()
                            if budget <= 0:
                                break
                            self.connection.settimeout(budget)
                            chunk = self.rfile.read1(remaining)
                            if not chunk:
                                break
                            remaining -= len(chunk)
                    except OSError:
                        pass
                    finally:
                        self.connection.settimeout(timeout)
                self._json({'error': reason}, status)

            def _do_POST(self) -> None:
                if read_only:
                    self._reject_post('read_only', 405)
                    return
                parsed = urlparse(self.path)
                # Cross-origin pages may submit forms even without CORS access.
                origin = self.headers.get('Origin')
                expected = f'127.0.0.1:{self.server.server_port}'
                if origin is not None and (origin != 'http://' + expected or self.headers.get('Host') != expected):
                    self._reject_post('untrusted_origin', 403)
                    return
                if parsed.path.startswith('/api/board/'):
                    self._reject_post('read_only', 405)
                    return
                try:
                    body = self._body()
                except (ValueError, TypeError):
                    self._json({'error': 'invalid_body'}, 400)
                    return
                if parsed.path == "/api/open-browser":
                    host = self.headers.get("Host", "")
                    origin = self.headers.get("Origin")
                    if not re.fullmatch(r"127\.0\.0\.1:\d+", host) or (origin and origin != f"http://{host}"):
                        self._json({"ok": False, "error": "untrusted_origin"}, HTTPStatus.FORBIDDEN)
                        return
                    relative = str(body.get("path", ""))
                    target = urlparse(relative)
                    if target.scheme or target.netloc or target.path not in {"/", "/dashboard"} or not relative.startswith("/"):
                        self._json({"ok": False, "error": "invalid_dashboard_path"}, HTTPStatus.BAD_REQUEST)
                        return
                    url = f"http://{host}{relative}"
                    opened = bool(service.browser_opener(url, new=1))
                    self._json({"ok": opened, "url": url} if opened else {"ok": False, "error": "browser_launch_failed"}, 200 if opened else 502)
                    return
                if parsed.path == "/api/poll":
                    self._json({"events": service.poll_once()})
                    return
                parts = parsed.path.strip("/").split("/")
                if len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "inject-review":
                    self._json(service.inject_review(parts[2]), 200)
                elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "retry-review":
                    result = service.retry_review(parts[2])
                    self._json(result, 200 if result.get('ok') else 409)
                elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "close":
                    self._json(service.close(parts[2]), 200)
                elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "reports":
                    self._json(service.report(parts[2], str(body.get("kind", "report")), str(body.get("text", "")), evidence=body.get("evidence", [])), 200)
                elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "check-in":
                    self._json(service.request_check_in(parts[2]), 200)
                elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "reconstruct-plan":
                    result = service.reconstruct_plan(parts[2])
                    self._json(result, 200 if result.get("ok") else 409)
                elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "receipt":
                    self._json(service.record_review_receipt(parts[2], body), 200)
                else:
                    self._json({"error": "not_found"}, 404)

            def log_message(self, *_args):
                return

        return ThreadingHTTPServer((host, port), Handler)

    def watch_forever(self, interval: float = 1.0) -> None:
        while not self._stop.wait(interval):
            try:
                self.poll_once()
                for run_id, state in self.ledger.watch_candidates():
                    if state == RunState.REVIEW_REQUIRED:
                        # inject_review reconciles first and rechecks the root lock.
                        result = self.inject_review(run_id)
                        if result.get("ok"):
                            self._append_events([{"type": "review_injected", "run_id": run_id}])
                    else:
                        self._reconcile_launch(run_id)
            except Exception as exc:
                self._append_events([{"type": "watch_error", "detail": str(exc)}])

    def close_db(self) -> None:
        self.ledger.close_db()
