# Changelog

## 0.1.14 — consolidation candidate

- Add the offline Markdown checklist, a local file watcher, and a paged, read-only Board Link companion. See [Workbench compatibility](docs/WORKBENCH.md).
- Preserve the 0.1.13 installer and resource fixes. Include both receipt validators in the wheel and report missing validator sources during diagnosis.
- Serialize manual and background polling, distinguish a timestamp touch from a same-size rewrite, and avoid rescanning idle sessions.
- Commit checklist and contract updates together. Migrate legacy ledgers atomically; stop rather than choose between two populated histories.
- Keep dashboard selection stable across out-of-order replies; filter long task lists and navigate parent/child tasks.
- Keep optional review transports opt-in. Opening a checklist does not launch reviewers or require a Workbench installation.

## 0.1.13

- Stat-cache quiet transcripts and the title index; stream changed complete JSONL
  records instead of buffering the whole unread tail. Preserve append watermarks.
- Discard unused reviewer stdout/stderr without RAM capture or a disk spool.
- Publish the deployed per-root persistent launch guard, privacy-safe exit
  diagnostics and explicit Retry-review control; no automatic retry storm.
- Make supported Windows launchers use the verified installed package in isolated
  import mode. Force-reinstall from clean staging or a wheel; fail on copy drift.
- Add read-only `doctor`, public agent repair guidance, a hash-checked reversible
  source+wheel upgrade bundle, and hermetic Windows install tests.

## 0.1.12 - 2026-08-14

- Persist the process that actually owns Plotkeeper's TCP listener rather than
  the Windows virtual-environment launcher wrapper.
- Migrate legacy wrapper records only when the listener is the wrapper's direct
  child and the recorded command, creation time, executable, paths, and port
  all match.
- Add executable positive and adversarial parent-child ownership regressions.

## 0.1.11 - 2026-08-14

- Match truthful legacy owner timestamps at their original whole-second
  precision while retaining exact fractional-tick comparison for new invariant
  owner records.
- Add executable regressions proving legacy fractional acceptance, exact
  invariant equality, and exact invariant mismatch rejection.

## 0.1.10 - 2026-08-14

- Compare listener creation times as canonical instants instead of
  locale-formatted strings, so a truthful owned listener remains recognizable
  across 12-hour and 24-hour Windows representations.
- Write new ownership records with an invariant UTC timestamp while continuing
  to accept valid legacy records.
- Preserve fail-closed rejection of malformed, stale, PID-reused, and foreign
  listener ownership records.

## 0.1.9 - 2026-08-14

- Keep the machine-local listener ownership record out of Git so a normal
  owned installation leaves the checkout clean.
- Skip only the Windows PowerShell process-boundary listener tests on platforms
  that cannot execute them, while retaining the portable owner-schema checks.
- Restore the public Linux release-verifier workflow after the v0.1.8
  attestation exposed the platform-specific test setup.

## 0.1.8 - 2026-08-13

- Fix the default installer path so an omitted `-Port` is passed to connector
  selection as an explicit zero sentinel instead of disappearing from the
  inline Python argument vector.
- Preserve explicit-port behavior and the existing fail-closed ownership checks
  for occupied loopback listeners.
- Supersede the immutable v0.1.7 release, whose package upgrade succeeded but
  whose no-port connector setup stopped before service readiness.

## 0.1.7 - 2026-08-13

- Group active runs by project in a viewport-bounded accessible picker and keep
  Run Detail below the execution board at every supported width.
- Use Codex's explicit task title as the run label, with one truthful fallback
  task when a legacy active run has not synchronized its SpecSwarm checklist.
- Add evidence-gated plan reconstruction that resumes the exact enrolled Codex
  task from its own repository, avoids duplicate requests, preserves retries
  after immediate launch failure, and reaps asynchronous child processes.
- Open the exact run/session surface in an isolated Chromium app window with a
  dedicated local profile, while retaining a default-browser fallback.
- Persist one dynamically selected private loopback connector, create it
  atomically across processes, reject unsupported filesystems and foreign
  listeners without takeover, and keep connector/profile locations independent
  from custom ledger paths.
- Harden connector parsing, accessibility, responsive CSS, static regression
  coverage, and release-contract privacy/path validation following CodeRabbit
  review.

## 0.1.6 - 2026-08-12

- Validate closeout receipts atomically at the ledger boundary so direct callers
  cannot bypass the canonical review validator, substitute another validator,
  or persist a terminal closeout from a malformed receipt.
- Launch every Plotkeeper-injected Codex review and check-in resume from the
  enrolled run repository instead of inheriting Plotkeeper's process directory.
- Fail closed before launch or state mutation when an enrolled run directory is
  missing, relative, nonexistent, or not a directory.
- Add cross-repository regressions proving resumed cwd, workspace root, and
  project association remain bound to the enrolled repository.

## 0.1.5 - 2026-08-12

- Let the production guard discover cryptographically valid DEPLOY_READY
  bundles inside immutable per-review subdirectories.
- Allow truthful target progression from isolated DEPLOY_READY proof to the
  public/live ATTESTED path while keeping contract, baseline, candidate, phase,
  verdict, and artifact identity locked.

## 0.1.4 - 2026-08-12

- Preserve every closed run as immutable history and create a linked successor
  when later SpecSwarm work begins in the same Codex task.
- Enforce one active run per canonical task while keeping predecessor and
  successor IDs available for exact historical navigation.
- Migrate existing SQLite ledgers without losing runs, reports, children,
  tasks, contracts, watermarks, timestamps, or foreign-key integrity.
- Restore SpecSwarm's gate to exact active-run enrollment without the mistaken
  one-run-per-task restriction or any fallback to project-directory matching.
- Exclude incomplete and unproven execution receipts from adaptive timing
  comparisons so a blocked preflight cannot create an absurd implementation
  deadline.
- Include the previously validated owned-listener restart and project-drive
  installer-cache fixes from the unreleased 0.1.3 candidate.

## 0.1.3 - 2026-08-11

- Restart an existing Plotkeeper-owned listener after every package upgrade so
  the live process cannot keep serving stale imported modules.
- Reject foreign listeners even when they return Plotkeeper-shaped healthy HTML.
- Keep installer build temporaries inside the project runtime and remove them
  after installation.

## 0.1.2 - 2026-08-11

- Bind dashboard and CLI lookup to an exact run or Codex root/session identity;
  ambiguous and unavailable locators now fail closed.
- Keep closed and legacy `msg_` history out of the interactive picker, using
  read-only Codex thread titles and transcript terminal state for live labels.
- Group the responsive run selector by project and open run-bound dashboard
  URLs from the bundled SpecSwarm bridge.

## 0.1.1 - 2026-08-11

- Keep dashboard HTTP failures non-empty and diagnosable instead of dropping
  clients on an empty socket.
- Make installer/startup replacement fail closed for foreign listeners and wait
  for valid dashboard HTML before reporting readiness.
- Require valid dashboard HTML before the `PK:PANEL_OPENED` receipt and
  prevent ordinary message IDs from being mistaken for new root sessions.
- Reuse stable canonical task identities across legitimate session/worktree
  variants while retaining their child history.
