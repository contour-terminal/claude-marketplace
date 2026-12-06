#!/usr/bin/env python3
"""Helpers for a session that runs several subagents or lanes on one machine.

Subcommands:
  rules     print the rule block every background dispatch carries
  wait-pid  wait for a process by PID (never by pattern), then show a log's tail
  stalls    report worktrees with nothing running and nothing changed lately
  guard     the plugin's PreToolUse hooks (pre-bash, pre-agent); always fails open

Linux for `stalls` (it reads /proc); the rest is portable.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

SCRIPT = Path(__file__).resolve()

# The marker a dispatch must carry; `rules` prints it as the block's first line.
MARKER = "Orchestration rules"

# ---------------------------------------------------------------------------
# rules


@dataclass(frozen=True)
class Budget:
    cpus: str
    jobs: int
    nice: int
    memory_gb: int
    handover_k: int


def rules_text(budget: Budget) -> str:
    pin = f"taskset -c {budget.cpus} " if budget.cpus else ""
    nice = f"nice -n {budget.nice} " if budget.nice else ""
    return "\n".join(
        [
            f"**{MARKER}** (from /orchestrate — binding for this dispatch):",
            f"- **Budget:** prefix every build and test with `{pin}{nice}`; -j{budget.jobs} for builds and test runners. "
            f"Wait while available memory is under {budget.memory_gb} GB; to wait, pause the build TOOL "
            "(SIGSTOP ninja/make), never its compiler jobs — stopped jobs keep their memory.",
            "- **Context:** read code with grep and line ranges; read logs with grep/tail; never `cat` a log or a whole large file.",
            f"- **Waiting:** wait on builds and tests **by PID** — `python3 {SCRIPT} wait-pid PID --log FILE` — "
            "never with `pgrep -f`/`pkill -f` patterns: they match the waiting shell itself and never fire.",
            "- **Kill only by recorded PID**, never by name or pattern.",
            "- **Gates in tiers:** after each fix → the touched tests + lint + format; the full suite once, at the end of the task; "
            "never re-run a tier that already passed on the same code.",
            "- **Timeouts under load:** re-run a timed-out test alone before calling it a failure; never raise a timeout.",
            f"- **Hand over at ~{budget.handover_k}k context:** commit (WIP is fine), push, write one handover line "
            "(done / left / gates / head), then stop.",
            "- **Before you stop, for any reason:** nothing of yours still running, work committed and pushed, the handover line written.",
            "- **Don't dispatch subagents.**",
        ]
    )


def cmd_rules(args: argparse.Namespace) -> int:
    print(rules_text(Budget(args.cpus, args.jobs, args.nice, args.memory_gb, args.handover_k)))
    return 0


# ---------------------------------------------------------------------------
# wait-pid


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def log_tail(path: Path, lines: int, grep: str | None) -> list[str]:
    try:
        text = path.read_text(errors="replace").splitlines()
    except OSError as e:
        return [f"(cannot read {path}: {e})"]
    if grep:
        rx = re.compile(grep)
        text = [line for line in text if rx.search(line)]
    return text[-lines:]


def cmd_wait_pid(args: argparse.Namespace, sleep=time.sleep, alive=pid_alive, now=time.monotonic) -> int:
    start = now()
    while alive(args.pid):
        if args.timeout and now() - start >= args.timeout:
            print(f"wait-pid: {args.pid} still running after {args.timeout} s")
            return 2
        sleep(args.interval)
    print(f"wait-pid: {args.pid} exited after {int(now() - start)} s")
    if args.log:
        for line in log_tail(Path(args.log), args.lines, args.grep):
            print(line)
    return 0


# ---------------------------------------------------------------------------
# stalls


@dataclass(frozen=True)
class TreeState:
    tree: Path
    processes: int
    last_change: float  # epoch seconds


def processes_under(tree: Path, proc: Path = Path("/proc")) -> int:
    count = 0
    uid = os.getuid()
    tree_s = str(tree.resolve())
    for entry in proc.iterdir() if proc.is_dir() else []:
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
            cwd = os.readlink(entry / "cwd")
        except OSError:
            continue
        if cwd == tree_s or cwd.startswith(tree_s + os.sep):
            count += 1
    return count


def last_change(tree: Path, extra: list[Path]) -> float:
    """Newest mtime among the tree's git state (commits, index) and the given files."""
    candidates: list[Path] = list(extra)
    git = tree / ".git"
    if git.is_file():  # a linked worktree: .git names the real git dir
        try:
            gitdir = Path(git.read_text().split(":", 1)[1].strip())
            candidates += [gitdir / "index", gitdir / "HEAD", gitdir / "logs" / "HEAD"]
        except (OSError, IndexError):
            pass
    elif git.is_dir():
        candidates += [git / "index", git / "HEAD", git / "logs" / "HEAD"]
    newest = 0.0
    for path in candidates:
        try:
            newest = max(newest, path.stat().st_mtime)
        except OSError:
            continue
    return newest


def cmd_stalls(args: argparse.Namespace) -> int:
    idle = 0
    wall = time.time()
    extra = [Path(p) for p in args.watch]
    for tree in (Path(t) for t in args.tree):
        state = TreeState(tree, processes_under(tree), last_change(tree, extra))
        minutes = int((wall - state.last_change) / 60) if state.last_change else -1
        stalled = state.processes == 0 and (minutes < 0 or minutes >= args.idle_min)
        idle += stalled
        mark = "IDLE " if stalled else "ok   "
        age = f"{minutes} min" if minutes >= 0 else "never"
        print(f"{mark}{tree}  processes={state.processes}  last change {age} ago")
    return 1 if idle else 0


# ---------------------------------------------------------------------------
# guard — PreToolUse hooks. Fail open: any trouble allows.

WAIT_LOOP = re.compile(r"\b(until|while)\b")
PATTERN_PGREP = re.compile(r"\b(pgrep|pkill)\b[^|;&]*\s-[a-zA-Z]*f")
REBASE_EXEC = re.compile(r"\bgit\b[^|;&]*\brebase\b[^|;&]*(\s--exec\b|\s-x\s)")
BUILDISH = re.compile(r"\b(cmake|ctest|ninja|make|cargo|meson|bazel|gradle|npm test|pytest|build|gates?)\b", re.I)
READ_ONLY_AGENTS = {
    "task-reviewer",
    "code-reviewer",
    "design-reviewer",
    "researcher",
    "Explore",
    "Plan",
    "web-fetch",
    "claude-code-guide",
    "statusline-setup",
}


def deny(reason: str) -> str:
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
    )


def guard_bash(command: str, env: dict[str, str]) -> str | None:
    if WAIT_LOOP.search(command) and PATTERN_PGREP.search(command):
        return deny(
            "A wait loop over `pgrep -f`/`pkill -f` matches the waiting shell's own command line, so it never ends "
            "(or ends on the wrong process). Record the PID when you start the job (`$!`) and wait on it: "
            f"`python3 {SCRIPT} wait-pid PID --log FILE`."
        )
    if REBASE_EXEC.search(command) and env.get("CLAUDE_ORCHESTRATE_ALLOW_REBASE_EXEC") != "1":
        return deny(
            "Commands under `git rebase --exec` inherit GIT_DIR/GIT_WORK_TREE; a test that runs git there once rewrote "
            "the shared repository's config. Rebase first, then run the tests on the result. "
            "(Set CLAUDE_ORCHESTRATE_ALLOW_REBASE_EXEC=1 if the exec runs no git.)"
        )
    return None


def guard_agent(tool_input: dict) -> str | None:
    if not tool_input.get("run_in_background"):
        return None
    if tool_input.get("subagent_type") in READ_ONLY_AGENTS:
        return None
    prompt = str(tool_input.get("prompt", ""))
    if not BUILDISH.search(prompt):
        return None
    if MARKER in prompt or ("by PID" in prompt and "hand over" in prompt.lower()):
        return None
    return deny(
        "This background agent will build or test, but its brief lacks the orchestration rules (wait by PID, "
        "hand over before the context runs out, budget, tiered gates). Append the block "
        f"`python3 {SCRIPT} rules [--cpus LIST --jobs N --nice N --memory-gb G]` prints, then dispatch again. "
        "See /orchestrate."
    )


def cmd_guard(args: argparse.Namespace) -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        tool_input = payload.get("tool_input") or {}
        if args.hook == "pre-bash":
            out = guard_bash(str(tool_input.get("command", "")), dict(os.environ))
        else:
            out = guard_agent(tool_input)
        if out:
            print(out)
    except Exception:  # fail open: a hook bug must never wedge a tool
        pass
    return 0


# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="orchestrate.py", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("rules", help="print the rule block for a dispatch")
    r.add_argument("--cpus", default="", help="taskset CPU list, e.g. 0-5,7-31 (empty: no pinning)")
    r.add_argument("--jobs", type=int, default=max(2, (os.cpu_count() or 4) // 2))
    r.add_argument("--nice", type=int, default=0)
    r.add_argument("--memory-gb", type=int, default=8)
    r.add_argument("--handover-k", type=int, default=130)

    w = sub.add_parser("wait-pid", help="wait for a PID, then print a log's tail")
    w.add_argument("pid", type=int)
    w.add_argument("--log")
    w.add_argument("--grep", help="only log lines matching this regex")
    w.add_argument("--lines", type=int, default=20)
    w.add_argument("--interval", type=float, default=10.0)
    w.add_argument("--timeout", type=float, default=0.0, help="seconds; 0 waits forever")

    s = sub.add_parser("stalls", help="report idle worktrees")
    s.add_argument("tree", nargs="+")
    s.add_argument("--idle-min", type=int, default=15)
    s.add_argument("--watch", action="append", default=[], help="extra files whose mtime counts as activity (logs, ledgers)")

    g = sub.add_parser("guard", help="PreToolUse hook")
    g.add_argument("--hook", choices=["pre-bash", "pre-agent"], required=True)

    args = p.parse_args(argv)
    return {"rules": cmd_rules, "wait-pid": cmd_wait_pid, "stalls": cmd_stalls, "guard": cmd_guard}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
