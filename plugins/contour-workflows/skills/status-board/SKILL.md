---
name: status-board
description: Use when the user wants to follow a run without having to ask — "keep me posted", "keep me updated", "keep me in the loop", "let me know how it goes", "report back as you go", "I want to follow along", "track progress", "I'll check in from my phone", "show me where we are" during a long run — or wants it timed, "time how long each phase takes". Also to set up, update or publish a status board or its page, or to start a board late from the plans, ledgers and logs a run already left. One event-sourced store per board in the repository's git common dir, shared by every worktree; every state change is one short `board.py` command, and the board — counts, states, blockers, times, the dependency graph — is derived from those events, never typed. One phone-friendly page at one private artifact URL — or, offline, a Markdown checklist in a local file (`render --local`); harness hooks block the end of a turn that leaves the page behind the data. The local counterpart of /sprint-status.
argument-hint: "[init | import | tick | status | publish]"
allowed-tools: Bash(git:*), Bash(python3:*), Bash(python:*), Read, Artifact
---

# Status Board

One store, one page, one link. Every state change of a run is **one short command**; the board is
a fold over those events, so nothing on the page is typed: N/M, landed, blocked, ready, *Now*, every
time total and the graph of what waits on what are all computed. The plugin's hooks keep the page
honest — a turn cannot end with events the page does not show.

```
B="python3 ${CLAUDE_PLUGIN_ROOT}/skills/status-board/board.py"   # every command below is $B …
```

## Where it lives

`$(git rev-parse --git-common-dir)/status-board/<board>/events.jsonl` — the main repository's git
dir, so every worktree writes the same store, `git worktree remove` cannot touch it, and it is never
committed. A bare command means the default board (`boards.json`); otherwise pass `--board NAME|DIR`,
set `STATUS_BOARD=<board dir>`, or `-C <repo>` (like `git -C`) from another repository.

## Setup

```
$B init isoline --title "Isoline, toward an engine as fast as Wasmtime" --repo isoline
$B set --repos isoline=contour-terminal/isoline,core-cpp=contour-terminal/core-cpp
$B render --out <scratchpad>/status-board.html        # once: the page goes where Artifact can publish it
```

Then either **import** what the run already left (also the way to start a board late — §Import), or
add phases by hand:

```
$B phase add P7 "Code memory and platform" --plan docs/…/p07-….md --needs P5 [--group side] [--order 70]
$B import-plan P7                     # its "### Task <id>: <title>" headings; a change asks for --apply
$B phase set P5 --pr isoline#32 --eta "2026-12-01 18:00:00" --ledger <worktree>/.superpowers/sdd/…/progress.md
```

## The events — log each the moment it happens

| When | Command |
|---|---|
| a task is dispatched | `$B start P7.6` (the title comes from the plan) |
| pre-flight, rebase or merge work | `$B start P7.rebase --extra "Rebase onto P5"` (time, never N/M) |
| its first report or commit | `$B report P7.6 [--commit e5bb7064]` |
| a fix round begins | `$B fix P7.6` |
| it completes | `$B done P7.6 [--note "clean after 1 fix round"]` |
| a step of a long task | `$B step P7.6 gate "Full gate" [--kind gate]` … `$B step-done P7.6 gate --note green` |
| its commits | `$B commits P7.6 [STEP] e5bb7064..754dd546` |
| where a phase or task is | `$B note P5 "coverage tests, then the last CI run"` |
| a stall, once found | `$B idle P21 --since "2026-12-01 13:25:00" "build ended unnoticed — nudged"` |
| something waits | `$B block P12 --on P7 "Task 3 (fibers) needs P7's code memory"` → `B14` |
| … until a PR or issue | `$B block P6.16 "needs the fix" --until-pr owner/repo#N` (or `--until-issue`; `--until "TEXT"` is shown) |
| it no longer waits | `$B unblock P6.16` (its open blocks, not its tasks') or `$B unblock B14 --ref P6.16` |
| a lane set aside (night) | `$B park P21 --until 08:00 --why "night rule"` … `$B unpark P21` |
| the owner's top priority | `$B set --top P21 [--top P5] [--why "owner, 12-06"]`; `$B set --top none` clears |
| a phase split into milestones | `$B phase set P21 --milestone P21a=14 --milestone P21b=21` (each ends at its gate task; `P21a=` removes) |
| S12's idle limit | `$B set --idle-limit 3h` (the default; 8 h inside the night window) |
| a phase merges | `$B land P11 --pr isoline#22 [--commit b536e2cc]` |
| work is dropped | `$B drop P7.7 "GCS moves to P6"` (a task or a phase) |
| a decision | `$B decide "go easy on RAM" [--by owner\|ruling\|controller] [--phase P5]` |
| a follow-up | `$B followup add "x86-64 encoder: pool over arena" --phase P5 [--tracks owner/repo#N]` → `F12`; `$B followup close F12` |
| a mistake | `$B undo 2071 "logged against the wrong task"` (the latest event of its ref) |

- Times come from the clock. `--at "YYYY-MM-DD HH:MM:SS"` (seconds included) or `--commit REV`
  only for a time a record carries; a time in the future or before the task's start is refused.
- Several events in one turn chain with `&&` in one Bash call. Each prints one line; the last
  prints the `publish:` line.
- A refusal is one line and exit 1, and nothing is written. Read it; do not retry blindly.
- **A lane's state change said in conversation is a board event in the same turn.** Parking a lane
  (`park`), resuming it (`unpark` or `start`), naming a top priority (`set --top`) and splitting a
  phase into milestones (`phase set --milestone`) are each one command, run in the turn you say
  them — a board that only the conversation corrected shows phases running that nothing runs.
- **Starting work on a task means `start`, before or in the same turn as the dispatch** — gate and
  integration work included: the gate task's `start`, then a `step` under it for each part. A phase
  whose agent is busy but whose board shows no running task reads as "ready", and S13 says so.
- **A milestone name is a ref:** `status P21a`, `start P21a.14` and `--top P21a` all mean its phase
  (P21, P21.14). `status` and the card show the current — first unfinished — milestone with its own
  count (`P21a 14/15`); `status` prints `top: …` first, and the page badges the top phase and sorts
  it first.
- **Lane sessions** (other worktrees) run with `STATUS_BOARD_BY=lane` and may only `note` and
  `block`; the controller runs everything else that writes (`undo`, `sync`, `import`, `published`,
  `render --out` and `attach --out` included).

## Blockers clear themselves

A target is `P7` (lands), `P8.F1` (done), `pr:contour#2431` (merged), `ci:46590928809` (green),
`owner:"CII badge registration"` or `ext:"wasi-sdk 35 release"`. `--needs` on a phase is the same
mechanism. The moment a target is met — `land P7`, or `sync` seeing the PR merge — every blocker on
it clears with no command, and its holders turn **ready**. Owner and ext blockers clear with
`$B answer B15 "registered"` or `$B unblock B15`; owner blockers show under **Waiting on you**. A
blocked task's clock stops.

Explicit blocks close themselves too: `done P6.16` closes the open blocks on P6.16, `land P6` those on
P6 and its tasks, and `tick` closes a `--until-pr` block when the PR merges and an `--until-issue` one
when the issue closes. Every closure prints `closed B23 on P6.16: <what> (<why>)`, `--quiet` or not.
`unblock` refuses an id whose ref differs from `--ref`.

**Parked** (`park`) is neither running nor idle-by-accident: its own group on the page and line in
`status`, idle in the timeline, never flagged as silent. `start`, `done` or `note` on it unparks it.

## Publishing

Every event re-renders the page and prints

```
publish: <scratchpad>/status-board.html → https://claude.ai/artifact/… (seq 2071)
```

Answer it with **one** Artifact call: `file_path` = that path, `url` = that URL. On a first
publish there is no URL yet (`→ (new artifact; icon "checklist")`): publish without `url`, with
icon `checklist`. The PostToolUse hook records the publish — there is no acknowledgement command.

- The page is private; never change its sharing.
- Never a second artifact. A read that says the artifact is gone means one new artifact, and the
  owner is told the new link. Any other failure: report it, and do not create another.
- The Artifact tool missing (e.g. after a container restart): `$B published --unavailable`; the
  hooks then warn instead of blocking for an hour, naming the local file.

## Offline: a local Markdown file instead of the artifact

The artifact is the default. When the owner wants **no artifact** — offline, or the board only on
disk — make the board local once:

```
$B render --out <repo>/STATUS.md --local     # or any path; prints `local: <path> (seq N)`
```

The page is then a Markdown list with one state emoji per phase, task and follow-up — legend
`✅ done · 🔄 running · ⛔ blocked · 🟢 ready · ⏸️ parked · ⬜ not started · 🗑️ dropped`, and 👉 for
**Waiting on you** — plus the latest decisions, and every event rewrites it. Writing the
file *is* the publish: no `publish:` line, no Artifact call, and the hooks never block for it. A
later `$B render --out <file>.html` (without `--local`) returns the board to the artifact.

`$B status --markdown` prints the same list on any board, local or not: paste it into a reply
when the owner asks for the status in the chat.

## The hooks (shipped with the plugin)

| Hook | What it does |
|---|---|
| `PostToolUse` Bash | a command that *runs* `board.py` (not one that merely names it; `$B …` and `env`/`time` prefixes count) attaches the session to its board (24 h) |
| `PostToolUse` Bash | after such a command, one line — `status board page is N min behind its events: publish PATH → URL` — while unpublished events are over 30 min newer than the published page; never for a lane. Reads `publish.json` and the store's ends only |
| `PreToolUse` Artifact | publishing the out path snapshots the hash the page carries at that moment |
| `PostToolUse` Artifact | records that snapshot (and the URL on a first publish); the publisher becomes the page's **owner** — never a lane session (`STATUS_BOARD_BY=lane`), and an interrupted one records nothing |
| `UserPromptSubmit` | the owner only: one line before the owner's message when the page lags or the run went quiet. A page with no owner (its controller restarted under a new session id) gives the line to the most recently attached session that is not a lane, until it publishes and so owns the page |
| `Stop` | **blocks the end of the owner's turn** with unpublished events or a moved ledger, naming the command (a `systemMessage` when it only lags); with no owner, that most recent non-lane session gets the `systemMessage`, never a block; any other attached session, a lane's too, hears nothing |

A hook is silent when the board is current, and in any session not attached. It fails open: no
`python3`, no script, a busy lock (it never waits; it skips the write and warns once) or any error
is a silent exit 0. Signals: S1
unpublished, S2 ledger drift, S3 no event for 90 min while phases run (4 h at night,
`set --silence 90m --night 22:30-08:00=4h`), S4 an overdue ETA, S5 a task with no event for 8 h,
S6 a branch that moved after its phase's last event, S7 the tool marked missing, **S11** (stale) a
top phase that nothing runs, blocks or parks, **S13** (stale) work in a phase's worktree — a
process there, or its branch moved within the hour — while the board shows it ready or parked.
`check` and `tick` add S8 an overlong step, S9 a block open over 12 h, S10 a block on a finished
ref, and **S12** a phase shown running whose worktree has no process and no change (HEAD, index,
reflog, ledgers, or a note) for the idle limit; the hooks never raise those.

| Signal | Severity | Hook | Fires when | Fix |
|---|---|---|---|---|
| S11 | stale | yes | a `--top` phase is ready or queued | `start` its next task, `block` it, or change `--top` |
| S12 | warn | no | running, but its worktree is idle past `--idle-limit` | `park` it, or `note` why |
| S13 | stale | yes, once per phase an hour | processes in its worktree, or its branch moved in the last hour, but it is ready or parked | `start` the task (or a `step`), or `unpark` |

A worktree that has another branch checked out than its phase's `--branch` was handed on: S12 and S13 say
nothing of it (a detached HEAD, as in a rebase, still counts as the phase's).

S12 and S13 read the phase's `worktree`: on Linux, `/proc` for this user's processes whose cwd is
inside it (bar the asking session's own ancestors and idle shells), and the mtimes of its git dir's
`HEAD`, `index` and `logs/HEAD` — no git process, so a hook affords them (a few ms). Elsewhere they
are skipped, and any error is no signal. Phases sharing one worktree count as running when one of
them is. The once-an-hour throttle is the hooks' only (`check` always reports): a parked tree the
controller is rebasing blocks one turn an hour, not every turn; when each S13 was last said lives in
the board's `sync.json`.

## Check-ins: `$B tick`

Every periodic check-in is **`$B tick`**: sync, the closures above, `check` and `render` in one. **No
output and exit 0** means nothing to do. Otherwise it prints one line: **exit 2** — it names the
`publish:` to make (answer it with the Artifact call), plus anything new; **exit 1** — a warning
alone (a stall, a block open over 12 h or on a finished ref, a step running past max(6 h, 3× its
phase's median step)). GitHub reads for `--until-*` and `--tracks` are cached an hour per item in the
board dir and fail soft: offline is no change and no noise.

## Reconciling

`$B sync && $B check` are tick's halves. `sync` reads
only the new lines of each phase's ledger (`Task N: complete`, `dispatched`, `DONE`, with or without
a time stamp) and asks `gh` about every open landing PR and every `pr:`/`ci:` target; a merged
landing PR lands its phase at `mergedAt`. It is idempotent, and lists every ledger line it could not
use with file and line. `$B status` prints a few lines; `$B graph [P7]` what waits on what. The page
keeps the latest 25 decisions; `$B log --type decide --tail N` reads the rest.

## Import: a board started late is still complete

```
$B import --plans <dir> --match 'isoline-*' [--roadmap FILE] [--discover ~/projects | --lanes lanes.toml] \
          [--status STATUS.md] [--times <1.x time log>] [--gh owner/repo,…] --dry-run
```

Run it with `--dry-run` first and show the owner the report; then the same command without it.
Sources: the roadmap table (phases, goals, order, needs), each plan's tasks (review and rulings files
as decisions; a plan split into `pNNa`/`pNNb` is skipped as superseded), SDD ledgers found under
`--discover` (only those whose plan matches `--match`; merged when a lane kept two), the 1.x time log
(ids mapped by their `Task N:` title; `Task 2a` is a part of plan Task 2 unless the plan has a 2a), a
1.x `STATUS.md` (land hints, notes, blockers, decisions, follow-ups; side-lane rows matched to the
log's side lanes) and `gh` PRs. A merged PR lands its phase only when no plan task but the last is
left open after it; otherwise it marks done the tasks it holds — by its title or summary (`Tasks 5–9`,
`Unit A`), its commits (a plan step's commit message), or the unit its ledger says it merged. Every event
carries the source it came from: a second run appends nothing, and a better source later wins over
an estimate (`≈` on the page) without rewriting anything. What cannot be inferred is listed in the
report and in the page's **Import gaps** card; `$B import --ack N` dismisses one. A 1.x board: import
it, then copy `STATUS.md` and the old time log to `<board dir>/archive/`.

## Event schema additions (all optional; old stores load unchanged)

`block.data`: `until` (text), `until_ref` (`pr:owner/repo#N` | `issue:owner/repo#N`). `unblock.data`:
`holder`, `what` (for the log line). `followup.add.data.tracks`: `owner/repo#N`. New types: `park`
(`until`, `why`) and `unpark` on a phase or task ref.
`board.set.data`: `top` (phase ids; `[]` clears), `top_why`, `idle_limit` (minutes).
`phase.add`/`phase.set.data.milestones`: `[[name, gate task id], …]`, merged by name (an empty gate
removes one).

## Rules

- Never edit the store by hand: a correction is an event (`undo`, `drop`, `unblock`).
- Never type a count, a state or a stamp; the fold derives them.
- Never create a second artifact, and never change its sharing.
- No secrets in notes — the page is private but meant to be read on a phone.
- 1.x boards (`STATUS.md` + `time_log.py`) keep working for one release from `legacy/`; see
  [legacy/README.md](legacy/README.md).
