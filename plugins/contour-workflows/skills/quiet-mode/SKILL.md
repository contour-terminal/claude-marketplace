---
name: quiet-mode
description: Use when the owner wants the machine quiet or lighter while work keeps going — "enable quiet mode", "quiet mode", "keep the fan down", "my wife is sleeping", "I'm gaming", "slow down the builds", "don't hog the CPU", "night mode" — and when they lift it — "quiet mode off", "full pace again", "the machine is yours". Pins the session's heavy work (compilers, linkers, build tools, test runners, emulators) onto a few CPUs at the lowest priority, pauses fuzzers, briefs every running agent with one rule line, and keeps new work inside the budget until lifted; then restores each process's affinity and resumes what it paused. Works in any project.
argument-hint: "[on [--cpus N] [--jobs J] [--keep-fuzzers] | off | status | sweep]"
allowed-tools: Bash(python3:*), Bash(date:*), Bash(nproc:*), Bash(lscpu:*), SendMessage, Read
---

# Quiet mode

The owner shares the machine the session builds on, and sometimes needs it quiet: someone is asleep
next to it, a game is running, a call is on. The work keeps going, at a pace the owner does not hear
or feel.

**Nice does not quiet a fan.** A build at nice 19 on every core still runs every core at full clock;
priority only decides who waits when there is contention. Fan noise follows *how many cores are
busy*, so quiet mode does three things:

- **Pins** heavy work onto a few CPUs (`sched_setaffinity`, every thread), so the rest stay idle.
- **Lowers its priority** to nice 19 and idle I/O, so whatever the owner runs wins every contest.
- **Pauses** what cannot be made quiet: fuzzers saturate every CPU they are given, and a pinned
  fuzzer is still a fan at full speed on those cores. They resume where they stopped.

It is a mode, not a one-off: everything the session starts while it is on stays inside the budget,
until the owner lifts it.

`$ARGUMENTS` picks the action; with none, `on` when quiet mode is off and `status` when it is on.

## Context

- Quiet mode now: !`python3 "${CLAUDE_PLUGIN_ROOT}/skills/quiet-mode/quiet_mode.py" status 2>&1 | head -3`
- CPUs: !`nproc`

## The script

`${CLAUDE_PLUGIN_ROOT}/skills/quiet-mode/quiet_mode.py` does the machine side. Linux only (it reads `/proc`); on another OS
say so and fall back to briefing agents with the rule line by hand.

| Command | Does |
|---|---|
| `on [--cpus N] [--jobs J] [--keep-fuzzers]` | Enters quiet mode, or changes the budget while on. Pins and lowers every heavy process of this user that runs now, pauses fuzzers, records each one, prints the rule line |
| `sweep` | Pins heavy work started since the last sweep: anything an agent launched without the prefix |
| `status` | Since when, the budget, and every heavy process still **escaping** the budget |
| `rule` | Prints the one line every agent is briefed with |
| `off` | Restores each recorded process's own affinity, resumes every paused one, ends the mode |

What it touches and what it never does:

- **Only this user's processes that its table names as heavy** — compilers and linkers, build tools,
  `ctest` and `*_test` binaries, qemu and wine, valgrind and clang-tidy, fuzzers. A browser, a game,
  the desktop, an editor: never. A new tool is a new row in `HEAVY`.
- **A process already pinned to no more CPUs than the budget** — a benchmark on its own core — is
  left where it is: it makes no noise, and moving it would spoil its measurement.
- **It kills nothing.** Pausing is `SIGSTOP`, resumed by `SIGCONT` at `off`.
- Each touched process is recorded with its start time, so `off` never restores or resumes a
  process that merely inherited a recycled PID.
- **Priorities stay lowered after `off`.** An unprivileged process cannot raise a priority back;
  the processes still running at `off` finish niced, and new ones start at normal priority.

The default budget is a quarter of the CPUs (at least two), with `-j` half of that. Take the
owner's numbers when they give them ("at most 8 cores", "-j4"); otherwise the default.

The state lives in `$XDG_STATE_HOME/claude-quiet-mode.json` (`~/.local/state/` by default): per
user, per machine, outside every repository. Every session on the machine sees the same mode.

## Mode `on`

### Step 1 — Enter it

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/skills/quiet-mode/quiet_mode.py" on --cpus 8 --jobs 4
```

It prints how many processes it pinned and paused, and the rule line.

### Step 2 — Brief every agent

**The pin covers what runs now; the brief covers what agents start next.** Send every running
subagent and teammate the rule line, word for word, with `SendMessage`. It takes effect at the
agent's next tool call. A build an agent starts without the prefix is caught by the next `sweep`,
but until then it is loud.

Put the same line in **every dispatch** while quiet mode is on: a new agent has never heard it.

### Step 3 — Defer what does not fit

What cannot run quietly waits; record what was deferred so `off` can resume it:

- fuzz campaigns and fuzz smokes (unless the owner said `--keep-fuzzers`);
- benchmarks and timing baselines that need many cores. A single pinned core is quiet and may
  still run, and its measurement is the more trustworthy for the idle machine around it;
- anything else that wants every core: a full-matrix rebuild, a parallel mutation sweep.

Lean on remote CI for breadth meanwhile.

### Step 4 — Keep it in force

At every check-in while it is on — each stall check, each loop tick, each dispatch:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/skills/quiet-mode/quiet_mode.py" status
```

If anything is **escaping**, run `sweep`, and re-brief the agent whose process it was: it ignored
the rule once and will again.

## Mode `off`

When the owner lifts it:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/skills/quiet-mode/quiet_mode.py" off
```

Then message every running agent: **"Quiet mode is off: back to the normal pace."** Resume what
Step 3 deferred, in the order it was deferred. Dispatches go back to the project's normal build
flags.

## Rules

- **The owner turns it on and off.** Never enter or lift quiet mode on a guess about the time of
  day or a remembered habit. A standing instruction that names a trigger ("at 22:00", "when I say
  so") is the owner's word; follow exactly that trigger.
- **Quiet means quiet, not stopped.** The work continues inside the budget. Stopping work is a
  different request; do not turn one into the other.
- **One heavy build at a time** while on: two pinned builds share the same few CPUs and both crawl.
- **Report the budget once**, when it starts and when it ends, in one line each. The owner asked for
  less noise, not for status messages about it.
