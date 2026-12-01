"""status-board 2.0: `board.py import` — populate a board from the files a run leaves behind.

A board started late is still complete (design §11). Every source is a function that turns files
into events; each event carries a `src` key derived from its source, never from the run, so a
second import appends nothing, and a better source appended later wins in the fold by its `prov`
rank instead of rewriting anything. What cannot be inferred is listed, never guessed.

Sources (design §11.3), one function each:
    roadmap      phases, names, goals, order, repository, needs
    plans        each phase's tasks; review/rulings files as decisions; superseded plans skipped
    crossplan    dated decisions from the roadmap's cross-plan notes
    ledgers      SDD progress.md: task start/report/done, fix rounds, rulings, blockers, handovers
    git          commit dates of the shas a ledger names, where the lane is a git worktree
    times        the 1.x time log: every start, report, done, step and idle, ids mapped by title
    status       a 1.x STATUS.md: land hints, notes, PRs, blockers, decisions, follow-ups
    gh           merged and open PRs of each repository, matched to phases
"""

from __future__ import annotations

import datetime
import fnmatch
import hashlib
import json
import os
import re
import shutil
from pathlib import Path

import board as bd

PLAN_NAME = re.compile(r"-p(\d+)([a-z]?)-(.+)\.md$")
# How a file in the plans directory is read: (pattern on the file name, kind). First match wins.
CLASSIFY = (
    (re.compile(r"-roadmap-crossplan-notes\.md$"), "crossplan"),
    (re.compile(r"-roadmap\.md$"), "roadmap"),
    (re.compile(r"-p\d+[a-z]?-(?:review|rulings)\.md$"), "rulings"),
    (re.compile(r"-p\d+[a-z]?-.+\.md$"), "plan"),
)
ROADMAP_ROW = re.compile(r"^\|\s*(P\d+[a-z]?)\s*\|(.*)\|\s*$")
PLAN_TITLE = re.compile(r"^#\s+(?:\w+\s+)?P\d+[a-z]?\s*[:—–-]\s*(.+?)\s*(?:[—–-]\s*)?(?:Implementation Plan)?\s*$", re.I)
P_ID = re.compile(r"\bP(\d+)([a-z]?)\b")
P_RANGE = re.compile(r"\bP(\d+)\s*[–-]\s*P(\d+)\b")
REPO_MARK = re.compile(r"\(\*\*([\w-]+) repo\*\*\)")
SIDE_GROUPS = frozenset({"X", "VF", "FIX"})
DATED_HEADING = re.compile(r"^#{2,3}\s+(.*?)(\d{4}-\d\d-\d\d)(?:[ T](\d\d:\d\d))?(.*)$")
DATED_QUOTE = re.compile(r"^>\s*\*\*(\d{4}-\d\d-\d\d)(?:[ T](\d\d:\d\d(?::\d\d)?))?\s*([^*]*)\*\*\s*(.*)$")
RULING_ITEM = re.compile(r"^\s*[-*]\s+\**Ruling\b\**[^:]*:\s*(.+)$", re.I)
LEDGER_RULING = re.compile(r"^(?:Owner )?Rulings?\b[^:]*:\s*(.+)$", re.I)
NUMBERED = re.compile(r"\(\d+\)\s*")
LEDGER_BLOCK = re.compile(r"\b(?:not startable|BLOCKED on|blocked on|waits? (?:on|for)|after P\d+[a-z]? merges?)\b", re.I)
# A lane-wide pause until other phases merge: "Lane paused until P5 and P7 merge (ruling)."
LANE_PAUSE = re.compile(r"\b(?:lane|phase) paused until\b", re.I)
PER_TASK_WAIT = re.compile(r"Task ([\w-]+) \((?:after|waits? on) (P\d+[a-z]?(?:[.-][\w]+)?) merges?\)")
HANDOVER = re.compile(r"\b(HANDOVER|handover|PAUSED|paused)\b")
SHA = re.compile(r"\b[0-9a-f]{7,40}\b")
# The answer to a gh query the dry pass before the lock did not make: unknown, never a failure. The next
# import asks it.
NOT_ASKED = object()
# A 1.x log title names its plan task up front: "Task 17: …", "P19a Task 1: …", "Preflight + Task 1: …";
# "Rebase onto P4's Task 8 head" names someone else's.
TITLE_TASK = re.compile(r"^(?:(?:P\d+[a-z]?|Pre-?flight \+)\s+)?Task ([\w-]+)\b", re.I)
STATUS_ROW = re.compile(r"^\|(.+)\|\s*$")
STATUS_MERGED = re.compile(r"Merged (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
STATUS_PR = re.compile(r"\bPR #(\d+)\b")
ENTRY = re.compile(r"^\s*[-*]\s+(?:\*\*)?(\d{4}-\d\d-\d\d \d\d:\d\d(?::\d\d)?)(?:\*\*)?\s*[:—–-]+\s*(.*)$")
PR_PARTIAL = re.compile(r"\b(?:Tasks? (\d+[a-z]?(?:\s*[–-]\s*\d+|(?:,\s*|,? and\s+)\d+[a-z]?)*)|Units? (\w+))", re.I)
# A ledger line that records a PR's merge: "Unit A: MERGED as PR #9", "Unit B1: MERGED — PR #12".
LEDGER_MERGED = re.compile(r"^Unit\s+([\w-]+):\s*MERGED\b.*?\bPR #(\d+)\b", re.I)
# A commit message on a plan line that says "commit": "**Step 5: Commit** `feat(api): …`".
PLAN_COMMIT = re.compile(r"`([a-z]+(?:\([^)`]*\))?!?: [^`]+)`")
# A plan's part that needs nothing unmerged: "**Can start on master now:** Tasks 0–14 (P21a)".
MASTER_NOW = re.compile(r"\bmaster now\W*Tasks? (\d+)\s*[–-]\s*(\d+)")
# A roadmap dependency clause that holds no task: a PR's timing, or "master now".
NOT_A_NEED = re.compile(r"\bPR\b|\bmaster now\b")
# How long after a PR's merge a ledger may still be catching up on the tasks the PR held.
MERGE_SLACK = datetime.timedelta(hours=12)
# Words that say nothing about which side lane a STATUS.md row is.
SIDE_NOISE = frozenset({"the", "and", "for", "own", "pre", "existing", "bug", "with", "fix", "fixes", "master"})
PR_PHASE = re.compile(r"\bP(\d+[a-z]?)\b|\bphase (\d+[a-z]?)\b", re.I)
NOISE_WORDS = frozenset({"master", "all", "and", "now", "merged", "merge", "", "the"})


def sha1(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def phase_id(number: str, letter: str = "") -> str:
    return f"P{int(number)}{letter}"


def task_range(order: list[str], first: str, last: str) -> list[str]:
    """The plan tasks from `first` to `last` by number, parts (9b) included: "5–9" → 5, 6, 7, 8, 9, 9b."""
    lo, hi = int(re.match(r"\d+", first).group(0)), int(re.match(r"\d+", last).group(0))
    return [i for i in order if re.match(r"\d+", i) and lo <= int(re.match(r"\d+", i).group(0)) <= hi]


def task_span(ids: list[str]) -> str:
    """Task ids as a phrase: "Tasks 1–4", "Task 1", "Tasks 9, 11, 13"."""
    numbers = [int(i) for i in ids if i.isdigit()]
    if len(ids) > 2 and len(numbers) == len(ids) and numbers == list(range(numbers[0], numbers[-1] + 1)):
        return f"Tasks {ids[0]}–{ids[-1]}"
    return ("Task " if len(ids) == 1 else "Tasks ") + ", ".join(ids)


def date_only(text: str, time: str | None = None) -> tuple[datetime.datetime | None, str]:
    if time:
        moment = bd.stamp(f"{text} {time}" + (":00" if len(time) == 5 else ""))
        return moment, ("logged" if len(time) == 8 else "estimate")
    moment = bd.stamp(f"{text} 00:00:00")
    return moment, "inferred"


def first_clause(text: str, limit: int = 220) -> str:
    text = re.sub(r"\*\*|`", "", text).strip()
    cut = re.split(r";\s|\.\s", text, maxsplit=1)[0]
    return cut if len(cut) <= limit else cut[: limit - 1].rstrip() + "…"


def read_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def mtime_of(path: Path) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(path.stat().st_mtime).replace(microsecond=0)


def parse_toml(text: str) -> dict:
    """The subset lanes.toml needs: [Section], key = "string" | ["a", "b"] | 12, # comments."""
    out: dict = {}
    section = out
    for raw in text.splitlines():
        line = re.sub(r'\s+#[^"]*$|^\s*#.*$', "", raw).strip()  # a comment, never a '#' inside a string
        if not line:
            continue
        m = re.fullmatch(r"\[([^\]]+)\]", line)
        if m:
            section = out.setdefault(m.group(1).strip(), {})
            continue
        key, _, value = line.partition("=")
        section[key.strip()] = json.loads(value.strip())
    return out


class Importer:
    def __init__(self, ctx: bd.Context, log: bd.Log, args, gh=bd.gh_json) -> None:
        self.ctx = ctx
        self.gh = gh  # gh_json, or the answers fetched before the lock was taken
        self.args = args
        self.log = log
        self.events: list[dict] = []
        self.sources = set(bd.fold(log).sources)
        self.gaps: list[tuple[str | None, str]] = []
        self.notes: list[str] = []
        self.id_map: list[str] = []
        self.plan_files: dict[str, Path] = {}  # plan basename → path
        self.plan_phase: dict[str, str] = {}   # plan basename → phase id
        self.splits: dict[str, list[str]] = {}  # roadmap id → its sub-phases (P14 → P14a, P14b)
        self.lanes: dict = {}
        self.unknown_tasks: dict[str, set] = {}
        self.folded: dict[str, str] = {}  # roadmap row → the plan phase that holds it as a part (P20a → P20)
        self.side_rows: set[str] = set()  # side lanes a STATUS.md row has been matched to
        self.status_prs: dict[str, tuple[str, str]] = {}  # PR key → (phase, src) a STATUS.md row names
        self.landing_prs: dict[str, str] = {}  # PR key → the phase a "landed" STATUS.md row says it landed
        self.status_lands: dict[str, tuple[dict, str, datetime.datetime]] = {}  # undated landings GitHub may date
        self.prs_seen: set[str] = set()  # PRs GitHub reported, matched to a phase
        self.board = bd.fold(log, close=False)
        self.ledger_reads: dict[str, dict] = {}  # ledger → what this import read of it, for sync.json

    # ------------------------------------------------------------------ plumbing

    def emit(self, kind: str, ref: str | None, data: dict, src: str, *, at: datetime.datetime | None = None,
             prov: str = "logged") -> None:
        if src in self.sources:
            return
        self.sources.add(src)
        self.events.append(bd.envelope(kind, ref, data, self.ctx.now, at=at, by="migrate", prov=prov, src=src))

    def refold(self) -> bd.Board:
        numbered = []
        seq = self.log.seq
        for event in self.ordered():
            seq += 1
            numbered.append({**event, "seq": seq})
        self.board = bd.fold(bd.Log(self.log.events + numbered, self.log.hash, []), close=False)
        return self.board

    def ordered(self) -> list[dict]:
        """Configuration first (as written), then everything timed, oldest first."""
        config = [e for e in self.events if e["type"] not in bd.TIMED_TYPES and e["type"] != "task.commits"]
        timed = [e for e in self.events if e not in config]
        timed.sort(key=lambda e: e["at"])
        return config + timed

    def gap(self, ref: str | None, text: str) -> None:
        if (ref, text) not in self.gaps:
            self.gaps.append((ref, text))

    def phase_exists(self, pid: str) -> bool:
        return pid in self.board.phases

    def resolve_phase(self, pid: str) -> str | None:
        """A roadmap id as the board knows it: itself, or the last part of a split (P14 → P14b)."""
        if self.phase_exists(pid):
            return pid
        if pid in self.folded:
            return self.folded[pid]
        parts = self.splits.get(pid) or sorted(p for p in self.board.phases if re.fullmatch(rf"{pid}[a-z]", p))
        return parts[-1] if parts else None

    # ------------------------------------------------------------------ the plans directory

    def plan_dir_files(self) -> list[Path]:
        if not self.args.plans:
            return []
        folder = Path(self.args.plans).expanduser()
        return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix == ".md" and self.matches(p.name))

    def matches(self, name: str) -> bool:
        """Whether a plan (or a ledger's directory) belongs to this run: --match, bare or after a date."""
        match = self.args.match or "*"
        return fnmatch.fnmatch(name, match) or fnmatch.fnmatch(name, f"*-{match}")

    def classify(self, files: list[Path]) -> dict[str, list[Path]]:
        kinds: dict[str, list[Path]] = {}
        for path in files:
            kind = next((k for pattern, k in CLASSIFY if pattern.search(path.name)), "ignored")
            kinds.setdefault(kind, []).append(path)
        for path in kinds.get("ignored", []):
            self.notes.append(f"ignored: {path.name}")
        return kinds

    def roadmap_rows(self, path: Path) -> list[dict]:
        rows = []
        for line in read_lines(path):
            m = ROADMAP_ROW.match(line)
            if not m:
                continue
            cells = [c.strip() for c in m.group(2).split("|")]
            if len(cells) < 3:
                continue
            plan, delivers, depends = cells[0], cells[1], cells[-1]
            repo = REPO_MARK.search(plan)
            name = re.sub(r"\s*\(\*\*[^)]*\*\*\)|\s*\(was [^)]*\)", "", plan).strip()
            rows.append({"id": m.group(1), "name": name, "goal": first_clause(delivers),
                         "depends": depends, "repo": repo.group(1) if repo else None})
        return rows

    def plan_title(self, path: Path) -> str:
        for line in read_lines(path)[:5]:
            m = PLAN_TITLE.match(line)
            if m:
                return m.group(1).strip(" —-")
        return path.stem

    def import_plans(self) -> None:
        files = self.plan_dir_files()
        kinds = self.classify(files)
        roadmap = Path(self.args.roadmap).expanduser() if self.args.roadmap else None
        if roadmap and not roadmap.is_absolute() and self.args.plans:
            roadmap = Path(self.args.plans).expanduser() / roadmap
        roadmaps = [roadmap] if roadmap else kinds.get("roadmap", [])
        rows = self.roadmap_rows(roadmaps[0]) if roadmaps else []
        row_ids = {r["id"] for r in rows}

        plans: dict[str, list[Path]] = {}
        for path in kinds.get("plan", []):
            m = PLAN_NAME.search(path.name)
            plans.setdefault(phase_id(m.group(1), m.group(2)), []).append(path)
        tasks_of: dict[str, tuple[Path, list]] = {}
        for pid, paths in sorted(plans.items()):
            with_tasks = [(p, bd.plan_tasks(p)) for p in paths]
            chosen = [(p, t) for p, t in with_tasks if t]
            for p, t in with_tasks:
                if t:
                    continue
                parts = sorted({x for x in list(plans) + list(row_ids) if re.fullmatch(rf"{pid}[a-z]", x)})
                if parts:
                    self.gap(pid, f"plan {p.name} superseded by {', '.join(parts)}? (skipped)")
                elif chosen:
                    self.notes.append(f"{pid}: {p.name} has no tasks; {chosen[0][0].name} is the plan")
                else:
                    self.gap(pid, f"plan {p.name} has no '### Task' headings")
            if chosen:
                tasks_of[pid] = chosen[0]
                if len(chosen) > 1:
                    self.gap(pid, f"{len(chosen)} plan files with tasks; using {chosen[0][0].name}")
            for p, _ in with_tasks:
                self.plan_files[p.name] = p
                self.plan_phase[p.name] = pid

        # Split roadmap rows: P14 in the roadmap, P14a and P14b as plans.
        for pid in tasks_of:
            parent = pid.rstrip("abcdefghijklmnopqrstuvwxyz")
            if pid != parent and pid not in row_ids and parent in row_ids:
                self.splits.setdefault(parent, []).append(pid)
        for parent, parts in self.splits.items():
            parts.sort()
            self.notes.append(f"{parent} is split into {', '.join(parts)}")

        # One plan for several roadmap rows: P20's plan holds the rows P20a and P20b as its parts.
        for pid in tasks_of:
            parts = [r["id"] for r in rows if pid not in row_ids and re.fullmatch(rf"{pid}[a-z]", r["id"])
                     and r["id"] not in tasks_of]
            self.folded.update({part: pid for part in parts})
            if parts:
                self.notes.append(f"roadmap rows {', '.join(parts)} are parts of {pid}'s plan")

        order = 0
        for row in rows:
            order += 10
            holder = self.folded.get(row["id"])
            if holder:
                if holder not in self.board.phases and not any(e["ref"] == holder for e in self.events
                                                               if e["type"] == "phase.add"):  # at its first row
                    self.emit("phase.add", holder, {"name": self.plan_title(tasks_of[holder][0]), "goal": row["goal"],
                                                    "order": order, "plans": [str(tasks_of[holder][0])]},
                              f"roadmap:{holder}")
                continue
            ids = self.splits.get(row["id"], [row["id"]])
            for index, pid in enumerate(ids):
                name = row["name"] if pid == row["id"] else self.plan_title(tasks_of[pid][0])
                data = {"name": name, "goal": row["goal"] if pid == row["id"] else "", "order": order + index}
                if row["repo"]:
                    data["repo"] = row["repo"]
                if pid in tasks_of:
                    data["plans"] = [str(tasks_of[pid][0])]
                self.emit("phase.add", pid, data, f"roadmap:{pid}")
        for pid, (path, _) in tasks_of.items():
            if pid not in row_ids and pid not in self.folded.values() and not any(pid in parts for parts in self.splits.values()):
                order += 10
                self.emit("phase.add", pid, {"name": self.plan_title(path), "plans": [str(path)], "order": order},
                          f"plan-phase:{pid}")
                self.gap(pid, "not in the roadmap; named from its plan's title")
        self.refold()

        dated = re.match(r"(\d{4}-\d\d-\d\d)", roadmaps[0].name) if roadmaps else None
        roadmap_at = date_only(dated.group(1))[0] if dated else None  # a roadmap need holds from the roadmap's day
        wanted: dict[str, list[str]] = {}  # phase → its needs, in roadmap order (a folded plan has several rows)
        for row in rows:
            needs, free = self.parse_depends(row["depends"], row["id"])
            ids = [self.folded[row["id"]]] if row["id"] in self.folded else self.splits.get(row["id"], [row["id"]])
            for index, pid in enumerate(ids):
                mine = needs if index == 0 else [ids[index - 1]]
                if self.board.phases.get(pid) is None:
                    continue
                wanted.setdefault(pid, []).extend(n for n in mine if n != pid and n not in wanted[pid])
                for text in (free if index == 0 else []):
                    self.emit("block", pid, {"id": self.next_blocker(), "on": f"ext:{text}", "what": text},
                              f"needs-ext:{pid}:{sha1(text)}", at=roadmap_at, prov="inferred")
                    self.gap(pid, f'depends on "{text}" — kept as ext: (map it to a pr: target?)')
        for pid, mine in wanted.items():
            if bd.needs_cycle(self.board, pid, mine):
                self.gap(pid, f"needs {', '.join(mine)} would make a cycle; left out")
            elif mine:
                self.emit("phase.set", pid, {"needs": mine}, f"needs:{pid}:{sha1(','.join(mine))}")
                self.board.phases[pid].needs = mine
        # A plan part that "can start on master now" is free of the phase's needs: they hold the rest.
        for pid, (path, tasks) in tasks_of.items():
            free_part = MASTER_NOW.search(path.read_text(encoding="utf-8", errors="replace"))
            if free_part and pid in self.board.phases:
                held = [t for t, _ in tasks if t not in task_range([t for t, _ in tasks], free_part.group(1), free_part.group(2))]
                self.emit("phase.set", pid, {"need_tasks": held}, f"need-tasks:{pid}:{sha1(','.join(held))}")
                self.notes.append(f"{pid}: Tasks {free_part.group(1)}–{free_part.group(2)} start on master now; "
                                  f"its needs hold {task_span(held) if held else 'no task'}")
        for pid, (path, tasks) in tasks_of.items():
            if pid in self.board.phases:
                self.emit("plan.import", pid, {"path": str(path), "tasks": tasks, "removed": []},
                          f"plan:{path.name}:{sha1(json.dumps(tasks))}")
        for path in kinds.get("rulings", []):
            self.import_rulings(path)
        for path in kinds.get("crossplan", []):
            self.import_crossplan(path)
        self.refold()

    def next_blocker(self) -> str:
        existing = set(self.board.blockers) | {e["data"].get("id") for e in self.events if e["type"] == "block"}
        return bd.next_id("B", [x for x in existing if x])

    def parse_depends(self, text: str, own: str) -> tuple[list[str], list[str]]:
        clean = re.sub(r"\([^)]*\)", "", text.replace("**", ""))
        # "master now; PR opens after P4–P8 merge": what the PR waits for, not the tasks
        clean = ";".join(seg for seg in clean.split(";") if not NOT_A_NEED.search(seg))
        found: list[str] = []
        for a, z in P_RANGE.findall(clean):
            found += [f"P{n}" for n in range(int(a), int(z) + 1)]
        clean_ids = P_RANGE.sub(" ", clean)
        found += [phase_id(n, l) for n, l in P_ID.findall(clean_ids)]
        needs = []
        for pid in found:
            resolved = self.resolve_phase(pid)
            if resolved is None:
                self.gap(own, f"needs {pid}: no such phase (left out)")
            elif resolved not in needs and resolved != own:
                needs.append(resolved)
        free = []
        for segment in re.split(r"[,;]", clean):
            for piece in re.split(r"\band\b", segment):
                words = [w for w in re.findall(r"[\w'’-]+", piece) if w.lower() not in NOISE_WORDS]
                # free text is a whole clause with no phase in it: "the migration session's … work"
                if P_ID.search(piece) or len(words) < 3 or words[0].lower() in ("each", "for", "then"):
                    continue
                free.append(" ".join(words))
        return needs, free

    def import_rulings(self, path: Path) -> None:
        m = PLAN_NAME.search(path.name)
        pid = self.resolve_phase(phase_id(m.group(1), m.group(2))) if m else None
        date = re.match(r"(\d{4}-\d\d-\d\d)", path.name)
        at, prov = date_only(date.group(1)) if date else (None, "inferred")
        for line in read_lines(path):
            r = RULING_ITEM.match(line)
            if r:
                text = first_clause(r.group(1), 300)
                self.emit("decide", None, {"text": text, "by": "ruling", "phase": pid},
                          f"rulings:{path.name}:{sha1(text)}", at=at, prov=prov)

    def import_crossplan(self, path: Path) -> None:
        lines = read_lines(path)
        for index, line in enumerate(lines):
            m = DATED_HEADING.match(line)
            q = DATED_QUOTE.match(line) if not m else None
            if not (m or q):
                continue
            if m:
                title = (m.group(1) + m.group(4)).strip(" —–-:")
                at, prov = date_only(m.group(2), m.group(3))
                body = next((l for l in lines[index + 1:] if l.strip() and not l.startswith("#")), "")
            else:
                title = q.group(3).strip(" —–-:")
                at, prov = date_only(q.group(1), q.group(2))
                body = q.group(4)
            text = first_clause(f"{title}: {body.lstrip('-* ')}" if title else body, 300)
            self.emit("decide", None, {"text": text, "by": "ruling"}, f"crossplan:{sha1(line)}", at=at, prov=prov)

    # ------------------------------------------------------------------ lanes and ledgers

    def discover(self) -> dict[str, list[Path]]:
        ledgers: dict[str, list[Path]] = {}
        if self.args.discover:
            root = Path(self.args.discover).expanduser()
            skipped = 0
            for path in sorted(root.glob("*/.superpowers/sdd/*/progress.md")):
                first = read_lines(path)[:1]
                m = re.search(r"plan:\s*(\S+\.md)", first[0]) if first else None
                name = Path(m.group(1)).name if m else None
                if not self.matches(name or path.parent.name):  # another run's ledger: not ours to report
                    skipped += 1
                    continue
                if name is None:
                    self.gap(None, f"{path}: first line names no plan")
                    continue
                pid = self.plan_phase.get(name)
                if pid is None:
                    pm = PLAN_NAME.search(name)
                    pid = self.resolve_phase(phase_id(pm.group(1), pm.group(2))) if pm else None
                if pid is None or pid not in self.board.phases:
                    self.gap(None, f"{path.parent.parent.parent.parent.name}: ledger for {name}, no such phase")
                    continue
                ledgers.setdefault(pid, []).append(path)
            if skipped:
                self.notes.append(f"discover: skipped {skipped} ledger{'s' if skipped != 1 else ''} "
                                  f"whose plan does not match '{self.args.match or '*'}'")
        if self.args.lanes:
            self.lanes = parse_toml(Path(self.args.lanes).expanduser().read_text(encoding="utf-8"))
            for pid, lane in self.lanes.items():
                for ledger in lane.get("ledgers", []):
                    ledgers.setdefault(pid, []).append(Path(ledger).expanduser())
        return ledgers

    def import_lanes(self, ledgers: dict[str, list[Path]]) -> None:
        for pid, paths in ledgers.items():
            worktree = paths[0].parents[3]
            data: dict = {"ledgers": [str(p) for p in paths], "worktree": str(worktree)}
            branch = bd.git("branch", "--show-current", cwd=worktree) if (worktree / ".git").exists() else None
            if branch:
                data["branch"] = branch
            lane = self.lanes.get(pid, {})
            for key, field in (("repo", "repo"), ("worktree", "worktree"), ("branch", "branch"), ("landing_pr", "pr")):
                if lane.get(key):
                    data[field] = lane[key]
            if len(paths) > 1:
                self.notes.append(f"{pid}: {len(paths)} ledgers merged ({', '.join(p.parents[3].name for p in paths)})")
            self.emit("phase.set", pid, data, f"lane:{pid}:{sha1(json.dumps(data, sort_keys=True))}")
        for pid, lane in self.lanes.items():
            if pid not in ledgers and pid in self.board.phases:
                data = {f: lane[k] for k, f in (("repo", "repo"), ("worktree", "worktree"), ("branch", "branch"),
                                                ("landing_pr", "pr")) if lane.get(k)}
                if data:
                    self.emit("phase.set", pid, data, f"lane:{pid}:{sha1(json.dumps(data, sort_keys=True))}")
        self.refold()
        for pid, paths in ledgers.items():
            for path in paths:
                self.import_ledger(pid, path)
        self.refold()

    def import_ledger(self, pid: str, path: Path) -> None:
        phase = self.board.phases[pid]
        plan_key = Path(phase.plans[0]).name if phase.plans else pid
        order = [self.board.tasks[r].id for r in phase.tasks if self.board.tasks[r].in_plan]
        stat = path.stat()
        data = path.read_bytes()
        # sync goes on from what was read here: a line appended while the import runs is the next sync's
        self.ledger_reads[str(path)] = {"size": data.rfind(b"\n") + 1, "bytes": len(data), "mtime": stat.st_mtime}
        # a last line without its newline is still being written: the next sync reads it whole
        raw = data[: data.rfind(b"\n") + 1].decode("utf-8", "replace").splitlines()
        entries = bd.read_ledger(order, list(enumerate(raw, 1)))
        parsed = [entry.line for entry in entries]
        mtime = mtime_of(path)
        worktree = path.parents[3]
        is_git = (worktree / ".git").exists()

        def when_of(index: int) -> tuple[datetime.datetime, str]:
            line = parsed[index]
            if line.at:
                return line.at, line.prov
            after = next((p.at for p in parsed[index + 1:] if p.at), None)
            if after:
                return after, "estimate"
            before = next((p.at for p in reversed(parsed[:index]) if p.at), None)
            return (before, "estimate") if before else (mtime, "inferred")

        unknown = self.unknown_tasks.setdefault(pid, set())
        for index, entry in enumerate(entries):
            line = entry.line
            if not line.text or index == 0:
                continue
            key = entry.src(plan_key)
            at, prov = when_of(index)
            body = line.body
            if entry.unknown and line.task not in unknown:
                unknown.add(line.task)
                self.gap(f"{pid}", f"ledger names Task {line.task} ({line.verb}): {pid}'s plan has no task "
                                   f"{line.task} — {path.parents[3].name}/…/progress.md:{line.number}")
            ref = f"{pid}.{entry.task}"
            if entry.verb == "start":
                self.emit("task.start", ref, entry.task_data(), key, at=at, prov=prov)
            elif entry.verb == "report":
                self.emit("task.start", ref, {}, key + ":start", at=at, prov="estimate")
                self.emit("task.report", ref, {}, key, at=at, prov=prov)
                self.import_commits(ref, line.rest, worktree, is_git, "report")
            elif entry.verb == "done":
                self.emit("task.done", ref, entry.done_data(), key, at=at, prov=prov)
                self.import_commits(ref, line.rest, worktree, is_git)
            ruling = LEDGER_RULING.match(body.strip())
            if ruling:
                for n, part in enumerate(p for p in NUMBERED.split(ruling.group(1)) if p.strip()):
                    text = first_clause(part, 300)
                    self.emit("decide", None, {"text": text, "by": "ruling", "phase": pid}, f"{key}:ruling:{n}", at=at, prov=prov)
            self.import_blockers(pid, line, key, at, prov)
            if HANDOVER.search(line.text) and not (line.task and line.verb):
                self.emit("note", pid, {"text": first_clause(line.text, 300)}, key + ":note", at=at, prov=prov)

    def import_blockers(self, pid: str, line: bd.LedgerLine, key: str, at, prov: str) -> None:
        pairs: list[tuple[str, str]] = []
        for task_id, target in PER_TASK_WAIT.findall(line.text):
            pairs.append((f"{pid}.{task_id}", target))
        if not pairs and line.task and LEDGER_BLOCK.search(line.rest):
            for n, letter in P_ID.findall(line.rest):
                pairs.append((f"{pid}.{line.task}", phase_id(n, letter)))
            for n, letter, tid in re.findall(r"\bP(\d+)([a-z]?)[-.](F\d+|\d+[a-z]?)\b", line.rest):
                pairs = [(h, t) for h, t in pairs if t != phase_id(n, letter)]
                pairs.append((f"{pid}.{line.task}", f"{phase_id(n, letter)}.{tid}"))
        if not pairs and not line.task and LANE_PAUSE.search(line.text):
            pairs = [(pid, phase_id(n, letter)) for n, letter in P_ID.findall(line.text)]
        seen = set()
        for holder, target in pairs:
            target = target.replace("-", ".") if re.fullmatch(r"P\d+[a-z]?-\w+", target) else target
            if target == pid or target.startswith(pid + ".") or (holder, target) in seen:
                continue
            seen.add((holder, target))
            if holder not in self.board.tasks and holder not in self.board.phases:
                continue
            if bd.parse_target(target)[0] == "task" and target not in self.board.tasks:
                self.gap(holder, f'blocker "{target}": {target.split(".")[0]} has no task {target.split(".")[1]} (kept as ext:)')
                target = f"ext:{target}"
            elif bd.parse_target(target)[0] == "phase":
                resolved = self.resolve_phase(target)
                if resolved is None:
                    self.gap(holder, f'blocker "{target}": no such phase (kept as ext:)')
                    target = f"ext:{target}"
                else:
                    target = resolved
            what = first_clause(line.rest or line.text, 200)
            self.emit("block", holder, {"id": self.next_blocker(), "on": target, "what": what},
                      f"{key}:block:{holder}:{target}", at=at, prov=prov)

    def import_commits(self, ref: str, text: str, worktree: Path, is_git: bool, field: str = "end") -> None:
        """Retime a task from the commits a ledger line names: their last commit date is the line's
        `field` (a report line's commits end the implementation, not the task), the first its start."""
        if not is_git:
            return
        dates = []
        for sha in SHA.findall(text)[:12]:
            out = bd.git("show", "-s", f"--format=%ad|%cd", f"--date=format-local:{bd.STAMP_FORMAT}", sha, "--", cwd=worktree)
            if out and "|" in out:
                authored, committed = out.splitlines()[0].split("|")
                dates.append((bd.stamp(authored), bd.stamp(committed), sha))
        dates = [d for d in dates if d[0] and d[1]]
        if not dates:
            return
        first = min(d[0] for d in dates)
        last = max(d[1] for d in dates)
        shas = ",".join(sorted(d[2] for d in dates))
        self.emit("task.retime", ref, {"field": field, "at": bd.when(last), "prov": "git"}, f"git:{shas}:{field}", at=last,
                  prov="git")
        self.emit("task.retime", ref, {"field": "start", "at": bd.when(first), "prov": "estimate"}, f"git:{shas}:start",
                  at=first, prov="estimate")

    # ------------------------------------------------------------------ the 1.x time log

    def group_phase(self, group: str, names: dict[str, str]) -> str:
        if self.phase_exists(group):
            return group
        parts = self.splits.get(group) or sorted(p for p in self.board.phases if re.fullmatch(rf"{group}[a-z]", p))
        if parts:
            self.notes.append(f"time-log group {group} → {parts[0]}")
            return parts[0]
        self.emit("phase.add", group, {"name": names.get(group, group), "group": "side" if group in SIDE_GROUPS else None,
                                       "order": 100000}, f"log-group:{group}")
        self.refold()
        if group not in SIDE_GROUPS:
            self.gap(group, f"time-log group {group} is not a phase of the roadmap; added")
        return group

    def import_times(self) -> None:
        path = Path(self.args.times).expanduser()
        records = []
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            try:
                records.append((number, line, json.loads(line)))
            except ValueError:
                self.gap(None, f"{path.name}:{number}: not JSON")
        names = {r["group"]: r["name"] for _, _, r in records if r.get("event") == "group"}
        mapping: dict[str, str] = {}
        taken: set[str] = set()
        parts: dict[str, list[str]] = {}  # plan task → the log tasks that are its parts (2a, 2b), in order
        for number, line, r in records:
            if r.get("event") != "start":
                continue
            group = r.get("group") or r["task"].split(".", 1)[0]
            pid = self.group_phase(group, names)
            phase = self.board.phases[pid]
            planned = {self.board.tasks[x].id for x in phase.tasks if self.board.tasks[x].in_plan}
            m = TITLE_TASK.search(r.get("title", ""))
            local = r["task"].split(".", 1)[1] if "." in r["task"] else r["task"]
            base = bd.plan_task_of(planned, m.group(1)) if m else None
            if m and base and base != m.group(1):
                ref = f"{pid}.{base}"  # a part goes on with its plan task, after the log task that began it
                parts.setdefault(ref, [owner for owner, mapped in mapping.items() if mapped == ref]).append(r["task"])
                self.id_map.append(f"{r['task']} → {ref} (part {m.group(1)})")
            elif m and m.group(1) in planned and f"{pid}.{m.group(1)}" not in taken:
                ref = f"{pid}.{m.group(1)}"
                if ref != r["task"]:
                    self.id_map.append(f"{r['task']} → {ref}")
            else:
                extra_id = local if local not in planned else f"log-{local}"
                ref = f"{pid}.{extra_id}"
                if m and planned:
                    why = "taken by an earlier log task" if m.group(1) in planned else f"no plan task {m.group(1)}"
                    self.gap(r["task"], f'log task "{r.get("title", "")[:60]}" — {why}; mapped to extra {ref}')
            taken.add(ref)
            mapping[r["task"]] = ref
        for number, line, r in records:
            event = r.get("event")
            if event == "group":
                continue
            src = f"log:{path.name}:{number}:{sha1(line)}"
            logged = bd.stamp(r.get("logged"))
            at = bd.stamp(r.get("at")) or logged
            if event == "idle":
                where = r.get("where", "")
                ref = mapping.get(where) or (self.group_phase(where, names) if bd.PHASE_REF.match(where) else None)
                if ref:
                    self.emit("idle", ref, {"since": r.get("since"), "what": r.get("what", "")}, src, at=logged)
                continue
            ref = mapping.get(r.get("task", ""))
            if ref is None:
                continue
            if event == "done" and ref in parts and r.get("task") != parts[ref][-1]:
                continue  # an earlier part is done; its plan task goes on with the next part
            task = self.board.tasks.get(ref)
            if event == "start":
                owner = self.board.phases.get(ref.split(".", 1)[0])
                planned = bool(owner) and any(self.board.tasks[x].in_plan for x in owner.tasks)
                if task and task.in_plan:
                    data = {}
                elif planned:
                    data = {"extra": True, "title": r.get("title", "")}
                else:  # a phase with no plan: its logged tasks are its tasks
                    data = {"title": r.get("title", "")}
                self.emit("task.start", ref, data, src, at=at)
            elif event == "report":
                self.emit("task.report", ref, {}, src, at=at)
            elif event == "done":
                data = {"fix_rounds": r["fix_rounds"]} if r.get("fix_rounds") is not None else {}
                self.emit("task.done", ref, data, src, at=at)
            elif event == "step":
                self.emit("task.step", ref, {"step": r.get("step"), "title": r.get("title", ""),
                                             "kind": bd.step_kind(r.get("step", ""))}, src, at=at)
            elif event == "step-done":
                data = {"step": r.get("step")}
                if r.get("note"):
                    data["note"] = r["note"][:bd.NOTE_LIMIT]
                self.emit("task.step-done", ref, data, src, at=at)
            elif event == "step-commits":
                self.emit("task.commits", ref, {"step": r.get("step"), "first": r.get("first"), "last": r.get("last"),
                                                "count": r.get("count")}, src, at=at)
        self.refold()

    # ------------------------------------------------------------------ STATUS.md

    def import_status(self) -> None:
        path = Path(self.args.status).expanduser()
        lines = read_lines(path)
        updated = next((bd.stamp(m.group(1)) for m in (re.match(r"^\*\*Last updated:\*\*\s*(.+?)\s*$", l) for l in lines) if m), None)
        updated = updated or mtime_of(path)
        default_repo = self.board.repo or next(iter(self.board.repos), None) or "repo"
        section = None
        progress = False  # inside the progress table: | Phase | Tasks done | State | Where it is |
        for line in lines:
            if line.startswith("## "):
                section = line[3:].strip().lower()
            if line.strip().lower() == "**decisions:**":
                section = "decisions"
                continue
            row = STATUS_ROW.match(line)
            if row and not line.startswith("|---"):
                cells = [c.strip() for c in row.group(1).split("|")]
                if cells[0] == "Phase" and "State" in cells:
                    progress = True
                elif progress:
                    self.status_row(cells, updated, default_repo)
                continue
            progress = progress and line.startswith("|")
            entry = ENTRY.match(line)
            if section in ("decisions", "key rulings") and (entry or RULING_ITEM.match(line)):
                if not entry:
                    continue
                at = bd.stamp(entry.group(1) if len(entry.group(1)) == 19 else entry.group(1) + ":00")
                prov = "logged" if len(entry.group(1)) == 19 else "estimate"
                text = entry.group(2).strip()
                by = "owner" if re.match(r"(?i)owner\b", text) else "ruling"
                text = re.sub(r"(?i)^(owner|ruling)(\s*\([^)]*\))?\s*[—–:-]\s*", "", text)
                self.emit("decide", None, {"text": first_clause(text, 400), "by": by},
                          f"status:{section}:{sha1(line)}", at=at, prov=prov)
            elif section == "follow-ups" and re.match(r"^\s*[-*]\s+", line):
                text = re.sub(r"^\s*[-*]\s+", "", line)
                stamp_m = re.search(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", text)
                at = bd.stamp(stamp_m.group(0)) if stamp_m else updated
                text = re.sub(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d:\s*", "", text)
                self.emit("followup.add", None, {"id": f"F{self.followup_count() + 1}", "text": first_clause(text, 400)},
                          f"status:followup:{sha1(line)}", at=at, prov="logged" if stamp_m else "inferred")
        self.refold()

    def followup_count(self) -> int:
        return len(self.board.followups) + sum(1 for e in self.events if e["type"] == "followup.add"
                                                 and e["src"] not in self.board.sources)

    def status_row(self, cells: list[str], updated: datetime.datetime, repo: str) -> None:
        if len(cells) < 4:
            return
        first = cells[0].split()
        if not first:
            return
        pid = first[0]
        if pid in SIDE_GROUPS or not bd.PHASE_REF.match(pid):
            pid = self.side_lane_of(cells)
            if pid is None:
                return
        elif pid not in self.board.phases:
            parts = self.splits.get(pid) or sorted(p for p in self.board.phases if re.fullmatch(rf"{pid}[a-z]", p))
            if parts:
                self.notes.append(f"STATUS.md row {pid} → split phases {', '.join(parts)} (hint not applied)")
            else:
                self.gap(pid, f"STATUS.md row {pid}: no such phase")
            return
        state, where = cells[2].lower(), cells[3]
        src = f"status:row:{pid}:{sha1('|'.join(cells))}"
        pr = STATUS_PR.search(where)
        repo = self.board.phases[pid].repo or repo  # "PR #105" of a core-cpp phase is core-cpp#105
        if pr and not self.board.phases[pid].pr:  # a hint: GitHub decides whether it is the landing PR
            self.status_prs.setdefault(f"{repo}#{pr.group(1)}", (pid, src + ":pr"))
        merged = STATUS_MERGED.search(where)
        if state.startswith("landed"):
            data = {"pr": f"{repo}#{pr.group(1)}" if pr else None}
            if pr:
                self.landing_prs[data["pr"]] = pid
            if merged:
                self.emit("phase.land", pid, data, src + ":land", at=bd.stamp(merged.group(1)))
            elif pr and self.args.gh:  # GitHub knows when it merged: the row's date is only the fallback
                self.status_lands[pid] = (data, src + ":land", updated)
            else:
                self.emit("phase.land", pid, data, src + ":land", at=updated, prov="inferred")
        if state.startswith("blocked"):
            for n, letter in P_ID.findall(cells[2]):
                target = self.resolve_phase(phase_id(n, letter))
                if target and target != pid:
                    self.emit("block", pid, {"id": self.next_blocker(), "on": target, "what": cells[2]},
                              f"{src}:block:{target}", at=updated, prov="inferred")
        text = re.sub(r"\*\*|`", "", where)
        self.emit("note", pid, {"text": first_clause(text, 400)}, src + ":note", at=updated, prov="inferred")

    def side_lane_of(self, cells: list[str]) -> str | None:
        """The side lane (a time-log group such as VF) a STATUS.md row that is no phase describes, by the
        words its name shares with the lane's name and task titles; a row that matches none is a gap."""
        name = re.sub(r"^X\s+", "", re.sub(r"\s*\(.*$", "", cells[0])).strip()

        def words(text: str) -> set[str]:
            return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2 and w not in SIDE_NOISE}

        row = words(cells[0])
        best, score = None, 1  # two shared words at least
        for phase in self.board.phases.values():
            if phase.group != "side" or phase.id in self.side_rows:
                continue
            lane = words(phase.name) | {w for r in phase.tasks for w in words(self.board.tasks[r].title or "")}
            if len(row & lane) > score:
                best, score = phase.id, len(row & lane)
        if best is None:
            self.gap(None, f'STATUS.md side-lane row "{name}" ({cells[2]}): no time-log group names it; left out')
            return None
        self.side_rows.add(best)
        self.notes.append(f'STATUS.md row "{name}" → side lane {best}')
        return best

    # ------------------------------------------------------------------ GitHub

    def import_gh(self) -> None:
        repos = bd.split_list(self.args.gh)
        mapping = {slug.split("/", 1)[1]: slug for slug in repos}
        self.emit("board.set", None, {"repos": mapping}, f"gh:repos:{sha1(json.dumps(mapping, sort_keys=True))}")
        self.refold()
        for slug in repos:
            key_repo = slug.split("/", 1)[1]
            data = self.gh(["pr", "list", "-R", slug, "--state", "all", "--limit", "500", "--json",
                               "number,title,headRefName,createdAt,mergedAt,mergeCommit,state"])
            if data is NOT_ASKED:
                self.notes.append(f"gh: the PRs of {slug} were not listed before the lock; the next import lists them")
                continue
            if not isinstance(data, list):
                self.gap(None, f"gh: cannot list the PRs of {slug}")
                continue
            for pr in sorted(data, key=lambda p: p.get("number", 0)):
                self.import_pr(slug, pr)
        self.refold()

    def import_pr(self, slug: str, pr: dict) -> None:
        repo = slug.split("/", 1)[1]
        key = f"{repo}#{pr['number']}"
        title = pr.get("title", "")
        hinted = self.status_prs.get(key, ("", ""))[0]
        phases = [p for p in self.board.phases.values()
                  if p.pr == key or p.id == hinted or p.id == self.landing_prs.get(key) or (p.branch and p.branch == pr.get("headRefName"))]
        if not phases:
            for m in PR_PHASE.finditer(title):
                pid = self.resolve_phase(f"P{(m.group(1) or m.group(2))}")
                if pid:
                    phases.append(self.board.phases[pid])
                    break
        if not phases:
            return
        self.prs_seen.add(key)
        state = (pr.get("state") or "").lower()
        merged = bd.from_utc_iso(pr.get("mergedAt"))
        commit = ((pr.get("mergeCommit") or {}).get("oid") or "")[:12]
        payload = {"state": state}
        if merged:
            payload["merged_at"] = bd.when(merged)
        if commit:
            payload["commit"] = commit
        self.emit("pr.state", key, payload, f"gh:{key}:state:{state}", at=merged or bd.from_utc_iso(pr.get("createdAt")), prov="gh")
        for phase in phases:
            if state == "merged" and merged and key in (phase.pr, self.landing_pr_key(phase)):
                # the phase's own landing PR lands it when it merged, whatever later work (a release) followed
                if not phase.pr:
                    self.emit("phase.set", phase.id, {"pr": key}, f"gh:{key}:phase:{phase.id}")
                self.emit("phase.land", phase.id, {"pr": key, "commit": commit}, f"gh:{key}:merged", at=merged, prov="gh")
                continue
            if state != "merged" or not merged:
                if not phase.pr and not PR_PARTIAL.search(title):
                    self.emit("phase.set", phase.id, {"pr": key}, f"gh:{key}:phase:{phase.id}")
                continue
            contained, what = self.pr_contents(slug, key, pr, phase, merged)
            if contained is None:
                if not phase.pr:
                    self.emit("phase.set", phase.id, {"pr": key}, f"gh:{key}:phase:{phase.id}")
                self.emit("phase.land", phase.id, {"pr": key, "commit": commit}, f"gh:{key}:merged", at=merged, prov="gh")
            elif not contained:
                if what:
                    self.gap(phase.id, what)
            else:
                self.notes.append(f"{phase.id}: PR {key} lands {what}, not the phase")
                for task_id in contained:
                    ref = f"{phase.id}.{task_id}"
                    if self.board.tasks[ref].end is None:
                        self.emit("task.done", ref, {"start_too": True}, f"gh:{key}:task:{task_id}", at=merged, prov="gh")

    def status_landings(self) -> None:
        """The undated "landed" STATUS.md rows GitHub did not land: at the row's date, inferred."""
        for pid, (data, src, updated) in self.status_lands.items():
            if not self.board.phases[pid].landed:
                self.emit("phase.land", pid, data, src, at=updated, prov="inferred")

    def landing_pr_key(self, phase: bd.Phase) -> str | None:
        """The PR a "landed" STATUS.md row says landed `phase`."""
        return next((key for key, pid in self.landing_prs.items() if pid == phase.id), None)

    def pr_contents(self, slug: str, key: str, pr: dict, phase: bd.Phase,
                    merged: datetime.datetime) -> tuple[list[str] | None, str]:
        """What a merged PR holds of its phase: None when it lands the phase, else the plan tasks it
        contains (by its title, body or commits, or the unit its ledger names) and a phrase naming them;
        an empty list when it cannot be told, with the gap line as the phrase.

        A PR lands its phase when nothing of the plan is left open after it but, at most, the last task
        (the PR itself), or when nothing at all says the phase had started (no ledger, no log)."""
        order = [self.board.tasks[r].id for r in phase.tasks if self.board.tasks[r].in_plan]
        if not order:
            return None, ""
        number = int(pr["number"])
        units: list[str] = []
        named: list[str] = []
        self.pr_names(pr.get("title", ""), phase, key, order, named, units)
        for ledger in phase.ledgers:
            path = Path(ledger).expanduser()
            for line in read_lines(path) if path.is_file() else []:
                m = LEDGER_MERGED.match(bd.parse_ledger_line(0, line).body)
                if m and int(m.group(2)) == number and m.group(1) not in units:
                    units.append(m.group(1))

        def left_after(contained: list[str]) -> list[str]:
            def done(task_id: str) -> bool:
                end = self.board.tasks[f"{phase.id}.{task_id}"].end
                return end is not None and end.at <= merged + MERGE_SLACK
            return [i for i in order if i not in contained and not done(i)]

        contained = self.unit_tasks(phase, units, order, named)
        left = left_after(contained)
        if not left or left == order[-1:]:
            return None, ""
        started = any(self.board.tasks[f"{phase.id}.{i}"].start or self.board.tasks[f"{phase.id}.{i}"].end for i in order)
        if not contained and not units and not started:
            return None, ""  # nothing says the phase had begun: the PR is its landing
        view = self.gh(["pr", "view", str(number), "-R", slug, "--json", "body,commits"])
        if view is NOT_ASKED:
            self.notes.append(f"{phase.id}: PR {key} was not read before the lock; the next import reads it")
            return [], ""
        view = view if isinstance(view, dict) else {}
        if not PR_PARTIAL.search(pr.get("title", "")):
            # the body's summary, by its first name only: what follows cites other units and tasks
            summary = next((p for p in (view.get("body") or "").split("\n\n") if p.strip() and not p.lstrip().startswith("#")), "")
            first = PR_PARTIAL.search(summary)
            self.pr_names(first.group(0) if first else "", phase, key, order, named, units)
        contained = self.unit_tasks(phase, units, order, named)
        contained += [i for i in self.commit_tasks(phase, view.get("commits") or []) if i not in contained]
        contained = [i for i in order if i in contained]
        left = left_after(contained)
        if not left or left == order[-1:]:
            return None, ""
        if not contained:
            if units:
                return [], f"PR {key} merged Unit {', '.join(units)}: which tasks is that? (not marked)"
            return [], f"PR {key} merged with {len(left)} plan tasks still open: which tasks does it hold? (not marked)"
        span = task_span(contained)
        return contained, (f"Unit {', '.join(units)} ({span})" if units else span)

    def pr_names(self, text: str, phase: bd.Phase, key: str, order: list[str], named: list[str], units: list[str]) -> None:
        """Collect the tasks ("Tasks 9, 11 and 13", "Tasks 5–9") and units ("Unit A") a PR's text names."""
        for m in PR_PARTIAL.finditer(text):
            if m.group(2):
                if m.group(2) not in units:
                    units.append(m.group(2))
                continue
            for piece in re.split(r",\s*|,?\s+and\s+", m.group(1)):
                bounds = re.split(r"\s*[–-]\s*", piece)
                ids = task_range(order, bounds[0], bounds[-1]) if len(bounds) == 2 else [piece.strip()]
                for task_id in ids:
                    if task_id not in order:
                        self.gap(phase.id, f"PR {key} names Task {task_id}: not in {phase.id}'s plan")
                    elif task_id not in named:
                        named.append(task_id)

    def unit_tasks(self, phase: bd.Phase, units: list[str], order: list[str], named: list[str]) -> list[str]:
        """The named tasks plus every task of the named units, by the range the plan, a ledger or the
        time log gives a unit: "Unit A (Tasks 1–4)", "B1 = Tasks 5–9"."""
        out = list(named)
        if not units:
            return out
        corpus = []
        for source in phase.plans[:1] + phase.ledgers:
            path = Path(source).expanduser()
            if path.is_file():
                corpus.append(path.read_text(encoding="utf-8", errors="replace"))
        corpus += [self.board.tasks[r].title or "" for r in phase.tasks]
        text = "\n".join(corpus)
        for unit in units:
            u = re.escape(unit)
            m = re.search(rf"\bUnit\s+{u}\b[^(\n]{{0,40}}?\(\s*Tasks?\s+(\d+)\s*[–-]\s*(\d+)"
                          rf"|\b{u}\s*=\s*Tasks?\s+(\d+)\s*[–-]\s*(\d+)", text)
            if m:
                a, z = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
                out += [i for i in task_range(order, a, z) if i not in out]
        return out

    def commit_tasks(self, phase: bd.Phase, commits: list[dict]) -> list[str]:
        """The plan tasks whose commit message (a plan line that says "commit") heads a PR commit."""
        if not phase.plans or not Path(phase.plans[0]).expanduser().is_file():
            return []
        messages: list[tuple[str, str]] = []
        current = None
        for line in read_lines(Path(phase.plans[0]).expanduser()):
            m = bd.PLAN_TASK.match(line)
            if m:
                current = m.group(1)
            elif current and re.search(r"commit", line, re.I):
                messages += [(current, msg.lower()) for msg in PLAN_COMMIT.findall(line)]
        found = []
        for c in commits:
            head = (c.get("messageHeadline") or "").rstrip("…").strip().lower()
            for task_id, msg in messages:
                common = len(os.path.commonprefix([head, msg]))
                if head and common >= max(24, 0.6 * min(len(head), len(msg))) and task_id not in found:
                    found.append(task_id)
        return found

    # ------------------------------------------------------------------ the run

    def run(self) -> None:
        self.import_plans()
        ledgers = self.discover()
        if self.args.times:
            self.import_times()
        self.import_lanes(ledgers)
        if self.args.status:
            self.import_status()
        if self.args.gh:
            self.import_gh()
        self.status_landings()
        for key, (pid, src) in self.status_prs.items():  # what GitHub was not asked about keeps the row's word
            if key not in self.prs_seen and not self.board.phases[pid].pr:
                self.emit("phase.set", pid, {"pr": key}, src)
        known = {(g.ref, g.text) for g in self.board.gaps.values()}
        first = len(self.board.gaps)
        n = 0
        for ref, text in self.gaps:
            if (ref, text) in known:
                continue
            n += 1
            self.emit("import.unresolved", ref, {"id": str(first + n), "text": text}, f"gap:{sha1(f'{ref}|{text}')}")
        self.refold()

    def report(self, before: bd.Board) -> list[str]:
        bd.close_landed(self.board)
        b = bd.derive(self.board, self.ctx.now)
        bd.derive(before, self.ctx.now)
        lines = []
        ordered = sorted(b.phases.values(), key=lambda p: (p.order if p.order is not None else 10**6, p.id))
        side = [p for p in ordered if p.group == "side"]
        for phase in [p for p in ordered if p.group != "side"] + side:
            if phase is (side[0] if side else None):
                lines.append(f"side lanes ({len(side)}):")
            done, total = bd.counts(b, phase)
            provs: dict[str, int] = {}
            for ref in phase.tasks:
                task = b.tasks[ref]
                if task.end is not None:
                    provs[task.end.prov] = provs.get(task.end.prov, 0) + 1
            times = ", ".join(f"{k} {v}" for k, v in sorted(provs.items(), key=lambda kv: bd.PROV_RANK.get(kv[0], 9))) or "none"
            pr = ""
            if phase.pr:
                state = b.prs.get(phase.pr)
                pr = f"  PR {phase.pr}" + (f" {state.state}" if state and state.state else "")
            blockers = [bl for bl in b.all_blockers if bl.cleared is None and b.phase_of(bl.holder) is phase and not bl.needs
                        and (bl.holder not in b.tasks or b.tasks[bl.holder].state == "blocked")]
            block = f"  blocker {blockers[0].holder} → {blockers[0].target}" if blockers else ""
            count = f"{done}/{total:<4}" if total else "no plan yet "
            name = f" {phase.name}" if phase.group == "side" else ""
            lines.append(f"{phase.id:<5}{phase.state:<8}{count} times: {times}{pr}{block}{name}")
        upgraded = 0
        for ref, task in b.tasks.items():
            old = before.tasks.get(ref)
            if old and old.end and task.end and bd.PROV_RANK[task.end.prov] < bd.PROV_RANK[old.end.prov]:
                upgraded += 1
        open_gaps = [g for g in b.gaps.values() if not g.acked]
        lines.append(f"upgraded estimates: {upgraded}")
        if self.id_map:
            lines.append(f"id map ({len(self.id_map)}): " + "; ".join(self.id_map))
        lines += [f"note: {n}" for n in self.notes]
        lines.append(f"could not infer ({len(open_gaps)}):")
        lines += [f"  {g.id}. {g.ref + ' ' if g.ref else ''}{g.text}" for g in open_gaps]
        return lines


def run(ctx: bd.Context, args) -> int:
    if args.ack is not None:
        with bd.locked(ctx.board_dir):
            log = bd.read_log(ctx.board_dir)
            b = bd.fold(log)
            if str(args.ack) not in b.gaps:
                raise bd.Refused(f"no import gap {args.ack}")
            bd.append(ctx.board_dir, log, [bd.envelope("import.ack", str(args.ack), {}, ctx.now, by=ctx.by)])
        ctx.out(f"import gap {args.ack} dismissed")
        return 0
    # GitHub first, with no lock held: a dry pass asks gh and keeps the answers. Under the lock the import
    # runs again from the current log against those answers only, so its dedupe sees every newer event.
    answers: dict[tuple, object] = {}

    def ask(argv: list[str]) -> object:
        if tuple(argv) not in answers:
            answers[tuple(argv)] = bd.gh_json(argv)
        return answers[tuple(argv)]

    if args.gh:
        Importer(ctx, bd.read_log(ctx.board_dir), args, ask).run()
    with bd.locked(ctx.board_dir):
        log = bd.read_log(ctx.board_dir)
        before = bd.fold(log)
        importer = Importer(ctx, log, args, lambda argv: answers.get(tuple(argv), NOT_ASKED))
        importer.run()
        events = importer.ordered()
        if not args.dry_run:
            events = bd.append(ctx.board_dir, log, events)
            # sync goes on from what the import read of each ledger, so S2 stays quiet
            state = bd.read_json(ctx.board_dir / bd.SYNC, {})
            state.setdefault("ledgers", {}).update(importer.ledger_reads)
            bd.write_json(ctx.board_dir / bd.SYNC, state)
            # a 1.x board's files are kept beside the store it became; nothing is deleted
            for source in (args.status, args.times):
                if source and Path(source).expanduser().is_file():
                    archive = ctx.board_dir / "archive" / Path(source).name
                    if not archive.exists():
                        archive.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(Path(source).expanduser(), archive)
    lines = importer.report(before)
    lines.insert(0, f"import: {len(events)} event{'s' if len(events) != 1 else ''} "
                    + ("would be appended (dry run)" if args.dry_run else "appended"))
    for line in lines:
        ctx.out(line)
    if args.report:
        Path(args.report).expanduser().write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0

