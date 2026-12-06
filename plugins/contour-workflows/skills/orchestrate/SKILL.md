---
name: orchestrate
description: Use when one session runs several subagents or lanes at once on one machine — subagent-driven development, a multi-phase plan, parallel worktrees, "keep the pace up", "use all the resources", a long controller run — and before every background dispatch that builds or tests. Sets the lane cap, the gate tiers, what starts early, the rule block every brief carries (budget, wait by PID, hand over before the context runs out), stall checks and measurement discipline. Its hooks refuse a background build agent whose brief lacks the rules, and wait loops over `pgrep -f`.
argument-hint: "[rules [--cpus LIST --jobs N --nice N --memory-gb G] | stalls TREE... | wait-pid PID --log FILE]"
allowed-tools: Bash(python3:*), Bash(free:*), Bash(nproc:*), Bash(git:*), Read, SendMessage, TaskStop
---

# Orchestrate

A controller running many agents on one machine loses most of its time not to the code but to
**process overhead**: full gates re-run after every small fix, a machine so oversubscribed that every
lane crawls and tests time out under load, agents that exhaust their context and hand over mid-step,
waits on watchers that can never fire, and measurements two agents took differently. This skill is
the set of rules that removes that overhead, and the tooling that enforces the mechanical half.

It sits beside the work's own process (`superpowers:subagent-driven-development`, `/sprint-run`,
`/work-issue`) and changes none of their review discipline: every task is still reviewed, every
finding still fixed. It governs **how much runs at once, which checks run when, and how agents are
briefed and watched**.

`$ARGUMENTS` picks a helper; with none, apply the rules below to the run in progress.

## Context

- CPUs: !`nproc 2>/dev/null`
- Memory: !`free -g 2>/dev/null | sed -n 2p`

## The helper

`${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/orchestrate.py`:

| Command | Does |
|---|---|
| `rules [--cpus LIST] [--jobs N] [--nice N] [--memory-gb G] [--handover-k K]` | Prints the rule block every background dispatch carries, with this lane's budget filled in |
| `wait-pid PID [--log FILE] [--grep RX] [--timeout S]` | Waits for a process by PID, then prints the log's tail (or its matching lines) |
| `stalls TREE... [--idle-min M] [--watch FILE]` | Lists each worktree's running processes and when its git state (or a watched log/ledger) last changed; marks a tree `IDLE` when nothing runs and nothing changed for M minutes |
| `guard --hook pre-bash\|pre-agent` | The plugin's hooks (below) |

## 1. Lanes: few, and each at full speed

- **At most two code lanes at once on one machine** — the top-priority lane plus one other — unless
  the owner sets a different number. Park the rest (push their work, write a parked line in their
  ledger) until the top lane merges. Four lanes at a load of three times the core count made every
  lane slower, and the load caused timeouts, reruns and false alarms. *Using all the machine* means
  the top lane gets all of it, not that every lane gets a share.
- **The top lane may itself split into two task lanes** where the plan has independent tasks; they
  count as one lane against the cap.
- **Budget by the sum of jobs, not per lane.** Each heavy job (a clang-tidy translation unit, a
  sanitizer link) costs about a gigabyte; add the lanes' `-j` up before you dispatch. Top lane: no
  nice. Others: nice 10–19, idle I/O. Keep a memory floor; to wait for memory, pause the build
  **tool**, never its jobs.
- **When a lane merges, resume what it unblocked in the same turn.** A parked lane nobody restarts
  is a day lost.

### Lanes on a status board

With a `/status-board`, parking, resuming and the top lane are board events in the same turn you
decide them: `park`, `unpark` (or `start`), `set --top`. A milestone inside a phase is
`phase set --milestone`, and integration or gate work is a `start` (or a `step`) before the
dispatch. The board's S11–S13 signals catch the drift when one is missed.

## 2. Gates in tiers

| When | What runs |
|---|---|
| After each fix (in a fix round, or mid-task) | The touched tests, lint, format |
| Once, at the end of a task | The full sanitizer suite, coverage and its ratchet, the second compiler |
| Once per phase, before its PR | Thread sanitizer, cross-architecture and emulated runs, performance measurement |
| CI | The platform matrix |

Never the full matrix after every fix round. A tier that passed on the same code is not re-run. A
timeout under load is re-run alone before it is called a failure; a timeout is never raised.

## 3. Start the long work early

- **Fuzz campaigns and CI start as soon as the code is stable**, in parallel with review — not after
  the final review. A campaign that runs during review costs no wall time.
- **Rebase onto the base branch early and often**, not once at the end: one large late rebase is the
  conflict that blocks the merge.
- **While a gate builds, prepare the next step** (its brief, its review package).

## 4. The brief

Every background dispatch that builds or tests carries the rule block `rules` prints — paste it at
the end of the brief, with this lane's budget:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/orchestrate.py" rules --cpus 0-5,7-31 --jobs 20 --memory-gb 8
```

Beyond the block, a brief is **sized to fit one agent**: about 60k of reading. An agent starts with a
large fixed context and fills the rest within minutes; a brief that sends it through whole files or
logs ends in a mid-step handover. Name exact files and line ranges, the exact gate commands, and the
shape of the last message. Hand artifacts over as files, not pasted text.

**Split a task into agents by role** where it is large: one implements (code and targeted tests,
pushed), one finishes the gates and squashes, one runs each fix round. Each starts from the ledger's
last lines, never from re-reading reports.

## 5. Watching agents

- **Stop the predecessor when you dispatch its successor** (`TaskStop`); a stopped-in-name agent keeps
  waking on its own background work.
- **At each check-in, run `stalls`** over the live worktrees, watching their ledgers. A tree marked
  `IDLE` whose agent claims to be waiting is waiting on something dead: nudge it once, and take over
  if it does not answer within one check-in.
- **An agent past its handover budget is told to hand over now**, with the three steps in the rule
  block — not left to finish.
- **Wait on processes by PID.** A loop over `pgrep -f PATTERN` matches the shell running it; the hook
  refuses it.

## 6. Measurements

Two agents measuring the same change must get the same number. A performance claim names: the exact
build configuration (preset and flags), the binary, the guests or inputs, the tool and its options,
and the pinned core — and both sides (base and head) are built **identically** and measured the same
way. Put that recipe in one script in the project and report its table; a number without its recipe
is not evidence. Measurements run on a core kept free of builds.

## 7. Rulings

The controller decides what a plan leaves open and records it in the ledger as
`Ruling: <what> — <why> — <cost if wrong>`. When an agent deviates from a ruling, record that too,
with its reason, and re-review it — never let it pass silently.

## The hooks

The plugin's `hooks.json` runs `orchestrate.py guard` before two tools. Both fail open.

- **Before `Bash`:** refuses a `until`/`while` loop over `pgrep -f`/`pkill -f` (it matches itself),
  and `git rebase --exec` (commands there inherit `GIT_DIR`; a test once rewrote the shared
  repository's config). Set `CLAUDE_ORCHESTRATE_ALLOW_REBASE_EXEC=1` when the exec runs no git.
- **Before `Agent`:** refuses a **background** dispatch to a non-read-only agent whose brief mentions
  building or testing but carries neither the rule block's marker nor its two load-bearing rules
  (wait by PID, hand over). The refusal says how to add the block. Reviewers and researchers are
  never checked.

## Project specifics

The numbers here (two lanes, 130k, 8 GB) are defaults. A project or the owner's memory may set its
own — which CPUs builds avoid, the memory floor, the night budget, which lane is top — and those win.
Keep them in memory or the project's agent instructions, and pass them to `rules`.
