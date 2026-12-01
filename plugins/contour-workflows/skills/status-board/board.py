#!/usr/bin/env python3
"""status-board 2.0: one event-sourced store per board, one page, one link.

Every state change of a run is one short command; the board is a fold over the events, and the
page is rendered from that fold. Nothing on the page is typed: counts, states, blockers, times and
the dependency graph are all derived.

    board.py [-C REPO] [--board NAME|DIR] [--at TIME | --commit REV] [--quiet] COMMAND ...

The store lives in $(git rev-parse --git-common-dir)/status-board/<board>/, shared by every
worktree of the repository and never committed. See SKILL.md for the command table.

Python 3.9+, standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

sys.dont_write_bytecode = True  # importing page.py must not leave a __pycache__ in the plugin
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

SCHEMA = 2
STAMP_FORMAT = "%Y-%m-%d %H:%M:%S"
STORE_DIR = "status-board"
EVENTS = "events.jsonl"
LOCK = "events.lock"
PUBLISH = "publish.json"
SYNC = "sync.json"
BOARDS = "boards.json"
DEFAULT_PAGE = "board.html"
NOTE_LIMIT = 600
LINE_LIMIT = 4000
ATTACH_HOURS = 24
UNAVAILABLE_MINUTES = 60
LONG_TASK_HOURS = 8
ACTIVE_HOURS = 24
DEFAULT_SILENCE_MINUTES = 90
NEW_ARTIFACT = '(new artifact; icon "checklist")'

PHASE_ID = r"[A-Z]+\d*[a-z]?"
TASK_ID = r"[\w-]+"
PHASE_REF = re.compile(rf"^{PHASE_ID}$")
TASK_REF = re.compile(rf"^({PHASE_ID})\.({TASK_ID})$")
STAMP = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
ARTIFACT_URL = re.compile(r"https://claude\.ai/(?:code/)?artifact/[\w-]+")

# Where a time came from, best first. A better source replaces a worse one in the fold; two of
# the same rank keep the first. The page marks the last two with "≈" (design §11.5).
PROV_RANK = {"logged": 1, "ledger": 2, "gh": 2, "git": 3, "estimate": 5, "inferred": 6}
ESTIMATED = frozenset({"estimate", "inferred"})
WRITERS = ("controller", "lane", "sync:ledger", "sync:gh", "migrate", "hook")

# Step kinds colour the timeline. A fix round opens a step of kind "fix".
STEP_KINDS = ("implement", "review", "fix", "gate", "ci", "merge")

# Phase states in evaluation order, with how the page groups them (design §3.4, §9).
PHASE_STATES = ("landed", "dropped", "running", "blocked", "ready", "waiting", "queued")
TASK_STATES = ("done", "dropped", "blocked", "running", "ready", "queued")


class Refused(Exception):
    """An event the store cannot take as given. Nothing is written; exit status 1."""


class UsageError(Exception):
    """A malformed command line; exit status 2."""


# =================================================================================================
# Time
# =================================================================================================

Clock = Callable[[], datetime.datetime]


def system_clock() -> datetime.datetime:
    return datetime.datetime.now().replace(microsecond=0)


def stamp(text: object) -> datetime.datetime | None:
    """A full local YYYY-MM-DD HH:MM:SS, or None for anything else."""
    if not isinstance(text, str) or not STAMP.match(text):
        return None
    try:
        return datetime.datetime.strptime(text, STAMP_FORMAT)
    except ValueError:
        return None


def when(moment: datetime.datetime | None) -> str:
    return moment.strftime(STAMP_FORMAT) if moment else ""


def from_utc_iso(text: str | None) -> datetime.datetime | None:
    """GitHub's 2026-12-01T09:49:07Z as a naive local time."""
    if not text or text.startswith("0001-"):
        return None
    try:
        moment = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is not None:
        moment = moment.astimezone().replace(tzinfo=None)
    return moment.replace(microsecond=0)


def duration(seconds: float | None) -> str:
    """'4 h 05 m', '37 m', '2 d 3 h'; an em dash for nothing."""
    if seconds is None:
        return "—"
    seconds = max(0, int(seconds))
    if seconds >= 86400 * 2:
        return f"{seconds // 86400} d {seconds % 86400 // 3600} h"
    if seconds >= 3600:
        return f"{seconds // 3600} h {seconds % 3600 // 60:02d} m"
    return f"{seconds // 60} m"


def short_hours(seconds: float | None) -> str:
    """A compact total for a narrow column: '111 h', '6.7 h', '37 m'."""
    if seconds is None:
        return "—"
    hours = seconds / 3600
    if hours >= 10:
        return f"{hours:.0f} h"
    if hours >= 1:
        return f"{hours:.1f} h"
    return f"{int(seconds // 60)} m"


def parse_minutes(text: str) -> int:
    """'90m', '4h', '90' → minutes."""
    m = re.fullmatch(r"(\d+)\s*([mh]?)", text.strip())
    if not m:
        raise UsageError(f"'{text}' is not a duration like 90m or 4h")
    return int(m.group(1)) * (60 if m.group(2) == "h" else 1)


def parse_night(text: str) -> dict:
    """'22:30-08:00=4h' → {from, to, minutes}."""
    m = re.fullmatch(r"(\d\d:\d\d)-(\d\d:\d\d)=(\S+)", text.strip())
    if not m:
        raise UsageError(f"'{text}' is not a night window like 22:30-08:00=4h")
    return {"from": m.group(1), "to": m.group(2), "minutes": parse_minutes(m.group(3))}


def in_window(moment: datetime.datetime, start: str, end: str) -> bool:
    clock = moment.strftime("%H:%M")
    return start <= clock < end if start <= end else (clock >= start or clock < end)


# =================================================================================================
# Where the store lives
# =================================================================================================


def git(*args: str, cwd: Path | str | None = None) -> str | None:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def common_dir(repo: Path) -> Path | None:
    out = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=repo)
    return Path(out) if out else None


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data) -> None:
    """Atomically: tmp + rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def resolve_board(board: str | None, repo: Path, env: dict) -> Path:
    """--board NAME|DIR, else $STATUS_BOARD, else the common dir's default board (design §2)."""
    if board and ("/" in board or os.sep in board or Path(board).is_dir()):
        return Path(board).expanduser().resolve()
    if not board and env.get("STATUS_BOARD"):
        return Path(env["STATUS_BOARD"]).expanduser().resolve()
    base = common_dir(repo)
    if base is None:
        raise Refused(f"{repo} is not inside a git repository; pass -C REPO or --board DIR")
    root = base / STORE_DIR
    name = board or read_json(root / BOARDS, {}).get("default")
    if not name:
        raise Refused(f"no board in {root}; run: board.py init NAME --title TITLE")
    return root / name


def state_dir(env: dict) -> Path:
    if env.get("STATUS_BOARD_STATE"):
        return Path(env["STATUS_BOARD_STATE"])
    base = env.get("XDG_STATE_HOME") or str(Path(env.get("HOME", str(Path.home()))) / ".local" / "state")
    return Path(base) / STORE_DIR


# =================================================================================================
# The log: append under a lock, read without one
# =================================================================================================


@contextlib.contextmanager
def locked(board_dir: Path):
    board_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(board_dir / LOCK, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        if os.name == "nt":  # pragma: no cover - exercised on Windows only
            import msvcrt
            import time
            for _ in range(600):
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
            else:
                raise Refused("the board is locked by another writer")
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        if os.name == "nt":  # pragma: no cover
            import msvcrt
            with contextlib.suppress(OSError):
                os.lseek(fd, 0, 0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        os.close(fd)


@dataclasses.dataclass
class Log:
    events: list[dict]
    hash: str
    problems: list[str]

    @property
    def seq(self) -> int:
        return self.events[-1]["seq"] if self.events else 0


def read_log(board_dir: Path) -> Log:
    """Every complete line; a last line without its newline is in flight and ignored."""
    try:
        raw = (board_dir / EVENTS).read_bytes()
    except FileNotFoundError:
        raw = b""
    complete = raw[: raw.rfind(b"\n") + 1]
    events, problems = [], []
    for number, line in enumerate(complete.splitlines(), 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
            if not isinstance(event, dict) or not isinstance(event.get("seq"), int):
                raise ValueError("not an event")
            events.append(event)
        except ValueError as exc:
            problems.append(f"{EVENTS}:{number}: {exc}")
    return Log(events, hashlib.sha256(complete).hexdigest()[:16], problems)


def append(board_dir: Path, log: Log, events: list[dict]) -> list[dict]:
    """Numbers and writes events after log (which must have been read under the lock)."""
    newer = [e.get("schema", 0) for e in log.events if e.get("schema", 0) > SCHEMA]
    if newer:
        raise Refused(f"this store was written by schema {max(newer)}; this board.py writes schema "
                      f"{SCHEMA} — use the newer plugin version")
    seq = log.seq
    lines = []
    for event in events:
        seq += 1
        event["seq"] = seq
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        if len(line.encode()) > LINE_LIMIT:
            raise Refused(f"event too long ({len(line)} bytes); shorten its text")
        lines.append(line + "\n")
    if not lines:
        return []
    fd = os.open(board_dir / EVENTS, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, "".join(lines).encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    return events


def envelope(kind: str, ref: str | None, data: dict, now: datetime.datetime, *,
             at: datetime.datetime | None = None, by: str = "controller", prov: str | None = None,
             src: str | None = None, session: str | None = None) -> dict:
    event = {"seq": 0, "at": when(at or now), "logged": when(now), "by": by, "schema": SCHEMA,
             "type": kind, "ref": ref, "data": data, "src": src}
    if prov and prov != "logged":
        event["prov"] = prov
    if session:
        event["session"] = session
    return event


# =================================================================================================
# The model
# =================================================================================================


@dataclasses.dataclass
class Timed:
    at: datetime.datetime
    prov: str = "logged"

    @property
    def estimated(self) -> bool:
        return self.prov in ESTIMATED


def better(current: Timed | None, candidate: Timed) -> bool:
    return current is None or PROV_RANK.get(candidate.prov, 9) < PROV_RANK.get(current.prov, 9)


@dataclasses.dataclass
class Note:
    at: datetime.datetime
    text: str
    ref: str | None
    prov: str = "logged"


@dataclasses.dataclass
class Idle:
    since: datetime.datetime
    until: datetime.datetime
    what: str


@dataclasses.dataclass
class Step:
    id: str
    title: str
    kind: str
    start: datetime.datetime
    end: datetime.datetime | None = None
    note: str | None = None
    commits: dict | None = None


@dataclasses.dataclass
class Task:
    ref: str
    phase: str
    id: str
    title: str = ""
    extra: bool = False
    in_plan: bool = False
    start: Timed | None = None
    report: Timed | None = None
    end: Timed | None = None
    dropped: str | None = None
    fix_rounds: int = 0
    steps: dict = dataclasses.field(default_factory=dict)
    commits: list = dataclasses.field(default_factory=list)
    notes: list = dataclasses.field(default_factory=list)
    idles: list = dataclasses.field(default_factory=list)
    last_at: datetime.datetime | None = None
    # derived
    state: str = "queued"
    blocked_seconds: float = 0.0
    intervals: list = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class Phase:
    id: str
    name: str
    goal: str = ""
    plans: list = dataclasses.field(default_factory=list)
    repo: str | None = None
    branch: str | None = None
    worktree: str | None = None
    needs: list = dataclasses.field(default_factory=list)
    order: int | None = None
    group: str | None = None
    pr: str | None = None
    eta: datetime.datetime | None = None
    ledgers: list = dataclasses.field(default_factory=list)
    need_tasks: list | None = None  # the plan tasks its needs hold (a part's); None: every task
    created: datetime.datetime | None = None
    landed: Timed | None = None
    land_pr: str | None = None
    land_commit: str | None = None
    dropped: str | None = None
    tasks: list = dataclasses.field(default_factory=list)  # task refs, plan order then extras
    notes: list = dataclasses.field(default_factory=list)
    idles: list = dataclasses.field(default_factory=list)
    last_at: datetime.datetime | None = None
    # derived
    state: str = "queued"
    active: float = 0.0
    agent: float = 0.0
    estimated: float = 0.0
    waits_on: list = dataclasses.field(default_factory=list)
    unblocks: list = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class Blocker:
    id: str
    holder: str
    target: str
    what: str
    since: datetime.datetime
    needs: bool = False
    waived: bool = False  # a need of a phase that started anyway (an early start by ruling)
    manual: Timed | None = None
    answer: str | None = None
    note: str | None = None
    # derived
    cleared: datetime.datetime | None = None
    cleared_by: str | None = None


@dataclasses.dataclass
class Decision:
    at: datetime.datetime
    text: str
    by: str
    phase: str | None
    prov: str = "logged"


@dataclasses.dataclass
class FollowUp:
    id: str
    text: str
    at: datetime.datetime
    phase: str | None = None
    closed: datetime.datetime | None = None
    note: str | None = None


@dataclasses.dataclass
class PullRequest:
    key: str
    state: str | None = None
    ci: str | None = None
    merged: datetime.datetime | None = None
    commit: str | None = None
    at: datetime.datetime | None = None


@dataclasses.dataclass
class Gap:
    id: str
    text: str
    ref: str | None
    at: datetime.datetime
    acked: bool = False


@dataclasses.dataclass
class Board:
    name: str = ""
    title: str = ""
    summary: str = ""
    repo: str | None = None
    repos: dict = dataclasses.field(default_factory=dict)
    silence: int = DEFAULT_SILENCE_MINUTES
    night: dict | None = None
    phases: dict = dataclasses.field(default_factory=dict)
    tasks: dict = dataclasses.field(default_factory=dict)
    blockers: dict = dataclasses.field(default_factory=dict)
    decisions: list = dataclasses.field(default_factory=list)
    followups: dict = dataclasses.field(default_factory=dict)
    prs: dict = dataclasses.field(default_factory=dict)
    gaps: dict = dataclasses.field(default_factory=dict)
    sources: set = dataclasses.field(default_factory=set)
    seq: int = 0
    hash: str = ""
    count: int = 0
    first_at: datetime.datetime | None = None
    last_at: datetime.datetime | None = None
    last_logged: datetime.datetime | None = None
    undone: set = dataclasses.field(default_factory=set)
    last_by_ref: dict = dataclasses.field(default_factory=dict)
    # derived
    all_blockers: list = dataclasses.field(default_factory=list)
    live_on: dict = dataclasses.field(default_factory=dict)
    now: datetime.datetime | None = None
    elapsed: float = 0.0
    agent: float = 0.0
    estimated: float = 0.0

    def phase_of(self, ref: str) -> Phase | None:
        m = TASK_REF.match(ref)
        return self.phases.get(m.group(1) if m else ref)

    def task(self, ref: str, title: str = "") -> Task:
        task = self.tasks.get(ref)
        if task is None:
            m = TASK_REF.match(ref)
            task = Task(ref=ref, phase=m.group(1), id=m.group(2), title=title)
            self.tasks[ref] = task
            phase = self.phases.get(task.phase)
            if phase is not None:
                phase.tasks.append(ref)
        return task


# =================================================================================================
# The fold: one handler per event type
# =================================================================================================

# Events that place the run on the clock; configuration events (stamped when they were typed,
# often long after) do not move "elapsed".
TIMED_TYPES = frozenset({"task.start", "task.report", "task.done", "task.step", "task.step-done",
                         "task.fix", "note", "idle", "decide", "block", "phase.land", "pr.state",
                         "followup.add"})

PHASE_FIELDS = ("name", "goal", "plans", "repo", "branch", "worktree", "needs", "order", "group",
                "pr", "ledgers", "need_tasks")


def _timed(event: dict, at: datetime.datetime) -> Timed:
    return Timed(at, event.get("prov") or "logged")


def _board_init(b: Board, e: dict, at, d: dict) -> None:
    b.title = d.get("title", b.title)
    b.summary = d.get("summary", b.summary)
    b.repo = d.get("repo", b.repo)
    b.name = d.get("name", b.name)


def _board_set(b: Board, e: dict, at, d: dict) -> None:
    for key in ("title", "summary", "repo"):
        if key in d:
            setattr(b, key, d[key])
    b.repos.update(d.get("repos") or {})
    if "silence" in d:
        b.silence = int(d["silence"])
    if "night" in d:
        b.night = d["night"]


def _phase_values(phase: Phase, d: dict, only_missing: bool) -> None:
    for key in PHASE_FIELDS:
        if key not in d or d[key] is None:
            continue
        if only_missing and getattr(phase, key) not in (None, "", []):
            continue
        setattr(phase, key, list(d[key]) if isinstance(d[key], list) else d[key])
    if "eta" in d:
        phase.eta = stamp(d["eta"])


def _phase_add(b: Board, e: dict, at, d: dict) -> None:
    phase = b.phases.get(e["ref"])
    if phase is None:
        b.phases[e["ref"]] = phase = Phase(id=e["ref"], name=d.get("name", e["ref"]), created=at)
        # tasks named before their phase (a store written out of order) join it now
        phase.tasks.extend(r for r, t in b.tasks.items() if t.phase == phase.id)
    _phase_values(phase, d, only_missing=True)


def _phase_set(b: Board, e: dict, at, d: dict) -> None:
    phase = b.phases.get(e["ref"])
    if phase is not None:
        _phase_values(phase, d, only_missing=False)


def _phase_land(b: Board, e: dict, at, d: dict) -> None:
    phase = b.phases.get(e["ref"])
    if phase is None:
        return
    timed = _timed(e, at)
    if better(phase.landed, timed):
        phase.landed = timed
    phase.land_pr = d.get("pr") or phase.land_pr
    phase.land_commit = d.get("commit") or phase.land_commit
    if d.get("pr"):
        phase.pr = d["pr"]


def _phase_drop(b: Board, e: dict, at, d: dict) -> None:
    if e["ref"] in b.phases:
        b.phases[e["ref"]].dropped = d.get("why") or "dropped"


def _plan_import(b: Board, e: dict, at, d: dict) -> None:
    phase = b.phases.get(e["ref"])
    if phase is None:
        return
    if d.get("path") and d["path"] not in phase.plans:
        phase.plans.append(d["path"])
    planned = []
    for task_id, title in d.get("tasks", []):
        ref = f"{phase.id}.{task_id}"
        task = b.task(ref, title)
        task.title = title
        task.in_plan = True
        task.extra = False
        planned.append(ref)
    for task_id in d.get("removed", []):
        task = b.tasks.get(f"{phase.id}.{task_id}")
        if task is not None:
            task.in_plan = False
    # plan order first, then whatever else the phase holds (extras, removed tasks)
    rest = [r for r in phase.tasks if r not in planned]
    phase.tasks = planned + rest if not d.get("partial") else phase.tasks + [r for r in planned if r not in phase.tasks]


def _task_start(b: Board, e: dict, at, d: dict) -> None:
    task = b.task(e["ref"], d.get("title", ""))
    if d.get("title") and not task.in_plan:
        task.title = d["title"]
    if d.get("extra"):
        task.extra = True
    if better(task.start, _timed(e, at)):
        task.start = _timed(e, at)


def _task_report(b: Board, e: dict, at, d: dict) -> None:
    task = b.task(e["ref"])
    if better(task.report, _timed(e, at)):
        task.report = _timed(e, at)


def _close_steps(task: Task, at: datetime.datetime, kinds: Iterable[str] | None = None) -> None:
    for step in task.steps.values():
        if step.end is None and (kinds is None or step.kind in kinds):
            step.end = max(at, step.start)


def _task_fix(b: Board, e: dict, at, d: dict) -> None:
    task = b.task(e["ref"])
    task.fix_rounds = int(d.get("round") or task.fix_rounds + 1)
    _close_steps(task, at, ("review", "fix"))
    step_id = f"fix-{task.fix_rounds}"
    task.steps[step_id] = Step(step_id, f"Fix round {task.fix_rounds}", "fix", at)


def _task_done(b: Board, e: dict, at, d: dict) -> None:
    task = b.task(e["ref"], d.get("title", ""))
    timed = _timed(e, at)
    if task.start is None and d.get("start_too"):
        task.start = Timed(stamp(d.get("start")) or at, d.get("start_prov") or timed.prov)
    if d.get("extra"):
        task.extra = True
    if d.get("title") and not task.title:
        task.title = d["title"]
    if better(task.end, timed):
        task.end = timed
    if d.get("fix_rounds") is not None:
        task.fix_rounds = max(task.fix_rounds, int(d["fix_rounds"]))
    if d.get("note"):
        task.notes.append(Note(at, d["note"], e["ref"], timed.prov))
    _close_steps(task, at)


def _task_retime(b: Board, e: dict, at, d: dict) -> None:
    task = b.tasks.get(e["ref"])
    moment = stamp(d.get("at"))
    if task is None or moment is None or d.get("field") not in ("start", "end", "report"):
        return
    timed = Timed(moment, d.get("prov") or "estimate")
    if better(getattr(task, d["field"]), timed):
        setattr(task, d["field"], timed)


def _task_drop(b: Board, e: dict, at, d: dict) -> None:
    b.task(e["ref"]).dropped = d.get("why") or "dropped"


def _task_step(b: Board, e: dict, at, d: dict) -> None:
    task = b.task(e["ref"])
    step_id = d.get("step") or "step"
    if step_id not in task.steps:
        task.steps[step_id] = Step(step_id, d.get("title") or step_id, d.get("kind") or step_kind(step_id), at)


def _task_step_done(b: Board, e: dict, at, d: dict) -> None:
    task = b.task(e["ref"])
    step = task.steps.get(d.get("step"))
    if step is not None:
        step.end = max(at, step.start)
        step.note = d.get("note") or step.note


def _task_commits(b: Board, e: dict, at, d: dict) -> None:
    task = b.task(e["ref"])
    record = {"first": d.get("first"), "last": d.get("last"), "count": d.get("count")}
    step = task.steps.get(d.get("step")) if d.get("step") else None
    if step is not None:
        step.commits = record
    else:
        task.commits.append(record)


def _note(b: Board, e: dict, at, d: dict) -> None:
    note = Note(at, d.get("text", ""), e.get("ref"), e.get("prov") or "logged")
    ref = str(e.get("ref") or "")
    if TASK_REF.match(ref):
        b.task(ref).notes.append(note)
    phase = b.phase_of(ref)
    if phase is not None:
        phase.notes.append(note)


def _idle(b: Board, e: dict, at, d: dict) -> None:
    since = stamp(d.get("since")) or at
    idle = Idle(min(since, at), at, d.get("what", ""))
    ref = e.get("ref") or ""
    if TASK_REF.match(ref):
        b.task(ref).idles.append(idle)
    phase = b.phase_of(ref)
    if phase is not None:
        phase.idles.append(idle)


def _block(b: Board, e: dict, at, d: dict) -> None:
    blocker_id = d.get("id") or f"B{len(b.blockers) + 1}"
    b.blockers[blocker_id] = Blocker(blocker_id, e["ref"], d["on"], d.get("what", ""), at)


def _unblock(b: Board, e: dict, at, d: dict) -> None:
    blocker = b.blockers.get(e["ref"])
    if blocker is not None and blocker.manual is None:
        blocker.manual = Timed(at, e.get("prov") or "logged")
        blocker.note = d.get("note")


def _answer(b: Board, e: dict, at, d: dict) -> None:
    blocker = b.blockers.get(e["ref"])
    if blocker is None:
        return
    if blocker.manual is None:
        blocker.manual = Timed(at, e.get("prov") or "logged")
    blocker.answer = d.get("text")
    phase = b.phase_of(blocker.holder)
    b.decisions.append(Decision(at, f"{blocker.what} — {d.get('text', '')}", "owner",
                                phase.id if phase else None))


def _pr_state(b: Board, e: dict, at, d: dict) -> None:
    pr = b.prs.setdefault(e["ref"], PullRequest(e["ref"]))
    pr.state = d.get("state") or pr.state
    pr.ci = d.get("ci") or pr.ci
    pr.merged = stamp(d.get("merged_at")) or pr.merged or (at if pr.state == "merged" else None)
    pr.commit = d.get("commit") or pr.commit
    pr.at = at


def _decide(b: Board, e: dict, at, d: dict) -> None:
    b.decisions.append(Decision(at, d.get("text", ""), d.get("by") or "controller", d.get("phase"),
                                e.get("prov") or "logged"))


def _followup_add(b: Board, e: dict, at, d: dict) -> None:
    followup_id = d.get("id") or f"F{len(b.followups) + 1}"
    b.followups[followup_id] = FollowUp(followup_id, d.get("text", ""), at, d.get("phase"))


def _followup_close(b: Board, e: dict, at, d: dict) -> None:
    followup = b.followups.get(e["ref"])
    if followup is not None:
        followup.closed = at
        followup.note = d.get("note")


def _gap(b: Board, e: dict, at, d: dict) -> None:
    gap_id = d.get("id") or str(len(b.gaps) + 1)
    b.gaps[gap_id] = Gap(gap_id, d.get("text", ""), e.get("ref"), at)


def _gap_ack(b: Board, e: dict, at, d: dict) -> None:
    if e.get("ref") in b.gaps:
        b.gaps[e["ref"]].acked = True


HANDLERS: dict[str, Callable] = {
    "board.init": _board_init, "board.set": _board_set,
    "phase.add": _phase_add, "phase.set": _phase_set, "phase.land": _phase_land,
    "phase.drop": _phase_drop, "plan.import": _plan_import,
    "task.start": _task_start, "task.report": _task_report, "task.fix": _task_fix,
    "task.done": _task_done, "task.drop": _task_drop, "task.retime": _task_retime,
    "task.step": _task_step, "task.step-done": _task_step_done, "task.commits": _task_commits,
    "note": _note, "idle": _idle, "block": _block, "unblock": _unblock, "answer": _answer,
    "pr.state": _pr_state, "decide": _decide, "followup.add": _followup_add,
    "followup.close": _followup_close, "import.unresolved": _gap, "import.ack": _gap_ack,
    "undo": lambda *a: None,
}


def step_kind(step_id: str) -> str:
    lowered = step_id.lower()
    for kind in ("review", "fix", "gate", "ci", "merge"):
        if kind in lowered:
            return kind
    return "implement"


def fold(log: Log, name: str = "") -> Board:
    b = Board(name=name, seq=log.seq, hash=log.hash, count=len(log.events))
    b.undone = {int(e["ref"]) for e in log.events if e.get("type") == "undo" and str(e.get("ref", "")).isdigit()}
    for e in log.events:
        if e.get("src"):
            b.sources.add(e["src"])
        if e["seq"] in b.undone:
            continue
        at = stamp(e.get("at")) or stamp(e.get("logged"))
        if at is None:
            continue
        handler = HANDLERS.get(e.get("type"))
        if handler is None:
            continue
        handler(b, e, at, e.get("data") or {})
        ref = e.get("ref")
        if ref and e.get("type") != "undo":
            b.last_by_ref[str(ref)] = e["seq"]
        logged = stamp(e.get("logged"))
        if logged and (b.last_logged is None or logged > b.last_logged):
            b.last_logged = logged
        if e.get("type") in TIMED_TYPES:
            if (e.get("prov") or "logged") not in ESTIMATED:  # a guessed time never moves the run's span
                b.first_at = at if b.first_at is None else min(b.first_at, at)
                b.last_at = at if b.last_at is None else max(b.last_at, at)
            if ref:
                phase = b.phase_of(str(ref))
                if phase is not None:
                    phase.last_at = at if phase.last_at is None else max(phase.last_at, at)
                if TASK_REF.match(str(ref)) and str(ref) in b.tasks:
                    task = b.tasks[str(ref)]
                    task.last_at = at if task.last_at is None else max(task.last_at, at)
    return b


# =================================================================================================
# Derived state: blockers, states, metrics, the graph (design §3.4, §3.5)
# =================================================================================================


def parse_target(target: str) -> tuple[str, str]:
    """'P7' → phase, 'P8.F1' → task, 'pr:isoline#32', 'ci:4659…', 'owner:…', 'ext:…'."""
    for kind in ("pr", "ci", "owner", "ext"):
        if target.startswith(kind + ":"):
            return kind, target[len(kind) + 1:].strip().strip('"')
    if TASK_REF.match(target):
        return "task", target
    if PHASE_REF.match(target):
        return "phase", target
    return "ext", target


# How a blocker reads on a row, and where it links: kind → (phrase, anchor). Data, not branches.
TARGET_PHRASES = {
    "phase": ("{value} merge", "{anchor}"),
    "task": ("{phase} · {task}", "{anchor}"),
    "pr": ("PR {value}", None),
    "ci": ("CI run {short}", None),
    "owner": ("you: {value}", None),
    "ext": ("{value}", None),
}


def anchor(ref: str) -> str:
    """'P7' → 'p7', 'P7.6' → 'p7-t6'."""
    m = TASK_REF.match(ref)
    if m:
        return f"{m.group(1).lower()}-t{m.group(2).lower()}"
    return re.sub(r"[^a-z0-9-]", "-", ref.lower())


def target_phrase(target: str) -> tuple[str, str | None]:
    kind, value = parse_target(target)
    phrase, link = TARGET_PHRASES[kind]
    m = TASK_REF.match(value) if kind == "task" else None
    fields = {"value": value, "anchor": anchor(value), "short": value[:4] + "…" if len(value) > 6 else value,
              "phase": m.group(1) if m else "", "task": m.group(2) if m else ""}
    return phrase.format(**fields), (link.format(**fields) if link else None)


def satisfied_at(b: Board, target: str) -> tuple[datetime.datetime | None, str]:
    """When the target was met, and by what; None while it is not."""
    kind, value = parse_target(target)
    if kind == "phase":
        phase = b.phases.get(value)
        return (phase.landed.at, f"{value} merge") if phase and phase.landed else (None, "")
    if kind == "task":
        task = b.tasks.get(value)
        return (task.end.at, f"{value} done") if task and task.end else (None, "")
    if kind == "pr":
        pr = b.prs.get(value)
        return (pr.merged, f"PR {value} merge") if pr and pr.state == "merged" else (None, "")
    if kind == "ci":
        pr = b.prs.get(f"ci:{value}")
        return (pr.at, f"CI {value} green") if pr and pr.ci == "green" else (None, "")
    return None, ""


def target_exists(b: Board, target: str) -> bool:
    kind, value = parse_target(target)
    if kind == "phase":
        return value in b.phases
    if kind == "task":
        return value in b.tasks
    return bool(value)


def all_blockers(b: Board) -> list[Blocker]:
    """Explicit blockers plus one per phase need (design §3.4: one mechanism)."""
    out = list(b.blockers.values())
    for phase in b.phases.values():
        for need in phase.needs:
            # a need holds from the run's start: a phase added late (an import) still needed it then
            since = min(x for x in (phase.created, b.first_at, datetime.datetime.max) if x is not None)
            out.append(Blocker(f"{phase.id}<{need}", phase.id, need, f"needs {need}", since, needs=True))
    return out


def subtract(span: tuple, holes: list[tuple]) -> list[tuple]:
    pieces = [span]
    for hs, he in holes:
        nxt = []
        for s, e in pieces:
            if he <= s or hs >= e:
                nxt.append((s, e))
                continue
            if hs > s:
                nxt.append((s, hs))
            if he < e:
                nxt.append((he, e))
        pieces = nxt
    return pieces


def union_seconds(spans: list[tuple]) -> float:
    total, end = 0.0, None
    for s, e in sorted(spans):
        if end is None or s > end:
            total += (e - s).total_seconds()
            end = e
        elif e > end:
            total += (e - end).total_seconds()
            end = e
    return total


def derive(b: Board, now: datetime.datetime) -> Board:
    b.now = now
    blockers = all_blockers(b)
    for blocker in blockers:
        met, by = satisfied_at(b, blocker.target)
        if blocker.manual is not None and (met is None or blocker.manual.at < met):
            met, by = blocker.manual.at, ("answered" if blocker.answer else "cleared")
        blocker.cleared = met  # a target met before the blocker was recorded clears it at once
        blocker.cleared_by = by if met else None
    b.all_blockers = blockers
    # A need says "not before". A phase that started anyway (an early start by ruling) carries it down
    # to the tasks it has not started: those still wait, its begun work does not. A need with no
    # unstarted task left to hold is waived. Explicit blockers (block, "not startable") always hold.
    started = {t.phase for t in b.tasks.values() if not t.extra and (t.start is not None or t.end is not None)}
    unstarted: dict[str, list[str]] = {}
    for ref, task in b.tasks.items():
        if not task.extra and task.start is None and task.end is None and not task.dropped:
            unstarted.setdefault(task.phase, []).append(ref)
    live_on: dict[str, list[Blocker]] = {}
    for blocker in blockers:
        # a plan that splits its phase into parts names the tasks a need holds (P21b's, not P21a's)
        part = b.phases[blocker.holder].need_tasks if blocker.needs and blocker.holder in b.phases else None
        carried = blocker.needs and blocker.cleared is None and (blocker.holder in started or part is not None)
        held = [r for r in unstarted.get(blocker.holder, []) if part is None or b.tasks[r].id in part]
        blocker.waived = carried and not held
        if blocker.cleared is not None or blocker.waived:
            continue
        for holder in held if carried else [blocker.holder]:
            live_on.setdefault(holder, []).append(blocker)
    b.live_on = live_on

    # A landed phase closes everything it still holds at its landing (mistakes B4).
    for phase in b.phases.values():
        if phase.landed is None:
            continue
        for ref in phase.tasks:
            task = b.tasks[ref]
            if task.end is None and not task.dropped and (task.in_plan or task.start):
                prov = phase.landed.prov if task.start else "inferred"
                task.end = Timed(max(phase.landed.at, task.start.at) if task.start else phase.landed.at, prov)
            _close_steps(task, phase.landed.at)

    for task in b.tasks.values():
        holes = []
        for blocker in blockers:
            if blocker.holder == task.ref and task.start is not None:
                start = max(blocker.since, task.start.at)
                end = blocker.cleared or (task.end.at if task.end else now)
                if end > start:
                    holes.append((start, end))
        task.intervals = []
        task.blocked_seconds = 0.0
        if task.start is not None and not task.dropped:
            end = task.end.at if task.end else now
            if end > task.start.at:
                task.intervals = subtract((task.start.at, end), holes)
                task.blocked_seconds = (end - task.start.at).total_seconds() - sum(
                    (e - s).total_seconds() for s, e in task.intervals)

    for phase in b.phases.values():
        phase_live = live_on.get(phase.id, [])
        first_ready = None
        for ref in phase.tasks:
            task = b.tasks[ref]
            own = live_on.get(ref, [])
            if task.end is not None:
                task.state = "done"
            elif task.dropped:
                task.state = "dropped"
            elif own or (phase_live and task.start is None):
                task.state = "blocked"
            elif task.start is not None:
                task.state = "running"
            elif first_ready is None and not task.extra:
                first_ready = task
                task.state = "ready"
            else:
                task.state = "queued"
        phase.state = phase_state(b, phase, phase_live)
        if phase.state in ("waiting", "queued") and first_ready is not None:
            first_ready.state = "queued"
        spans, agent, estimated = [], 0.0, 0.0
        for ref in phase.tasks:
            task = b.tasks[ref]
            seconds = sum((e - s).total_seconds() for s, e in task.intervals)
            spans.extend(task.intervals)
            agent += seconds
            if (task.start and task.start.estimated) or (task.end and task.end.estimated):
                estimated += seconds
        phase.active = union_seconds(spans)
        phase.agent = agent
        phase.estimated = estimated

    for phase in b.phases.values():
        phase.waits_on = [bl for bl in blockers if bl.cleared is None and not bl.waived and b.phase_of(bl.holder) is phase
                          and (bl.holder not in b.tasks or b.tasks[bl.holder].state not in ("done", "dropped"))]
        phase.unblocks = []
        for bl in blockers:
            kind, value = parse_target(bl.target)
            target_phase = b.phase_of(value) if kind in ("phase", "task") else None
            holder = b.phase_of(bl.holder)
            if target_phase is phase and holder is not None and holder is not phase and holder.id not in phase.unblocks:
                phase.unblocks.append(holder.id)

    counted = [p for p in b.phases.values() if not p.dropped]
    b.agent = sum(p.agent for p in counted)
    b.estimated = sum(p.estimated for p in counted)
    ends = [p.landed.at for p in counted if p.landed]
    all_landed = counted and all(p.landed for p in counted)
    end = max(ends) if all_landed and ends else now
    b.elapsed = (end - b.first_at).total_seconds() if b.first_at else 0.0
    return b


def phase_state(b: Board, phase: Phase, phase_live: list[Blocker]) -> str:
    tasks = [b.tasks[r] for r in phase.tasks]
    if phase.landed:
        return "landed"
    if phase.dropped:
        return "dropped"
    # evidence of activity wins over an inferred block: a step outside the plan (a rebase) runs its
    # phase while the phase has had an event in the last ACTIVE_HOURS; a stale one says nothing
    recent = phase.last_at is not None and b.now is not None and b.now - phase.last_at <= datetime.timedelta(hours=ACTIVE_HOURS)
    if any(t.state == "running" and (recent or not t.extra) for t in tasks):
        return "running"
    # extras (plan writing, pre-flight, rebases) make a phase run, never "started" (it may not be)
    started = any(t.start is not None or t.end is not None for t in tasks if not t.extra)
    remaining = [t for t in tasks if t.state not in ("done", "dropped") and not t.extra]
    every_remaining_blocked = bool(remaining) and all(t.state == "blocked" for t in remaining)
    if started and (phase_live or every_remaining_blocked):
        return "blocked"
    if not started and (phase_live or every_remaining_blocked):
        return "waiting"
    # a task begun and not finished keeps its phase running while it waits (P6.15's part 2 on P5's merge)
    if any(t.start is not None and t.state == "blocked" and not t.extra for t in tasks):
        return "running"
    ever_blocked = any(bl.holder == phase.id or b.phase_of(bl.holder) is phase
                       for bl in b.all_blockers)
    if started or ever_blocked:
        return "ready"
    return "queued"


def blocker_line(b: Board, holder_blockers: list[Blocker]) -> tuple[str, str | None]:
    """The first live blocker's phrase plus '+N' for the rest."""
    first = holder_blockers[0]
    phrase, link = target_phrase(first.target)
    if len(holder_blockers) > 1:
        phrase += f" +{len(holder_blockers) - 1}"
    return phrase, link


def recently_cleared(b: Board, phase: Phase, hours: int = 24) -> list[Blocker]:
    out = []
    for bl in b.all_blockers:
        if bl.cleared and b.phase_of(bl.holder) is phase and b.now and (b.now - bl.cleared).total_seconds() < hours * 3600:
            out.append(bl)
    return sorted(out, key=lambda bl: bl.cleared, reverse=True)


def counts(b: Board, phase: Phase) -> tuple[int, int]:
    """N/M over plan tasks: extras count in time, never here (mistakes B3)."""
    planned = [b.tasks[r] for r in phase.tasks if not b.tasks[r].extra and not b.tasks[r].dropped
               and (b.tasks[r].in_plan or not any(b.tasks[x].in_plan for x in phase.tasks))]
    return sum(1 for t in planned if t.state == "done"), len(planned)


def newest_note(phase: Phase) -> Note | None:
    return max(phase.notes, key=lambda n: n.at) if phase.notes else None


# =================================================================================================
# Ledger lines: shared by sync and import
# =================================================================================================

LEDGER_STAMP = re.compile(r"^(?:\*\*)?(\d{4}-\d\d-\d\d[ T]\d\d:\d\d(?::\d\d)?)(?:\*\*)?:?\s+")
LEDGER_TASK = re.compile(r"^Task ([\w-]+?)(?::|\s)\s*(.*)$")
# What a ledger's status word means: word → (event, rank). Data: a new spelling is a new row.
LEDGER_WORDS = (
    (re.compile(r"^complete\b|^completed\b|^done\b(?! \w{7})|^merged\b", re.I), "done"),
    (re.compile(r"^(?:implementer )?DONE\b"), "report"),
    (re.compile(r"^(?:dispatched|running|started|resumed)\b", re.I), "start"),
)
FIX_ROUNDS = re.compile(r"after (\d+) fix rounds?|clean after (\d+)", re.I)


@dataclasses.dataclass
class LedgerLine:
    number: int
    text: str
    at: datetime.datetime | None
    prov: str
    task: str | None
    verb: str | None
    rest: str
    body: str = ""


def parse_ledger_line(number: int, raw: str) -> LedgerLine:
    text = raw.strip()
    at, prov = None, "ledger"
    m = LEDGER_STAMP.match(text)
    body = text
    if m:
        value = m.group(1).replace("T", " ")
        if len(value) == 16:
            value += ":00"
            prov = "estimate"
        at = stamp(value)
        body = text[m.end():]
    task = verb = None
    rest = body
    tm = LEDGER_TASK.match(body)
    if tm:
        task, rest = tm.group(1), tm.group(2)
        for pattern, meaning in LEDGER_WORDS:
            if pattern.search(rest):
                verb = meaning
                break
    return LedgerLine(number, text, at, prov, task, verb, rest, body)


# A letter-suffixed task (2a, 13a) extends its plan task (2) unless the plan has a row of its own.
TASK_PART = re.compile(r"^(\d+)([a-z])$")
# Ledger lines that put a phase into its last plan task (final review, finish): one row per spelling.
FINAL_LINE = re.compile(r"^(?:Whole-branch final review|Final (?:whole-branch )?review|Finish agent)\b", re.I)
# A step outside the plan, in progress or over: "Rebase onto master: running (own step, before Task 7)".
STEP_LINE = re.compile(r"^([A-Z][\w' -]{2,60}?):\s*(running|dispatched|started|complete|completed|done)\b")


def plan_task_of(planned: set | list, task_id: str) -> str | None:
    """The plan task a logged task id stands for: itself, or the plan task a part (2a) extends."""
    if task_id in planned:
        return task_id
    m = TASK_PART.match(task_id)
    return m.group(1) if m and m.group(1) in planned else None


@dataclasses.dataclass
class LedgerEntry:
    """What one ledger line says about a plan task: `verb` (start, report, done) on `task`, or nothing."""
    line: LedgerLine
    task: str | None = None
    verb: str | None = None
    unknown: bool = False  # it names a task the plan does not have
    final: bool = False    # a final review or finish line: the plan's last task runs
    title: str = ""        # a step outside the plan (an extra task): its name

    def task_data(self) -> dict:
        return {"extra": True, "title": self.title} if self.title else {}

    def src(self, plan_key: str) -> str:
        return f"ledger:{plan_key}:{line_key(self.line.text)}" + (":final" if self.final else "")

    def done_data(self) -> dict:
        data: dict = {"start_too": True, **self.task_data()}
        rounds = fix_rounds_in(self.line.rest)
        if rounds is not None:
            data["fix_rounds"] = rounds
        return data


def read_ledger(order: list[str], lines: list[tuple[int, str]]) -> list[LedgerEntry]:
    """The one ledger interpreter, for sync and import alike: one entry per line, in order.

    `order` is the phase's plan task ids (empty: every task id stands for itself). A part (2a) maps to
    its plan task; only the last part a ledger names ends it, an earlier part's "complete" says
    nothing. A final review or finish line starts the plan's last task. Pass the whole ledger, even
    to emit only its tail: whether a part is the last depends on what follows it."""
    parsed = [parse_ledger_line(number, raw) for number, raw in lines]
    last_part: dict[str, str] = {}
    for line in parsed:
        base = plan_task_of(order, line.task) if line.task else None
        if base and base != line.task:
            last_part[base] = line.task
    entries = []
    for line in parsed:
        entry = LedgerEntry(line)
        if line.task and line.verb:
            task = plan_task_of(order, line.task) if order else line.task
            if task is None:
                entry.unknown = True
            elif not (line.verb == "done" and task != line.task and last_part.get(task) != line.task):
                entry.task, entry.verb = task, line.verb
        elif order and not line.task and FINAL_LINE.match(line.body.strip()):
            entry.task, entry.verb, entry.final = order[-1], "start", True
        elif not line.task and (step := STEP_LINE.match(line.body.strip())):
            entry.title = step.group(1).strip()
            entry.task = "step-" + re.sub(r"[^a-z0-9]+", "-", entry.title.lower()).strip("-")
            entry.verb = "start" if step.group(2).lower() in ("running", "dispatched", "started") else "done"
        entries.append(entry)
    return entries


def fix_rounds_in(text: str) -> int | None:
    m = FIX_ROUNDS.search(text)
    return int(m.group(1) or m.group(2)) if m else None


def line_key(text: str) -> str:
    return hashlib.sha1(" ".join(text.split()).encode()).hexdigest()[:12]


# =================================================================================================
# Command → event
# =================================================================================================


@dataclasses.dataclass
class Context:
    board_dir: Path
    repo: Path
    now: datetime.datetime
    at: datetime.datetime | None
    at_given: bool
    commit: str | None
    by: str
    env: dict
    out: Callable[[str], None]
    err: Callable[[str], None]
    quiet: bool = False
    session: str | None = None


def require_phase(b: Board, ref: str) -> Phase:
    phase = b.phase_of(ref)
    if phase is None:
        raise Refused(f"unknown phase {ref.split('.')[0]}; add it with: board.py phase add")
    return phase


def require_task_ref(ref: str) -> None:
    if not TASK_REF.match(ref):
        raise UsageError(f"'{ref}' is not a task ref like P7.6")


def check_at(ctx: Context, b: Board, ref: str | None = None) -> datetime.datetime:
    """The event's time: --at/--commit validated, else the clock (mistakes F3)."""
    at = ctx.at or ctx.now
    if at > ctx.now:
        raise Refused(f"--at {when(at)} is in the future")
    task = b.tasks.get(ref) if ref else None
    if ctx.at_given and task is not None and task.start is not None and at < task.start.at:
        raise Refused(f"{when(at)} is before {ref}'s start at {when(task.start.at)}")
    return at


def commit_date(rev: str, cwd: Path, which: str = "%ad") -> datetime.datetime | None:
    if rev.startswith("-"):
        raise Refused(f"'{rev}' is not a commit")
    out = git("show", "-s", f"--format={which}", f"--date=format-local:{STAMP_FORMAT}", rev, "--", cwd=cwd)
    return stamp(out.splitlines()[0]) if out else None


def needs_cycle(b: Board, phase_id: str, needs: list[str]) -> list[str] | None:
    graph = {p.id: list(p.needs) for p in b.phases.values()}
    graph[phase_id] = list(needs)

    def walk(node: str, path: list[str]) -> list[str] | None:
        for nxt in graph.get(node, []):
            if nxt == phase_id:
                return path + [nxt]
            if nxt not in path:
                found = walk(nxt, path + [nxt])
                if found:
                    return found
        return None
    return walk(phase_id, [phase_id])


def split_list(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def phase_data(args, b: Board, phase_id: str) -> dict:
    data = {}
    for key in ("goal", "repo", "branch", "worktree", "group", "pr"):
        value = getattr(args, key, None)
        if value is not None:
            data[key] = value
    if getattr(args, "name", None):
        data["name"] = args.name
    if getattr(args, "order", None) is not None:
        data["order"] = args.order
    if getattr(args, "plan", None):
        data["plans"] = args.plan
    if getattr(args, "ledger", None):
        data["ledgers"] = [str(Path(p).expanduser()) for p in args.ledger]
    if getattr(args, "eta", None):
        if stamp(args.eta) is None:
            raise Refused(f"--eta '{args.eta}' is not YYYY-MM-DD HH:MM:SS")
        data["eta"] = args.eta
    if getattr(args, "needs", None) is not None:
        needs = split_list(args.needs)
        for need in needs:
            if need not in b.phases:
                raise Refused(f"--needs {need}: no such phase")
        cycle = needs_cycle(b, phase_id, needs)
        if cycle:
            raise Refused(f"--needs makes a cycle: {' → '.join(cycle)}")
        data["needs"] = needs
    return data


def cmd_init(ctx: Context, b: Board, args) -> list[dict]:
    if b.count:
        raise Refused(f"{ctx.board_dir} already holds a board ({b.count} events)")
    data = {"title": args.title, "name": ctx.board_dir.name}
    if args.summary:
        data["summary"] = args.summary
    if args.repo:
        data["repo"] = args.repo
    return [envelope("board.init", None, data, ctx.now, by=ctx.by)]


def cmd_set(ctx: Context, b: Board, args) -> list[dict]:
    data: dict = {}
    for key in ("title", "summary", "repo"):
        if getattr(args, key) is not None:
            data[key] = getattr(args, key)
    if args.repos:
        repos = {}
        for item in split_list(args.repos):
            key, _, full = item.partition("=")
            if not full or "/" not in full:
                raise UsageError(f"--repos wants key=owner/repo, not '{item}'")
            repos[key.strip()] = full.strip()
        data["repos"] = repos
    if args.silence:
        data["silence"] = parse_minutes(args.silence)
    if args.night:
        data["night"] = parse_night(args.night)
    if not data:
        raise UsageError("set: nothing to set")
    return [envelope("board.set", None, data, ctx.now, by=ctx.by)]


def cmd_phase(ctx: Context, b: Board, args) -> list[dict]:
    if not PHASE_REF.match(args.id):
        raise UsageError(f"'{args.id}' is not a phase id like P7, P5b or X")
    if args.action == "add":
        if args.id in b.phases:
            raise Refused(f"phase {args.id} exists; change it with: board.py phase set")
        data = phase_data(args, b, args.id)
        return [envelope("phase.add", args.id, data, ctx.now, by=ctx.by)]
    require_phase(b, args.id)
    data = phase_data(args, b, args.id)
    if not data:
        raise UsageError("phase set: nothing to set")
    return [envelope("phase.set", args.id, data, ctx.now, by=ctx.by)]


PLAN_TASK = re.compile(r"^#{2,4}\s+Task\s+([\w-]+)\s*(?:\([^)]*\)\s*)?[:.—–-]\s*(.+?)\s*#*\s*$")  # "Task 23b (contingency):"
TRAILING_ASIDE = re.compile(r"\s*\((?:owner|ruling)[^)]*\)\s*$", re.I)


def plan_tasks(path: Path) -> list[list[str]]:
    """'### Task <id>: <title>' headings, in order; a trailing '(owner, …)' aside is dropped."""
    out, seen = [], set()
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = PLAN_TASK.match(line)
        if m and m.group(1) not in seen:
            seen.add(m.group(1))
            out.append([m.group(1), TRAILING_ASIDE.sub("", m.group(2)).strip("` ")])
    return out


def plan_diff(b: Board, phase: Phase, tasks: list[list[str]]) -> tuple[list, list, list]:
    old = {b.tasks[r].id: b.tasks[r].title for r in phase.tasks if b.tasks[r].in_plan}
    new = dict((i, t) for i, t in tasks)
    added = [i for i in new if i not in old]
    removed = [i for i in old if i not in new]
    retitled = [i for i in new if i in old and old[i] != new[i]]
    return added, removed, retitled


def cmd_import_plan(ctx: Context, b: Board, args) -> list[dict]:
    phase = require_phase(b, args.phase)
    path = Path(args.plan or (phase.plans[0] if phase.plans else "")).expanduser()
    if not str(path) or not path.is_file():
        raise Refused(f"no plan file for {phase.id}; pass its path")
    tasks = plan_tasks(path)
    if not tasks:
        raise Refused(f"{path} has no '### Task <id>: <title>' headings")
    added, removed, retitled = plan_diff(b, phase, tasks)
    if not (added or removed or retitled):
        ctx.out(f"{phase.id}: plan unchanged ({len(tasks)} tasks)")
        return []
    had = any(b.tasks[r].in_plan for r in phase.tasks)
    if had and not args.apply:
        raise Refused(f"{phase.id}: +{len(added)} −{len(removed)} ~{len(retitled)} "
                      f"({', '.join(added + removed + retitled)}); rerun with --apply")
    started = [i for i in removed if b.tasks[f"{phase.id}.{i}"].start is not None]
    if started:
        ctx.err(f"note: removed tasks already started stay on the board: {', '.join(started)}")
    events = [envelope("plan.import", phase.id, {"path": str(path), "tasks": tasks, "removed": removed},
                       ctx.now, by=ctx.by)]
    for task_id in removed:
        if task_id not in started:
            events.append(envelope("task.drop", f"{phase.id}.{task_id}", {"why": "removed from plan"},
                                   ctx.now, by=ctx.by))
    return events


def cmd_start(ctx: Context, b: Board, args) -> list[dict]:
    require_task_ref(args.ref)
    phase = require_phase(b, args.ref)
    task = b.tasks.get(args.ref)
    planned = any(b.tasks[r].in_plan for r in phase.tasks)
    if task is not None and task.start is not None:
        raise Refused(f"{args.ref} already started at {when(task.start.at)}")
    if task is not None and task.end is not None:
        raise Refused(f"{args.ref} is already done")
    data: dict = {}
    if args.extra is not None:
        data.update(extra=True, title=args.extra or args.title or args.ref)
    elif task is None or not task.in_plan:
        if planned:
            raise Refused(f"{phase.id}'s plan has no task {args.ref.split('.', 1)[1]}; "
                          f"pass --extra TITLE for pre-flight, rebase or merge work")
        if not args.title:
            raise Refused(f"{phase.id} has no plan; pass --title for {args.ref}")
        data["title"] = args.title
    at = check_at(ctx, b)
    return [envelope("task.start", args.ref, data, ctx.now, at=at, by=ctx.by)]


def started_task(b: Board, ref: str) -> Task:
    require_task_ref(ref)
    require_phase(b, ref)
    task = b.tasks.get(ref)
    if task is None or task.start is None:
        raise Refused(f"{ref} was never started")
    return task


def cmd_report(ctx: Context, b: Board, args) -> list[dict]:
    task = started_task(b, args.ref)
    if task.report is not None:
        raise Refused(f"{args.ref}'s first report is logged at {when(task.report.at)}")
    return [envelope("task.report", args.ref, {}, ctx.now, at=check_at(ctx, b, args.ref), by=ctx.by)]


def cmd_fix(ctx: Context, b: Board, args) -> list[dict]:
    task = started_task(b, args.ref)
    if task.end is not None:
        raise Refused(f"{args.ref} is done")
    data = {"round": args.round} if args.round else {}
    return [envelope("task.fix", args.ref, data, ctx.now, at=check_at(ctx, b, args.ref), by=ctx.by)]


def cmd_done(ctx: Context, b: Board, args) -> list[dict]:
    require_task_ref(args.ref)
    phase = require_phase(b, args.ref)
    task = b.tasks.get(args.ref)
    data: dict = {}
    if task is None or task.start is None:
        if not args.start_too:
            raise Refused(f"{args.ref} was never started; --start-too starts and finishes it at once")
        if task is None and any(b.tasks[r].in_plan for r in phase.tasks):
            raise Refused(f"{phase.id}'s plan has no task {args.ref.split('.', 1)[1]}")
        data["start_too"] = True
    elif task.end is not None:
        raise Refused(f"{args.ref} is already done at {when(task.end.at)}")
    if args.note:
        data["note"] = args.note[:NOTE_LIMIT]
    if args.fix_rounds is not None:
        data["fix_rounds"] = args.fix_rounds
    return [envelope("task.done", args.ref, data, ctx.now, at=check_at(ctx, b, args.ref), by=ctx.by)]


def cmd_step(ctx: Context, b: Board, args) -> list[dict]:
    task = started_task(b, args.ref)
    if args.step in task.steps:
        raise Refused(f"step {args.step} of {args.ref} already started")
    kind = args.kind or step_kind(args.step)
    if kind not in STEP_KINDS:
        raise UsageError(f"--kind is one of {', '.join(STEP_KINDS)}")
    return [envelope("task.step", args.ref, {"step": args.step, "title": args.title, "kind": kind},
                     ctx.now, at=check_at(ctx, b, args.ref), by=ctx.by)]


def cmd_step_done(ctx: Context, b: Board, args) -> list[dict]:
    task = started_task(b, args.ref)
    if args.step not in task.steps:
        raise Refused(f"{args.ref} has no step {args.step}")
    data = {"step": args.step}
    if args.note:
        data["note"] = args.note[:NOTE_LIMIT]
    return [envelope("task.step-done", args.ref, data, ctx.now, at=check_at(ctx, b, args.ref), by=ctx.by)]


def cmd_commits(ctx: Context, b: Board, args) -> list[dict]:
    started_task(b, args.ref)
    rev, step = (args.step_or_range, None) if args.range is None else (args.range, args.step_or_range)
    if rev.startswith("-"):
        raise Refused(f"'{rev}' is not a commit")
    verb = ["log"] if ".." in rev else ["show", "-s"]
    out = git(*verb, "--format=%ad", f"--date=format-local:{STAMP_FORMAT}", rev, "--", cwd=ctx.repo)
    dates = [d for d in (stamp(line) for line in (out or "").splitlines()) if d]
    if not dates:
        raise Refused(f"git cannot read {rev} in {ctx.repo}")
    data = {"first": when(min(dates)), "last": when(max(dates)), "count": len(dates)}
    if step:
        data["step"] = step
    return [envelope("task.commits", args.ref, data, ctx.now, by=ctx.by)]


def cmd_note(ctx: Context, b: Board, args) -> list[dict]:
    require_phase(b, args.ref)
    return [envelope("note", args.ref, {"text": args.text[:NOTE_LIMIT]}, ctx.now, at=check_at(ctx, b),
                     by=ctx.by)]


def cmd_idle(ctx: Context, b: Board, args) -> list[dict]:
    phase = require_phase(b, args.ref)
    since = stamp(args.since)
    if since is None:
        raise Refused(f"--since '{args.since}' is not YYYY-MM-DD HH:MM:SS")
    task = b.tasks.get(args.ref)
    floor = task.start.at if task and task.start else min(
        (b.tasks[r].start.at for r in phase.tasks if b.tasks[r].start), default=None)
    if floor is not None and since < floor or since > ctx.now:
        raise Refused(f"--since {args.since} is not between {args.ref}'s start and now")
    return [envelope("idle", args.ref, {"since": args.since, "what": args.what[:NOTE_LIMIT]}, ctx.now,
                     by=ctx.by)]


def next_id(prefix: str, existing: Iterable[str]) -> str:
    numbers = [int(x[len(prefix):]) for x in existing if x.startswith(prefix) and x[len(prefix):].isdigit()]
    return f"{prefix}{max(numbers, default=0) + 1}"


def cmd_block(ctx: Context, b: Board, args) -> list[dict]:
    require_phase(b, args.ref)
    if TASK_REF.match(args.ref) and args.ref not in b.tasks:
        raise Refused(f"no task {args.ref}")
    kind, value = parse_target(args.on)
    if not target_exists(b, args.on):
        raise Refused(f"--on {args.on}: no such {kind}")
    on = args.on if kind not in ("owner", "ext") else f"{kind}:{value}"
    blocker_id = next_id("B", b.blockers)
    return [envelope("block", args.ref, {"id": blocker_id, "on": on, "what": args.what[:NOTE_LIMIT]},
                     ctx.now, at=check_at(ctx, b), by=ctx.by)]


def live_blocker(b: Board, blocker_id: str) -> Blocker:
    blocker = b.blockers.get(blocker_id)
    if blocker is None:
        raise Refused(f"no blocker {blocker_id}")
    if blocker.manual is not None:
        raise Refused(f"{blocker_id} was cleared at {when(blocker.manual.at)}")
    return blocker


def cmd_unblock(ctx: Context, b: Board, args) -> list[dict]:
    live_blocker(b, args.id)
    data = {"note": args.note} if args.note else {}
    return [envelope("unblock", args.id, data, ctx.now, at=check_at(ctx, b), by=ctx.by)]


def cmd_answer(ctx: Context, b: Board, args) -> list[dict]:
    live_blocker(b, args.id)
    return [envelope("answer", args.id, {"text": args.text[:NOTE_LIMIT]}, ctx.now, at=check_at(ctx, b), by=ctx.by)]


def cmd_land(ctx: Context, b: Board, args) -> list[dict]:
    if not PHASE_REF.match(args.phase):
        raise UsageError(f"'{args.phase}' is not a phase id")
    phase = require_phase(b, args.phase)
    if phase.landed is not None:
        raise Refused(f"{phase.id} landed at {when(phase.landed.at)}")
    data = {}
    if args.pr:
        data["pr"] = args.pr
    if ctx.commit:
        data["commit"] = ctx.commit
    return [envelope("phase.land", phase.id, data, ctx.now, at=check_at(ctx, b), by=ctx.by)]


def cmd_drop(ctx: Context, b: Board, args) -> list[dict]:
    require_phase(b, args.ref)
    if TASK_REF.match(args.ref):
        task = b.tasks.get(args.ref)
        if task is None:
            raise Refused(f"no task {args.ref}")
        if task.end is not None:
            raise Refused(f"{args.ref} is done")
        return [envelope("task.drop", args.ref, {"why": args.why}, ctx.now, at=check_at(ctx, b), by=ctx.by)]
    return [envelope("phase.drop", args.ref, {"why": args.why}, ctx.now, at=check_at(ctx, b), by=ctx.by)]


def cmd_decide(ctx: Context, b: Board, args) -> list[dict]:
    data = {"text": args.text[:NOTE_LIMIT], "by": args.by_whom}
    if args.phase:
        require_phase(b, args.phase)
        data["phase"] = args.phase
    return [envelope("decide", None, data, ctx.now, at=check_at(ctx, b), by=ctx.by)]


def cmd_followup(ctx: Context, b: Board, args) -> list[dict]:
    if args.action == "add":
        data = {"id": next_id("F", b.followups), "text": args.text[:NOTE_LIMIT]}
        if args.phase:
            require_phase(b, args.phase)
            data["phase"] = args.phase
        return [envelope("followup.add", None, data, ctx.now, at=check_at(ctx, b), by=ctx.by)]
    followup = b.followups.get(args.text)
    if followup is None:
        raise Refused(f"no follow-up {args.text}")
    if followup.closed:
        raise Refused(f"{args.text} was closed at {when(followup.closed)}")
    return [envelope("followup.close", args.text, {"note": args.note} if args.note else {}, ctx.now,
                     at=check_at(ctx, b), by=ctx.by)]


def cmd_undo(ctx: Context, b: Board, args, log: Log) -> list[dict]:
    target = next((e for e in log.events if e["seq"] == args.seq), None)
    if target is None:
        raise Refused(f"no event {args.seq}")
    if target.get("type") == "undo":
        raise Refused("an undo cannot be undone; log the event again")
    if args.seq in b.undone:
        raise Refused(f"event {args.seq} is already undone")
    ref = target.get("ref")
    later = [e["seq"] for e in log.events if e["seq"] > args.seq and e.get("ref") == ref
             and e.get("type") != "undo" and e["seq"] not in b.undone] if ref else []
    if later:
        raise Refused(f"only the latest event of {ref} can be undone; undo {later[-1]} first")
    return [envelope("undo", str(args.seq), {"why": args.why}, ctx.now, by=ctx.by)]


def summary_line(event: dict) -> str:
    data = event.get("data") or {}
    bits = [event["type"], event.get("ref") or ""]
    for key in ("id", "on", "title", "step", "text", "why", "what"):
        if data.get(key):
            bits.append(str(data[key])[:60])
            break
    return " ".join(b for b in bits if b)


# =================================================================================================
# Publishing state
# =================================================================================================


def page_meta(path: Path) -> dict:
    """The <meta name="board-…"> values a rendered page carries."""
    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:4000]
    except OSError:
        return {}
    return dict(re.findall(r'<meta name="board-(\w+)" content="([^"]*)"', head))


def publish_line(board_dir: Path, b: Board) -> str | None:
    """'publish: PATH → URL (seq N)' while the page lags the data; None when it does not."""
    publish = read_json(board_dir / PUBLISH, {})
    out = publish.get("out")
    if not out or publish.get("published_hash") == b.hash:
        return None
    target = publish.get("url") or NEW_ARTIFACT
    return f"publish: {out} → {target} (seq {b.seq})"


def render_to(board_dir: Path, b: Board, out: Path, now: datetime.datetime) -> int:
    import page  # noqa: PLC0415  (the renderer loads only when a page is written)
    html = page.render(b, now)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    tmp.write_text(html, encoding="utf-8")
    os.replace(tmp, out)
    return len(html.encode())


def record_publish(board_dir: Path, path: Path, url: str | None, now: datetime.datetime) -> dict:
    meta = page_meta(path)
    with locked(board_dir):
        publish = read_json(board_dir / PUBLISH, {})
        if url:
            publish["url"] = url
        publish.update(published_hash=meta.get("hash"), published_seq=int(meta.get("seq", 0) or 0),
                       at=when(now), path=str(path))
        publish.setdefault("out", str(path))
        publish.pop("unavailable_until", None)
        write_json(board_dir / PUBLISH, publish)
    return publish


# =================================================================================================
# Sync: ledgers and GitHub (design §4.3)
# =================================================================================================


def ledger_events(b: Board, phase: Phase, path: Path, lines: list[tuple[int, str]],
                  mtime: datetime.datetime, now: datetime.datetime, by: str, plan_key: str,
                  since: int = 1) -> tuple[list[dict], list[str]]:
    """Task start/done events from the ledger lines numbered `since` and later, deduplicated by src.
    `lines` is the whole ledger (read_ledger needs what follows a part)."""
    events, unread = [], []
    order = [b.tasks[r].id for r in phase.tasks if b.tasks[r].in_plan]
    for entry in read_ledger(order, lines):
        line = entry.line
        if line.number < since:
            continue
        if entry.unknown:
            unread.append(f"{path}:{line.number}: Task {line.task} is not in {phase.id}'s plan")
        if entry.verb is None:
            continue
        ref = f"{phase.id}.{entry.task}"
        src = entry.src(plan_key)
        if src in b.sources:
            continue
        at, prov = (line.at, line.prov) if line.at else (mtime, "inferred")
        task = b.tasks.get(ref)
        if entry.verb == "start" and (task is None or task.start is None):
            events.append(envelope("task.start", ref, entry.task_data(), now, at=at, by=by, prov=prov, src=src))
        elif entry.verb == "report" and (task is None or task.report is None):
            if task is None or task.start is None:
                events.append(envelope("task.start", ref, {}, now, at=at, by=by, prov="estimate",
                                       src=src + ":start"))
            events.append(envelope("task.report", ref, {}, now, at=at, by=by, prov=prov, src=src))
        elif entry.verb == "done" and (task is None or task.end is None or better(task.end, Timed(at, prov))):
            events.append(envelope("task.done", ref, entry.done_data(), now, at=at, by=by, prov=prov, src=src))
        b.sources.add(src)
    return events, unread


def sync_ledgers(ctx: Context, b: Board, state: dict) -> tuple[list[dict], list[str]]:
    events, unread = [], []
    seen = state.setdefault("ledgers", {})
    for phase in b.phases.values():
        for ledger in phase.ledgers:
            path = Path(ledger).expanduser()
            try:
                stat = path.stat()
                raw = path.read_bytes()
            except OSError:
                unread.append(f"{path}: unreadable")
                continue
            record = seen.get(str(path), {})
            offset = record.get("size", 0) if record.get("size", 0) <= len(raw) else 0
            tail = raw[offset:]
            complete = tail[: tail.rfind(b"\n") + 1]
            first = raw[:offset].count(b"\n") + 1
            lines = list(enumerate(raw[:offset + len(complete)].decode("utf-8", "replace").splitlines(), 1))
            mtime = datetime.datetime.fromtimestamp(stat.st_mtime).replace(microsecond=0)
            plan_key = Path(phase.plans[0]).name if phase.plans else phase.id
            new, bad = ledger_events(b, phase, path, lines, mtime, ctx.now, "sync:ledger", plan_key, first)
            events += new
            unread += bad
            seen[str(path)] = {"size": offset + len(complete), "bytes": len(raw), "mtime": stat.st_mtime}
    return events, unread


def gh_json(args: list[str]) -> object | None:
    try:
        r = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except ValueError:
        return None


def ci_state(checks: list | None) -> str | None:
    if not checks:
        return None
    conclusions = [(c.get("conclusion") or c.get("state") or "").upper() for c in checks]
    statuses = [(c.get("status") or "").upper() for c in checks]
    if any(x in ("FAILURE", "CANCELLED", "TIMED_OUT", "ERROR", "ACTION_REQUIRED") for x in conclusions):
        return "red"
    if any(s and s != "COMPLETED" for s in statuses) or any(x in ("", "PENDING") for x in conclusions):
        return "running"
    return "green"


def repo_slug(b: Board, key: str) -> str | None:
    if "/" in key:
        return key
    if key in b.repos:
        return b.repos[key]
    return None


def sync_gh(ctx: Context, b: Board) -> tuple[list[dict], list[str]]:
    events, problems = [], []
    wanted: dict[str, list[Phase]] = {}
    for phase in b.phases.values():
        if phase.pr and not phase.landed:
            wanted.setdefault(phase.pr, []).append(phase)
    for blocker in all_blockers(b):
        kind, value = parse_target(blocker.target)
        if kind in ("pr", "ci") and satisfied_at(b, blocker.target)[0] is None:
            wanted.setdefault(f"{kind}:{value}" if kind == "ci" else value, [])
    for key, phases in wanted.items():
        if key.startswith("ci:"):
            run_id = key[3:]
            repo = next(iter(b.repos.values()), None) if "/" not in run_id else run_id.rsplit("/", 1)[0]
            data = gh_json(["run", "view", run_id.rsplit("/", 1)[-1], *(["-R", repo] if repo else []),
                            "--json", "status,conclusion,updatedAt"])
            if not isinstance(data, dict):
                problems.append(f"gh: cannot read run {run_id}")
                continue
            state = ci_state([data])
            old = b.prs.get(key)
            if old is None or old.ci != state:
                events.append(envelope("pr.state", key, {"ci": state}, ctx.now,
                                       at=from_utc_iso(data.get("updatedAt")) or ctx.now, by="sync:gh", prov="gh"))
            continue
        repo_key, _, number = key.partition("#")
        slug = repo_slug(b, repo_key)
        if not slug or not number.isdigit():
            problems.append(f"gh: no repository for {key}; board.py set --repos {repo_key}=owner/repo")
            continue
        data = gh_json(["pr", "view", number, "-R", slug, "--json",
                        "state,mergedAt,mergeCommit,statusCheckRollup"])
        if not isinstance(data, dict):
            problems.append(f"gh: cannot read {key}")
            continue
        state = (data.get("state") or "").lower() or None
        ci = ci_state(data.get("statusCheckRollup"))
        merged = from_utc_iso(data.get("mergedAt"))
        commit = (data.get("mergeCommit") or {}).get("oid")
        old = b.prs.get(key)
        if old is None or (old.state, old.ci) != (state, ci):
            payload = {"state": state, "ci": ci}
            if merged:
                payload["merged_at"] = when(merged)
            if commit:
                payload["commit"] = commit[:12]
            events.append(envelope("pr.state", key, payload, ctx.now, at=merged or ctx.now, by="sync:gh", prov="gh"))
        if state == "merged" and merged:
            for phase in phases:
                src = f"gh:{key}:merged"
                if src not in b.sources:
                    events.append(envelope("phase.land", phase.id, {"pr": key, "commit": (commit or "")[:12]},
                                           ctx.now, at=merged, by="sync:gh", prov="gh", src=src))
    return events, problems


def cmd_sync(ctx: Context, b: Board, args) -> int:
    both = not args.ledgers and not args.gh
    with locked(ctx.board_dir):
        log = read_log(ctx.board_dir)
        b = fold(log, ctx.board_dir.name)
        state = read_json(ctx.board_dir / SYNC, {})
        events, problems = [], []
        if args.ledgers or both:
            new, bad = sync_ledgers(ctx, b, state)
            events += new
            problems += bad
        if args.gh or both:
            new, bad = sync_gh(ctx, b)
            events += new
            problems += bad
        if not args.dry_run:
            append(ctx.board_dir, log, events)
            state["at"] = when(ctx.now)
            write_json(ctx.board_dir / SYNC, state)
    for event in events:
        if not ctx.quiet:
            ctx.out(f"{event['seq'] or '-'} {event['at']} {summary_line(event)}")
    for problem in problems:
        ctx.err(problem)
    ctx.out(f"sync: {len(events)} event{'s' if len(events) != 1 else ''}"
            + (" (dry run)" if args.dry_run else ""))
    return 0


# =================================================================================================
# Check and the hooks (design §7)
# =================================================================================================


@dataclasses.dataclass
class Signal:
    code: str
    severity: str  # stale | warn
    text: str


def silence_limit(b: Board, now: datetime.datetime) -> int:
    night = b.night
    if night and in_window(now, night["from"], night["to"]):
        return int(night["minutes"])
    return b.silence


def signals(board_dir: Path, b: Board, now: datetime.datetime, *, with_git: bool = True) -> list[Signal]:
    out: list[Signal] = []
    publish = read_json(board_dir / PUBLISH, {})
    unavailable = stamp(publish.get("unavailable_until"))
    tool_missing = unavailable is not None and unavailable > now
    if b.count and publish.get("published_hash") != b.hash:
        behind = b.seq - int(publish.get("published_seq") or 0)
        published_at = stamp(publish.get("at"))
        text = f"{behind} event{'s' if behind != 1 else ''} unpublished"
        if published_at:
            text += f" (page from {duration((now - published_at).total_seconds())} ago)"
        out.append(Signal("S1", "warn" if tool_missing else "stale", text))
    if tool_missing:
        out.append(Signal("S7", "warn", f"Artifact tool marked missing until {unavailable:%H:%M}; open {publish.get('out')}"))
    seen = read_json(board_dir / SYNC, {}).get("ledgers", {})
    drifted = []
    for phase in b.phases.values():
        for ledger in phase.ledgers:
            path = Path(ledger).expanduser()
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if seen.get(str(path), {}).get("bytes") != size:
                drifted.append(phase.id)
    if drifted:
        out.append(Signal("S2", "stale", f"ledger moved for {', '.join(sorted(set(drifted)))} — run board.py sync"))
    derive(b, now)
    running = [p for p in b.phases.values() if p.state == "running"]
    if running and b.last_logged:
        quiet = (now - b.last_logged).total_seconds()
        if quiet >= silence_limit(b, now) * 60:
            out.append(Signal("S3", "warn", f"no event for {duration(quiet)} while {len(running)} "
                                            f"phase{'s' if len(running) != 1 else ''} run"))
    for phase in b.phases.values():
        if phase.eta and not phase.landed and phase.eta < now:
            out.append(Signal("S4", "warn", f"{phase.id} overdue {duration((now - phase.eta).total_seconds())}"))
    for task in b.tasks.values():
        last = task.last_at or (task.start.at if task.start else None)
        if task.state == "running" and last and (now - last).total_seconds() >= LONG_TASK_HOURS * 3600:
            out.append(Signal("S5", "warn", f"{task.ref} running {duration((now - last).total_seconds())} with no event"))
    if with_git:
        branches = {p.branch: p for p in b.phases.values() if p.branch and not p.landed and not p.dropped}
        if branches:
            refs = git("for-each-ref", f"--format=%(refname:short) %(committerdate:format-local:{STAMP_FORMAT})",
                       "refs/heads/", cwd=board_dir) or ""
            for line in refs.splitlines():
                name, _, date = line.partition(" ")
                phase = branches.get(name)
                moved = stamp(date)
                if phase and moved and phase.last_at and moved > phase.last_at:
                    out.append(Signal("S6", "warn", f"{phase.id}'s branch moved at {moved:%m-%d %H:%M}, after its last event"))
    return out


def check_line(board_dir: Path, sigs: list[Signal], b: Board) -> str:
    texts = [s.text for s in sigs[:4]]
    publish = read_json(board_dir / PUBLISH, {})
    out = publish.get("out") or str(board_dir / DEFAULT_PAGE)
    run = "board.py sync && board.py render" if any(s.code == "S2" for s in sigs) else "board.py render"
    return (f"status-board: {' · '.join(texts)} — run: {run}, then publish {out} → "
            f"{publish.get('url') or NEW_ARTIFACT}")


def sessions_path(env: dict) -> Path:
    return state_dir(env) / "sessions.json"


def attach_session(env: dict, session: str | None, board_dir: Path, now: datetime.datetime) -> None:
    if not session:
        return
    path = sessions_path(env)
    sessions = read_json(path, {})
    stale = [k for k, v in sessions.items()
             if (now - (stamp(v.get("last_seen")) or now)).total_seconds() > ATTACH_HOURS * 3600 * 7]
    for key in stale:
        sessions.pop(key)
    publish = read_json(board_dir / PUBLISH, {})
    sessions[session] = {"board_dir": str(board_dir), "out_path": publish.get("out"), "last_seen": when(now)}
    write_json(path, sessions)


def attached_board(env: dict, session: str | None, now: datetime.datetime) -> Path | None:
    if not session:
        return None
    entry = read_json(sessions_path(env), {}).get(session)
    if not entry:
        return None
    seen = stamp(entry.get("last_seen"))
    if seen is None or (now - seen).total_seconds() > ATTACH_HOURS * 3600:
        return None
    path = Path(entry["board_dir"])
    return path if (path / EVENTS).exists() else None


def board_from_command(command: str, cwd: Path, env: dict) -> Path | None:
    """Which board a Bash command's board.py call used: -C, --board, STATUS_BOARD=, or the cwd."""
    try:
        words = shlex.split(command, comments=False)
    except ValueError:
        words = command.split()
    repo, board, board_env = cwd, None, None
    for i, word in enumerate(words):
        if word.startswith("STATUS_BOARD="):
            board_env = word.split("=", 1)[1]
        if word == "-C" and i + 1 < len(words):
            repo = Path(os.path.expanduser(words[i + 1]))
            if not repo.is_absolute():
                repo = cwd / repo
        if word == "--board" and i + 1 < len(words):
            board = words[i + 1]
        if word.startswith("--board="):
            board = word.split("=", 1)[1]
    scoped = dict(env)
    if board_env:
        scoped["STATUS_BOARD"] = board_env
    try:
        path = resolve_board(board, repo, scoped)
    except Refused:
        return None
    return path if (path / EVENTS).exists() else None


def urls_in(value) -> list[str]:
    if isinstance(value, str):
        return ARTIFACT_URL.findall(value)
    if isinstance(value, dict):
        return [u for v in value.values() for u in urls_in(v)]
    if isinstance(value, list):
        return [u for v in value for u in urls_in(v)]
    return []


def run_hook(mode: str, payload: dict, env: dict, now: datetime.datetime, out, err) -> int:
    session = payload.get("session_id")
    cwd = Path(payload.get("cwd") or os.getcwd())
    tool_input = payload.get("tool_input") or {}
    if mode == "post-bash":
        command = tool_input.get("command") or ""
        if "board.py" not in command:
            return 0
        board_dir = board_from_command(command, cwd, env)
        if board_dir is not None:
            attach_session(env, session, board_dir, now)
        return 0
    if mode == "post-artifact":
        file_path = tool_input.get("file_path")
        if not file_path:
            return 0
        file_path = str(Path(file_path).expanduser().resolve())
        candidates = []
        attached = attached_board(env, session, now)
        if attached:
            candidates.append(attached)
        candidates += [Path(v["board_dir"]) for v in read_json(sessions_path(env), {}).values()]
        for board_dir in candidates:
            publish = read_json(board_dir / PUBLISH, {})
            outs = {str(Path(p).expanduser().resolve()) for p in (publish.get("out"), publish.get("path")) if p}
            if file_path in outs:
                urls = ([tool_input["url"]] if tool_input.get("url") else []) or urls_in(payload.get("tool_response"))
                record_publish(board_dir, Path(file_path), urls[0] if urls else None, now)
                return 0
        return 0
    board_dir = attached_board(env, session, now)
    if board_dir is None:
        return 0
    if mode == "stop" and payload.get("stop_hook_active"):
        return 0
    b = fold(read_log(board_dir), board_dir.name)
    sigs = signals(board_dir, b, now, with_git=(mode != "stop"))
    if not sigs:
        return 0
    line = check_line(board_dir, sigs, b)
    if mode == "prompt":
        out(line)
        return 0
    if any(s.severity == "stale" for s in sigs):
        out(json.dumps({"decision": "block", "reason": line}))
    else:
        out(json.dumps({"systemMessage": line}))
    return 0


def cmd_check(ctx: Context, args, stdin) -> int:
    if args.hook:
        try:
            payload = json.loads(stdin.read() or "{}")
        except ValueError:
            payload = {}
        try:
            return run_hook(args.hook, payload, ctx.env, ctx.now, ctx.out, ctx.err)
        except Exception as exc:  # a hook never breaks the session: report and stay silent
            ctx.err(f"status-board hook: {exc}")
            return 0
    b = fold(read_log(ctx.board_dir), ctx.board_dir.name)
    sigs = signals(ctx.board_dir, b, ctx.now)
    if args.json:
        ctx.out(json.dumps({"schema": SCHEMA, "seq": b.seq, "hash": b.hash,
                            "signals": [dataclasses.asdict(s) for s in sigs]}))
    elif sigs:
        ctx.out(check_line(ctx.board_dir, sigs, b))
    return 0


# =================================================================================================
# Reading: status, graph, log
# =================================================================================================


def cmd_status(ctx: Context, b: Board, args) -> int:
    derive(b, ctx.now)
    phases = [p for p in b.phases.values() if not p.dropped]
    if args.phase:
        phase = require_phase(b, args.phase)
        done, total = counts(b, phase)
        ctx.out(f"{phase.id} {phase.name}: {phase.state} {done}/{total} · active {short_hours(phase.active)}")
        for task in (b.tasks[r] for r in phase.tasks):
            if task.state in ("running", "blocked", "ready"):
                ctx.out(f"  {task.ref} {task.state}: {task.title}")
        return 0
    landed = sum(1 for p in phases if p.landed)
    done = total = 0
    for p in phases:
        d, t = counts(b, p)
        done, total = done + d, total + t
    ctx.out(f"{b.title}: {landed}/{len(phases)} phases landed · {done}/{total} tasks · elapsed "
            f"{duration(b.elapsed)} · agent-hours {short_hours(b.agent)}")
    by_state: dict[str, list[str]] = {}
    for p in phases:
        by_state.setdefault(p.state, []).append(p.id)
    for state in ("running", "blocked", "ready"):
        if by_state.get(state):
            ctx.out(f"{state}: {' '.join(by_state[state])}")
    owner = [bl for bl in b.all_blockers if bl.cleared is None and bl.target.startswith("owner:")]
    if owner:
        ctx.out("waiting on you: " + "; ".join(f"{bl.id} {bl.target[6:]} ({bl.holder})" for bl in owner))
    sigs = signals(ctx.board_dir, b, ctx.now, with_git=False)
    if sigs:
        ctx.out("staleness: " + " · ".join(s.text for s in sigs))
    return 0


def cmd_graph(ctx: Context, b: Board, args) -> int:
    derive(b, ctx.now)
    phases = [require_phase(b, args.phase)] if args.phase else list(b.phases.values())
    for p in phases:
        waits = ", ".join(f"{bl.target}" + ("" if b.phase_of(bl.holder) is p and bl.holder == p.id else f" ({bl.holder})")
                          for bl in p.waits_on) or "—"
        ctx.out(f"{p.id} [{p.state}] waits on: {waits} · unblocks: {', '.join(p.unblocks) or '—'}")
    return 0


def cmd_log(ctx: Context, log: Log, args) -> int:
    events = [e for e in log.events if not args.ref or str(e.get("ref") or "").split(".")[0] == args.ref
              or e.get("ref") == args.ref]
    for e in events[-args.tail:]:
        ctx.out(f"{e['seq']:>5} {e.get('at')} {e.get('by', ''):<11} {summary_line(e)}")
    return 0


# =================================================================================================
# The command line
# =================================================================================================


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-C", dest="directory", metavar="REPO", default=argparse.SUPPRESS,
                        help="run as if started in REPO (like git -C)")
    common.add_argument("--board", default=argparse.SUPPRESS, help="board name, or a board directory")
    common.add_argument("--at", default=argparse.SUPPRESS, metavar="TIME",
                        help="when it happened, YYYY-MM-DD HH:MM:SS (default: now)")
    common.add_argument("--commit", default=argparse.SUPPRESS, metavar="REV",
                        help="when it happened: that commit's author date")
    common.add_argument("--quiet", action="store_true", default=argparse.SUPPRESS)
    p = argparse.ArgumentParser(prog="board.py", parents=[common],
                                description="status-board 2.0: log an event, render the page, check staleness.")
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def cmd(name: str, helptext: str, *aliases: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=helptext, parents=[common], aliases=list(aliases))

    c = cmd("init", "create a board")
    c.add_argument("name")
    c.add_argument("--title", required=True)
    c.add_argument("--summary")
    c.add_argument("--repo", help="the gh repository key of this board's own repository")
    c = cmd("set", "set board-wide values")
    c.add_argument("--title")
    c.add_argument("--summary")
    c.add_argument("--repo")
    c.add_argument("--repos", help="key=owner/repo,…")
    c.add_argument("--silence", help="no-event warning threshold, e.g. 90m")
    c.add_argument("--night", help="a longer threshold at night, e.g. 22:30-08:00=4h")
    c = cmd("phase", "add or change a phase")
    c.add_argument("action", choices=("add", "set"))
    c.add_argument("id")
    c.add_argument("name", nargs="?")
    c.add_argument("--goal")
    c.add_argument("--plan", action="append")
    c.add_argument("--repo")
    c.add_argument("--branch")
    c.add_argument("--worktree")
    c.add_argument("--needs", help="P5,P7")
    c.add_argument("--group", choices=("side",))
    c.add_argument("--order", type=int)
    c.add_argument("--pr", help="repo#n, e.g. isoline#32")
    c.add_argument("--eta", help="YYYY-MM-DD HH:MM:SS")
    c.add_argument("--ledger", action="append")
    c = cmd("import-plan", "import a phase's tasks from its plan")
    c.add_argument("phase")
    c.add_argument("plan", nargs="?")
    c.add_argument("--apply", action="store_true")
    c = cmd("start", "a task dispatched")
    c.add_argument("ref")
    c.add_argument("--extra", nargs="?", const="", metavar="TITLE",
                   help="pre-flight, rebase or merge work: counts in time, not in N/M")
    c.add_argument("--title")
    for name, helptext in (("report", "a task's first report: implement ends"),):
        c = cmd(name, helptext)
        c.add_argument("ref")
    c = cmd("fix", "a fix round begins")
    c.add_argument("ref")
    c.add_argument("--round", type=int)
    c = cmd("done", "a task complete")
    c.add_argument("ref")
    c.add_argument("--note")
    c.add_argument("--fix-rounds", type=int)
    c.add_argument("--start-too", action="store_true")
    c = cmd("step", "a step of a task begins")
    c.add_argument("ref")
    c.add_argument("step")
    c.add_argument("title")
    c.add_argument("--kind", choices=STEP_KINDS)
    c = cmd("step-done", "a step complete")
    c.add_argument("ref")
    c.add_argument("step")
    c.add_argument("--note")
    c = cmd("commits", "a task's (or step's) commits: first, last, count")
    c.add_argument("ref")
    c.add_argument("step_or_range")
    c.add_argument("range", nargs="?")
    c = cmd("note", "where a phase or task is")
    c.add_argument("ref")
    c.add_argument("text")
    c = cmd("idle", "a stall, found now")
    c.add_argument("ref")
    c.add_argument("what")
    c.add_argument("--since", required=True)
    c = cmd("block", "a blocker: --on P7 | P8.F1 | pr:repo#n | ci:ID | owner:TEXT | ext:TEXT")
    c.add_argument("ref")
    c.add_argument("what")
    c.add_argument("--on", required=True)
    c = cmd("unblock", "clear an owner, ext or wrong blocker")
    c.add_argument("id")
    c.add_argument("--note")
    c = cmd("answer", "answer an owner blocker")
    c.add_argument("id")
    c.add_argument("text")
    c = cmd("land", "a phase merged")
    c.add_argument("phase")
    c.add_argument("--pr")
    c = cmd("drop", "a task or phase dropped")
    c.add_argument("ref")
    c.add_argument("why")
    c = cmd("decide", "a decision")
    c.add_argument("text")
    c.add_argument("--by", dest="by_whom", default="owner", choices=("owner", "ruling", "controller"))
    c.add_argument("--phase")
    c = cmd("followup", "add or close a follow-up")
    c.add_argument("action", choices=("add", "close"))
    c.add_argument("text", help="the text (add) or F<n> (close)")
    c.add_argument("--phase")
    c.add_argument("--note")
    c = cmd("undo", "retract an event")
    c.add_argument("seq", type=int)
    c.add_argument("why")
    c = cmd("sync", "reconcile ledgers and GitHub")
    c.add_argument("--ledgers", action="store_true")
    c.add_argument("--gh", action="store_true")
    c.add_argument("--dry-run", action="store_true")
    c = cmd("status", "six lines: where the run stands")
    c.add_argument("phase", nargs="?")
    c = cmd("graph", "waits-on and unblocks")
    c.add_argument("phase", nargs="?")
    c = cmd("log", "the events")
    c.add_argument("--tail", type=int, default=20)
    c.add_argument("--ref")
    c = cmd("render", "write the page")
    c.add_argument("--out")
    c = cmd("published", "record a publish (the PostToolUse hook does this)")
    c.add_argument("--url")
    c.add_argument("--path")
    c.add_argument("--unavailable", action="store_true")
    c.add_argument("--minutes", type=int, default=UNAVAILABLE_MINUTES)
    c = cmd("check", "is the page current?")
    c.add_argument("--hook", choices=("prompt", "stop", "post-bash", "post-artifact"))
    c.add_argument("--json", action="store_true")
    c = cmd("attach", "attach this session to the board explicitly")
    c.add_argument("--session")
    c.add_argument("--out")
    c = cmd("import", "populate the board from plans, ledgers, logs and GitHub", "migrate")
    c.add_argument("--plans")
    c.add_argument("--match", default="*")
    c.add_argument("--roadmap")
    c.add_argument("--discover")
    c.add_argument("--lanes")
    c.add_argument("--status")
    c.add_argument("--times")
    c.add_argument("--gh")
    c.add_argument("--dry-run", action="store_true")
    c.add_argument("--report")
    c.add_argument("--ack", type=int)
    return p


EVENT_COMMANDS: dict[str, Callable] = {
    "init": cmd_init, "set": cmd_set, "phase": cmd_phase, "import-plan": cmd_import_plan,
    "start": cmd_start, "report": cmd_report, "fix": cmd_fix, "done": cmd_done, "step": cmd_step,
    "step-done": cmd_step_done, "commits": cmd_commits, "note": cmd_note, "idle": cmd_idle,
    "block": cmd_block, "unblock": cmd_unblock, "answer": cmd_answer, "land": cmd_land,
    "drop": cmd_drop, "decide": cmd_decide, "followup": cmd_followup,
}
LANE_COMMANDS = frozenset({"note", "block"})  # owner ruling 2: lanes may only note and block


def auto_render(ctx: Context) -> None:
    publish = read_json(ctx.board_dir / PUBLISH, {})
    out = publish.get("out")
    b = fold(read_log(ctx.board_dir), ctx.board_dir.name)
    if out:
        render_to(ctx.board_dir, b, Path(out), ctx.now)
    line = publish_line(ctx.board_dir, b)
    if line:
        ctx.out(line)


def main(argv: list[str] | None = None, *, clock: Clock = system_clock, env: dict | None = None,
         stdin=None, stdout=None, stderr=None) -> int:
    env = dict(os.environ if env is None else env)
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    stdin = stdin or sys.stdin

    def out(text: str) -> None:
        print(text, file=stdout)

    def err(text: str) -> None:
        print(text, file=stderr)

    argv = list(sys.argv[1:] if argv is None else argv)
    # Hooks first and cheapest: an unattached session costs one small file read.
    if argv[:2] == ["check", "--hook"] and len(argv) >= 3:
        args = argparse.Namespace(hook=argv[2], json=False)
        ctx = Context(Path("."), Path("."), clock(), None, False, None, "hook", env, out, err)
        return cmd_check(ctx, args, stdin)
    parser = build_parser()
    try:
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(stdout):
            args = parser.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    command = {"migrate": "import"}.get(args.command, args.command)
    for name in ("directory", "board", "at", "commit", "quiet"):  # globals may come before or after COMMAND
        if getattr(args, name, None) in (None, False):
            with contextlib.suppress(AttributeError):
                delattr(args, name)
    repo = Path(os.path.expanduser(getattr(args, "directory", "."))).resolve()
    now = clock()
    try:
        at = None
        at_given = hasattr(args, "at") or hasattr(args, "commit")
        if hasattr(args, "at") and hasattr(args, "commit"):
            raise UsageError("--at and --commit are exclusive")
        if hasattr(args, "at"):
            at = stamp(args.at)
            if at is None:
                raise Refused(f"--at '{args.at}' is not YYYY-MM-DD HH:MM:SS (seconds included)")
        commit = getattr(args, "commit", None)
        if commit:
            at = commit_date(commit, repo)
            if at is None and command != "land":
                raise Refused(f"git cannot read commit {commit} in {repo}")
            at_given = at is not None
        if command == "init":
            base = common_dir(repo)
            if hasattr(args, "board") and ("/" in args.board or Path(args.board).is_dir()):
                board_dir = Path(args.board).expanduser().resolve()
            elif base is None:
                raise Refused(f"{repo} is not inside a git repository; pass -C REPO or --board DIR")
            else:
                board_dir = base / STORE_DIR / args.name
                boards = read_json(base / STORE_DIR / BOARDS, {})
                if not boards.get("default"):
                    write_json(base / STORE_DIR / BOARDS, {**boards, "default": args.name})
        else:
            board_dir = resolve_board(getattr(args, "board", None), repo, env)
            if not (board_dir / EVENTS).exists() and command not in ("check",):
                raise Refused(f"no board at {board_dir}; run: board.py init NAME --title TITLE")
        by = env.get("STATUS_BOARD_BY", "controller")
        if by not in WRITERS:
            raise UsageError(f"STATUS_BOARD_BY is one of {', '.join(WRITERS)}")
        ctx = Context(board_dir, repo, now, at, at_given, commit, by, env, out, err,
                      getattr(args, "quiet", False), env.get("CLAUDE_SESSION_ID"))
        if command in EVENT_COMMANDS:
            if by == "lane" and command not in LANE_COMMANDS:
                raise Refused(f"a lane session may only note and block; the controller logs {command}")
            with locked(board_dir):
                log = read_log(board_dir)
                b = fold(log, board_dir.name)
                events = EVENT_COMMANDS[command](ctx, b, args)
                append(board_dir, log, events)
            for event in events:
                if not ctx.quiet:
                    out(f"{event['seq']} {event['at']} {summary_line(event)}")
            if events:
                auto_render(ctx)
            return 0
        if command == "undo":
            with locked(board_dir):
                log = read_log(board_dir)
                events = cmd_undo(ctx, fold(log, board_dir.name), args, log)
                append(board_dir, log, events)
            out(f"{events[0]['seq']} {events[0]['at']} undo {args.seq}")
            auto_render(ctx)
            return 0
        if command == "sync":
            rc = cmd_sync(ctx, None, args)
            auto_render(ctx)
            return rc
        if command == "check":
            return cmd_check(ctx, args, stdin)
        log = read_log(board_dir)
        for problem in log.problems:
            err(f"warning: {problem}")
        b = fold(log, board_dir.name)
        if command == "status":
            return cmd_status(ctx, b, args)
        if command == "graph":
            return cmd_graph(ctx, b, args)
        if command == "log":
            return cmd_log(ctx, log, args)
        if command == "render":
            publish = read_json(board_dir / PUBLISH, {})
            target = Path(args.out).expanduser().resolve() if args.out else Path(publish.get("out") or board_dir / DEFAULT_PAGE)
            size = render_to(board_dir, b, target, now)
            if args.out or not publish.get("out"):
                with locked(board_dir):
                    publish = read_json(board_dir / PUBLISH, {})
                    publish["out"] = str(target)
                    write_json(board_dir / PUBLISH, publish)
            attach_session(env, ctx.session, board_dir, now)
            line = publish_line(board_dir, b)
            out(line or f"rendered {target} ({size // 1024} KB, seq {b.seq}); published")
            return 0
        if command == "published":
            if args.unavailable:
                with locked(board_dir):
                    publish = read_json(board_dir / PUBLISH, {})
                    publish["unavailable_until"] = when(now + datetime.timedelta(minutes=args.minutes))
                    write_json(board_dir / PUBLISH, publish)
                out(f"published: the Artifact tool is marked missing until {publish['unavailable_until']}")
                return 0
            publish = read_json(board_dir / PUBLISH, {})
            path = Path(args.path or publish.get("out") or board_dir / DEFAULT_PAGE)
            if not path.is_file():
                raise Refused(f"no page at {path}; run board.py render")
            record = record_publish(board_dir, path, args.url, now)
            out(f"published: seq {record['published_seq']} → {record.get('url') or '(no url yet)'}")
            return 0
        if command == "attach":
            if args.out:
                with locked(board_dir):
                    publish = read_json(board_dir / PUBLISH, {})
                    publish["out"] = str(Path(args.out).expanduser().resolve())
                    write_json(board_dir / PUBLISH, publish)
            attach_session(env, args.session or ctx.session, board_dir, now)
            out(f"attached {args.session or ctx.session or '(no session id)'} to {board_dir}")
            return 0
        if command == "import":
            import importer  # noqa: PLC0415
            rc = importer.run(ctx, args)
            if not args.dry_run:
                auto_render(ctx)
            return rc
        raise UsageError(f"unknown command {command}")
    except Refused as exc:
        err(f"refused: {exc}")
        return 1
    except UsageError as exc:
        err(f"usage: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
