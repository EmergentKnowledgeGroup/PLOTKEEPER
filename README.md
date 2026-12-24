# Plotkeeper

**See what’s done, what’s next, and what needs review.** Start with a local Markdown checklist or connect a full SpecSwarm dashboard.

![Plotkeeper checklist preview with sample project](docs/images/checklist.png)

**Already have a run ledger?** [Board Link](board_link/README.md) is an optional standalone Windows viewer with expiring, read-only project sharing. No dashboard restart or Workbench installation required.

## Choose a starting point

| Goal | Start here | Requirements |
|---|---|---|
| Read one checklist offline | [Plotkeeper.html](Plotkeeper.html) | Browser only |
| Follow saved changes to local files | [Plotkeeper.cmd](Plotkeeper.cmd) or `py -3 -m plotkeeper.cli view plan.md` | Extracted source, Python 3.11+ |
| Inspect an existing ledger or share a limited view | [Board Link](board_link/README.md) | Windows, Python with Tk |
| Track a live run | [Install the dashboard](docs/INSTALLATION.md) | Windows and a supported local installation |

See [0.1.14 changes](CHANGELOG.md), [release and rollback](docs/RELEASE.md) and [Workbench pairing](docs/WORKBENCH.md). A source checkout is not a signed release. Do not point test builds at your only ledger.

### Try it without installing anything

1. Download [Plotkeeper.html](Plotkeeper.html) using **Download raw file** on GitHub. Open the saved file in a modern browser.
2. Explore the sample, then choose **Open checklist** for a UTF-8 `.md`, `.markdown` or `.txt` file (up to 2 MiB and 5,000 checkbox tasks).
3. Search by heading or task, or filter to **Pending**. Edit the original and reopen it to refresh.

```md
# Release
- [x] Prepare the build
- [ ] Verify the handoff
```

This read-only view runs in one browser tab without uploads, external assets, a server or a login. It recognizes `- [ ]` and `- [x]` rows outside fenced code, not every Markdown dialect. It does not run agents or certify completion. For the **live run dashboard**, use the [installation guide](docs/INSTALLATION.md).

## Upgrading or troubleshooting an existing installation

Version 0.1.13 fixes repeated transcript rereads, unused reviewer-output buffering
and source/installed-package drift, and includes the deployed single-worker launch
guard plus explicit Retry-review UI. Start with the read-only identity check and
[agent repair / legacy-copy runbook](docs/AGENT_REPAIR.md). Use the supported
installer/launchers rather than a global Python or an old copied package.

Plotkeeper is a local, read-only run ledger and dashboard for Codex SpecSwarm.
It watches newly written Codex session events, connects root and child agents,
shows tasks, claims, evidence, and goal-contract context, and refuses to call a
run closed until the independent review gate reports `PASS` with zero open
items.

![Plotkeeper desktop dashboard](docs/images/plotkeeper-desktop.png)

<details>
<summary>Mobile dashboard</summary>

![Plotkeeper mobile dashboard](docs/images/plotkeeper-mobile.png)

</details>

## Why Plotkeeper

Long agent runs are difficult to inspect from one chat window. Plotkeeper gives
the human operator a local control surface without becoming another writer of
session truth:

- enrolls only new root sessions that invoke `$specswarm`;
- tails session JSONL by byte watermark and never edits those files;
- attaches child sessions and explicitly marked independent sessions;
- displays the active production goal, invariant set, task board, reports, and
  evidence links;
- opens the exact active run by run/session locator, and groups the active
  picker by project with real task labels and IDs;
- preserves closed runs as immutable history and creates a predecessor-linked
  successor when the same Codex task begins genuinely new SpecSwarm work;
- launches the required closeout review in a fresh, same-run session after the root requests completion;
- closes only on a verified `verdict=PASS open_items=0` receipt from that review.
- launches reviews in a fresh session explicitly attached to the same run,
  without resuming or forking the original chat; enrolled cwd remains authoritative.
- keeps check-ins queued for the existing owner to read through `current` or the
  run payload and acknowledge through `report`; it does not start a root writer.

## Requirements

- Windows 10 or 11
- Python 3.11 or newer
- Codex sessions stored under `%USERPROFILE%\.codex\sessions` (configurable)
- Codex CLI on `PATH` for isolated review and plan-recovery sessions

Plotkeeper has no third-party runtime Python or browser dependencies.

## Install and run

Clone or download the repository, open PowerShell in its root, then run:

```powershell
.\scripts\install.ps1
```

The installer creates an isolated `.venv`, installs Plotkeeper into it, chooses
and persists an available high private loopback connector, starts the local
service, and registers it for the current Windows user at sign-in. The exact URL
is printed after installation and stored in `runtime/plotkeeper-connector.json`.
Use **Pop out** to open the exact current surface as a standalone Edge or Chrome app window. Plotkeeper uses a dedicated machine-local browser profile so the window does not join your normal browser session; if neither browser is available, it falls back to the Windows default browser.

Run names come from Codex's user-visible task title, not the first prompt. If an active run predates checklist synchronization, Plotkeeper shows one explicitly labeled Codex thread task instead of an empty execution board; a synchronized SpecSwarm checklist always replaces that fallback.

For that fallback state, **Reconstruct plan** starts an isolated session in the enrolled repository with a read-only original-history path verified against the exact root session ID and cwd. It asks the session to recover, synchronize the exact run, read back, and verify the original SpecSwarm artifacts. Missing or mismatched history fails visibly; Plotkeeper does not guess among similarly named historical checklists or resume the original chat.

**Request check-in** queues instructions in `current` and run payloads as `check_in.status=pending`. The existing owner can acknowledge with report kind `check-in-acknowledged`. Queuing does not mean delivered and does not guarantee an idle chat wakes up. Only the existing validated immutable review-receipt gate can close the run.

For an evaluation that does not touch your Codex sessions:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python -m pip install -e .
.\.venv\Scripts\python examples\demo.py --serve --open
```

The populated demo runs at <http://127.0.0.1:47832/>.

## Use with SpecSwarm

1. Start Plotkeeper before beginning a new SpecSwarm run.
2. Invoke `$specswarm` in the root Codex task. Plotkeeper enrolls that root or,
   when its previous run is closed, creates one active successor linked to the
   immutable predecessor. Historical sessions remain available by exact run ID.
3. Put the displayed `Plotkeeper-Run-ID` in locked artifacts and any independent
   task that must attach to the run.
4. Sync the approved checklist and goal contract:

   ```powershell
   .\scripts\pk.ps1 sync-plan --run-id <RUN_ID> `
     --file .\path\to\CHECKLIST.md `
     --contract .\runtime\goal-contracts\<CONTRACT>.json
   ```

5. Agents report claims or evidence through the CLI or session markers. When
   the root emits `PK:GOAL_COMPLETE_REQUEST` and completes its turn, Plotkeeper
   injects `$production-goal-review`.
6. Plotkeeper closes the run only after the injected task emits:

   ```text
   PK:REVIEW_RESULT run_id=<RUN_ID> verdict=PASS open_items=0
   ```

See [Integration](docs/INTEGRATION.md) for the complete marker contract and
[Usage](docs/USAGE.md) for every command.

## Documentation

- [Installation and configuration](docs/INSTALLATION.md)
- [Usage and CLI reference](docs/USAGE.md)
- [SpecSwarm integration](docs/INTEGRATION.md)
- [Architecture and trust boundaries](docs/ARCHITECTURE.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)
- [Examples](examples/README.md)
- [Contributing](docs/CONTRIBUTING.md)
- [Security](docs/SECURITY.md)
- [Release and rollback](docs/RELEASE.md)

## Automatic Codex execution gate

Plotkeeper includes an optional, one-command Codex integration that removes the
need to invoke MSW or invent a duration on every task:

```powershell
.\integrations\codex\install.ps1
```

It installs the bundled EKG-owned `specswarm`, `production-goal-contract`,
`production-goal-review`, and `adaptive-execution` skills, plus vendored copies
of Slopware's `msw`, `msw-hook`, and `timebox` packages. No required skill code
is downloaded from another marketplace. It then adds Plotkeeper's adaptive
`UserPromptSubmit` and `Stop` hooks. The first
unfamiliar task runs as an untimed calibration; later comparable work reuses
measured timing evidence from completed work. Incomplete or unproven preflights
remain in history but cannot seed a timebox. The stop hook loops an agent back when its execution
receipt is missing or incomplete.

After installation, run `/hooks` in Codex to inspect and trust the three
effective hooks. Trust cannot and should not be silently granted by an
installer. See the [complete Codex integration guide](integrations/codex/README.md).

Credit for MSW, MSW Hook, and Timebox belongs to **Slopware Engineer
(`@aienginerd`)** and upstream contributors. See
[third-party notices](THIRD_PARTY_NOTICES.md).

## Current scope

Plotkeeper is Windows-first and local-only. It binds to loopback by default,
uses SQLite for its derived ledger, and expects Codex's local JSONL session
format. It is not a remote collaboration server, a replacement for Git or CI,
or authority to bypass the production goal contract.

## License

Plotkeeper, SpecSwarm, and the bundled EKG governance skills are licensed under
the [Apache License 2.0](LICENSE). Vendored Slopware packages retain their
upstream CC BY 4.0 license and attribution.
