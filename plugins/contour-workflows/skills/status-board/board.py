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
import functools
import hashlib
import json
import os
import re
import shlex
import statistics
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
STATE = "state.json"
BOARDS = "boards.json"
DEFAULT_PAGE = "board.html"
LOCAL_MODE = "local"
NOTE_LIMIT = 600
LINE_LIMIT = 4000
ATTACH_HOURS = 24
UNAVAILABLE_MINUTES = 60
LONG_TASK_HOURS = 8
LONG_STEP_HOURS = 6          # a step running longer than this, or 3x its phase's median step, is flagged
LONG_STEP_FACTOR = 3
LONG_STEP_SAMPLES = 3        # finished steps a phase needs before its median counts
LONG_BLOCK_HOURS = 12        # an explicit block open longer than this is flagged
GH_CACHE = "gh-cache.json"   # until-/tracks- lookups: one gh call per item and hour at most
GH_CACHE_MINUTES = 60
PUBLISH_LAG_MINUTES = 30     # the post-bash reminder: a page this far behind its newest event
ACTIVE_HOURS = 24
DEFAULT_SILENCE_MINUTES = 90
DEFAULT_IDLE_MINUTES = 180   # S12: a running phase's worktree with no process and no git change this long
NIGHT_IDLE_MINUTES = 480     # ... inside the board's night window
MOVED_MINUTES = 60           # S13: a branch that moved this recently is work in progress
SAID_MINUTES = 60            # the hooks say S13 at most once per phase in this long
SHELLS = frozenset({"bash", "sh", "dash", "zsh", "fish", "ksh", "tcsh", "csh", "nu", "xonsh"})  # idle in a tree, not work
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

# Step kinds colour the timeline. A fix round opens a step of kind "fix". The first is the default:
# a step whose id names no other kind implements.
STEP_KINDS = ("implement", "review", "fix", "gate", "ci", "merge")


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


class Busy(Exception):
    """The lock is held and the caller would not wait for it (a hook)."""


@contextlib.contextmanager
def locked(board_dir: Path, wait: bool = True):
    """The board's writer lock. wait=False raises Busy at once instead of waiting: hooks never wait."""
    with lock_file(board_dir / LOCK, wait):
        yield


@contextlib.contextmanager
def lock_file(path: Path, wait: bool = True):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        if os.name == "nt":  # pragma: no cover - exercised on Windows only
            import msvcrt
            import time
            for _ in range(600 if wait else 1):
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
            else:
                if not wait:
                    raise Busy(str(path))
                raise Refused("the board is locked by another writer")
        else:
            import fcntl
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError as exc:
                raise Busy(str(path)) from exc
        yield
    finally:
        if os.name == "nt":  # pragma: no cover
            import msvcrt
            with contextlib.suppress(OSError):
                os.lseek(fd, 0, 0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        os.close(fd)


class Log:
    """The complete lines of events.jsonl. `length` and `hash` key the fold cache; the events are parsed
    on first use, so a cache hit never parses the log."""

    def __init__(self, events: list[dict] | None = None, hash: str = "", problems: list[str] | None = None,
                 raw: bytes | None = None) -> None:
        self._raw = raw
        self._events = events
        self._problems = problems or []
        self.hash = hash
        self.length = len(raw) if raw is not None else 0

    @property
    def events(self) -> list[dict]:
        if self._events is None:
            self._events = []
            for number, line in enumerate((self._raw or b"").splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                    if not isinstance(event, dict) or not isinstance(event.get("seq"), int):
                        raise ValueError("not an event")
                    self._events.append(event)
                except ValueError as exc:
                    self._problems.append(f"{EVENTS}:{number}: {exc}")
        return self._events

    @property
    def problems(self) -> list[str]:
        return self._problems if self.events is not None else []  # parsing the events is what finds them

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
    return Log(hash=hashlib.sha256(complete).hexdigest()[:16], raw=complete)


def _read_at(fd: int, size: int, offset: int) -> bytes:
    os.lseek(fd, offset, os.SEEK_SET)  # os.pread is POSIX-only
    parts = []
    while size > 0:
        part = os.read(fd, size)
        if not part:
            break
        parts.append(part)
        size -= len(part)
    return b"".join(parts)


def _torn_tail(fd: int) -> tuple[int, bytes]:
    """Where the last complete line ends, and the bytes after it (a writer that died mid-line)."""
    size = os.fstat(fd).st_size
    end = size
    while end > 0:
        start = max(0, end - 8192)
        cut = _read_at(fd, end - start, start).rfind(b"\n")
        if cut >= 0:
            keep = start + cut + 1
            return keep, _read_at(fd, size - keep, keep)
        end = start
    return 0, _read_at(fd, size, 0)


def append(board_dir: Path, log: Log, events: list[dict]) -> list[dict]:
    """Numbers and writes events after log (which must have been read under the lock).

    Crash-safe: a torn last line (a writer that died mid-line; under the lock nobody else is writing) is
    cut off first and recorded as a gap holding the bytes it lost, and a short os.write is continued."""
    newer = [e.get("schema", 0) for e in log.events if e.get("schema", 0) > SCHEMA]
    if newer:
        raise Refused(f"this store was written by schema {max(newer)}; this board.py writes schema "
                      f"{SCHEMA} — use the newer plugin version")
    if not events:
        return []
    fd = os.open(board_dir / EVENTS, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        keep, lost = _torn_tail(fd)
        if lost:
            events = [torn_gap(log, lost, events[0]), *events]
        seq = log.seq
        lines = []
        for event in events:
            seq += 1
            event["seq"] = seq
            line = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
            if len(line.encode()) > LINE_LIMIT:
                raise Refused(f"event too long ({len(line)} bytes); shorten its text")
            lines.append(line + "\n")
        if lost:  # only once every line is known to fit: a refused append leaves the torn bytes to the next
            os.ftruncate(fd, keep)
        data = memoryview("".join(lines).encode())
        while data:
            data = data[os.write(fd, data):]
        os.fsync(fd)
    finally:
        os.close(fd)
    with contextlib.suppress(OSError):
        (board_dir / STATE).unlink()  # the fold cache keys on the log; an append retires it
    return events


def torn_gap(log: Log, lost: bytes, first: dict) -> dict:
    """The gap that records a cut torn line, with the bytes it lost (shortened), stamped like `first`."""
    ids = [int(e["data"]["id"]) for e in log.events
           if e.get("type") == "import.unresolved" and str((e.get("data") or {}).get("id", "")).isdigit()]
    preview = lost[:300].decode("utf-8", "replace")
    text = f"store: a torn last line ({len(lost)} bytes, from a writer that died mid-line) was cut: {preview!r}"
    now = stamp(first.get("logged")) or system_clock()
    return envelope("import.unresolved", None, {"id": str(max(ids, default=0) + 1), "text": text}, now,
                    by=first.get("by") or "controller")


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
class Park:
    """A lane set aside on purpose (a night rule, a wait for the owner): its time counts as idle."""
    since: datetime.datetime
    until: str = ""
    why: str = ""
    end: datetime.datetime | None = None


def parked(parks: list) -> Park | None:
    """The park still in force, if any."""
    return parks[-1] if parks and parks[-1].end is None else None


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
    parks: list = dataclasses.field(default_factory=list)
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
    milestones: list = dataclasses.field(default_factory=list)  # [name, gate task id]: P21a ends at P21.14
    created: datetime.datetime | None = None
    landed: Timed | None = None
    land_pr: str | None = None
    land_commit: str | None = None
    dropped: str | None = None
    tasks: list = dataclasses.field(default_factory=list)  # task refs, plan order then extras
    notes: list = dataclasses.field(default_factory=list)
    idles: list = dataclasses.field(default_factory=list)
    parks: list = dataclasses.field(default_factory=list)
    last_at: datetime.datetime | None = None
    # derived
    state: str = "queued"
    parked_spans: list = dataclasses.field(default_factory=list)  # Idle spans of its own and its tasks' parks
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
    until: str | None = None      # the release condition, as the page shows it
    until_ref: str | None = None  # "pr:owner/repo#N" | "issue:owner/repo#N": tick closes the block when met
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
    tracks: str | None = None  # "owner/repo#N": tick closes it when that PR merges or the issue closes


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
    idle_limit: int = DEFAULT_IDLE_MINUTES
    night: dict | None = None
    top: list = dataclasses.field(default_factory=list)  # the phases the owner named top priority
    top_why: str = ""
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

    def milestone_phase(self, name: str) -> Phase | None:
        """The phase that holds the milestone `name`, if any."""
        return next((p for p in self.phases.values() if any(m[0] == name for m in p.milestones)), None)

    def resolve(self, ref: str) -> str:
        """`ref` with a milestone name in its phase part replaced by its phase's id: P21a → P21, P21a.14 → P21.14."""
        head, dot, rest = ref.partition(".")
        owner = None if head in self.phases else self.milestone_phase(head)
        return f"{owner.id}{dot}{rest}" if owner else ref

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


# The entities a cached fold holds, by name (the fold cache's tags).
CACHE_TYPES: dict[str, type] = {cls.__name__: cls for cls in (Timed, Note, Idle, Park, Step, Task, Phase, Blocker, Decision,
                                                               FollowUp, PullRequest, Gap, Board)}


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
    if "idle_limit" in d:
        b.idle_limit = int(d["idle_limit"])
    if "top" in d:
        b.top = list(d["top"])
        b.top_why = d.get("top_why") or ""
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
    for name, gate in d.get("milestones") or []:  # merged by name; an empty gate removes one
        phase.milestones = [m for m in phase.milestones if m[0] != name] + ([[name, gate]] if gate else [])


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
    b.blockers[blocker_id] = Blocker(blocker_id, e["ref"], d["on"], d.get("what", ""), at,
                                     until=d.get("until"), until_ref=d.get("until_ref"))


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
    b.followups[followup_id] = FollowUp(followup_id, d.get("text", ""), at, d.get("phase"), tracks=d.get("tracks"))


def _followup_close(b: Board, e: dict, at, d: dict) -> None:
    followup = b.followups.get(e["ref"])
    if followup is not None:
        followup.closed = at
        followup.note = d.get("note")


def parkable(b: Board, ref: str) -> Phase | Task | None:
    return b.tasks.get(ref) if TASK_REF.match(ref) else b.phases.get(ref)


def _park(b: Board, e: dict, at, d: dict) -> None:
    owner = parkable(b, str(e.get("ref") or ""))
    if owner is not None and parked(owner.parks) is None:
        owner.parks.append(Park(at, d.get("until") or "", d.get("why") or ""))


def _unpark(b: Board, e: dict, at, d: dict) -> None:
    owner = parkable(b, str(e.get("ref") or ""))
    current = parked(owner.parks) if owner is not None else None
    if current is not None:
        current.end = max(at, current.since)


# Work logged on a parked ref (or its phase, or its tasks) ends the park: a lane that moves is not parked.
UNPARKING_TYPES = frozenset({"task.start", "task.report", "task.fix", "task.done", "task.step", "task.step-done", "note"})


def unpark_on_activity(b: Board, ref: str, at: datetime.datetime) -> None:
    phase = b.phase_of(ref)
    if phase is None:
        return
    related = [phase] + [b.tasks[r] for r in phase.tasks if r == ref or ref == phase.id]
    for owner in related:
        current = parked(owner.parks)
        if current is not None:
            current.end = max(at, current.since)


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
    "park": _park, "unpark": _unpark,
    "undo": lambda *a: None,
}


def step_kind(step_id: str) -> str:
    lowered = step_id.lower()
    return next((kind for kind in STEP_KINDS[1:] if kind in lowered), STEP_KINDS[0])


def fold(log: Log, name: str = "", cache: Path | None = None, *, close: bool = True) -> Board:
    """The board the log describes. With `cache` (a board dir), state.json answers when its key, the log's
    length and hash, matches; it is only ever a cache (design §3.1, §5): anything else folds afresh.

    close=False leaves a landed phase's open tasks open (close_landed): the importer reasons about what its
    sources say, not about what a landing implies."""
    if cache is not None and close:
        cached = read_cache(cache, log, name)
        if cached is not None:
            return cached
    b = _fold(log, name)
    if close:
        close_landed(b)
    if cache is not None and close:
        write_cache(cache, log, name, b)
    return b


def _fold(log: Log, name: str) -> Board:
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
        if ref and e.get("type") in UNPARKING_TYPES:
            unpark_on_activity(b, str(ref), at)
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


def close_landed(b: Board) -> None:
    """A landed phase closes everything it still holds at its landing (mistakes B4). Part of the fold, so
    a blocker on such a task is judged against its closed end on the first derive."""
    for phase in b.phases.values():
        if phase.landed is None:
            continue
        for ref in phase.tasks:
            task = b.tasks[ref]
            if task.end is None and not task.dropped and (task.in_plan or task.start):
                prov = phase.landed.prov if task.start else "inferred"
                task.end = Timed(max(phase.landed.at, task.start.at) if task.start else phase.landed.at, prov)
            _close_steps(task, phase.landed.at)


# The fold cache (state.json): the folded board, keyed by the log it came from. Every entity is a dataclass
# of plain values (CACHE_TYPES), so a tagged JSON form round-trips it exactly.


def _encode(value):
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {"@": type(value).__name__, **{f.name: _encode(getattr(value, f.name)) for f in dataclasses.fields(value)}}
    if isinstance(value, datetime.datetime):
        return {"@t": value.isoformat()}
    if isinstance(value, (set, frozenset)):
        return {"@s": [_encode(v) for v in value]}
    if isinstance(value, tuple):
        return {"@u": [_encode(v) for v in value]}
    if isinstance(value, dict):
        return {"@d": [[_encode(k), _encode(v)] for k, v in value.items()]}
    if isinstance(value, list):
        return [_encode(v) for v in value]
    return value


def _decode(value):
    if isinstance(value, list):
        return [_decode(v) for v in value]
    if not isinstance(value, dict):
        return value
    if "@" in value:
        return CACHE_TYPES[value["@"]](**{k: _decode(v) for k, v in value.items() if k != "@"})
    if "@t" in value:
        return datetime.datetime.fromisoformat(value["@t"])
    if "@s" in value:
        return {_decode(v) for v in value["@s"]}
    if "@u" in value:
        return tuple(_decode(v) for v in value["@u"])
    if "@d" in value:
        return {_decode(k): _decode(v) for k, v in value["@d"]}
    raise ValueError("not a cached value")


@functools.lru_cache(maxsize=None)
def code_version() -> str:
    """This board.py's own hash: a fold cached by other code is not this code's fold, schema or not."""
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]


def read_cache(board_dir: Path, log: Log, name: str) -> Board | None:
    entry = read_json(board_dir / STATE, {})
    key = (entry.get("schema"), entry.get("code"), entry.get("length"), entry.get("hash"), entry.get("name")) \
        if isinstance(entry, dict) else None
    if key != (SCHEMA, code_version(), log.length, log.hash, name):
        return None
    try:
        board = _decode(entry["board"])
    except (KeyError, TypeError, ValueError):
        return None
    return board if isinstance(board, Board) else None


def write_cache(board_dir: Path, log: Log, name: str, b: Board) -> None:
    """Best effort: a cache that cannot be written is simply not there."""
    with contextlib.suppress(OSError):
        tmp = board_dir / f".{STATE}.{os.getpid()}.tmp"
        tmp.write_text(json.dumps({"schema": SCHEMA, "code": code_version(), "length": log.length, "hash": log.hash, "name": name,
                                   "board": _encode(b)}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, board_dir / STATE)


def load(board_dir: Path) -> Board:
    """The board in `board_dir`, through its fold cache."""
    return fold(read_log(board_dir), board_dir.name, board_dir)




# =================================================================================================
# Derived state: blockers, states, metrics, the graph (design §3.4, §3.5)
# =================================================================================================


def _never_met(b: Board, value: str) -> tuple[datetime.datetime | None, str]:
    return None, ""


def _phase_met(b: Board, value: str) -> tuple[datetime.datetime | None, str]:
    phase = b.phases.get(value)
    return (phase.landed.at, f"{value} merge") if phase and phase.landed else (None, "")


def _task_met(b: Board, value: str) -> tuple[datetime.datetime | None, str]:
    task = b.tasks.get(value)
    return (task.end.at, f"{value} done") if task and task.end else (None, "")


def _pr_met(b: Board, value: str) -> tuple[datetime.datetime | None, str]:
    pr = b.prs.get(value)
    return (pr.merged, f"PR {value} merge") if pr and pr.state == "merged" else (None, "")


def _ci_met(b: Board, value: str) -> tuple[datetime.datetime | None, str]:
    pr = b.prs.get(f"ci:{value}")
    return (pr.at, f"CI {value} green") if pr and pr.ci == "green" else (None, "")


def _ci_query(b: Board, run_id: str) -> list[str] | str:
    repo = next(iter(b.repos.values()), None) if "/" not in run_id else run_id.rsplit("/", 1)[0]
    return ["run", "view", run_id.rsplit("/", 1)[-1], *(["-R", repo] if repo else []), "--json", "status,conclusion,updatedAt"]


def _pr_query(b: Board, key: str) -> list[str] | str:
    repo_key, _, number = key.partition("#")
    slug = repo_slug(b, repo_key)
    if not slug or not number.isdigit():
        return f"gh: no repository for {key}; board.py set --repos {repo_key}=owner/repo"
    return ["pr", "view", number, "-R", slug, "--json", "state,mergedAt,mergeCommit,statusCheckRollup"]


def _ci_events(ctx: Context, b: Board, key: str, data: dict, phases: list[Phase]) -> list[dict]:
    old = b.prs.get(key)
    state = ci_state([data])
    if old is not None and old.ci == state:
        return []
    return [envelope("pr.state", key, {"ci": state}, ctx.now,
                     at=from_utc_iso(data.get("updatedAt")) or ctx.now, by="sync:gh", prov="gh")]


def _pr_events(ctx: Context, b: Board, key: str, data: dict, phases: list[Phase]) -> list[dict]:
    old = b.prs.get(key)
    events = []
    state = (data.get("state") or "").lower() or None
    ci = ci_state(data.get("statusCheckRollup"))
    merged = from_utc_iso(data.get("mergedAt"))
    commit = (data.get("mergeCommit") or {}).get("oid")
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
    return events


@dataclasses.dataclass(frozen=True)
class GhSource:
    """How `sync --gh` reads one kind of target from GitHub. Its pr.state key is `prefix` + the value."""
    prefix: str
    query: Callable[[Board, str], list[str] | str]  # the gh argv that reads a value, or why there is none
    label: str                                       # how a failed read names the key ("{key}", "{value}")
    events: Callable[[Context, Board, str, dict, list[Phase]], list[dict]]  # the events an answer makes


@dataclasses.dataclass(frozen=True)
class TargetKind:
    """One kind of blocker target: how it is spelled, phrased, met, checked and fetched."""
    prefix: bool                     # spelled "kind:value"; otherwise matched by `pattern`
    pattern: re.Pattern | None
    phrase: str                      # how a blocker on it reads on a row
    link: str | None                 # where that phrase links, if anywhere on the page
    met: Callable[[Board, str], tuple]  # when it was met, and by what; (None, "") while it is not
    exists: Callable[[Board, str], bool]
    gh: GhSource | None = None       # how `sync --gh` asks GitHub about it, if it does


def _named(b: Board, value: str) -> bool:
    return bool(value)


# Every target kind, one row each (design §3.4). Bare ids are tried in this order: a task before a phase;
# anything else is "ext".
TARGET_KINDS: dict[str, TargetKind] = {
    "pr": TargetKind(True, None, "PR {value}", None, _pr_met, _named,
                     gh=GhSource("", _pr_query, "{key}", _pr_events)),
    "ci": TargetKind(True, None, "CI run {short}", None, _ci_met, _named,
                     gh=GhSource("ci:", _ci_query, "run {value}", _ci_events)),
    "owner": TargetKind(True, None, "you: {value}", None, _never_met, _named),
    "ext": TargetKind(True, None, "{value}", None, _never_met, _named),
    "task": TargetKind(False, TASK_REF, "{phase} · {task}", "{anchor}", _task_met, lambda b, value: value in b.tasks),
    "phase": TargetKind(False, PHASE_REF, "{value} merge", "{anchor}", _phase_met, lambda b, value: value in b.phases),
}
OTHER_TARGET = "ext"


def parse_target(target: str) -> tuple[str, str]:
    """'P7' → phase, 'P8.F1' → task, 'pr:isoline#32', 'ci:4659…', 'owner:…', 'ext:…'."""
    for kind, spec in TARGET_KINDS.items():
        if spec.prefix and target.startswith(kind + ":"):
            return kind, target[len(kind) + 1:].strip().strip('"')
    for kind, spec in TARGET_KINDS.items():
        if spec.pattern is not None and spec.pattern.match(target):
            return kind, target
    return OTHER_TARGET, target


def anchor(ref: str) -> str:
    """'P7' → 'p7', 'P7.6' → 'p7-t6'."""
    m = TASK_REF.match(ref)
    if m:
        return f"{m.group(1).lower()}-t{m.group(2).lower()}"
    return re.sub(r"[^a-z0-9-]", "-", ref.lower())


def target_phrase(target: str) -> tuple[str, str | None]:
    kind, value = parse_target(target)
    phrase, link = TARGET_KINDS[kind].phrase, TARGET_KINDS[kind].link
    m = TASK_REF.match(value) if kind == "task" else None
    fields = {"value": value, "anchor": anchor(value), "short": value[:4] + "…" if len(value) > 6 else value,
              "phase": m.group(1) if m else "", "task": m.group(2) if m else ""}
    return phrase.format(**fields), (link.format(**fields) if link else None)


def satisfied_at(b: Board, target: str) -> tuple[datetime.datetime | None, str]:
    """When the target was met, and by what; None while it is not."""
    kind, value = parse_target(target)
    return TARGET_KINDS[kind].met(b, value)


def target_exists(b: Board, target: str) -> bool:
    kind, value = parse_target(target)
    return TARGET_KINDS[kind].exists(b, value)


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
    """The state at `now`: blockers, task and phase states, metrics and the graph. Pure over the fold: it
    writes only the derived fields, each from scratch, so a second call gives the same answer."""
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

    for phase in b.phases.values():
        phase.parked_spans = [Idle(park.since, park.end or now, f"parked: {park.why}".rstrip(": "))
                              for owner in [phase, *(b.tasks[r] for r in phase.tasks)] for park in owner.parks
                              if (park.end or now) > park.since]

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
                unblocked = subtract((task.start.at, end), holes)
                task.blocked_seconds = (end - task.start.at).total_seconds() - sum(
                    (e - s).total_seconds() for s, e in unblocked)
                phase = b.phases.get(task.phase)
                parks = [(p.since, p.end or now) for p in task.parks + (phase.parks if phase else [])]
                task.intervals = [piece for span in unblocked for piece in subtract(span, parks)]  # parked time is idle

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
                task.state = "parked" if parked(task.parks) or parked(phase.parks) else "running"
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
    if parked(phase.parks):
        return "parked"
    # evidence of activity wins over an inferred block: a step outside the plan (a rebase) runs its
    # phase while the phase has had an event in the last ACTIVE_HOURS; a stale one says nothing
    recent = phase.last_at is not None and b.now is not None and b.now - phase.last_at <= datetime.timedelta(hours=ACTIVE_HOURS)
    if any(t.state == "running" and (recent or not t.extra) for t in tasks):
        return "running"
    if any(t.state == "parked" for t in tasks):
        return "parked"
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


def planned_tasks(b: Board, phase: Phase) -> list[Task]:
    """The tasks N/M counts, in plan order: extras count in time, never here (mistakes B3)."""
    return [b.tasks[r] for r in phase.tasks if not b.tasks[r].extra and not b.tasks[r].dropped
            and (b.tasks[r].in_plan or not any(b.tasks[x].in_plan for x in phase.tasks))]


def counts(b: Board, phase: Phase) -> tuple[int, int]:
    """N/M over plan tasks."""
    planned = planned_tasks(b, phase)
    return sum(1 for t in planned if t.state == "done"), len(planned)


def milestone_spans(b: Board, phase: Phase) -> list[tuple[str, list[Task]]]:
    """Each milestone with the tasks it covers: those after the previous milestone's gate, up to and
    including its own. A milestone whose gate is not (or no longer) a planned task covers nothing."""
    planned = planned_tasks(b, phase)
    order = [t.id for t in planned]
    gated = sorted((order.index(gate), name) for name, gate in phase.milestones if gate in order)
    spans, start = [], 0
    for index, name in gated:
        spans.append((name, planned[start:index + 1]))
        start = index + 1
    return spans


def current_milestone(b: Board, phase: Phase) -> tuple[str, int, int] | None:
    """The first unfinished milestone as (name, done, total); None when the phase has none left."""
    for name, tasks in milestone_spans(b, phase):
        done = sum(1 for t in tasks if t.state == "done")
        if done < len(tasks):
            return name, done, len(tasks)
    return None


def milestone_text(b: Board, phase: Phase) -> str:
    """'P21a 14/15', or '' when the phase has no unfinished milestone."""
    current = current_milestone(b, phase)
    return f"{current[0]} {current[1]}/{current[2]}" if current else ""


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
# ... closed without the colon ("Rebase done → 3e9be4e"): only a step the ledger opened, never a new one.
STEP_CLOSE = re.compile(r"^([A-Z][\w' -]{2,60}?)\s+(?:complete|completed|done)\b")
STEP_OPEN_WORDS = frozenset({"running", "dispatched", "started"})


def step_ref(title: str) -> str:
    return "step-" + re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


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
    opened: set[str] = set()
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
            entry.task = step_ref(entry.title)
            entry.verb = "start" if step.group(2).lower() in STEP_OPEN_WORDS else "done"
            opened.add(entry.task)
        elif not line.task and (step := STEP_CLOSE.match(line.body.strip())) and step_ref(step.group(1)) in opened:
            entry.title = step.group(1).strip()
            entry.task, entry.verb = step_ref(entry.title), "done"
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
    if getattr(args, "milestone", None):
        data["milestones"] = [milestone_value(b, phase_id, item) for item in args.milestone]
    return data


def milestone_value(b: Board, phase_id: str, item: str) -> list[str]:
    """'P21a=14' → ['P21a', '14'], checked: a name no phase or other milestone holds, a gate in the plan.
    'P21a=' removes the milestone."""
    name, eq, gate = (part.strip() for part in item.partition("="))
    if not eq or not PHASE_REF.match(name):
        raise UsageError(f"--milestone wants NAME=GATE like P21a=14, not '{item}'")
    if name in b.phases:
        raise Refused(f"--milestone {name}: a phase has that id")
    owner = b.milestone_phase(name)
    if owner is not None and owner.id != phase_id:
        raise Refused(f"--milestone {name}: {owner.id} holds a milestone of that name")
    phase = b.phases.get(phase_id)
    if gate and phase is not None and phase.tasks and f"{phase_id}.{gate}" not in b.tasks:
        raise Refused(f"--milestone {name}: {phase_id} has no task {gate}")
    return [name, gate]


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
    if args.idle_limit:
        data["idle_limit"] = parse_minutes(args.idle_limit)
    if args.top:
        data.update(top_data(b, args.top, args.why))
    elif args.why:
        raise UsageError("--why goes with --top")
    if not data:
        raise UsageError("set: nothing to set")
    return [envelope("board.set", None, data, ctx.now, by=ctx.by)]


def top_data(b: Board, tops: list[str], why: str | None) -> dict:
    """--top P21 [--top P5] [--why TEXT] → the event's data; '--top none' clears. A milestone names its phase."""
    if [t.lower() for t in tops] == ["none"]:
        return {"top": [], "top_why": ""}
    ids: list[str] = []
    for top in tops:
        phase = b.phases.get(b.resolve(top))
        if phase is None:
            raise Refused(f"--top {top}: no such phase or milestone")
        if phase.id not in ids:
            ids.append(phase.id)
    return {"top": ids, "top_why": (why or "")[:NOTE_LIMIT]}


def cmd_phase(ctx: Context, b: Board, args) -> list[dict]:
    if not PHASE_REF.match(args.id):
        raise UsageError(f"'{args.id}' is not a phase id like P7, P5b or X")
    if args.action == "add":
        if args.id in b.phases:
            raise Refused(f"phase {args.id} exists; change it with: board.py phase set")
        if b.milestone_phase(args.id) is not None:
            raise Refused(f"{args.id} is a milestone of {b.milestone_phase(args.id).id}; pick another phase id")
        data = phase_data(args, b, args.id)
        return [envelope("phase.add", args.id, data, ctx.now, by=ctx.by)]
    args.id = b.resolve(args.id)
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
    at = check_at(ctx, b, args.ref)
    closed = open_blocks(b, ctx.now, lambda holder: holder == args.ref)
    return [envelope("task.done", args.ref, data, ctx.now, at=at, by=ctx.by),
            *(unblock_event(ctx, bl, f"{args.ref} done") for bl in closed)]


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


# How a block names its release condition: the option, the until_ref kind, and how the page says it.
UNTIL_OPTIONS = (("until_pr", "pr", "PR {key} merges"), ("until_issue", "issue", "issue {key} closes"))


def cmd_block(ctx: Context, b: Board, args) -> list[dict]:
    require_phase(b, args.ref)
    if TASK_REF.match(args.ref) and args.ref not in b.tasks:
        raise Refused(f"no task {args.ref}")
    given = [(kind, gh_item_key(b, getattr(args, option)), phrase)
             for option, kind, phrase in UNTIL_OPTIONS if getattr(args, option)]
    if len(given) > 1:
        raise UsageError("--until-pr and --until-issue are exclusive")
    until = args.until[:NOTE_LIMIT] if args.until else (given[0][2].format(key=given[0][1]) if given else None)
    on_text = args.on or (f"ext:{until}" if until else None)
    if on_text is None:
        raise UsageError("block needs --on TARGET, --until-pr, --until-issue or --until")
    kind, value = parse_target(on_text)
    if not target_exists(b, on_text):
        raise Refused(f"--on {on_text}: no such {kind}")
    on = on_text if kind not in ("owner", "ext") else f"{kind}:{value}"
    data = {"id": next_id("B", b.blockers), "on": on, "what": args.what[:NOTE_LIMIT]}
    if until:
        data["until"] = until
    if given:
        data["until_ref"] = f"{given[0][0]}:{given[0][1]}"
    return [envelope("block", args.ref, data, ctx.now, at=check_at(ctx, b), by=ctx.by)]


def open_blocks(b: Board, now: datetime.datetime, holds: Callable[[str], bool]) -> list[Blocker]:
    """The explicit blocks still open (neither unblocked nor met) whose holder `holds` accepts."""
    derive(b, now)
    return [bl for bl in b.blockers.values() if bl.manual is None and bl.cleared is None and holds(bl.holder)]


def unblock_event(ctx: Context, blocker: Blocker, note: str | None, at: datetime.datetime | None = None,
                  prov: str | None = None) -> dict:
    """An unblock that says what it closed: its holder and what it waited for ride along for the log line."""
    data = {"holder": blocker.holder, "what": blocker.what}
    if note:
        data["note"] = note[:NOTE_LIMIT]
    return envelope("unblock", blocker.id, data, ctx.now, at=max(at or ctx.now, blocker.since), by=ctx.by, prov=prov)


def live_blocker(b: Board, blocker_id: str) -> Blocker:
    blocker = b.blockers.get(blocker_id)
    if blocker is None:
        raise Refused(f"no blocker {blocker_id}")
    if blocker.manual is not None:
        raise Refused(f"{blocker_id} was cleared at {when(blocker.manual.at)}")
    return blocker


def cmd_unblock(ctx: Context, b: Board, args) -> list[dict]:
    """`unblock B23` closes that block; `unblock P6.16` every open block on P6.16 (not on its tasks). With
    --ref, an id on another ref is refused: an opaque id typed wrong must not close someone else's block."""
    at = check_at(ctx, b)
    if args.id in b.blockers:
        blocker = live_blocker(b, args.id)
        if args.ref and blocker.holder != args.ref:
            raise Refused(f"{args.id} is on {blocker.holder}, not {args.ref}: {blocker.what}")
        chosen = [blocker]
    elif b.phase_of(args.id) is not None:
        if args.ref and args.ref != args.id:
            raise Refused(f"unblock {args.id} --ref {args.ref}: the refs differ")
        chosen = open_blocks(b, ctx.now, lambda holder: holder == args.id)
        if not chosen:
            raise Refused(f"no open block on {args.id}")
    else:
        raise Refused(f"no blocker {args.id}")
    return [unblock_event(ctx, bl, args.note, at) for bl in chosen]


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
    at = check_at(ctx, b)
    closed = open_blocks(b, ctx.now, lambda holder: b.phase_of(holder) is phase)
    return [envelope("phase.land", phase.id, data, ctx.now, at=at, by=ctx.by),
            *(unblock_event(ctx, bl, f"{phase.id} landed") for bl in closed)]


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
        if args.tracks:
            data["tracks"] = gh_item_key(b, args.tracks)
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


def finished(b: Board, ref: str) -> str | None:
    """Why `ref` can no longer be held or parked: its task done or dropped, its phase landed or dropped."""
    task = b.tasks.get(ref)
    if task is not None and (task.end is not None or task.dropped):
        return f"{ref} {'done' if task.end else 'dropped'}"
    phase = b.phase_of(ref)
    if phase is not None and (phase.landed or phase.dropped):
        return f"{phase.id} {'landed' if phase.landed else 'dropped'}"
    return None


def cmd_park(ctx: Context, b: Board, args) -> list[dict]:
    require_phase(b, args.ref)
    owner = parkable(b, args.ref)
    if owner is None:
        raise Refused(f"no task {args.ref}")
    current = parked(owner.parks)
    if current is not None:
        raise Refused(f"{args.ref} is parked since {when(current.since)}")
    done = finished(b, args.ref)
    if done:
        raise Refused(f"{done}: nothing to park")
    data = {"why": args.why[:NOTE_LIMIT]}
    if args.until:
        data["until"] = args.until[:80]
    return [envelope("park", args.ref, data, ctx.now, at=check_at(ctx, b), by=ctx.by)]


def cmd_unpark(ctx: Context, b: Board, args) -> list[dict]:
    require_phase(b, args.ref)
    owner = parkable(b, args.ref)
    if owner is None or parked(owner.parks) is None:
        raise Refused(f"{args.ref} is not parked")
    return [envelope("unpark", args.ref, {}, ctx.now, at=check_at(ctx, b), by=ctx.by)]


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
    if event["type"] == "unblock" and data.get("holder"):
        return f"closed {event.get('ref')} on {data['holder']}: {str(data.get('what') or '')[:60]}" + (
            f" ({data['note'][:60]})" if data.get("note") else "")
    bits = [event["type"], event.get("ref") or ""]
    if "top" in data:
        bits.append(f"top {' '.join(data['top']) or 'none'}")
    if data.get("milestones"):
        bits.append("milestone " + " ".join(f"{name}={gate}" for name, gate in data["milestones"]))
    for key in ("id", "on", "title", "step", "text", "why", "what", "note"):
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


def is_local(publish: dict) -> bool:
    """An offline board: its page is a local Markdown file, and writing it is the publish."""
    return publish.get("mode") == LOCAL_MODE


def publish_line(board_dir: Path, b: Board) -> str | None:
    """'publish: PATH → URL (seq N)' while the page lags the data; None when it does not (or is local)."""
    publish = read_json(board_dir / PUBLISH, {})
    out = publish.get("out")
    if not out or is_local(publish) or publish.get("published_hash") == b.hash:
        return None
    target = publish.get("url") or NEW_ARTIFACT
    return f"publish: {out} → {target} (seq {b.seq})"


def render_to(board_dir: Path, b: Board, out: Path, now: datetime.datetime) -> int:
    """Write the page: HTML for the artifact, or — on a local board — the Markdown status list, which is
    recorded as published at once (there is nothing else to publish it to)."""
    import page  # noqa: PLC0415  (the renderer loads only when a page is written)
    local = is_local(read_json(board_dir / PUBLISH, {}))
    text = page.render_markdown(b, now) if local else page.render(b, now)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, out)
    if local:
        record_publish(board_dir, out, None, now, meta={"hash": b.hash, "seq": str(b.seq)})
    return len(text.encode())


def local_line(board_dir: Path, b: Board) -> str | None:
    publish = read_json(board_dir / PUBLISH, {})
    return f"local: {publish.get('out')} (seq {b.seq})" if is_local(publish) and publish.get("out") else None


def record_publish(board_dir: Path, path: Path, url: str | None, now: datetime.datetime, *,
                   meta: dict | None = None, session: str | None = None, wait: bool = True) -> dict:
    """Record a publish of `path`: the hash and seq it carried (`meta`, the PreToolUse snapshot, else the
    file as it is now). The publishing session owns the page from then on."""
    meta = page_meta(path) if meta is None else meta
    with locked(board_dir, wait):
        publish = read_json(board_dir / PUBLISH, {})
        if url:
            publish["url"] = url
        publish.update(published_hash=meta.get("hash"), published_seq=int(meta.get("seq", 0) or 0),
                       at=when(now), path=str(path))
        publish.setdefault("out", str(path))
        publish.pop("unavailable_until", None)
        if session:
            publish["owner"] = session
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


def gh_wanted(b: Board) -> dict[str, list[Phase]]:
    """What `sync --gh` asks GitHub about: each unlanded phase's PR (→ the phases it lands), and every
    pr:/ci: target of a live blocker."""
    wanted: dict[str, list[Phase]] = {}
    for phase in b.phases.values():
        if phase.pr and not phase.landed:
            wanted.setdefault(phase.pr, []).append(phase)
    for blocker in all_blockers(b):
        kind, value = parse_target(blocker.target)
        source = TARGET_KINDS[kind].gh
        if source is not None and satisfied_at(b, blocker.target)[0] is None:
            wanted.setdefault(source.prefix + value, [])
    return wanted


def gh_source(key: str) -> GhSource:
    """The row a pr.state key belongs to: the longest GhSource prefix it starts with."""
    sources = sorted((k.gh for k in TARGET_KINDS.values() if k.gh is not None), key=lambda g: -len(g.prefix))
    return next(g for g in sources if key.startswith(g.prefix))


def gh_query(b: Board, key: str) -> list[str] | str:
    """The gh arguments that read `key`, or why there are none."""
    source = gh_source(key)
    return source.query(b, key[len(source.prefix):])


def fetch_gh(b: Board) -> dict[str, object | None]:
    """Ask GitHub, with no lock held: the network may take seconds (design §5)."""
    fetched: dict[str, object | None] = {}
    for key in gh_wanted(b):
        query = gh_query(b, key)
        if isinstance(query, list):
            fetched[key] = gh_json(query)
    return fetched


def gh_events(ctx: Context, b: Board, fetched: dict[str, object | None]) -> tuple[list[dict], list[str]]:
    """The events GitHub's answers make, judged against `b` (folded under the lock: dedupe happens here)."""
    events, problems = [], []
    for key, phases in gh_wanted(b).items():
        source = gh_source(key)
        query = gh_query(b, key)
        if isinstance(query, str):
            problems.append(query)
            continue
        if key not in fetched:
            continue  # wanted only since the fetch; the next sync asks
        data = fetched[key]
        if not isinstance(data, dict):
            problems.append(f"gh: cannot read {source.label.format(key=key, value=key[len(source.prefix):])}")
            continue
        events += source.events(ctx, b, key, data, phases)
    return events, problems


def cmd_sync(ctx: Context, b: Board, args) -> int:
    both = not args.ledgers and not args.gh
    with_gh = args.gh or both
    # GitHub first, outside the lock; the answers are judged against the fold read under it.
    fetched = fetch_gh(fold(read_log(ctx.board_dir), ctx.board_dir.name)) if with_gh else {}
    with locked(ctx.board_dir):
        log = read_log(ctx.board_dir)
        b = fold(log, ctx.board_dir.name)
        state = read_json(ctx.board_dir / SYNC, {})
        events, problems = [], []
        if args.ledgers or both:
            new, bad = sync_ledgers(ctx, b, state)
            events += new
            problems += bad
        if with_gh:
            new, bad = gh_events(ctx, b, fetched)
            events += new
            problems += bad
        if not args.dry_run:
            events = append(ctx.board_dir, log, events)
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
# Release conditions: PRs and issues that close a block or a follow-up (cached gh lookups)
# =================================================================================================

GH_ITEM = re.compile(r"^(?:([\w.-]+)/)?([\w.-]+)#(\d+)$")


def gh_item_key(b: Board, text: str) -> str:
    """'owner/repo#N', or 'key#N' through `set --repos`, as 'owner/repo#N'."""
    m = GH_ITEM.match(text.strip())
    if m is None:
        raise Refused(f"'{text}' is not owner/repo#N")
    slug = f"{m.group(1)}/{m.group(2)}" if m.group(1) else repo_slug(b, m.group(2))
    if slug is None:
        raise Refused(f"no repository for {text}; board.py set --repos {m.group(2)}=owner/repo")
    return f"{slug}#{m.group(3)}"


def gh_item_state(key: str) -> dict | None:
    """What GitHub says of a PR or an issue (the issues API answers both): open, merged or closed, and
    when. None when gh cannot answer (no gh, no network, no such item)."""
    slug, _, number = key.rpartition("#")
    data = gh_json(["api", f"repos/{slug}/issues/{number}"])
    if not isinstance(data, dict) or "state" not in data:
        return None
    merged = (data.get("pull_request") or {}).get("merged_at")
    if merged:
        return {"state": "merged", "at": when(from_utc_iso(merged))}
    if data.get("state") == "closed":
        return {"state": "closed", "at": when(from_utc_iso(data.get("closed_at")))}
    return {"state": "open"}


def tracked_items(b: Board) -> set[str]:
    """Every PR or issue an open block or an open follow-up waits for."""
    items = {bl.until_ref.split(":", 1)[1] for bl in b.blockers.values() if bl.until_ref and bl.manual is None}
    return items | {f.tracks for f in b.followups.values() if f.tracks and not f.closed}


def lookup_items(board_dir: Path, keys: Iterable[str], now: datetime.datetime) -> dict[str, dict]:
    """GitHub's answer for each key, asked at most once an hour per key (cached in the board dir). A failed
    read keeps what was known and waits its hour too: no network is no change and no noise."""
    cache = read_json(board_dir / GH_CACHE, {})
    asked = False
    for key in sorted(keys):
        entry = cache.get(key) if isinstance(cache.get(key), dict) else {}
        checked = stamp(entry.get("checked"))
        if checked is not None and (now - checked).total_seconds() < GH_CACHE_MINUTES * 60:
            continue
        answer = gh_item_state(key)
        cache[key] = {**entry, **(answer or {}), "checked": when(now)}
        asked = True
    if asked:
        with contextlib.suppress(OSError):
            write_json(board_dir / GH_CACHE, cache)
    return {key: cache.get(key) or {} for key in keys}


def closure_events(ctx: Context, b: Board, answers: dict[str, dict]) -> list[dict]:
    """What a tick closes: blocks whose PR merged or issue closed, blocks whose holder finished, and
    follow-ups whose PR or issue is done. Each event carries a note that says why."""
    events = []
    for bl in open_blocks(b, ctx.now, lambda holder: True):
        kind, _, key = (bl.until_ref or "").partition(":")
        answer = answers.get(key) or {}
        met = answer.get("state") == "merged" if kind == "pr" else answer.get("state") in ("merged", "closed")
        if bl.until_ref and met:
            noun = "PR" if kind == "pr" else "issue"
            events.append(unblock_event(ctx, bl, f"{noun} {key} {answer['state']}",
                                        at=min(stamp(answer.get("at")) or ctx.now, ctx.now), prov="gh"))
            continue
        done = finished(b, bl.holder)
        if done:
            events.append(unblock_event(ctx, bl, done))
    for followup in b.followups.values():
        answer = answers.get(followup.tracks or "") or {}
        if followup.tracks and not followup.closed and answer.get("state") in ("merged", "closed"):
            at = max(min(stamp(answer.get("at")) or ctx.now, ctx.now), followup.at)
            events.append(envelope("followup.close", followup.id, {"note": f"{followup.tracks} {answer['state']}"},
                                   ctx.now, at=at, by=ctx.by, prov="gh"))
    return events


def cmd_tick(ctx: Context, args) -> int:
    """The one periodic check-in: sync, the closures, check and render. Silent when the board is current
    and the page published; otherwise one line, exit 2 when a publish is due and 1 for anything else."""
    name = ctx.board_dir.name
    before = fold(read_log(ctx.board_dir), name)
    fetched = fetch_gh(before)  # the network, outside the lock (design §5); a failed read is no news
    answers = lookup_items(ctx.board_dir, tracked_items(before), ctx.now)
    with locked(ctx.board_dir):
        log = read_log(ctx.board_dir)
        b = fold(log, name)
        state = read_json(ctx.board_dir / SYNC, {})
        events, problems = sync_ledgers(ctx, b, state)
        events += gh_events(ctx, b, fetched)[0]
        events = append(ctx.board_dir, log, events)
        state["at"] = when(ctx.now)
        write_json(ctx.board_dir / SYNC, state)
        log = read_log(ctx.board_dir)
        events += append(ctx.board_dir, log, closure_events(ctx, fold(log, name), answers))
        publish = read_json(ctx.board_dir / PUBLISH, {})
        if not publish.get("out"):
            publish["out"] = str(ctx.board_dir / DEFAULT_PAGE)
            write_json(ctx.board_dir / PUBLISH, publish)
    b = load(ctx.board_dir)
    render_to(ctx.board_dir, b, Path(publish["out"]), ctx.now)
    sigs = signals(ctx.board_dir, b, ctx.now)
    tool_missing = any(s.code == "S7" for s in sigs)
    due = publish_line(ctx.board_dir, b) if not tool_missing else None
    parts = [f"{len(events)} new: " + "; ".join(summary_line(e) for e in events[:3])
             + (f" +{len(events) - 3}" if len(events) > 3 else "")] if events else []
    parts += [s.text for s in sigs if s.code != "S1"] + problems
    if due is None and not parts:
        return 0
    line = " · ".join(([due] if due else []) + parts[:5])
    ctx.out(f"status-board: {line}")
    return 2 if due else 1


# =================================================================================================
# Check and the hooks (design §7)
# =================================================================================================


@dataclasses.dataclass
class Signal:
    code: str
    severity: str  # stale | warn
    text: str
    ref: str | None = None  # the phase it is about, where the hooks throttle it (S13)


def silence_limit(b: Board, now: datetime.datetime) -> int:
    night = b.night
    if night and in_window(now, night["from"], night["to"]):
        return int(night["minutes"])
    return b.silence


def signals(board_dir: Path, b: Board, now: datetime.datetime, *, with_git: bool = True,
            processes: Callable[[], list[str] | None] | None = None) -> list[Signal]:
    """Every staleness signal at `now`. `processes` lists the cwds of this user's working processes, or
    None where it cannot (default: proc_cwds); the reality checks (S12, S13) need it."""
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
    out += overlong_steps(b, now) + block_signals(b, now) + top_signals(b)
    with contextlib.suppress(Exception):  # a reality check fails open: no signal, never a broken check
        out += reality_signals(b, now, (processes or proc_cwds)())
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


def overlong_steps(b: Board, now: datetime.datetime) -> list[Signal]:
    """S8: a step running past max(6 h, 3x the median of its phase's finished steps, given 3 of them)."""
    out = []
    for phase in b.phases.values():
        steps = [step for ref in phase.tasks for step in b.tasks[ref].steps.values()]
        finished_steps = [(s.end - s.start).total_seconds() for s in steps if s.end is not None]
        limit = LONG_STEP_HOURS * 3600.0
        if len(finished_steps) >= LONG_STEP_SAMPLES:
            limit = max(limit, LONG_STEP_FACTOR * statistics.median(finished_steps))
        for ref in phase.tasks:
            task = b.tasks[ref]
            for step in task.steps.values():
                running = (now - step.start).total_seconds()
                if task.state == "running" and step.end is None and running > limit:
                    out.append(Signal("S8", "warn", f"{ref} step {step.id} running {duration(running)} "
                                                    f"(limit {short_hours(limit)}) — step-done, or note why"))
    return out


def block_signals(b: Board, now: datetime.datetime) -> list[Signal]:
    """S9: an explicit block open past LONG_BLOCK_HOURS. S10: a block on a ref that is already finished."""
    out = []
    for bl in b.blockers.values():
        if bl.manual is not None or bl.cleared is not None:
            continue
        done = finished(b, bl.holder)
        open_for = (now - bl.since).total_seconds()
        if done:
            out.append(Signal("S10", "warn", f"{bl.id} still open on {bl.holder} ({done}) — board.py tick closes it"))
        elif open_for > LONG_BLOCK_HOURS * 3600:
            until = f", until {bl.until}" if bl.until else ""
            out.append(Signal("S9", "warn", f"{bl.id} on {bl.holder} open {duration(open_for)}{until} — still true?"))
    return out


def top_signals(b: Board) -> list[Signal]:
    """S11: a top phase that nothing runs, blocks or parks."""
    out = []
    for pid in b.top:
        phase = b.phases.get(pid)
        if phase is not None and phase.state in ("ready", "queued"):
            milestone = milestone_text(b, phase)
            out.append(Signal("S11", "stale", f"top phase {pid}{f' ({milestone})' if milestone else ''} has no running task — "
                                              f"start its next task, block it, or change --top", pid))
    return out


def proc_cwds() -> list[str] | None:
    """The working directories of this user's processes, bar this one's ancestors (the session asking) and
    idle shells (a terminal left open in a tree is not work). None off Linux: the reality checks skip."""
    proc = Path("/proc")
    if not sys.platform.startswith("linux") or not proc.is_dir():
        return None
    uid = os.getuid()
    own = ancestors(os.getpid())
    out = []
    for entry in os.scandir(proc):
        if not entry.name.isdigit() or int(entry.name) in own:
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
            if (proc / entry.name / "comm").read_text().strip() in SHELLS:
                continue
            out.append(os.readlink(proc / entry.name / "cwd"))
        except OSError:  # gone, or not ours to read
            continue
    return out


def ancestors(pid: int) -> set[int]:
    seen: set[int] = set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        try:
            pid = int((Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return seen


def mtime(path: Path) -> datetime.datetime | None:
    try:
        return datetime.datetime.fromtimestamp(path.stat().st_mtime).replace(microsecond=0)
    except OSError:
        return None


def git_dir_of(worktree: Path) -> Path | None:
    """A worktree's own git dir: .git itself, or where its .git file points."""
    dot_git = worktree / ".git"
    if dot_git.is_dir():
        return dot_git
    try:
        text = dot_git.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    path = Path(text[len("gitdir:"):].strip())
    return path if path.is_absolute() else (worktree / path).resolve()


def checked_out(git_dir: Path) -> str | None:
    """The branch a worktree has checked out; None on a detached HEAD (a rebase, say) or an unreadable one."""
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    prefix = "ref: refs/heads/"
    return head[len(prefix):] if head.startswith(prefix) else None


def handed_on(phase: Phase, git_dir: Path | None) -> bool:
    """Whether the phase's worktree now has another branch checked out: what happens there is not its work.
    Without a branch on record, or with none checked out, the tree stays the phase's."""
    branch = checked_out(git_dir) if git_dir and phase.branch else None
    return branch is not None and branch != phase.branch


@dataclasses.dataclass
class TreeActivity:
    processes: int                       # working processes whose cwd is in the tree
    moved: datetime.datetime | None      # HEAD's reflog: a commit, rebase, reset or checkout
    changed: datetime.datetime | None    # the newest of HEAD, index, HEAD's reflog and the phase's ledgers


def reality_signals(b: Board, now: datetime.datetime, cwds: list[str] | None) -> list[Signal]:
    """S12: a phase shown running whose worktree is idle. S13: work in a worktree whose phase shows nothing
    running. Neither speaks of a tree that was handed on to another branch. Both read only files (no git
    process), so a hook can afford them; off Linux, nothing."""
    if cwds is None:
        return []
    trees: dict[Path, list[Phase]] = {}
    for phase in b.phases.values():
        if phase.worktree and not phase.landed and not phase.dropped:
            tree = Path(phase.worktree).expanduser()
            if tree.is_dir():
                trees.setdefault(tree.resolve(), []).append(phase)
    if not trees:
        return []
    busy: dict[Path, int] = {}
    for cwd in cwds:  # a nested worktree claims its own processes, not its parent's
        holders = [tree for tree in trees if cwd == str(tree) or cwd.startswith(f"{tree}{os.sep}")]
        if holders:
            tree = max(holders, key=lambda t: len(str(t)))
            busy[tree] = busy.get(tree, 0) + 1
    night = b.night and in_window(now, b.night["from"], b.night["to"])
    limit = max(b.idle_limit, NIGHT_IDLE_MINUTES) if night else b.idle_limit
    out = []
    for tree, phases in trees.items():
        git_dir = git_dir_of(tree)
        stamps = [mtime(git_dir / name) for name in ("HEAD", "index", "logs/HEAD")] if git_dir else []
        moved = mtime(git_dir / "logs" / "HEAD") if git_dir else None
        sharing = any(p.state == "running" for p in phases)  # one tree, several phases: one running covers all
        for phase in phases:
            if handed_on(phase, git_dir):
                continue
            ledgers = [mtime(Path(ledger).expanduser()) for ledger in phase.ledgers]
            note = newest_note(phase)
            known = [t for t in stamps + ledgers + [note.at if note else None] if t is not None]
            activity = TreeActivity(busy.get(tree, 0), moved, max(known) if known else None)
            out += tree_signals(phase, activity, sharing, now, limit)
    return out


def tree_signals(phase: Phase, activity: TreeActivity, sharing: bool, now: datetime.datetime,
                 limit: int) -> list[Signal]:
    if phase.state == "running" and not activity.processes and activity.changed is not None:
        idle = (now - activity.changed).total_seconds()
        if idle >= limit * 60:
            return [Signal("S12", "warn", f"{phase.id} shows running but its worktree is idle {duration(idle)} — "
                                          f"park it, or note why", phase.id)]
    moved = activity.moved is not None and (now - activity.moved).total_seconds() < MOVED_MINUTES * 60
    if phase.state in ("ready", "parked") and not sharing and (activity.processes or moved):
        evidence = (f"{activity.processes} process{'es' if activity.processes != 1 else ''}" if activity.processes
                    else f"branch moved {duration((now - activity.moved).total_seconds())} ago")
        return [Signal("S13", "stale", f"work in {phase.id}'s worktree ({evidence}) but no running task — start the "
                                       f"task (or a step) it belongs to, or unpark", phase.id)]
    return []


def said_once(board_dir: Path, sigs: list[Signal], now: datetime.datetime) -> list[Signal]:
    """The hooks say S13 at most once per phase and SAID_MINUTES: a parked tree the controller is rebasing
    would otherwise block every turn. When each was last said lives in sync.json; a busy store says none."""
    if not any(s.code == "S13" for s in sigs):
        return sigs
    keep = []
    with contextlib.suppress(Busy, OSError), locked(board_dir, wait=False):
        state = read_json(board_dir / SYNC, {})
        said = state.setdefault("said", {})
        for sig in sigs:
            if sig.code != "S13":
                continue
            last = stamp(said.get(sig.ref))
            if last is None or now < last or (now - last).total_seconds() >= SAID_MINUTES * 60:
                said[sig.ref] = when(now)
                keep.append(sig)
        if keep:
            write_json(board_dir / SYNC, state)
    return [s for s in sigs if s.code != "S13"] + keep


# The signals the hooks speak of; the rest (S8–S10, S12) are for `check` and `tick`, never a turn's end.
HOOK_SIGNALS = frozenset({"S1", "S2", "S3", "S4", "S5", "S6", "S7", "S11", "S13"})


def check_line(board_dir: Path, sigs: list[Signal], b: Board) -> str:
    texts = [s.text for s in sigs[:4]]
    publish = read_json(board_dir / PUBLISH, {})
    out = publish.get("out") or str(board_dir / DEFAULT_PAGE)
    run = "board.py sync && board.py render" if any(s.code == "S2" for s in sigs) else "board.py render"
    return (f"status-board: {' · '.join(texts)} — run: {run}, then publish {out} → "
            f"{publish.get('url') or NEW_ARTIFACT}")


def sessions_path(env: dict) -> Path:
    return state_dir(env) / "sessions.json"


def attach_session(env: dict, session: str | None, board_dir: Path, now: datetime.datetime, wait: bool = True,
                   by: str = "controller") -> None:
    """Record `session` as watching `board_dir`, writing as `by`: a read-modify-write of sessions.json under
    its own lock. A lane session (`by` lane) watches, but never comes to own the page."""
    if not session:
        return
    path = sessions_path(env)
    with lock_file(path.with_name("sessions.lock"), wait):
        sessions = read_json(path, {})
        stale = [k for k, v in sessions.items()
                 if (now - (stamp(v.get("last_seen")) or now)).total_seconds() > ATTACH_HOURS * 3600 * 7]
        for key in stale:
            sessions.pop(key)
        publish = read_json(board_dir / PUBLISH, {})
        sessions[session] = {"board_dir": str(board_dir), "out_path": publish.get("out"), "last_seen": when(now), "by": by}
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


SHELL_OPERATORS = frozenset({"&&", "||", ";", "|", "&", "|&", ";;", "(", ")", "{", "}", "!"})
PYTHON = re.compile(r"^python(?:\d+(?:\.\d+)?)?(?:\.exe)?$")
ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")
EXPANSION = re.compile(r"^\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)\})$")
# Words that run the command after them: their options that take a value, and how many plain arguments
# come before that command (`timeout 600 $B …`). Shell keywords that start a command (`if`, `do`) are rows.
@dataclasses.dataclass(frozen=True)
class CommandPrefix:
    valued: frozenset = frozenset()
    operands: int = 0


COMMAND_PREFIXES: dict[str, CommandPrefix] = {
    "env": CommandPrefix(frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"})),
    "time": CommandPrefix(frozenset({"-f", "--format", "-o", "--output"})),
    "timeout": CommandPrefix(frozenset({"-s", "--signal", "-k", "--kill-after"}), operands=1),
    "nice": CommandPrefix(frozenset({"-n", "--adjustment"})),
    "command": CommandPrefix(), "exec": CommandPrefix(frozenset({"-a"})), "nohup": CommandPrefix(),
    "if": CommandPrefix(), "then": CommandPrefix(), "else": CommandPrefix(), "elif": CommandPrefix(),
    "while": CommandPrefix(), "until": CommandPrefix(), "do": CommandPrefix(),
}
# python's own options: those that take a value, and those after which no script file follows.
PYTHON_VALUED = frozenset({"-X", "-W", "-Q"})
PYTHON_NO_SCRIPT = frozenset({"-c", "-m", "-"})
# board.py's global options that take a value: skipped when looking for the command word.
VALUED_OPTIONS = frozenset({"-C", "--board", "--at", "--commit"})


@dataclasses.dataclass
class Invocation:
    """One simple command of a Bash line that runs board.py itself."""
    args: list[str]         # the words after board.py
    assignments: dict       # VAR=value words before it (and env's)

    @property
    def command(self) -> str | None:
        skip = False
        for word in self.args:
            if skip:
                skip = False
            elif word in VALUED_OPTIONS:
                skip = True
            elif not word.startswith("-"):
                return word
        return None


HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)\s*(['\"]?)([\w.-]+)\2")


def shell_statements(command: str) -> list[str]:
    """`command`'s statements, one string each for shlex: split at unquoted newlines and ';', with
    backslash-newlines joined, comments cut (a '#' that starts a word, outside quotes) and heredoc bodies
    left out. A quote left open drops only the statement it opened in: the next line starts afresh."""
    out: list[str] = []
    cur: list[str] = []
    quote = None
    opened = (0, 0)  # where the open quote began, and how many statements were whole then
    heredocs: list[tuple[str, bool]] = []
    i = 0
    while i < len(command):
        c = command[i]
        nxt = command[i + 1] if i + 1 < len(command) else ""
        if c == "\\" and quote != "'" and nxt:
            if nxt != "\n":
                cur.append(c + nxt)
            i += 2
            continue
        m = HEREDOC.match(command, i) if not quote and c == "<" else None
        if not quote and command.startswith("$((", i):  # arithmetic: its << is a shift, never a heredoc
            depth, j = 0, i + 1
            while j < len(command):
                depth += {"(": 1, ")": -1}.get(command[j], 0)
                j += 1
                if depth == 0:
                    break
            cur.append(command[i:j])
            i = j
            continue
        if not quote and command.startswith("<<<", i):  # a here-string: one token, no body to skip
            cur.append("<<<")
            i += 3
            continue
        if quote:
            quote = None if c == quote else quote
            cur.append(c)
        elif c in "\"'":
            quote = c
            opened = (i, len(out))
            cur.append(c)
        elif c == "#" and (not cur or cur[-1][-1] in " \t;&|()"):
            while i < len(command) and command[i] != "\n":
                i += 1
            continue
        elif m:
            heredocs.append((m.group(3), m.group(1) == "-"))
            i = m.end()
            continue
        elif c in "\n;":
            out.append("".join(cur))
            cur = []
            if c == "\n":
                for delimiter, tabs in heredocs:  # each body runs to a line that is its delimiter
                    while i < len(command):
                        end = command.find("\n", i + 1)
                        end = len(command) if end < 0 else end
                        line = command[i + 1:end]
                        i = end
                        if (line.lstrip("\t") if tabs else line) == delimiter:
                            break
                heredocs = []
        else:
            cur.append(c)
        i += 1
    if quote:
        rest = command.find("\n", opened[0])
        return out[:opened[1]] + (shell_statements(command[rest + 1:]) if rest >= 0 else [])
    out.append("".join(cur))
    return [statement for statement in out if statement.strip()]


def _program(argv: list[str], assignments: dict) -> list[str] | None:
    """The words after board.py when `argv` (its assignments taken) runs it, through env/time/… prefixes
    and python's options; None when it does not."""
    while argv and Path(argv[0]).name in COMMAND_PREFIXES:
        prefix = COMMAND_PREFIXES[Path(argv[0]).name]
        argv = argv[1:]
        while argv and (argv[0].startswith("-") or ASSIGNMENT.match(argv[0])):
            word = argv.pop(0)
            if ASSIGNMENT.match(word):
                key, _, value = word.partition("=")
                assignments[key] = value
            elif word in prefix.valued and argv:
                argv.pop(0)
        argv = argv[prefix.operands:]
    if argv and Path(argv[0]).name == "board.py":
        return argv[1:]
    if not argv or not PYTHON.match(Path(argv[0]).name):
        return None
    rest = argv[1:]
    while rest and rest[0].startswith("-"):
        word = rest.pop(0)
        if word in PYTHON_NO_SCRIPT:
            return None
        if word in PYTHON_VALUED and rest:
            rest.pop(0)
    return rest[1:] if rest and Path(rest[0]).name == "board.py" else None


def board_invocations(command: str) -> list[Invocation]:
    """The simple commands whose program is board.py: argv[0] is board.py, or python with board.py as its
    script, behind any env/time/timeout/nice prefix or if/do keyword. `$B` and `${B}` resolve against the
    assignments the same command made before (SKILL.md's `B="python3 …/board.py"`), and exported variables
    reach every later invocation's environment. A command that only mentions board.py (grep, cat, echo, an
    editor) is none of them."""
    simple: list[list[str]] = []
    for statement in shell_statements(command):
        lexer = shlex.shlex(statement, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        try:
            words = list(lexer)
        except ValueError:
            continue
        simple.append([])
        for word in words:
            if word in SHELL_OPERATORS:
                simple.append([])
            else:
                simple[-1].append(word)
    variables: dict[str, str] = {}  # shell variables: what `$B` expands to
    exported: dict[str, str] = {}   # and those exported: the environment of every later command
    out = []
    for argv in simple:
        if argv and argv[0] == "export":
            argv = argv[1:]
            if all(ASSIGNMENT.match(w) for w in argv):
                pairs = dict(w.partition("=")[::2] for w in argv)
                variables.update(pairs)
                exported.update(pairs)
                continue
        local = {}
        while argv and ASSIGNMENT.match(argv[0]):
            key, _, value = argv.pop(0).partition("=")
            local[key] = value
        if not argv:  # `B=…` alone sets a variable (and the exported value, if it was exported)
            variables.update(local)
            exported.update({k: v for k, v in local.items() if k in exported})
            continue
        assignments = {**exported, **local}
        expanded = []
        for word in argv:
            m = EXPANSION.match(word)
            name = m and (m.group(1) or m.group(2))
            expanded += variables[name].split() if name in variables else [word]
        args = _program(expanded, assignments)
        if args is not None:
            out.append(Invocation(args, assignments))
    return out


def board_of_invocation(invocation: Invocation, cwd: Path, env: dict) -> Path | None:
    """Which board an invocation used: -C, --board, STATUS_BOARD=, or the cwd."""
    repo, board = cwd, None
    words = invocation.args
    for i, word in enumerate(words):
        if word == "-C" and i + 1 < len(words):
            repo = Path(os.path.expanduser(words[i + 1]))
            if not repo.is_absolute():
                repo = cwd / repo
        if word == "--board" and i + 1 < len(words):
            board = words[i + 1]
        if word.startswith("--board="):
            board = word.split("=", 1)[1]
    scoped = dict(env)
    if invocation.assignments.get("STATUS_BOARD"):
        scoped["STATUS_BOARD"] = invocation.assignments["STATUS_BOARD"]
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


def board_for_page(env: dict, session: str | None, file_path: str, now: datetime.datetime) -> Path | None:
    """The board whose rendered page `file_path` is, among those sessions are attached to."""
    candidates = []
    attached = attached_board(env, session, now)
    if attached:
        candidates.append(attached)
    candidates += [Path(v["board_dir"]) for v in read_json(sessions_path(env), {}).values() if v.get("board_dir")]
    for board_dir in candidates:
        publish = read_json(board_dir / PUBLISH, {})
        outs = {str(Path(p).expanduser().resolve()) for p in (publish.get("out"), publish.get("path")) if p}
        if file_path in outs:
            return board_dir
    return None


def snapshot_path(env: dict, session: str | None, tool_use: str | None, file_path: str) -> Path:
    key = hashlib.sha1(f"{session}|{tool_use}|{file_path}".encode()).hexdigest()[:20]
    return state_dir(env) / "publishing" / f"{key}.json"


def warn_busy(env: dict, session: str | None, out, what: str) -> None:
    """One systemMessage per busy spell and session; a later write that gets the lock re-arms it."""
    marker = state_dir(env) / "busy" / hashlib.sha1(str(session).encode()).hexdigest()[:20]
    marker.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.close(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
    except FileExistsError:
        return
    out(json.dumps({"systemMessage": f"status-board: the board is busy (another writer holds its lock); {what}"}))


def calm(env: dict, session: str | None) -> None:
    with contextlib.suppress(OSError):
        (state_dir(env) / "busy" / hashlib.sha1(str(session).encode()).hexdigest()[:20]).unlink()


def tool_failed(payload: dict) -> bool:
    """Whether the call the hook reports did not complete. PostToolUse fires only for a call that did not
    fail, so an interruption is the one case left to tell."""
    response = payload.get("tool_response")
    return isinstance(response, dict) and bool(response.get("interrupted"))


def lane_session(env: dict, session: str | None) -> bool:
    """A lane session: STATUS_BOARD_BY=lane in its environment, or in the board.py command that attached it."""
    if env.get("STATUS_BOARD_BY") == "lane":
        return True
    return bool(session) and read_json(sessions_path(env), {}).get(session, {}).get("by") == "lane"


def hook_post_bash(payload: dict, env: dict, now: datetime.datetime, out) -> None:
    """Attach the session to the board a board.py command used. Ownership is the publish's (post-artifact)."""
    session = payload.get("session_id")
    command = (payload.get("tool_input") or {}).get("command") or ""
    if "board.py" not in command or tool_failed(payload):  # the cheap test first: most commands never get past it
        return
    cwd = Path(payload.get("cwd") or os.getcwd())
    for invocation in board_invocations(command):
        board_dir = board_of_invocation(invocation, cwd, env)
        if board_dir is None:
            continue
        by = invocation.assignments.get("STATUS_BOARD_BY") or env.get("STATUS_BOARD_BY", "controller")
        try:
            attach_session(env, session, board_dir, now, wait=False, by=by)
            calm(env, session)
        except Busy:
            warn_busy(env, session, out, "this session was not attached; the next board.py command attaches it")
        return


def hook_pre_artifact(payload: dict, env: dict, now: datetime.datetime, out) -> None:
    """Snapshot the page about to be published: the hash it carries now is the one the publish shows."""
    session = payload.get("session_id")
    tool_input = payload.get("tool_input") or {}
    if not tool_input.get("file_path"):
        return
    file_path = str(Path(tool_input["file_path"]).expanduser().resolve())
    board_dir = board_for_page(env, session, file_path, now)
    if board_dir is None:
        return
    meta = page_meta(Path(file_path))
    target = snapshot_path(env, session, payload.get("tool_use_id"), file_path)
    if target.parent.is_dir():  # a call that failed never reached PostToolUse: its snapshot expires
        for old in target.parent.glob("*.json"):
            with contextlib.suppress(OSError):
                if now.timestamp() - old.stat().st_mtime > ATTACH_HOURS * 3600:
                    old.unlink()
    write_json(target,
               {"board_dir": str(board_dir), "path": file_path, "hash": meta.get("hash"), "seq": meta.get("seq"),
                "at": when(now)})


def hook_post_artifact(payload: dict, env: dict, now: datetime.datetime, out) -> None:
    """Record the publish: the PreToolUse snapshot when there is one, else the file as it is now. The
    publishing session owns the page from then on, unless it is a lane; a failed call records nothing."""
    session = payload.get("session_id")
    tool_input = payload.get("tool_input") or {}
    if not tool_input.get("file_path") or tool_failed(payload):
        return
    file_path = str(Path(tool_input["file_path"]).expanduser().resolve())
    snapshot_file = snapshot_path(env, session, payload.get("tool_use_id"), file_path)
    snapshot = read_json(snapshot_file, None)
    board_dir = Path(snapshot["board_dir"]) if snapshot else board_for_page(env, session, file_path, now)
    if board_dir is None:
        return
    meta = {"hash": snapshot.get("hash"), "seq": snapshot.get("seq")} if snapshot else None
    urls = ([tool_input["url"]] if tool_input.get("url") else []) or urls_in(payload.get("tool_response"))
    try:
        owner = None if lane_session(env, session) else session
        record_publish(board_dir, Path(file_path), urls[0] if urls else None, now, meta=meta, session=owner, wait=False)
        calm(env, session)
    except Busy:
        warn_busy(env, session, out, "this publish was not recorded — after it, run: board.py published")
        return
    with contextlib.suppress(OSError):
        snapshot_file.unlink()


def stand_in(env: dict, board_dir: Path) -> str | None:
    """The session reminded while the page has no owner: the most recently attached one that is not a lane."""
    if env.get("STATUS_BOARD_BY") == "lane":
        return None
    attached = [(v.get("last_seen") or "", k) for k, v in read_json(sessions_path(env), {}).items()
                if v.get("board_dir") == str(board_dir) and v.get("by") != "lane"]
    return max(attached)[1] if attached else None


def hook_check(mode: str, payload: dict, env: dict, now: datetime.datetime, out) -> None:
    """prompt and stop: the staleness line, for the page's owner. Stop blocks the owner on a stale signal,
    and warns it otherwise. A page with no owner (its controller restarted under a new session id) warns
    the most recently attached session that is not a lane, never blocking, until it publishes and so owns
    the page. Any other session, every lane's, hears nothing."""
    session = payload.get("session_id")
    board_dir = attached_board(env, session, now)
    if board_dir is None:
        return
    if mode == "stop" and payload.get("stop_hook_active"):
        return
    owner = read_json(board_dir / PUBLISH, {}).get("owner")
    if session is None or (session != owner and (owner or session != stand_in(env, board_dir))):
        return
    b = load(board_dir)
    sigs = said_once(board_dir, [s for s in signals(board_dir, b, now, with_git=(mode != "stop"))
                                 if s.code in HOOK_SIGNALS], now)
    if not sigs:
        return
    line = check_line(board_dir, sigs, b)
    if mode == "prompt":
        out(line)
    elif session == owner and any(s.severity == "stale" for s in sigs):
        out(json.dumps({"decision": "block", "reason": line}))
    else:
        out(json.dumps({"systemMessage": line}))


def event_line(board_dir: Path, last: bool) -> dict | None:
    """The store's first or last complete event, read from its head or tail only (the hooks stay fast)."""
    try:
        with (board_dir / EVENTS).open("rb") as f:
            if last:
                f.seek(max(0, f.seek(0, os.SEEK_END) - LINE_LIMIT * 2))
            lines = f.read(LINE_LIMIT * 2).split(b"\n")[:-1]  # what follows the last newline is still in flight
    except OSError:
        return None
    for raw in reversed(lines) if last else lines[:1]:
        with contextlib.suppress(ValueError):
            event = json.loads(raw)
            if isinstance(event, dict):
                return event
    return None


def publish_lag_line(board_dir: Path, now: datetime.datetime) -> str | None:
    """'status board page is N min behind its events: publish PATH → URL' when unpublished events exist and the
    published page is over PUBLISH_LAG_MINUTES older than the newest one; None otherwise. Reads publish.json
    and the store's first and last lines only."""
    publish = read_json(board_dir / PUBLISH, {})
    unavailable = stamp(publish.get("unavailable_until"))
    if not publish.get("out") or is_local(publish) or (unavailable is not None and unavailable > now):
        return None
    newest = event_line(board_dir, last=True)
    if newest is None or int(newest.get("seq") or 0) <= int(publish.get("published_seq") or 0):
        return None
    page_at = stamp(publish.get("at")) or stamp((event_line(board_dir, last=False) or {}).get("logged"))
    newest_at = stamp(newest.get("logged"))
    if page_at is None or newest_at is None:
        return None
    lag = (newest_at - page_at).total_seconds() / 60
    if lag <= PUBLISH_LAG_MINUTES:
        return None
    return f"status board page is {int(lag)} min behind its events: publish {publish['out']} → {publish.get('url') or NEW_ARTIFACT}"


def hook_post_bash_publish(payload: dict, env: dict, now: datetime.datetime, out) -> None:
    """One reminder line after a board.py command while the published page lags its events. Never for a lane."""
    command = (payload.get("tool_input") or {}).get("command") or ""
    if "board.py" not in command or tool_failed(payload):
        return
    cwd = Path(payload.get("cwd") or os.getcwd())
    for invocation in board_invocations(command):
        if (invocation.assignments.get("STATUS_BOARD_BY") or env.get("STATUS_BOARD_BY")) == "lane":
            return
        board_dir = board_of_invocation(invocation, cwd, env)
        if board_dir is None:
            continue
        line = publish_lag_line(board_dir, now)
        if line:
            out(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": line}}))
        return


HOOKS: dict[str, Callable] = {
    "post-bash": hook_post_bash,
    "post-bash-publish": hook_post_bash_publish,
    "pre-artifact": hook_pre_artifact,
    "post-artifact": hook_post_artifact,
    "prompt": lambda payload, env, now, out: hook_check("prompt", payload, env, now, out),
    "stop": lambda payload, env, now, out: hook_check("stop", payload, env, now, out),
}


def run_hook(mode: str, payload: dict, env: dict, now: datetime.datetime, out, err) -> int:
    handler = HOOKS.get(mode)
    if handler is not None:
        handler(payload, env, now, out)
    return 0


def cmd_check(ctx: Context, args, stdin) -> int:
    if args.hook:
        # A hook fails open: any error is a silent exit 0, never a broken turn (design §7).
        with contextlib.suppress(Exception):
            try:
                payload = json.loads(stdin.read() or "{}")
            except ValueError:
                payload = {}
            if isinstance(payload, dict):
                run_hook(args.hook, payload, ctx.env, ctx.now, ctx.out, ctx.err)
        return 0
    b = load(ctx.board_dir)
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
    if args.markdown:
        import page  # noqa: PLC0415
        ctx.out(page.render_markdown(b, ctx.now).rstrip("\n"))
        return 0
    derive(b, ctx.now)
    phases = [p for p in b.phases.values() if not p.dropped]
    if args.phase:
        phase = require_phase(b, args.phase)
        done, total = counts(b, phase)
        milestone = milestone_text(b, phase)
        ctx.out(f"{phase.id} {phase.name}: {phase.state} {done}/{total}{f' · {milestone}' if milestone else ''}"
                f"{' · top' if phase.id in b.top else ''} · active {short_hours(phase.active)}")
        for task in (b.tasks[r] for r in phase.tasks):
            if task.state in ("running", "blocked", "ready", "parked"):
                ctx.out(f"  {task.ref} {task.state}: {task.title}")
        return 0
    top_line = top_text(b)
    if top_line:
        ctx.out(f"top: {top_line}")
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
            ctx.out(f"{state}: {' '.join(phase_label(b, b.phases[pid]) for pid in by_state[state])}")
    if by_state.get("parked"):
        parks = [(pid, parked(b.phases[pid].parks)) for pid in by_state["parked"]]
        ctx.out("parked: " + " ".join(f"{pid} (until {park.until})" if park and park.until else pid for pid, park in parks))
    owner = [bl for bl in b.all_blockers if bl.cleared is None and bl.target.startswith("owner:")]
    if owner:
        ctx.out("waiting on you: " + "; ".join(f"{bl.id} {bl.target[6:]} ({bl.holder})" for bl in owner))
    sigs = signals(ctx.board_dir, b, ctx.now, with_git=False)
    if sigs:
        ctx.out("staleness: " + " · ".join(s.text for s in sigs))
    return 0


def phase_label(b: Board, phase: Phase) -> str:
    """'P21 (P21a 14/15)', or the bare id when the phase has no unfinished milestone."""
    milestone = milestone_text(b, phase)
    return f"{phase.id} ({milestone})" if milestone else phase.id


def top_text(b: Board) -> str:
    """'P21 P21a 14/15 · ready — why', the top phases with their current milestone and state; '' with none."""
    parts = []
    for pid in b.top:
        phase = b.phases.get(pid)
        if phase is not None:
            milestone = milestone_text(b, phase)
            parts.append(f"{pid}{f' {milestone}' if milestone else ''} · {phase.state}")
    if not parts:
        return ""
    return "; ".join(parts) + (f" — {b.top_why}" if b.top_why else "")


def cmd_graph(ctx: Context, b: Board, args) -> int:
    derive(b, ctx.now)
    phases = [require_phase(b, args.phase)] if args.phase else list(b.phases.values())
    for p in phases:
        waits = ", ".join(f"{bl.target}" + ("" if b.phase_of(bl.holder) is p and bl.holder == p.id else f" ({bl.holder})")
                          for bl in p.waits_on) or "—"
        ctx.out(f"{p.id} [{p.state}] waits on: {waits} · unblocks: {', '.join(p.unblocks) or '—'}")
    return 0


def cmd_log(ctx: Context, log: Log, args) -> int:
    events = [e for e in log.events if (not args.ref or str(e.get("ref") or "").split(".")[0] == args.ref
                                        or e.get("ref") == args.ref) and (not args.type or e.get("type") == args.type)]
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
    c.add_argument("--idle-limit", help="S12: a running phase's worktree idle this long, e.g. 3h (8 h at night)")
    c.add_argument("--top", action="append", metavar="PHASE",
                   help="the owner's top priority (repeatable; a milestone names its phase; 'none' clears)")
    c.add_argument("--why", help="why it is top")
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
    c.add_argument("--milestone", action="append", metavar="NAME=GATE",
                   help="a milestone ending at gate task GATE, e.g. P21a=14 (repeatable; NAME= removes it)")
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
    c.add_argument("--on")
    c.add_argument("--until-pr", metavar="OWNER/REPO#N", help="tick closes the block when this PR merges")
    c.add_argument("--until-issue", metavar="OWNER/REPO#N", help="tick closes the block when this issue closes")
    c.add_argument("--until", metavar="TEXT", help="the release condition, shown on the page")
    c = cmd("unblock", "close a block by id (B23), or every open block on a ref (P6.16)")
    c.add_argument("id", metavar="ID|REF")
    c.add_argument("--ref", help="refuse unless the block is on this ref")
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
    c.add_argument("--tracks", metavar="OWNER/REPO#N", help="tick closes it when this PR merges or issue closes")
    c = cmd("park", "set a phase or task aside (a night rule): idle, not running")
    c.add_argument("ref")
    c.add_argument("--until", help="when it resumes, e.g. 08:00")
    c.add_argument("--why", required=True)
    c = cmd("unpark", "resume a parked phase or task (start, done and note do this too)")
    c.add_argument("ref")
    c = cmd("undo", "retract an event")
    c.add_argument("seq", type=int)
    c.add_argument("why")
    c = cmd("sync", "reconcile ledgers and GitHub")
    c.add_argument("--ledgers", action="store_true")
    c.add_argument("--gh", action="store_true")
    c.add_argument("--dry-run", action="store_true")
    c = cmd("tick", "the periodic check-in: sync, auto-closures, check, render; silent when nothing is due")
    c = cmd("status", "a few lines: where the run stands")
    c.add_argument("phase", nargs="?")
    c.add_argument("--markdown", action="store_true", help="the board as a Markdown status list, for a chat reply")
    c = cmd("graph", "waits-on and unblocks")
    c.add_argument("phase", nargs="?")
    c = cmd("log", "the events")
    c.add_argument("--tail", type=int, default=20)
    c.add_argument("--ref")
    c.add_argument("--type", help="only events of this type, e.g. decide")
    c = cmd("render", "write the page")
    c.add_argument("--out")
    c.add_argument("--local", action="store_true", help="offline: a Markdown status list in a local file, no artifact")
    c = cmd("published", "record a publish (the PostToolUse hook does this)")
    c.add_argument("--url")
    c.add_argument("--path")
    c.add_argument("--unavailable", action="store_true")
    c.add_argument("--minutes", type=int, default=UNAVAILABLE_MINUTES)
    c = cmd("check", "is the page current?")
    c.add_argument("--hook", choices=tuple(HOOKS))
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
    "drop": cmd_drop, "decide": cmd_decide, "followup": cmd_followup, "park": cmd_park, "unpark": cmd_unpark,
}
LANE_COMMANDS = frozenset({"note", "block"})  # owner ruling 2: lanes may only note and block
# The other commands that write the store or its publish state, and when they do; a lane runs none of them.
WRITING_COMMANDS: dict[str, Callable] = {
    "undo": lambda args: True,
    "tick": lambda args: True,
    "sync": lambda args: not args.dry_run,
    "import": lambda args: not args.dry_run or args.ack is not None,
    "published": lambda args: True,
    "render": lambda args: bool(args.out),
    "attach": lambda args: bool(args.out),
}


# The arguments that name a phase or a task: a milestone in them names its phase (P21a → P21, P21a.14 → P21.14).
REF_ARGUMENTS = ("ref", "phase", "on")


def resolve_refs(b: Board, args) -> None:
    for name in REF_ARGUMENTS:
        value = getattr(args, name, None)
        if isinstance(value, str):
            setattr(args, name, b.resolve(value))


def writes(command: str, args) -> bool:
    return command in EVENT_COMMANDS or WRITING_COMMANDS.get(command, lambda a: False)(args)


def auto_render(ctx: Context) -> None:
    publish = read_json(ctx.board_dir / PUBLISH, {})
    out = publish.get("out")
    b = load(ctx.board_dir)
    if out:
        render_to(ctx.board_dir, b, Path(out), ctx.now)
    line = publish_line(ctx.board_dir, b) or local_line(ctx.board_dir, b)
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
        with contextlib.suppress(Exception):  # a hook fails open (design §7)
            args = argparse.Namespace(hook=argv[2], json=False)
            ctx = Context(Path("."), Path("."), clock(), None, False, None, "hook", env, out, err)
            cmd_check(ctx, args, stdin)
        return 0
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
                      getattr(args, "quiet", False), env.get("CLAUDE_CODE_SESSION_ID") or env.get("CLAUDE_SESSION_ID"))
        if by == "lane" and command not in LANE_COMMANDS and writes(command, args):
            raise Refused(f"a lane session may only note and block; the controller runs {command}")
        if command in EVENT_COMMANDS:
            with locked(board_dir):
                log = read_log(board_dir)
                b = fold(log, board_dir.name)
                resolve_refs(b, args)
                events = append(board_dir, log, EVENT_COMMANDS[command](ctx, b, args))
            for event in events:
                if not ctx.quiet or event["type"] == "unblock":  # what an unblock closed is always said
                    out(f"{event['seq']} {event['at']} {summary_line(event)}")
            if events:
                auto_render(ctx)
            return 0
        if command == "undo":
            with locked(board_dir):
                log = read_log(board_dir)
                events = append(board_dir, log, cmd_undo(ctx, fold(log, board_dir.name), args, log))
            out(f"{events[-1]['seq']} {events[-1]['at']} undo {args.seq}")
            auto_render(ctx)
            return 0
        if command == "sync":
            rc = cmd_sync(ctx, None, args)
            auto_render(ctx)
            return rc
        if command == "check":
            return cmd_check(ctx, args, stdin)
        if command == "tick":
            return cmd_tick(ctx, args)
        log = read_log(board_dir)
        for problem in log.problems:
            err(f"warning: {problem}")
        # only the commands that read the board fold it (and so write its cache): never import, a dry run too
        b = fold(log, board_dir.name, board_dir) if command in ("status", "graph", "render") else None
        if b is not None:
            resolve_refs(b, args)
        if command == "status":
            return cmd_status(ctx, b, args)
        if command == "graph":
            return cmd_graph(ctx, b, args)
        if command == "log":
            return cmd_log(ctx, log, args)
        if command == "render":
            publish = read_json(board_dir / PUBLISH, {})
            target = Path(args.out).expanduser().resolve() if args.out else Path(publish.get("out") or board_dir / DEFAULT_PAGE)
            # --local makes the board offline; a render with --out and without it returns to the artifact
            mode = LOCAL_MODE if args.local else (None if args.out else publish.get("mode"))
            if args.out or args.local or not publish.get("out") or mode != publish.get("mode"):
                with locked(board_dir):
                    publish = read_json(board_dir / PUBLISH, {})
                    publish["out"] = str(target)
                    if mode:
                        publish["mode"] = mode
                    elif publish.pop("mode", None):
                        publish.pop("published_hash", None)  # the artifact never saw this board's pages
                    write_json(board_dir / PUBLISH, publish)
            size = render_to(board_dir, b, target, now)
            attach_session(env, ctx.session, board_dir, now, by=ctx.by)
            line = publish_line(board_dir, b) or local_line(board_dir, b)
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
            record = record_publish(board_dir, path, args.url, now, session=None if ctx.by == "lane" else ctx.session)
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
