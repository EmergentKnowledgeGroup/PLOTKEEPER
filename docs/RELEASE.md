# Release and rollback

## Current patch

This candidate is `0.1.14`. See [agent upgrade and rollback instructions](AGENT_REPAIR.md).
Qualify this candidate’s installer in an isolated Windows checkout. Earlier installer results do not qualify this payload. Before declaring the local dashboard ready, verify
that `/health` is healthy and `/` returns HTTP 200 with a non-empty HTML body
containing `<html` and the exact `data-testid="plotkeeper-app"` marker. The installer/startup scripts replace a
listener only when its process is Plotkeeper-owned; a foreign process on the
configured port is a hard stop.

The cumulative release line includes immutable predecessor/successor chains.
Version `0.1.7` added project-grouped active-run selection, canonical Codex task
titles, truthful fallback tasks, evidence-gated plan reconstruction, isolated
Chromium app-window pop-out, and an atomic persisted private connector. It also
keeps every injected Codex resume bound to the enrolled run repository.
Rollback may restore an older executable, but it must never downgrade or rewrite
a ledger after a successor has been created. Preserve a copy of the migrated
ledger before any executable rollback.

Version `0.1.8` fixes the default installer path discovered during the v0.1.7
live installation: PowerShell now supplies an explicit zero sentinel when no
`-Port` was requested, so the connector-selection helper receives a stable
argument vector. The v0.1.7 tag remains immutable and is superseded by v0.1.8.

Version `0.1.9` keeps the generated listener owner record machine-local and
restores cross-platform CI by skipping only Windows PowerShell process-boundary
tests where those tools do not exist. The portable owner-schema checks still run.

Version `0.1.10` canonicalizes the process creation instant used by the listener
ownership proof. Equivalent legacy 12-hour, 24-hour, and new invariant UTC
representations match the same process, while malformed or mismatched records
continue to fail closed.

Version `0.1.11` preserves the whole-second precision of legacy owner records
while requiring full fractional-tick equality for new invariant ISO records.

Version `0.1.12` records the process that actually owns the TCP listener. A
legacy virtual-environment wrapper record migrates only when the listener is
its direct child and all applicable recorded identity fields still match.

## Release contract authority

Release authority is selected by the tracked pointer at
`runtime/goal-contracts/RELEASE_CONTRACT.json`. It names one contract path,
contract ID, and SHA-256 of the canonical JSON contract content. The host guard and
`scripts/verify_public_release.py` both resolve and validate this pointer;
filesystem mtime and contract filename ordering are never release authority.
The GitHub workflow passes the same pointer through
`PLOTKEEPER_CONTRACT_POINTER`. A successor contract that is not itself an
authorized release contract (including an `RL-NONE` lane) cannot unlock or
supersede the designated release contract.

## Publication and rollback

Use `EmergentKnowledgeGroup/PLOTKEEPER`. The protected starting revision for this consolidation is `a704fb114b756baa486d1fdc86f0f564a0b15f04` on main, not the older v0.1.12 tag. Recheck the base before promotion. The earlier resource-safe upgrade contract alone does not authorize the new paths or behavior.

1. Require a current scoped release designation and independent exact-revision VALIDATED, MERGE_READY and DEPLOY_READY receipts. Resolve substantive review findings and required CI. Preserve the verifier and its signature checks.
2. In an isolated Windows environment with empty test sessions, exercise the complete test suite, dashboard and offline checklist, build the source and wheel installer, verify its manifest, and test fresh install, repeat upgrade, repair and rollback. Do not run installer tests against a personal environment.
3. Publish only the verified revision. Confirm remote main, tag, release notes, downloadable assets and checksums independently. A PR, source version or CI pass alone is not a release.
4. On failure preserve the candidate for investigation. Use a separately reviewed revert, never a forced history rewrite. Retain live data and restore a known backup in isolation. Never use an old executable to downgrade a migrated ledger.


### Transcript recovery at first startup

The scanner follows append-only Codex sessions, not arbitrary edits to old logs. If a transcript is locked during activation, the scanner retries on the next poll. For a replacement before that poll, it uses the original standard rollout filename UUID or a unique path match captured from the read-only thread registry. Copies keep the history boundary; a distinct session starts at its first record. Keep rollout names and registry entries accurate. If a locked, anonymous file is replaced before any successful read and neither identifier exists, old and new prefixes are indistinguishable. Plotkeeper warns and keeps the boundary rather than launching work from possible history. Check the dashboard, and repeat a missed request in a fresh session. Do not reset the ledger.

Do not truncate and reuse a session to start work. A same-session restore may stop between complete lines; it does not lower the original history boundary. Requests written back inside a truncated prefix cannot be distinguished from a copy of old commands. Use a fresh session instead. During activation through the first successful scan, a different identified session is processed from its first complete record, even when the original file is overwritten in place.

At first activation the scanner samples the registered session together with the file size. If the path changes during the registry lookup, it checks the registration again against the sampled file. If all file attributes (including size and timestamps) match on both sides of the lookup, the registered owner read during that lookup defines the boundary. A same-size, same-tick switch after that observation counts as a new session. If attributes change, a verified header at the size sample takes precedence over conflicting registrations. If the header is unreadable and the registration cannot be tied to a stable file, the anonymous-file limitation above applies. A session already in place at this boundary is history; a **different** registered session arriving before the first successful scan is new, even when the file length and timestamps are unchanged. After that scan, unchanged file signatures take the quiet-file fast path. An in-place rewrite preserving the entire signature can go unnoticed. Start a fresh session at a new path and repeat any missed request. Use one truthful identifier per path. A previously stale registry row or a rollout renamed to a different session's UUID can look exactly like a new session replacing the original during activation and may replay history. Correct mismatched registrations before enabling observation. Do not rotate through multiple owners while starting the observer.
