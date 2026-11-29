#!/usr/bin/env python3
"""Quiet mode: cap how much of the machine the session's heavy work may use, and give it back.

Nice does not quiet a fan: a niced build on every core still runs every core at full clock. Fan
noise follows how many cores are busy, so quiet mode pins heavy work onto a few CPUs and lowers its
priority, and pauses what cannot be made quiet at all (fuzzers, which saturate whatever they get).

    quiet_mode.py on [--cpus N] [--jobs J] [--keep-fuzzers]   enter quiet mode, pin what runs
    quiet_mode.py sweep                                       pin heavy work started since
    quiet_mode.py status                                      what is pinned, paused, and escaping
    quiet_mode.py rule                                        the one line to brief every agent with
    quiet_mode.py off                                         restore affinity, resume fuzzers

Only processes the current user owns and the table below names as heavy are touched. A process
already pinned to no more CPUs than the quiet set (a benchmark on one core) is left alone. Every
pinned or paused process is recorded with its start time, so `off` never touches a recycled PID.
Linux only: it reads /proc and uses sched_setaffinity.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path


class Refused(Exception):
    """A command that cannot run in the current state; the message says why."""


# What counts as heavy work, by the process's command name (`comm`, at most 15 characters) or its
# command line. A row's action: `pin` moves it onto the quiet CPUs; `pause` stops it until `off`.
# A new tool is a new row.
HEAVY = [
    # (category, field, pattern, action)
    ("compile", "comm", r"^(cc1|cc1plus|cc1obj|clang|clang\+\+|clang-\d+|gcc|g\+\+|c\+\+|cc|rustc|"
                        r"cl\.exe|link\.exe|lld-link|ld|ld\.lld|ld\.gold|ld\.bfd|mold|lld|as|"
                        r"collect2|lto1|lto-wrapper|ld64\.lld)$", "pin"),
    ("build", "comm", r"^(ninja|make|gmake|cmake|ctest|msbuild|cargo|bazel|meson|scons|pace)$", "pin"),
    ("analysis", "comm", r"^(clang-tidy|clang-format|valgrind|memcheck-.*|callgrind-.*|cppcheck|"
                         r"iwyu|include-what-you-use)$", "pin"),
    ("emulation", "comm", r"^(qemu-.*|wine.*|wineserver|.*\.exe)$", "pin"),
    ("test", "comm", r"(_test|_tests|-test|-tests|_bench|_benchmark)$", "pin"),
    ("test", "comm", r"^(pytest|py\.test)$", "pin"),
    ("fuzz", "comm", r"(_fuzz|_fuzzer|-fuzz|-fuzzer)$|^(afl-fuzz|honggfuzz)$", "pause"),
    ("fuzz", "args", r"(^|\s)-(fork|jobs|workers|max_total_time|runs)=", "pause"),
]
_COMPILED = [(category, field, re.compile(pattern), action) for category, field, pattern, action in HEAVY]


@dataclasses.dataclass(frozen=True)
class Process:
    pid: int
    start: int  # clock ticks since boot (/proc/<pid>/stat field 22): with the pid, a unique identity
    uid: int
    comm: str
    args: str
    affinity: frozenset[int]
    stopped: bool


def classify(process: Process) -> tuple[str, str] | None:
    """The (category, action) of the first heavy row that names the process, or None."""
    for category, field, pattern, action in _COMPILED:
        if pattern.search(process.comm if field == "comm" else process.args):
            return category, action
    return None


class System:
    """The operating system as quiet mode sees it. Tests substitute a fake."""

    def cpus(self) -> list[int]:
        return sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else []

    def all_cpus(self) -> list[int]:
        online = Path("/sys/devices/system/cpu/online")
        if not online.exists():
            return self.cpus()
        cpus: list[int] = []
        for part in online.read_text().strip().split(","):
            low, _, high = part.partition("-")
            cpus += range(int(low), int(high or low) + 1)
        return cpus

    def processes(self) -> list[Process]:
        found = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                stat = (entry / "stat").read_text()
                comm = stat[stat.index("(") + 1:stat.rindex(")")]
                fields = stat[stat.rindex(")") + 2:].split()
                args = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
                found.append(Process(pid=int(entry.name), start=int(fields[19]), uid=entry.stat().st_uid,
                                     comm=comm, args=args,
                                     affinity=frozenset(os.sched_getaffinity(int(entry.name))),
                                     stopped=fields[0] in ("T", "t")))
            except (OSError, ValueError, IndexError):
                continue  # gone, or not ours to read
        return found

    def uid(self) -> int:
        return os.getuid()

    def threads(self, pid: int) -> list[int]:
        try:
            return [int(t.name) for t in Path(f"/proc/{pid}/task").iterdir()]
        except OSError:
            return []

    def pin(self, pid: int, cpus: frozenset[int]) -> None:
        for tid in self.threads(pid) or [pid]:
            try:
                os.sched_setaffinity(tid, cpus)
            except OSError:
                pass

    def lower_priority(self, pid: int) -> None:
        try:
            os.setpriority(os.PRIO_PROCESS, pid, 19)
        except OSError:
            pass
        try:
            subprocess.run(["ionice", "-c", "3", "-p", str(pid)], capture_output=True, check=False)
        except OSError:
            pass

    def signal(self, pid: int, number: int) -> None:
        try:
            os.kill(pid, number)
        except OSError:
            pass

    def now(self) -> str:
        return time.strftime("%Y-%m-%d %H:%M:%S")


def state_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "claude-quiet-mode.json"


def load(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def save(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2) + "\n")
    temporary.replace(path)


def compact(cpus: list[int]) -> str:
    """0,1,2,3,8 → 0-3,8 — the spelling taskset takes."""
    ranges: list[str] = []
    for cpu in sorted(cpus):
        if ranges and cpu == int(ranges[-1].split("-")[-1]) + 1:
            ranges[-1] = f"{ranges[-1].split('-')[0]}-{cpu}"
        else:
            ranges.append(str(cpu))
    return ",".join(ranges)


def rule(state: dict) -> str:
    cpus = compact(state["cpus"])
    jobs = state["jobs"]
    fuzz = "" if state["keep_fuzzers"] else " No fuzzing, no benchmarks, no timing baselines."
    return (f"Quiet mode is on: prefix every build, test and analysis command with "
            f"`taskset -c {cpus} nice -n 19 ionice -c 3`, use -j{jobs} and ctest -j{jobs}, "
            f"run one heavy build at a time.{fuzz} Hold until told \"quiet mode off\".")


def heavy_targets(system: System, quiet: frozenset[int], keep_fuzzers: bool):
    """(process, category, action) for each heavy process of ours that quiet mode should act on."""
    own = system.uid()
    for process in system.processes():
        if process.uid != own or process.pid == os.getpid():
            continue
        found = classify(process)
        if found is None:
            continue
        category, action = found
        if action == "pause" and keep_fuzzers:
            action = "pin"
        if action == "pin" and (process.affinity <= quiet or len(process.affinity) <= len(quiet)):
            continue  # already quiet, or deliberately pinned narrower (a benchmark on its own core)
        if action == "pause" and process.stopped:
            continue
        yield process, category, action


def apply(system: System, state: dict) -> tuple[int, int]:
    """Pin and pause what runs now; record it in the state. Returns (pinned, paused)."""
    quiet = frozenset(state["cpus"])
    pinned = paused = 0
    known = {(entry["pid"], entry["start"]) for entry in state["touched"]}
    for process, category, action in heavy_targets(system, quiet, state["keep_fuzzers"]):
        if action == "pin":
            system.pin(process.pid, quiet)
            system.lower_priority(process.pid)
            pinned += 1
        else:
            system.signal(process.pid, signal.SIGSTOP)
            paused += 1
        if (process.pid, process.start) not in known:
            state["touched"].append({"pid": process.pid, "start": process.start, "comm": process.comm,
                                     "category": category, "action": action,
                                     "affinity": sorted(process.affinity)})
    return pinned, paused


def command_on(system: System, path: Path, cpus: int | None, jobs: int | None, keep_fuzzers: bool) -> str:
    available = system.all_cpus()
    if not available:
        raise Refused("no CPUs visible: quiet mode needs Linux's /proc and sched_setaffinity")
    count = cpus if cpus is not None else max(2, len(available) // 4)
    if not 1 <= count < len(available):
        raise Refused(f"--cpus must be between 1 and {len(available) - 1}; this machine has {len(available)}")
    state = load(path) or {"since": system.now(), "touched": []}
    state.update(cpus=available[:count], jobs=jobs if jobs is not None else max(1, count // 2),
                 keep_fuzzers=keep_fuzzers)
    pinned, paused = apply(system, state)
    save(path, state)
    return (f"quiet mode on since {state['since']}: CPUs {compact(state['cpus'])} of {len(available)}, "
            f"-j{state['jobs']}; pinned {pinned}, paused {paused}\n{rule(state)}")


def command_sweep(system: System, path: Path) -> str:
    state = load(path)
    if state is None:
        raise Refused("quiet mode is off: nothing to sweep")
    pinned, paused = apply(system, state)
    save(path, state)
    return f"swept: pinned {pinned}, paused {paused}"


def command_status(system: System, path: Path) -> str:
    state = load(path)
    if state is None:
        return "quiet mode is off"
    quiet = frozenset(state["cpus"])
    alive = {(p.pid, p.start): p for p in system.processes()}
    live = [entry for entry in state["touched"] if (entry["pid"], entry["start"]) in alive]
    escaping = list(heavy_targets(system, quiet, state["keep_fuzzers"]))
    lines = [f"quiet mode on since {state['since']}: CPUs {compact(state['cpus'])}, -j{state['jobs']}",
             f"touched {len(state['touched'])}, still running {len(live)}"]
    lines += [f"  escaping: {p.pid} {p.comm} ({category}) on {compact(sorted(p.affinity))}"
              for p, category, _ in escaping]
    if escaping:
        lines.append("run `sweep` to pin them")
    return "\n".join(lines)


def command_off(system: System, path: Path) -> str:
    state = load(path)
    if state is None:
        return "quiet mode was already off"
    everything = frozenset(system.all_cpus())
    alive = {(p.pid, p.start) for p in system.processes()}
    restored = resumed = 0
    for entry in state["touched"]:
        if (entry["pid"], entry["start"]) not in alive:
            continue  # finished, or its PID now belongs to someone else
        if entry["action"] == "pause":
            system.signal(entry["pid"], signal.SIGCONT)
            resumed += 1
        else:
            system.pin(entry["pid"], frozenset(entry["affinity"]) or everything)
            restored += 1
    path.unlink(missing_ok=True)
    return (f"quiet mode off: restored the affinity of {restored}, resumed {resumed}; "
            f"priorities stay lowered (an unprivileged process cannot raise them back)")


def main(argv: list[str] | None = None, system: System | None = None, path: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    on = sub.add_parser("on", help="enter quiet mode and pin what runs now")
    on.add_argument("--cpus", type=int, help="CPUs heavy work may use (default: a quarter, at least 2)")
    on.add_argument("--jobs", type=int, help="parallel jobs to brief agents with (default: half the CPUs)")
    on.add_argument("--keep-fuzzers", action="store_true", help="pin fuzzers instead of pausing them")
    for name in ("sweep", "status", "rule", "off"):
        sub.add_parser(name)
    arguments = parser.parse_args(argv)
    system = system or System()
    path = path or state_path()
    try:
        if arguments.command == "on":
            print(command_on(system, path, arguments.cpus, arguments.jobs, arguments.keep_fuzzers))
        elif arguments.command == "sweep":
            print(command_sweep(system, path))
        elif arguments.command == "status":
            print(command_status(system, path))
        elif arguments.command == "rule":
            state = load(path)
            print(rule(state) if state else "quiet mode is off: work at the normal pace")
        else:
            print(command_off(system, path))
    except Refused as refusal:
        print(f"refused: {refusal}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
