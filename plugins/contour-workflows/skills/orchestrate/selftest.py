#!/usr/bin/env python3
"""Self-test for orchestrate.py: the guards, the rule block, wait-pid and stalls. Touches no real process."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import orchestrate as o  # noqa: E402

failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(("ok   " if condition else "FAIL ") + name + (f" — {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


def denied(out: str | None) -> bool:
    return bool(out) and json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


def run_guard(hook: str, tool_input: dict) -> str:
    stdin = sys.stdin
    sys.stdin = io.StringIO(json.dumps({"tool_input": tool_input}))
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            o.cmd_guard(argparse.Namespace(hook=hook))
    finally:
        sys.stdin = stdin
    return buf.getvalue().strip()


# --- pre-bash ---------------------------------------------------------------
env: dict[str, str] = {}
check("bash: until-loop over pgrep -f is denied", denied(o.guard_bash('until ! pgrep -f "cmake --build"; do sleep 60; done', env)))
check("bash: while-loop over pkill -0 -f is denied", denied(o.guard_bash("while pkill -0 -f ninja; do sleep 5; done", env)))
check("bash: combined flags -af are seen", denied(o.guard_bash("while pgrep -af ctest >/dev/null; do sleep 5; done", env)))
check("bash: a one-off pgrep -f is allowed", o.guard_bash("pgrep -f ctest", env) is None)
check("bash: a loop over pgrep -x is allowed", o.guard_bash("while pgrep -x ninja; do sleep 5; done", env) is None)
check("bash: a wait on a PID is allowed", o.guard_bash("while kill -0 $PID; do sleep 5; done", env) is None)
check("bash: rebase --exec is denied", denied(o.guard_bash("git rebase -i origin/master --exec 'ctest'", env)))
check("bash: rebase -x is denied", denied(o.guard_bash("git rebase -x 'make test' main", env)))
check("bash: a plain rebase is allowed", o.guard_bash("git rebase --autosquash origin/master", env) is None)
check(
    "bash: rebase --exec is allowed with the opt-out",
    o.guard_bash("git rebase --exec true main", {"CLAUDE_ORCHESTRATE_ALLOW_REBASE_EXEC": "1"}) is None,
)

# --- pre-agent --------------------------------------------------------------
block = o.rules_text(o.Budget("0-5", 8, 0, 8, 130))
base = {"run_in_background": True, "subagent_type": "implementer"}
check("agent: a background build brief without rules is denied", denied(o.guard_agent({**base, "prompt": "Run ctest and fix it."})))
check("agent: the rule block satisfies it", o.guard_agent({**base, "prompt": "Run ctest.\n\n" + block}) is None)
check(
    "agent: the two load-bearing rules in prose satisfy it",
    o.guard_agent({**base, "prompt": "Build it. Wait on builds by PID. Hand over at 130k."}) is None,
)
check("agent: a foreground agent is not checked", o.guard_agent({**base, "run_in_background": False, "prompt": "Run ctest."}) is None)
check("agent: a reviewer is not checked", o.guard_agent({**base, "subagent_type": "task-reviewer", "prompt": "Review the build."}) is None)
check("agent: a brief with no build or test is not checked", o.guard_agent({**base, "prompt": "Summarize the design doc."}) is None)
check("agent: the hook entry point denies too", denied(run_guard("pre-agent", {**base, "prompt": "cmake --build out"})))
check("agent: malformed input fails open", run_guard("pre-agent", {"run_in_background": True, "prompt": None}) == "")

# --- rules ------------------------------------------------------------------
check("rules: carry the marker", o.MARKER in block)
check("rules: carry the budget", "taskset -c 0-5" in block and "-j8" in block)
check("rules: name the wait-pid helper by absolute path", str(o.SCRIPT) in block and "wait-pid" in block)
check("rules: no pin without CPUs", "taskset" not in o.rules_text(o.Budget("", 4, 10, 8, 130)))

# --- wait-pid ---------------------------------------------------------------
with tempfile.TemporaryDirectory() as d:
    log = Path(d) / "build.log"
    log.write_text("compiling a\nFAILED: b\ncompiling c\nerror: d\n")
    states = iter([True, True, False])
    clock = iter([0.0, 1.0, 2.0, 3.0, 4.0])
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = o.cmd_wait_pid(
            argparse.Namespace(pid=4242, log=str(log), grep="FAILED|error", lines=10, interval=0, timeout=0),
            sleep=lambda _: None,
            alive=lambda _: next(states),
            now=lambda: next(clock),
        )
    out = buf.getvalue()
    check("wait-pid: returns 0 when the PID exits", rc == 0)
    check("wait-pid: prints only the matching log lines", "FAILED: b" in out and "error: d" in out and "compiling" not in out)

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = o.cmd_wait_pid(
            argparse.Namespace(pid=4242, log=None, grep=None, lines=10, interval=0, timeout=5),
            sleep=lambda _: None,
            alive=lambda _: True,
            now=iter([0.0, 1.0, 6.0, 7.0]).__next__,
        )
    check("wait-pid: times out with 2", rc == 2)
    check("wait-pid: the real probe sees this process", o.pid_alive(os.getpid()))

# --- stalls -----------------------------------------------------------------
with tempfile.TemporaryDirectory() as d:
    tree = Path(d) / "tree"
    (tree / ".git").mkdir(parents=True)
    head = tree / ".git" / "HEAD"
    head.write_text("ref: refs/heads/x\n")
    old = time.time() - 3600
    os.utime(head, (old, old))
    check("stalls: last change comes from the git state", abs(o.last_change(tree, []) - old) < 2)
    ledger = Path(d) / "progress.md"
    ledger.write_text("x")
    check("stalls: a watched file counts as activity", o.last_change(tree, [ledger]) > old + 3000)
    check("stalls: an empty tree has no processes", o.processes_under(tree) == 0)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = o.cmd_stalls(argparse.Namespace(tree=[str(tree)], idle_min=15, watch=[]))
    check("stalls: an hour-old tree with nothing running is IDLE", rc == 1 and buf.getvalue().startswith("IDLE"))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = o.cmd_stalls(argparse.Namespace(tree=[str(tree)], idle_min=15, watch=[str(ledger)]))
    check("stalls: a fresh ledger keeps it ok", rc == 0)
    check("stalls: this process's own cwd counts", o.processes_under(Path.cwd()) >= 1)

# --- gate
with tempfile.TemporaryDirectory() as d:
    tree = Path(d)
    ran: list[str] = []

    def fake(cmd: str, log: Path) -> int:
        ran.append(cmd)
        log.write_text("compiling\nsrc/a.cpp:3:1: error: nested conditional\n" if "build" in cmd else "ok\n")
        return 1 if "build" in cmd else 0

    args = argparse.Namespace(tree=d, out=str(tree / "gate.md"), base="HEAD", precheck=["fmt {files}", "lint-all"],
                              build=["do-build"], test=["do-test"], memory_gb=0)
    with contextlib.redirect_stdout(io.StringIO()):
        code = o.cmd_gate(args, execute=fake)
    summary = (tree / "gate.md").read_text()
    check("gate: a failed build fails the gate", code == 1)
    check("gate: summary names the failing stage", summary.startswith("GATE: FAIL at build"), summary.splitlines()[0])
    check("gate: summary carries the error line", "nested conditional" in summary)
    check("gate: {files} with no changed files skips that precheck", "fmt" not in " ".join(ran) and "lint-all" in ran, str(ran))
    check("gate: stages after a failure do not run", "do-test" not in ran, str(ran))

    args.build = ["ok"]
    with contextlib.redirect_stdout(io.StringIO()):
        code = o.cmd_gate(args, execute=lambda c, log: (log.write_text("fine\n"), 0)[1])
    check("gate: all stages green passes", code == 0 and (tree / "gate.md").read_text().startswith("GATE: PASS"))

check("expand_files quotes names", o.expand_files("fmt {files}", ["a b.cpp", "c.cpp"]) == "fmt 'a b.cpp' c.cpp")
check("expand_files without {files} keeps the command", o.expand_files("lint", []) == "lint")

# --- wait-quiet
loads = iter([20.0, 15.0, 5.0])
with contextlib.redirect_stdout(io.StringIO()):
    code = o.cmd_wait_quiet(argparse.Namespace(load=8.0, memory_gb=0, interval=1, timeout=0), sleep=lambda s: None,
                            load=lambda: next(loads, 5.0), mem=lambda: 64.0)
check("wait-quiet returns once the load drops", code == 0)
with contextlib.redirect_stdout(io.StringIO()):
    clock = iter(range(0, 10000, 100))
    code = o.cmd_wait_quiet(argparse.Namespace(load=8.0, memory_gb=0, interval=1, timeout=250), sleep=lambda s: None,
                            load=lambda: 30.0, mem=lambda: 64.0, now=lambda: next(clock))
check("wait-quiet times out on a busy machine", code == 2)

# --- CI polling guard
check("guard: fast gh polling loop denied",
      denied(o.guard_bash("while true; do gh run view 123; sleep 30; done", {})))
check("guard: gh polling loop without sleep denied",
      denied(o.guard_bash("until gh pr checks 63 | grep -q pass; do :; done", {})))
check("guard: slow gh polling loop allowed",
      o.guard_bash("while true; do gh run view 123; sleep 300; done", {}) is None)
check("guard: gh run watch allowed", o.guard_bash("gh run watch 123", {}) is None)
check("rules mention the gate helper", "gate --tree" in o.rules_text(o.Budget("", 4, 0, 8, 130)))

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
