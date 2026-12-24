# Workbench compatibility · Plotkeeper 0.1.14

## Current read-only interface

Use [Board Link](../board_link/README.md) for PK3. Select the exact enrolled project folder and run. Counts are the default. Titles require agreement at both ends. A changed revision invalidates a multi-page scan: discard stale contents and restart from page one. A row reference is not a permanent task identity. Disconnect locally and revoke at the issuer. Do not put pairing links in logs, chat, screenshots, command lines or Git.

## Lifecycle decision · coordinated on demand

The design target is reciprocal activation, not unconditional startup. Standalone use must remain possible. When a paired feature needs its peer, reuse a verified healthy instance or start the approved local peer once. Coalesce simultaneous requests, suppress reciprocal launch loops and use bounded readiness checks. A listener alone is not identity. Unknown owners, incompatible protocols and missing consent must leave local functionality intact with an actionable reason. Closing one application must not terminate a peer it did not start.

Qualify compatible versions by negotiated capabilities and exact release evidence. Preserve the last working pairing on upgrade failure. Never treat a new executable as a new permission, silently downgrade from PK3 to HTTP, grant writes, or infer permanent task identity from a title or position. Verify cold start in each direction, both running, simultaneous start, restart, stale owner, protocol mismatch, revocation and rollback before enabling this lifecycle. Reciprocal startup is not implemented in this candidate.

## Historical and isolated test routes

Use only disposable data for these examples. Never point experiments at a personal ledger, session directory or startup connector.

## Workbench 0.3.9 · private pairing (rc4)

Use the extracted **source ZIP**, not the installed service. Register the extracted root in Workbench → Settings → Workspace → Register local folder. Open **⋯ → Plotkeeper board…** on that project. Double-click `PairDemo.cmd`, paste the project ID, and paste the returned PK2 code into Workbench. Choose Read snapshot. The sample uses a new temporary ledger with two children and four tasks. Ctrl+C stops the listener. No installation, observation, dashboard HTTP endpoint or provider request. The older public-port example below is **not** used by Workbench 0.3.9.

For a disposable, trusted existing test ledger only, from this source directory:

```powershell
py -3 -m plotkeeper.pair --ledger <fixture.sqlite> --run <32-hex-id> --project <exact-workbench-project-id> --folder <absolute-registered-path>
```

Counts only unless `--titles` AND the client checkbox are enabled. `PK2.port.run.key` is a sensitive 15-minute shared capability. Avoid logs, clipboard history, remote consoles and screenshots. Stop with Ctrl+C to revoke future reads; closing the Workbench dialog forgets that copy, not the server grant. Already disclosed data cannot be recalled. IPv4 loopback only. HMAC-SHA256 binds fresh server/client challenges, port, exact run, Workbench ID, resolved folder and view; the response tag binds the request and body. No key, project ID or path in the request. The bounded response is authenticated **not encrypted**. Anyone with the code and scope can act as a peer. This authenticates possession, not OS accounts, process provenance, exclusive project ownership or the integrity of a compromised machine. Do not run in a shared or untrusted environment. The ledger is opened SQLite mode=ro without schema maintenance; SQLite may use WAL sidecars. The existing dashboard listener and viewer are independent and not secured by this mechanism.

## Legacy HTTP demo (0.3.8 only)

In an extracted source root with Python 3.11+ and no other Plotkeeper on the import path:

```powershell
py -3 -m examples.demo --serve --port 57832 --workbench-view counts --runtime examples\.trial-01
```

Use an unused high port and a fresh runtime folder each time. Open the exact printed URL. Ctrl+C stops the process. The demo has four synthetic tasks. No watcher or enrollment; the demo is separate from the normal service (which can launch reviews). Never pass real session information. Keep the board off unless evaluating the connector. Titles may contain sensitive material. Do not treat localhost as user authentication.

## Read-only contract

- Production CLI syntax: `serve --workbench-view off|counts|tasks`. Default off, not persisted, only supported on literal 127.0.0.1. Do not restart or change an existing service to test this candidate. Loopback is shared by local processes. This is an additive projection, not a replacement for authorization or a lockdown of the existing full dashboard API.
- Exact `GET /api/board/<32 lowercase hex run id>` with Host `127.0.0.1:<port>`, no Origin, `X-Plotkeeper-View: 1`, optional `X-Plotkeeper-Fields: counts` or `tasks`. No wildcard CORS. Disabled or unknown → 404; closed → 410 (not a PASS assertion); malformed view → 400. No fallback to lists or current-by-directory. No write methods. The run ID is a locator, not a secret or a proof that a run belongs to a desktop project.
- `plotkeeper.board.v1` returns the exact run ID, ledger state, nullable launch status, check-in signal, child count, completed and total synchronized tasks, view and task array. Zero tasks means no checklist, not completion. Both ends must opt in to task text; only the first 50 in ordinal order (1-based position, title ≤160 characters, status ≤32). A counts-only client must refuse a task-bearing reply. Every snapshot is a single SELECT, no entry in the review gate. State does not assert worker liveness. Only the existing independent receipt path can close a run. No sessions, paths, raw IDs for tasks or children, reports, evidence or launcher arguments as fields. Free text is not redacted.

## Engineering and reproduction

Python standard library runtime, SQLite with additive indexes; no new daemon. `py -3 -m scripts.measure_local` probes synthetic data only. `py -3 -m unittest discover -s tests -p test_rebuild.py -v` exercises the offline core. Do **not** run the entire Windows suite against your account: inherited installer and listener tests require a disposable machine. `tests/dashboard.cjs` needs a separate QA installation of playwright-core 1.56.1 and Edge; fixture requests intercepted. For a wheel, build a fresh source copy with setuptools 80.9.0, `SOURCE_DATE_EPOCH=1700000000`, `python -c "import setuptools.build_meta as b; b.build_wheel('dist')"`. Run `python -m plotkeeper doctor --source-root <source>` from outside the tree in an isolated installation. The wheel includes the canonical contract and review validators, not the complete optional Codex integration or Windows installer. Keep the source archive for scripts, licenses and tests. Do not deploy by copying a wheel into an existing checkout.

Migration is not qualified. On an isolated clone only, preserve a consistent backup before any first open; opening creates indexes and normal historical schema maintenance still runs. For rollback discard the disposable runtime and use the untouched original, not a reverse migration. This is not public release evidence or a claim of validated reviewer execution.

## Legacy database safety (rc3)

Only test migration on a disposable, consistent SQLite backup. Do not copy a running database file alone: committed records may still be in its WAL. Startup now upgrades the schema and indexes in one transaction. It can recover a recognized interrupted `runs_legacy_migration` rename if `runs` is absent or empty. If both tables contain rows, the legacy shape is unfamiliar or active root keys collide, the upgrade stops. Keep the original, including WAL and sidecars, and have the owner reconcile a separate copy. Never resolve a failure by deleting rows, tables or indexes. Downgrade by restoring a verified pre-upgrade backup to an isolated location, not by opening an upgraded ledger with an old binary.
