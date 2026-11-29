#!/usr/bin/env python3
"""Self-test for quiet_mode.py, against a fake System: no process of the machine is touched."""
from __future__ import annotations

import contextlib
import io
import signal
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import quiet_mode as qm  # noqa: E402

ALL = frozenset(range(32))
ME = 1000
failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(("ok   " if condition else "FAIL ") + name + (f" — {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


class FakeSystem(qm.System):
    def __init__(self, processes: list[qm.Process]):
        self.table = {p.pid: p for p in processes}
        self.pins: dict[int, frozenset[int]] = {}
        self.niced: set[int] = set()
        self.signals: list[tuple[int, int]] = []

    def all_cpus(self):
        return sorted(ALL)

    def processes(self):
        return list(self.table.values())

    def uid(self):
        return ME

    def pin(self, pid, cpus):
        self.pins[pid] = cpus
        p = self.table[pid]
        self.table[pid] = qm.Process(p.pid, p.start, p.uid, p.comm, p.args, frozenset(cpus), p.stopped)

    def lower_priority(self, pid):
        self.niced.add(pid)

    def signal(self, pid, number):
        self.signals.append((pid, number))
        p = self.table[pid]
        self.table[pid] = qm.Process(p.pid, p.start, p.uid, p.comm, p.args, p.affinity,
                                     number == signal.SIGSTOP)

    def now(self):
        return "2026-11-29 22:00:00"


def proc(pid, comm, args="", uid=ME, affinity=ALL, start=None, stopped=False):
    return qm.Process(pid, start if start is not None else pid * 10, uid, comm, args or comm,
                      frozenset(affinity), stopped)


def run(system, path, *argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = qm.main(list(argv), system=system, path=path)
    return code, out.getvalue()


# The heavy table names the work it should, and nothing an owner is using.
cases = {
    "cc1plus": ("compile", "pin"), "clang++": ("compile", "pin"), "ld.lld": ("compile", "pin"),
    "ninja": ("build", "pin"), "ctest": ("build", "pin"), "isoline_test": ("test", "pin"),
    "qemu-aarch64": ("emulation", "pin"), "wineserver": ("emulation", "pin"),
    "valgrind": ("analysis", "pin"), "module_fuzzer": ("fuzz", "pause"),
    "firefox": None, "Overwatch": None, "kwin_wayland": None, "python3": None, "bash": None,
}
for comm, expected in cases.items():
    got = qm.classify(proc(1, comm))
    check(f"classify {comm}", got == expected, f"got {got}")
check("classify libFuzzer by its flags",
      qm.classify(proc(1, "differential", "./differential -fork=8 corpus")) == ("fuzz", "pause"))

with tempfile.TemporaryDirectory() as directory:
    path = Path(directory) / "state.json"
    system = FakeSystem([
        proc(10, "cc1plus"), proc(11, "ninja"), proc(12, "isoline_test"),
        proc(13, "module_fuzzer"),
        proc(14, "cc1plus", uid=0),                       # not ours
        proc(15, "firefox"),                              # not heavy
        proc(16, "bench_test", affinity={12}),            # a benchmark pinned to its own core, outside the set
        proc(17, "ctest", affinity={0, 1}),               # already inside the quiet set
    ])
    code, out = run(system, path, "on", "--cpus", "8")
    quiet = frozenset(range(8))
    check("on succeeds", code == 0, out)
    check("on pins compiles, builds and tests onto the quiet CPUs",
          all(system.pins.get(pid) == quiet for pid in (10, 11, 12)), str(system.pins))
    check("on lowers their priority", {10, 11, 12} <= system.niced)
    check("on pauses a fuzzer", (13, signal.SIGSTOP) in system.signals)
    check("on leaves another user's process alone", 14 not in system.pins and 14 not in system.niced)
    check("on leaves what is not heavy alone", 15 not in system.pins)
    check("on leaves a narrowly pinned benchmark on its core", 16 not in system.pins)
    check("on leaves a process already inside the set alone", 17 not in system.pins)
    check("on defaults -j to half the CPUs", "-j4" in out)
    check("on prints the rule for agents", "taskset -c 0-7 nice -n 19 ionice -c 3" in out, out)
    check("the rule forbids fuzzing", "No fuzzing" in qm.rule(qm.load(path)))

    # A build started after `on` escapes until a sweep pins it; a second sweep finds nothing.
    system.table[20] = proc(20, "cc1plus")
    code, out = run(system, path, "status")
    check("status names an escaping process", "escaping: 20 cc1plus" in out, out)
    code, out = run(system, path, "sweep")
    check("sweep pins new heavy work", system.pins.get(20) == quiet and "pinned 1" in out, out)
    code, out = run(system, path, "sweep")
    check("a second sweep is a no-op", "pinned 0, paused 0" in out, out)

    # Entering again keeps the original start time and record, and can change the budget.
    code, out = run(system, path, "on", "--cpus", "4", "--jobs", "2")
    check("on again keeps the original since", "since 2026-11-29 22:00:00" in out)
    check("on again narrows the set", system.pins.get(10) == frozenset(range(4)), str(system.pins.get(10)))

    # Off restores each live process's own affinity, resumes the fuzzer, and skips a recycled PID.
    system.table[11] = proc(11, "ninja", start=999)       # pid 11 finished and was reused
    system.table.pop(12)                                  # pid 12 finished
    system.signals.clear()
    code, out = run(system, path, "off")
    check("off restores the original affinity", system.pins.get(10) == ALL, str(system.pins.get(10)))
    check("off resumes a paused fuzzer", (13, signal.SIGCONT) in system.signals)
    check("off never touches a recycled PID", system.pins.get(11) == frozenset(range(4)))
    check("off removes the state", not path.exists())
    code, out = run(system, path, "off")
    check("off twice is harmless", code == 0 and "already off" in out)
    code, out = run(system, path, "sweep")
    check("sweep while off is refused", code == 2)
    code, out = run(system, path, "rule")
    check("rule while off says the normal pace", "normal pace" in out)

    # --keep-fuzzers pins a fuzzer instead of pausing it; a budget of every CPU is refused.
    system = FakeSystem([proc(30, "module_fuzzer")])
    code, out = run(system, path, "on", "--keep-fuzzers")
    check("--keep-fuzzers pins a fuzzer", system.pins.get(30) == frozenset(range(8)) and not system.signals)
    run(system, path, "off")
    code, out = run(system, path, "on", "--cpus", "32")
    check("a budget of every CPU is refused", code == 2 and "between 1 and 31" in out, out)

check("compact spells ranges", qm.compact([0, 1, 2, 3, 8, 10, 11]) == "0-3,8,10-11")

print(f"\n{len(failures)} failed" if failures else "\nall passed")
sys.exit(1 if failures else 0)
