#!/usr/bin/env python3
"""status-board self-test: the 2.0 store, fold, CLI, hooks, sync, page and import — and the 1.x
renderer's own suite, which runs from legacy/ for as long as old boards are supported.

    python3 selftest.py

Expected values are worked out by hand from the fixtures (fixtures/events/*.jsonl, and the
acceptance fixture fixtures/isoline-2026-12-01, trimmed from a real run), not captured from a run;
the one exception is the collapsed-rows snapshot, which is reviewed when it changes
(STATUS_BOARD_UPDATE_GOLDEN=1 rewrites it).

Every case runs in a temp directory: throwaway git repositories under a config of their own, a
fake `gh` on PATH, and a private hook state directory. Nothing touches a real board.
"""

from __future__ import annotations

import ast
import contextlib
import datetime
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
ACCEPTANCE = FIXTURES / "isoline-2026-12-01"
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
os.environ["TZ"] = "Europe/Berlin"  # the recorded gh times are UTC; the fixture's clock is Berlin's
if hasattr(time, "tzset"):
    time.tzset()

import board as bd  # noqa: E402
import page  # noqa: E402
import importer  # noqa: E402

NOW = datetime.datetime(2026, 12, 1, 17, 10, 0)
PAGE_BUDGET = 256 * 1024  # every phase lists every task (owner, 2026-12-08); ~36 KB gzipped on the live board

passed = failed = 0
skipped: list[str] = []


def ok(what: str, expected, actual) -> None:
    global passed, failed
    if expected == actual:
        passed += 1
    else:
        failed += 1
        print(f"FAIL  {what}\n        expected: {expected!r}\n        actual:   {actual!r}", file=sys.stderr)


def has(what: str, needle: str, haystack: str) -> None:
    ok(what, True, needle in haystack)
    if needle not in haystack:
        print(f"        missing {needle!r} in:\n{haystack[:1500]}", file=sys.stderr)


def t(text: str) -> datetime.datetime:
    return datetime.datetime.strptime(text, bd.STAMP_FORMAT)


# =================================================================================================
# The fold: table-driven, events in, state out (design §3.4, §3.5)
# =================================================================================================


def log_of(rows: list[tuple]) -> bd.Log:
    """(type, ref, data, at[, prov]) rows → a log; seq in row order."""
    events = []
    for seq, row in enumerate(rows, 1):
        kind, ref, data, at = row[:4]
        event = {"seq": seq, "at": at, "logged": at, "by": "controller", "schema": 2, "type": kind,
                 "ref": ref, "data": data, "src": None}
        if len(row) > 4:
            event["prov"] = row[4]
        events.append(event)
    return bd.Log(events, "h", [])


def board_of(rows: list[tuple], now: datetime.datetime = NOW) -> bd.Board:
    return bd.derive(bd.fold(log_of(rows)), now)


BASE = [
    ("board.init", None, {"title": "T", "name": "demo"}, "2026-12-01 08:00:00"),
    ("phase.add", "P1", {"name": "One"}, "2026-12-01 08:00:00"),
    ("phase.add", "P2", {"name": "Two"}, "2026-12-01 08:00:00"),
    ("plan.import", "P1", {"path": "p1.md", "tasks": [["1", "a"], ["2", "b"], ["3", "c"]]}, "2026-12-01 08:00:00"),
    ("plan.import", "P2", {"path": "p2.md", "tasks": [["1", "x"], ["2", "y"]]}, "2026-12-01 08:00:00"),
]

PHASE_STATES = [
    # (name, extra rows, phase, state)
    ("queued: never started, no blocker", [], "P1", "queued"),
    ("running: a task runs", [("task.start", "P1.1", {}, "2026-12-01 09:00:00")], "P1", "running"),
    ("landed", [("phase.land", "P1", {"pr": "r#1"}, "2026-12-01 09:00:00")], "P1", "landed"),
    ("dropped", [("phase.drop", "P1", {"why": "moved"}, "2026-12-01 09:00:00")], "P1", "dropped"),
    ("waiting: never started, a need is live", [("phase.set", "P2", {"needs": ["P1"]}, "2026-12-01 08:00:00")], "P2", "waiting"),
    ("ready: started, nothing running, no live blocker",
     [("task.start", "P1.1", {}, "2026-12-01 09:00:00"), ("task.done", "P1.1", {}, "2026-12-01 10:00:00")], "P1", "ready"),
    ("blocked: started, nothing running, a live phase blocker",
     [("task.start", "P1.1", {}, "2026-12-01 09:00:00"), ("task.done", "P1.1", {}, "2026-12-01 10:00:00"),
      ("block", "P1", {"id": "B1", "on": "P2", "what": "w"}, "2026-12-01 10:00:00")], "P1", "blocked"),
    ("blocked: every remaining task blocked",
     [("task.start", "P1.1", {}, "2026-12-01 09:00:00"), ("task.done", "P1.1", {}, "2026-12-01 10:00:00"),
      ("block", "P1.2", {"id": "B1", "on": "P2", "what": "w"}, "2026-12-01 10:00:00"),
      ("block", "P1.3", {"id": "B2", "on": "ext:x", "what": "w"}, "2026-12-01 10:00:00")], "P1", "blocked"),
    ("ready: one remaining task blocked, another free",
     [("task.start", "P1.1", {}, "2026-12-01 09:00:00"), ("task.done", "P1.1", {}, "2026-12-01 10:00:00"),
      ("block", "P1.2", {"id": "B1", "on": "P2", "what": "w"}, "2026-12-01 10:00:00")], "P1", "ready"),
    ("ready: the need cleared by a landing (no command typed)",
     [("phase.set", "P2", {"needs": ["P1"]}, "2026-12-01 08:00:00"), ("phase.land", "P1", {}, "2026-12-01 11:00:00")], "P2", "ready"),
    ("a phase that started ahead of its need carries it to its unstarted tasks: blocked",
     [("phase.set", "P1", {"needs": ["P2"]}, "2026-12-01 08:00:00"),
      ("task.start", "P1.1", {}, "2026-12-01 09:00:00"), ("task.done", "P1.1", {}, "2026-12-01 10:00:00")], "P1", "blocked"),
    ("... while its begun work runs",
     [("phase.set", "P1", {"needs": ["P2"]}, "2026-12-01 08:00:00"),
      ("task.start", "P1.1", {}, "2026-12-01 09:00:00")], "P1", "running"),
    ("a need is waived once every task of the phase has started",
     [("phase.set", "P1", {"needs": ["P2"]}, "2026-12-01 08:00:00"),
      ("task.start", "P1.1", {}, "2026-12-01 09:00:00"), ("task.done", "P1.1", {}, "2026-12-01 10:00:00"),
      ("task.start", "P1.2", {}, "2026-12-01 10:00:00"), ("task.done", "P1.2", {}, "2026-12-01 11:00:00"),
      ("task.start", "P1.3", {}, "2026-12-01 11:00:00"), ("task.done", "P1.3", {}, "2026-12-01 12:00:00")], "P1", "ready"),
    ("a need held by a part's tasks (need_tasks) leaves the rest free: ready, not waiting",
     [("phase.set", "P1", {"needs": ["P2"], "need_tasks": ["3"]}, "2026-12-01 08:00:00")], "P1", "ready"),
    ("a step outside the plan in progress, with an event in the last 24 h, runs its phase over a need",
     [("phase.set", "P1", {"needs": ["P2"]}, "2026-12-01 08:00:00"),
      ("task.start", "P1.1", {}, "2026-12-01 09:00:00"), ("task.done", "P1.1", {}, "2026-12-01 10:00:00"),
      ("task.start", "P1.step-rebase", {"extra": True, "title": "Rebase"}, "2026-12-01 11:00:00")], "P1", "running"),
    ("... a stale one (no event for 24 h) does not",
     [("phase.set", "P1", {"needs": ["P2"]}, "2026-11-28 08:00:00"),
      ("task.start", "P1.1", {}, "2026-11-28 09:00:00"), ("task.done", "P1.1", {}, "2026-11-28 10:00:00"),
      ("task.start", "P1.step-rebase", {"extra": True, "title": "Rebase"}, "2026-11-28 11:00:00")], "P1", "blocked"),
    ("running wins over a live blocker on another task",
     [("task.start", "P1.1", {}, "2026-12-01 09:00:00"),
      ("block", "P1.2", {"id": "B1", "on": "P2", "what": "w"}, "2026-12-01 10:00:00")], "P1", "running"),
    ("an extra (plan writing) does not make a phase started",
     [("phase.set", "P2", {"needs": ["P1"]}, "2026-12-01 08:00:00"),
      ("task.start", "P2.plan", {"extra": True, "title": "Write the plan"}, "2026-12-01 09:00:00"),
      ("task.done", "P2.plan", {}, "2026-12-01 10:00:00")], "P2", "waiting"),
]

for name, rows, phase_id, state in PHASE_STATES:
    ok(f"phase state — {name}", state, board_of(BASE + rows).phases[phase_id].state)

TASK_STATES = [
    ("done", [("task.start", "P1.1", {}, "2026-12-01 09:00:00"), ("task.done", "P1.1", {}, "2026-12-01 10:00:00")], "P1.1", "done"),
    ("dropped", [("task.drop", "P1.2", {"why": "moved"}, "2026-12-01 09:00:00")], "P1.2", "dropped"),
    ("blocked by its own blocker, even while started",
     [("task.start", "P1.1", {}, "2026-12-01 09:00:00"), ("block", "P1.1", {"id": "B1", "on": "P2", "what": "w"}, "2026-12-01 10:00:00")],
     "P1.1", "blocked"),
    ("blocked by the phase's blocker while not started",
     [("block", "P1", {"id": "B1", "on": "P2", "what": "w"}, "2026-12-01 10:00:00")], "P1.2", "blocked"),
    ("running", [("task.start", "P1.2", {}, "2026-12-01 09:00:00")], "P1.2", "running"),
    ("ready: the first free task of a started phase",
     [("task.start", "P1.1", {}, "2026-12-01 09:00:00"), ("task.done", "P1.1", {}, "2026-12-01 10:00:00")], "P1.2", "ready"),
    ("queued: the rest", [("task.start", "P1.1", {}, "2026-12-01 09:00:00"), ("task.done", "P1.1", {}, "2026-12-01 10:00:00")],
     "P1.3", "queued"),
    ("queued: every task of a phase not yet started", [], "P1.1", "queued"),
    ("a satisfied task target clears", [("phase.set", "P2", {}, "2026-12-01 08:00:00"),
                                        ("block", "P2.1", {"id": "B1", "on": "P1.1", "what": "w"}, "2026-12-01 08:00:00"),
                                        ("task.done", "P1.1", {"start_too": True}, "2026-12-01 09:00:00")], "P2.1", "ready"),
]
for name, rows, ref, state in TASK_STATES:
    ok(f"task state — {name}", state, board_of(BASE + rows).tasks[ref].state)

# Target kinds and their phrases; pr/ci/owner/ext satisfaction.
b = board_of(BASE + [
    ("block", "P1.1", {"id": "B1", "on": "pr:isoline#32", "what": "w"}, "2026-12-01 09:00:00"),
    ("block", "P1.2", {"id": "B2", "on": "ci:46590928809", "what": "w"}, "2026-12-01 09:00:00"),
    ("block", "P1.3", {"id": "B3", "on": "owner:CII badge registration", "what": "w"}, "2026-12-01 09:00:00"),
    ("block", "P2.1", {"id": "B4", "on": "ext:wasi-sdk 35", "what": "w"}, "2026-12-01 09:00:00"),
    ("pr.state", "isoline#32", {"state": "merged", "merged_at": "2026-12-01 12:00:00"}, "2026-12-01 12:05:00", "gh"),
    ("pr.state", "ci:46590928809", {"ci": "green"}, "2026-12-01 12:30:00", "gh"),
    ("answer", "B3", {"text": "registered"}, "2026-12-01 13:00:00"),
])
ok("pr: target clears at the merge time", t("2026-12-01 12:00:00"), b.blockers["B1"].cleared)
ok("ci: target clears when green", t("2026-12-01 12:30:00"), b.blockers["B2"].cleared)
ok("owner: target clears by answer", (t("2026-12-01 13:00:00"), "answered"), (b.blockers["B3"].cleared, b.blockers["B3"].cleared_by))
ok("an answer is recorded as an owner decision", ("owner", True), (b.decisions[-1].by, "registered" in b.decisions[-1].text))
ok("ext: target stays live until unblocked", None, b.blockers["B4"].cleared)
PHRASES = [("P7", ("P7 merge", "p7")), ("P8.F1", ("P8 · F1", "p8-tf1")), ("pr:contour#2431", ("PR contour#2431", None)),
           ("ci:46590928809", ("CI run 4659…", None)), ('owner:CII badge', ("you: CII badge", None)),
           ("ext:wasi-sdk 35 release", ("wasi-sdk 35 release", None))]
for target, expected in PHRASES:
    ok(f"blocker phrase for {target}", expected, bd.target_phrase(target))
ok("several live blockers read as the first plus +N", "P2 merge +1",
   bd.blocker_line(b, [bd.Blocker("x", "P1", "P2", "", NOW), bd.Blocker("y", "P1", "P3", "", NOW)])[0])

# Metrics (§3.5): two overlapping tasks, one blocked for an hour.
b = board_of(BASE + [
    ("task.start", "P1.1", {}, "2026-12-01 09:00:00"), ("task.done", "P1.1", {}, "2026-12-01 11:00:00"),
    ("task.start", "P1.2", {}, "2026-12-01 10:00:00"), ("task.done", "P1.2", {}, "2026-12-01 12:00:00"),
    ("task.start", "P1.3", {}, "2026-12-01 12:00:00"),
    ("block", "P1.3", {"id": "B1", "on": "P2", "what": "w"}, "2026-12-01 13:00:00"),
    ("phase.land", "P2", {}, "2026-12-01 14:00:00"), ("task.done", "P1.3", {}, "2026-12-01 15:00:00"),
], now=t("2026-12-01 16:00:00"))
p1 = b.phases["P1"]
ok("active = union of task intervals, blocked hour excluded (09–12, 12–13, 14–15)", 5 * 3600, p1.active)
ok("agent-hours = summed task time, blocked excluded (2 + 2 + 2 h)", 6 * 3600, p1.agent)
ok("a blocked task's blocked time is counted apart", 3600, b.tasks["P1.3"].blocked_seconds)
ok("elapsed: first event to now", 7 * 3600, b.elapsed)
ok("N/M over plan tasks", (3, 3), bd.counts(b, p1))

b = board_of(BASE + [
    ("task.start", "P1.1", {}, "2026-12-01 09:00:00"),
    ("task.start", "P1.x", {"extra": True, "title": "Rebase"}, "2026-12-01 09:30:00"),
    ("task.step", "P1.1", {"step": "review", "title": "Review", "kind": "review"}, "2026-12-01 10:00:00"),
    ("phase.land", "P1", {"pr": "r#1"}, "2026-12-01 11:00:00"),
    ("phase.land", "P2", {}, "2026-12-01 12:00:00"),
])
ok("an extra task counts in time, not in N/M", (3, 3), bd.counts(b, b.phases["P1"]))
ok("a landing closes running tasks at the land time (mistakes B4)", (t("2026-12-01 11:00:00"), "logged"),
   (b.tasks["P1.1"].end.at, b.tasks["P1.1"].end.prov))
ok("... and their open steps", t("2026-12-01 11:00:00"), b.tasks["P1.1"].steps["review"].end)
ok("... and never-started plan tasks are done without a time", ("done", "inferred", None),
   (b.tasks["P1.2"].state, b.tasks["P1.2"].end.prov, b.tasks["P1.2"].start))
ok("elapsed ends at the last landing once every phase has landed", 3 * 3600, b.elapsed)

# Precedence: a better source wins; an equal or worse one never downgrades.
b = board_of(BASE + [
    ("task.done", "P1.1", {"start_too": True}, "2026-12-01 12:00:00", "estimate"),
    ("task.done", "P1.1", {"start_too": True}, "2026-12-01 11:00:00", "ledger"),
    ("task.done", "P1.1", {"start_too": True}, "2026-12-01 10:00:00", "inferred"),
    ("task.retime", "P1.2", {"field": "end", "at": "2026-12-01 09:00:00", "prov": "git"}, "2026-12-01 09:00:00"),
])
ok("ledger beats estimate; inferred never downgrades it", (t("2026-12-01 11:00:00"), "ledger"),
   (b.tasks["P1.1"].end.at, b.tasks["P1.1"].end.prov))
ok("a retime fills a missing time", "git", b.tasks["P1.2"].end.prov if b.tasks["P1.2"].end else None)

# Undo, graph.
rows = BASE + [("task.start", "P1.1", {}, "2026-12-01 09:00:00"), ("phase.set", "P2", {"needs": ["P1"]}, "2026-12-01 08:00:00")]
log = log_of(rows + [("undo", "6", {"why": "wrong"}, "2026-12-01 09:05:00")])
ok("an undone event is skipped by the fold", None, bd.derive(bd.fold(log), NOW).tasks["P1.1"].start)
b = board_of(rows)
ok("graph: P2 waits on P1", ["P1"], [bl.target for bl in b.phases["P2"].waits_on])
ok("graph: P1 unblocks P2", ["P2"], b.phases["P1"].unblocks)

# Fixture event logs, one per behaviour.
for path in sorted((FIXTURES / "events").glob("*.jsonl")):
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("//")]
    expect = events.pop(0)["expect"]
    b = bd.derive(bd.fold(bd.Log(events, "h", [])), t(expect.pop("now")))
    for key, value in expect.items():
        ref, _, field = key.rpartition(".")
        entity = b.tasks.get(ref) or b.phases.get(ref) or b.blockers.get(ref)
        actual = getattr(entity, field, None) if entity else None
        if isinstance(actual, datetime.datetime):
            actual = bd.when(actual)
        if isinstance(actual, bd.Timed):
            actual = [bd.when(actual.at), actual.prov]
        ok(f"{path.name}: {key}", value, actual)

# Ledger lines: both shapes, and what each word means.
LEDGER_LINES = [
    ("Task 1: complete (commit ebdda0c1, review clean after 1 fix round)", ("1", "done", None, 1)),
    ("2026-11-27 19:56: Task 1 DONE e8bcf6c6 (pushed)", ("1", "report", "2026-11-27 19:56:00", None)),
    ("2026-11-29 16:03:38 Task 2: dispatched (BASE f647526)", ("2", "start", "2026-11-29 16:03:38", None)),
    ("Task 18b: implementer DONE 4c6c2652", ("18b", "report", None, None)),
    ("Task 1: review — spec PASS, quality PASS", ("1", None, None, None)),
    ("Ruling: start P7 ahead of P5", (None, None, None, None)),
]
for text, expected in LEDGER_LINES:
    line = bd.parse_ledger_line(1, text)
    ok(f"ledger line: {text[:40]}", expected, (line.task, line.verb, bd.when(line.at) or None, bd.fix_rounds_in(line.rest)))
ok("a minute-only stamp is an estimate", "estimate", bd.parse_ledger_line(1, "2026-11-27 19:56: Task 1 DONE x").prov)

# A step outside the plan opens with "Title: dispatched" and may close with "Title done →" (no colon).
entries = bd.read_ledger([], [(1, "Rebase: dispatched to the T1 agent — onto P4 7b7280e, keep only 77bbf72"),
                              (2, "Rebase done → 3e9be4e (on P4 7b7280e + the Compiled row); asan 289/289"),
                              (3, "Everything done → no step of that name was opened")])
ok("ledger: 'Rebase: dispatched' then 'Rebase done →' open and close one step; an unopened 'done' is nothing",
   [("step-rebase", "start"), ("step-rebase", "done"), (None, None)], [(x.task, x.verb) for x in entries])

# derive is pure: a landed phase's tasks close in the fold, before any blocker on them is judged.
rows = BASE + [("task.start", "P1.1", {}, "2026-12-01 09:00:00"),
               ("block", "P2.1", {"id": "B1", "on": "P1.2", "what": "needs P1.2"}, "2026-12-01 09:10:00"),
               ("phase.land", "P1", {}, "2026-12-01 10:00:00")]
b = bd.fold(log_of(rows))
ok("the fold closes a landed phase's tasks (P1.2 ends at the land)", t("2026-12-01 10:00:00"), b.tasks["P1.2"].end.at if b.tasks["P1.2"].end else None)
first = (bd.derive(b, NOW).tasks["P2.1"].state, b.blockers["B1"].cleared)
second = (bd.derive(b, NOW).tasks["P2.1"].state, b.blockers["B1"].cleared)
ok("block P2.1 on P1.2, land P1: the blocker clears at the land on the first derive", ("ready", t("2026-12-01 10:00:00")), first)
ok("... and derive gives the same answer again", first, second)

# Code quality: no dead tables; one table drives every target kind; step kinds come from STEP_KINDS.
ok("unused PHASE_STATES, TASK_STATES and TICK_DAYS are gone", [False, False, False],
   [hasattr(bd, "PHASE_STATES"), hasattr(bd, "TASK_STATES"), hasattr(page, "TICK_DAYS")])
# A sixth target kind is one row: parse, phrase, satisfaction, existence and the whole gh path follow it.
issue_met = t("2026-12-01 11:00:00")
bd.TARGET_KINDS["issue"] = bd.TargetKind(
    True, None, "issue {value}", None, lambda b, v: (issue_met, f"issue {v} closed") if v == "7" else (None, ""),
    lambda b, v: v.isdigit(),
    gh=bd.GhSource("issue:", lambda b, v: ["issue", "view", v, "--json", "state"], "issue {value}",
                   lambda ctx, b, key, data, phases: [bd.envelope("pr.state", key, {"state": data["state"]}, ctx.now)]))
try:
    b = bd.fold(log_of(BASE + [("block", "P2.1", {"id": "B1", "on": "issue:9", "what": "needs the issue"}, "2026-12-01 09:00:00"),
                               ("block", "P2.2", {"id": "B2", "on": "issue:7", "what": "needs the other"}, "2026-12-01 09:00:00")]))
    gh_ctx = bd.Context(Path("."), Path("."), NOW, None, False, None, "sync:gh", {}, print, print)
    ok("a new TARGET_KINDS row parses, phrases, satisfies and exists with no code edited",
       (("issue", "9"), "issue 9", (issue_met, "issue 7 closed"), (True, False)),
       (bd.parse_target("issue:9"), bd.target_phrase("issue:9")[0], bd.satisfied_at(b, "issue:7"),
        (bd.target_exists(b, "issue:9"), bd.target_exists(b, "issue:x"))))
    ok("... gh is asked about its live, unmet blockers only, with the row's query",
       (["issue:9"], ["issue", "view", "9", "--json", "state"]),
       ([k for k in bd.gh_wanted(b) if k.startswith("issue:")], bd.gh_query(b, "issue:9")))
    events, problems = bd.gh_events(gh_ctx, b, {"issue:9": {"state": "closed"}})
    ok("... and its answer makes the row's events", [("pr.state", "issue:9", {"state": "closed"})],
       [(e["type"], e["ref"], e["data"]) for e in events])
    ok("... a failed read is named by the row's label", ["gh: cannot read issue 9"], bd.gh_events(gh_ctx, b, {"issue:9": None})[1])
finally:
    del bd.TARGET_KINDS["issue"]
real_step_kinds = bd.STEP_KINDS
bd.STEP_KINDS = (*real_step_kinds, "bench")
try:
    ok("a new STEP_KINDS row is a step kind with no code edited", "bench", bd.step_kind("nightly-bench"))
finally:
    bd.STEP_KINDS = real_step_kinds
ok("every step kind maps to itself", list(bd.STEP_KINDS), [bd.step_kind(k) for k in bd.STEP_KINDS])

# Every phase lists every task: open ones in full, done and dropped ones folded under their count.
rows = BASE + [("task.start", "P1.1", {}, "2026-12-01 09:00:00"),
               ("phase.set", "P1", {"needs": ["P2"], "need_tasks": ["2", "3"]}, "2026-12-01 09:00:00"),
               ("phase.add", "P3", {"name": "Three", "needs": ["P1"]}, "2026-12-01 09:00:00"),
               ("plan.import", "P3", {"path": "p3.md", "tasks": [["1", "first of three"], ["2", "second"]]}, "2026-12-01 09:00:00"),
               ("task.start", "P2.1", {}, "2026-12-01 09:01:00"), ("task.done", "P2.1", {}, "2026-12-01 09:02:00"),
               ("note", "P2", {"text": "older note"}, "2026-12-01 09:03:00"), ("note", "P2", {"text": "newest note"}, "2026-12-01 09:04:00"),
               ("block", "P2", {"id": "B1", "on": "owner:a decision", "what": "w"}, "2026-12-01 09:05:00")]
structure = bd.fold(log_of(rows))
structure_html = page.render(structure, NOW)
p1_html = structure_html[structure_html.find('id="p1"'):structure_html.find('</details>', structure_html.find('id="p1"'))]
ok("a running phase lists its open tasks; a run one need holds names its blocker once", (3, True, 1),
   (len(re.findall(r'<li id="p1-t', p1_html)), "holds the next 1 too" in p1_html, p1_html.count('<span class="tnote">')))
for pid, state, title, rows in (("P2", "blocked", "y", 1), ("P3", "waiting", "first of three", 2)):
    html_of = structure_html[structure_html.find(f'id="{pid.lower()}"'):]
    html_of = html_of[:html_of.find('</div></details>')]
    ok(f"a {state} phase lists every unstarted task by title", (state, True, rows, False),
       (bd.derive(structure, NOW).phases[pid].state, title in html_of, len(re.findall(rf'<li id="{pid.lower()}-t\d+" class="(?:queued|ready|blocked)', html_of)),
        "to go · next: " in html_of))

p2_html = structure_html[structure_html.find('id="p2"'):]
p2_html = p2_html[:p2_html.find("</div></details>")]
ok("a blocked phase is compact: no task strip, only its newest note", (False, True, False),
   ('class="strip"' in p2_html, "newest note" in p2_html, "older note" in p2_html))

def check_page(html_text: str, label: str, hash_value: str, anchors: tuple = ()):
    """What every rendered page must be: balanced, self-contained, anchored, themed."""
    class Parser(HTMLParser):
        VOID = {"meta", "br", "img", "input", "link", "hr"}

        def __init__(self) -> None:
            super().__init__()
            self.stack: list[str] = []
            self.errors: list[str] = []
            self.ids: set[str] = set()
            self.hrefs: list[str] = []
            self.urls: list[str] = []
            self.rows: list[str] = []
            self._in_summary = 0
            self._text: list[str] = []

        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if a.get("id"):
                if a["id"] in self.ids:
                    self.errors.append(f"duplicate id {a['id']}")
                self.ids.add(a["id"])
            if tag == "a" and a.get("href", "").startswith("#"):
                self.hrefs.append(a["href"][1:])
            for v in a.values():
                if v and re.search(r"https?://", v):
                    self.urls.append(v)
            if tag == "summary" and self.stack and self.stack[-1] == "details" and "phase" in (self._last_details or ""):
                self._in_summary += 1
                self._text = []
            if tag == "details":
                self._last_details = a.get("class", "")
            if tag not in self.VOID:
                self.stack.append(tag)

        _last_details = ""

        def handle_endtag(self, tag):
            if tag in self.VOID:
                return
            if not self.stack or self.stack[-1] != tag:
                self.errors.append(f"</{tag}> closes <{self.stack[-1] if self.stack else None}>")
                return
            self.stack.pop()
            if tag == "summary" and self._in_summary:
                self._in_summary -= 1
                self.rows.append(" ".join("".join(self._text).split()))

        def handle_data(self, data):
            if self._in_summary:
                self._text.append(data + " ")
            for url in re.findall(r"https?://\S+", data):
                self.urls.append(url)

    parser = Parser()
    parser.feed(html_text)
    ok(f"{label}: the page parses with balanced tags", [], parser.errors + ([f"unclosed {parser.stack}"] if parser.stack else []))
    ok(f"{label}: no http URL but artifact links", [], [u for u in parser.urls if not u.startswith("https://claude.ai/artifact/")])
    ok(f"{label}: every #anchor target exists", [], sorted({h for h in parser.hrefs if h not in parser.ids}))
    for anchor_id in anchors:
        ok(f"{label}: anchor #{anchor_id} exists", True, anchor_id in parser.ids)
    has(f"{label}: the page carries its hash for the post-artifact hook", f'<meta name="board-hash" content="{hash_value}">', html_text)
    has(f"{label}: theme tokens: dark under prefers-color-scheme", ':root:not([data-theme="light"])', html_text)
    has(f"{label}: theme tokens: forced dark", ':root[data-theme="dark"]', html_text)
    has(f"{label}: folds are remembered, storage guarded", "try { localStorage.setItem", html_text)

    return parser


# =================================================================================================
# A board of live size (synthetic): the page budget holds for a whole run, not just the fixture
# =================================================================================================


# The live run's shape (2026-12-01): phases by state, and per state (plan tasks, tasks done).
LIVE_SHAPE = (("landed", 11, 16, 16), ("running", 3, 18, 8), ("blocked", 5, 18, 2), ("ready", 2, 17, 11),
              ("waiting", 8, 14, 0))


def synthetic_rows() -> tuple[list[tuple], datetime.datetime]:
    """A board shaped like the live run: 29 phases (11 landed, 3 running, 5 blocked, 2 ready, 8 waiting),
    about 230 open tasks, 375 decisions and 4,000 events. A started phase carries what a live one does: a
    branch, fix rounds, idle stalls, long notes, and blockers on several of its tasks."""
    rows: list[tuple] = []
    clock = [t("2026-11-01 08:00:00")]

    def at(minutes: int = 3) -> str:
        clock[0] += datetime.timedelta(minutes=minutes)
        return bd.when(clock[0])

    shapes = [(state, size, done) for state, count, size, done in LIVE_SHAPE for _ in range(count)]
    running = [p for p, (state, _, _) in enumerate(shapes, 1) if state == "running"]
    rows.append(("board.init", None, {"title": "Synthetic run", "name": "synthetic"}, at()))
    for p, (state, size, _) in enumerate(shapes, 1):
        needs = [f"P{p - 1}"] if state == "landed" and p % 3 == 0 else \
            [f"P{running[p % 3]}", f"P{running[(p + 1) % 3]}"] if state == "waiting" else []
        rows.append(("phase.add", f"P{p}", {"name": f"Phase {p}: a name of an ordinary length", "needs": needs,
                                            "goal": "What this phase delivers, in one sentence of a plan's usual "
                                                    "length, naming the parts a reader looks for."}, at(0)))
        rows.append(("plan.import", f"P{p}", {"path": f"p{p}.md", "tasks": [
            [str(n), f"Task {n} of phase {p}, titled the way a plan titles its tasks"] for n in range(1, size + 1)]}, at(0)))
    decided = 0
    blocker = 0
    for p, (state, _, done) in enumerate(shapes, 1):
        if state != "waiting":
            rows.append(("phase.set", f"P{p}", {"branch": f"feature/phase-{p}-of-the-run"}, at(0)))
        for n in range(1, done + 1):
            ref = f"P{p}.{n}"
            rows.append(("task.start", ref, {}, at(75)))  # tasks are hours apart: the timeline draws each
            rows.append(("task.step", ref, {"step": "implement", "title": "Implement", "kind": "implement"}, at()))
            rows.append(("task.step-done", ref, {"step": "implement"}, at(20)))
            rows.append(("task.report", ref, {}, at()))
            if n % 2 == 0:
                rows.append(("task.fix", ref, {}, at()))
            rows.append(("task.step", ref, {"step": "review", "title": "Review", "kind": "review"}, at()))
            rows.append(("task.step-done", ref, {"step": "review", "note": "spec PASS, quality PASS"}, at(15)))
            rows.append(("task.done", ref, {"note": "review clean after 1 fix round"}, at()))
            if n % 3 == 0:
                rows.append(("note", f"P{p}", {"text": f"Task {n} merged into the lane; gates green on every preset, "
                                                       "coverage unchanged, and the review found nothing left open."}, at()))
            if decided < 375 and n % 2 == 0:
                for _ in range(3):
                    decided += 1
                    rows.append(("decide", None, {"text": f"Ruling {decided}: keep the table the single source; "
                                                          "a sixth case is a row, never a branch.",
                                                  "by": "ruling", "phase": f"P{p}"}, at()))
        if state in ("blocked", "ready"):
            since = bd.when(clock[0])
            rows.append(("idle", f"P{p}", {"since": since, "what": "build ended unnoticed — nudged"}, at(40)))
            rows.append(("note", f"P{p}", {"text": "Fix round 1 paused for the night at a pushed head; CI ran the "
                                                   "GCC and coverage rows, all green but one false positive in a "
                                                   "file another phase owns, which its own CI rows pass."}, at()))
        if state == "landed":
            rows.append(("phase.land", f"P{p}", {"pr": f"isoline#{p}"}, at()))
        elif state == "running":
            rows.append(("task.start", f"P{p}.{done + 1}", {}, at()))
        elif state == "blocked":
            for n in range(done + 1, done + 4):
                blocker += 1
                rows.append(("block", f"P{p}.{n}", {"id": f"B{blocker}", "on": f"P{running[n % 3]}",
                                                    "what": "this task needs the running phase's merge first"}, at()))
            blocker += 1
            rows.append(("block", f"P{p}", {"id": f"B{blocker}", "on": f"P{running[p % 3]}",
                                            "what": "its next task needs the running phase's merge"}, at()))
    while decided < 375:
        decided += 1
        rows.append(("decide", None, {"text": f"Ruling {decided}: the backward-copy bar is the later phase's, not "
                                              "this one's — the kernel is the interpreter's copy path.",
                                      "by": "ruling", "phase": f"P{running[decided % 3]}"}, at()))
    for n in range(1, 7):
        rows.append(("import.unresolved", f"P{n}", {"id": str(n), "text": f"STATUS.md side-lane row {n} (landed): "
                                                                     "no time-log group names it; left out"}, at(0)))
    for n in range(1, 21):
        rows.append(("followup.add", None, {"id": f"F{n}", "text": f"Follow-up {n}: a later improvement."}, at()))
    while len(rows) < 4000:
        rows.append(("note", f"P{running[0]}", {"text": "Gates running; nothing to report yet."}, at(1)))
    return rows, clock[0] + datetime.timedelta(minutes=10)


SYNTHETIC, SYNTHETIC_NOW = synthetic_rows()
synthetic = bd.fold(log_of(SYNTHETIC))
synthetic_html = page.render(synthetic, SYNTHETIC_NOW)
size = len(synthetic_html.encode())
synthetic_states = [p.state for p in bd.derive(synthetic, SYNTHETIC_NOW).phases.values()]
ok("synthetic board shaped like the live one: ~4,000 events, ~230 open tasks, 375 decisions, its phases by state",
   (True, True, 375, sum(c for _, c, _, _ in LIVE_SHAPE), {state: c for state, c, _, _ in LIVE_SHAPE}),
   (3900 <= len(SYNTHETIC) <= 4100, 220 <= sum(1 for x in synthetic.tasks.values() if x.state not in ("done", "dropped")) <= 240,
    len(synthetic.decisions), len(synthetic.phases), {s: synthetic_states.count(s) for s in set(synthetic_states)}))

def state_bytes(html_text: str, state: str) -> int:
    """The bytes of every phase body in `state` on a page."""
    return sum(html_text.find("</details>", m.end()) - m.start()
               for m in re.finditer(rf'<details class="phase {state}" id="[^"]+"', html_text))


timeline_bytes = len(re.search(r'<section aria-label="Timeline".*?</section>', synthetic_html, re.S).group(0))
ok("the synthetic page weighs what the live one did where it is heaviest (blocked phases ≥ 9 KB, timeline ≥ 14 KB)",
   (True, True), (state_bytes(synthetic_html, "blocked") >= 9000, timeline_bytes >= 14000))
ok(f"synthetic page {size // 1024} KB is at most 200 KB (headroom under the {PAGE_BUDGET // 1024} KB budget)", True,
   size <= 200 * 1024)
check_page(synthetic_html, "synthetic page", synthetic.hash, ("p1", "p29", "decisions"))
decisions_html = synthetic_html[synthetic_html.find('id="decisions"'):synthetic_html.find('id="followups"')]
ok("the page holds the latest 25 decisions, no more", 25, decisions_html.count("<li><time>"))
has("... and counts the rest, with where to read them", "350 earlier decisions", decisions_html)


def phase_html(html_text: str, pid: str) -> str:
    start = html_text.find(f'id="{bd.anchor(pid)}"')
    end = html_text.find('<details class="phase', start + 1)
    return html_text[start:end if end > 0 else len(html_text)]


p1_html = phase_html(synthetic_html, "P1")
ok("a landed phase: its totals and every task folded under its count, no strip", (True, True, 16, False, True),
   ('<details class="closed"><summary>✓ 16 done' in p1_html, 'class="tasks"' in p1_html,
    len(re.findall(r'<li id="p1-t\d+" class="done lt"', p1_html)), 'class="strip"' in p1_html, "Tasks</dt><dd>16/16" in p1_html))
p12_html = phase_html(synthetic_html, "P12")

# A task's id gets the letter T only where it is a number: "T12", but "docs" as it is. What a person
# cleared says so without naming the word the fold uses for it.
WAITS = [
    ("phase.add", "P1", {"name": "One"}, "2026-12-01 08:00:00"),
    ("plan.import", "P1", {"path": "p1.md", "tasks": [["12", "numbered"], ["docs", "named"], ["last", "still open"]]}, "2026-12-01 08:00:00"),
    ("task.start", "P1.last", {}, "2026-12-01 08:30:00"),
    ("task.done", "P1.last", {}, "2026-12-01 08:40:00"),
]


def waits_html(ref: str, target: str, end: tuple) -> str:
    rows = [BASE[0], *WAITS, ("block", ref, {"id": "B1", "on": target, "what": "w"}, "2026-12-01 09:00:00"), end]
    return phase_html(page.render(bd.fold(log_of(rows)), t("2026-12-01 11:00:00")), "P1")


CLEARED = ("unblock", "B1", {}, "2026-12-01 10:00:00")
ANSWERED = ("answer", "B1", {"text": "yes"}, "2026-12-01 10:00:00")
for name, ref, target, end, needles in [
    ("a numbered task, cleared by hand", "P1.12", "ext:x", CLEARED, [">T12 unblocked · 10:00<", ">T12 → "]),
    ("a named task, cleared by hand", "P1.docs", "ext:x", CLEARED, [">docs unblocked · 10:00<", ">docs → "]),
    ("a named task, answered by the owner", "P1.docs", "owner:x", ANSWERED, [">docs unblocked by an answer · 10:00<", ">docs → "]),
    ("the phase itself, cleared by hand", "P1", "ext:x", CLEARED, [">unblocked · 10:00<"]),
]:
    shown = waits_html(ref, target, end)
    for needle in needles:
        has(f"what waited is named right — {name}", needle, shown)
    ok(f"... and nobody reads the fold's own words — {name}", (False, False), ("Tdocs" in shown, "by cleared" in shown))
ok("a running phase: its done tasks are folded under their count, each still listed", (True, True),
   ('<summary>✓ 8 done</summary>' in p12_html, 'id="p12-t1" class="done lt"' in p12_html))


# =================================================================================================
# The CLI: a temp repository with a linked worktree; a fixed clock
# =================================================================================================

GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
for key in ("STATUS_BOARD", "CLAUDE_SESSION_ID", "STATUS_BOARD_BY", "GIT_DIR", "GIT_WORK_TREE"):
    GIT_ENV.pop(key, None)


def git(*args: str, cwd: Path, env: dict | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, env=env or GIT_ENV, capture_output=True, text=True, check=True).stdout.strip()


class Clock:
    def __init__(self, start: datetime.datetime) -> None:
        self.now = start

    def __call__(self) -> datetime.datetime:
        return self.now

    def tick(self, minutes: int = 1) -> None:
        self.now += datetime.timedelta(minutes=minutes)


def run(argv: list[str], clock: Clock, env: dict, stdin: str = "") -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    rc = bd.main(argv, clock=clock, env=env, stdin=io.StringIO(stdin), stdout=out, stderr=err)
    return rc, out.getvalue(), err.getvalue()


tmp = Path(tempfile.mkdtemp(prefix="status-board-selftest-"))
have_git = shutil.which("git") is not None
try:
    if not have_git:
        skipped.append("CLI, hooks, sync and import cases (git is not on PATH)")
        raise StopIteration
    repo = tmp / "repo"
    repo.mkdir()
    git("init", "-q", "-b", "main", cwd=repo)
    (repo / "f").write_text("x\n")
    git("add", "f", cwd=repo)
    git("commit", "-q", "-m", "one", "--date", "2026-12-01T08:30:00", cwd=repo,
        env={**GIT_ENV, "GIT_COMMITTER_DATE": "2026-12-01T08:30:00"})
    git("worktree", "add", "-q", "-b", "lane", str(tmp / "lane"), cwd=repo)
    env = {"HOME": str(tmp / "home"), "STATUS_BOARD_STATE": str(tmp / "state"), "PATH": os.environ.get("PATH", "")}
    os.environ.update({k: v for k, v in GIT_ENV.items() if k.startswith("GIT_")})
    clock = Clock(t("2026-12-01 09:00:00"))
    plan = tmp / "p7.md"
    plan.write_text("# P7\n### Task 1: One\n### Task 2: Two\n### Task 3: Three (owner, 2026-11-28)\n", encoding="utf-8")
    R = str(repo)
    L = str(tmp / "lane")

    rc, out, err = run(["-C", R, "init", "isoline", "--title", "Isoline", "--repo", "isoline"], clock, env)
    ok("init", (0, ""), (rc, err))
    store = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=repo)) / "status-board" / "isoline"
    ok("the store lives in the common dir", True, (store / "events.jsonl").is_file())
    ok("boards.json names the default board", {"default": "isoline"},
       json.loads((store.parent / "boards.json").read_text()))
    ok("the store is not in git status", "", git("status", "--porcelain", cwd=repo))

    steps = [
        (["-C", R, "phase", "add", "P5", "Compiler"], 0),
        (["-C", L, "phase", "add", "P7", "Code memory", "--plan", str(plan), "--needs", "P5"], 0),
        (["-C", L, "import-plan", "P7"], 0),
        (["-C", R, "land", "P5", "--pr", "isoline#32"], 0),
        (["-C", L, "start", "P7.1"], 0),
        (["-C", R, "report", "P7.1"], 0),
        (["-C", R, "fix", "P7.1"], 0),
        (["-C", R, "step", "P7.1", "gate", "Full gate"], 0),
        (["-C", R, "step-done", "P7.1", "gate", "--note", "green"], 0),
        (["-C", R, "done", "P7.1", "--note", "clean after 1 fix round"], 0),
        (["-C", R, "start", "P7.rebase", "--extra", "Rebase onto P5"], 0),
        (["-C", R, "note", "P7", "rebasing"], 0),
        (["-C", R, "block", "P7.3", "--on", "owner:CII badge", "badge first"], 0),
        (["-C", R, "followup", "add", "pool over arena", "--phase", "P7"], 0),
        (["-C", R, "decide", "go easy on RAM"], 0),
        (["-C", R, "idle", "P7", "--since", "2026-12-01 09:05:00", "build ended unnoticed"], 0),
    ]
    for argv, expected in steps:
        clock.tick()
        rc, out, err = run(argv, clock, env)
        ok(f"board.py {' '.join(argv[2:4])}", expected, rc)
        if rc != expected:
            print(err, file=sys.stderr)
    ok("worktree and main checkout wrote one store", 17, bd.read_log(store).seq)
    rc, out, _ = run(["-C", R, "status"], clock, env)
    ok("status is at most six lines", True, 0 < len(out.splitlines()) <= 6)
    has("status names the waiting-on-you blocker", "waiting on you: B1 CII badge (P7.3)", out)
    rc, out, _ = run(["-C", R, "graph", "P7"], clock, env)
    has("graph: P7 waits on the owner blocker its task holds", "P7 [running] waits on: owner:CII badge (P7.3)", out)
    rc, out, _ = run(["-C", R, "log", "--tail", "2"], clock, env)
    ok("log --tail 2", 2, len(out.splitlines()))
    b = bd.derive(bd.fold(bd.read_log(store)), clock.now)
    ok("P7 after the run: running (the extra runs), 1/3", ("running", (1, 3)), (b.phases["P7"].state, bd.counts(b, b.phases["P7"])))
    ok("the plan title drops a trailing (owner, …) aside", "Three", b.tasks["P7.3"].title)
    ok("fix opened step fix-1", ["fix-1", "gate"], list(b.tasks["P7.1"].steps))

    REFUSALS = [
        ("unknown phase", ["start", "P9.1"], "unknown phase P9"),
        ("a task id the plan lacks", ["start", "P7.9"], "P7's plan has no task 9"),
        ("a second start", ["start", "P7.rebase", "--extra", "x"], "already started"),
        ("done for a task never started", ["done", "P7.2"], "never started; --start-too"),
        ("--at in the future", ["note", "P7", "x", "--at", "2026-12-02 00:00:00"], "in the future"),
        ("--at without seconds", ["note", "P7", "x", "--at", "2026-12-01 09:00"], "seconds included"),
        ("--at before the task's start", ["done", "P7.rebase", "--at", "2026-12-01 08:00:00"], "before P7.rebase's start"),
        ("a block whose target does not exist", ["block", "P7.2", "--on", "P99", "x"], "--on P99: no such phase"),
        ("a needs cycle", ["phase", "set", "P5", "--needs", "P7"], "cycle: P5 → P7 → P5"),
        ("a second land", ["land", "P5"], "P5 landed at"),
        ("undo of an event that is not the latest of its ref", ["undo", "6", "x"], "only the latest event of P7.1"),
        ("--commit that git cannot read", ["note", "P7", "x", "--commit", "deadbeef"], "cannot read commit"),
    ]
    for name, argv, message in REFUSALS:
        clock.tick()
        rc, out, err = run(["-C", R] + argv, clock, env)
        ok(f"refused: {name} (exit 1)", 1, rc)
        has(f"refused: {name} says why", message, err)
    ok("refusals wrote nothing", 17, bd.read_log(store).seq)
    rc, _, err = run(["-C", R, "bogus"], clock, env)
    ok("a usage error exits 2", 2, rc)
    rc, _, err = run(["-C", R, "done", "P7.rebase"], clock, {**env, "STATUS_BOARD_BY": "lane"})
    ok("a lane session may not log done (owner ruling 2)", (1, True), (rc, "may only note and block" in err))
    rc, _, _ = run(["-C", R, "note", "P7", "lane note"], clock, {**env, "STATUS_BOARD_BY": "lane"})
    ok("... but may note", 0, rc)
    rc, out, _ = run(["-C", R, "commits", "P7.1", "HEAD"], clock, env)
    ok("commits reads git", (0, True), (rc, "task.commits P7.1" in out))
    seq = bd.read_log(store).seq
    rc, out, _ = run(["-C", R, "undo", str(seq), "wrong"], clock, env)
    ok("undo the latest event", 0, rc)
    rc, _, err = run(["-C", R, "undo", str(seq + 1), "x"], clock, env)
    ok("an undo cannot be undone", (1, True), (rc, "cannot be undone" in err))
    rc, _, _ = run(["--board", str(store), "note", "P7", "by dir"], clock, env)
    ok("--board DIR works from anywhere", 0, rc)
    rc, _, _ = run(["note", "P7", "by env"], clock, {**env, "STATUS_BOARD": str(store)})
    ok("$STATUS_BOARD works from anywhere", 0, rc)

    # Concurrency: 8 writers × 200 appends, one store.
    conc = tmp / "conc"
    conc.mkdir()
    writer = ("import sys; sys.path.insert(0, %r); import board as bd, datetime\n"
              "from pathlib import Path\nd = Path(sys.argv[1]); now = datetime.datetime(2026, 12, 1, 9)\n"
              "for i in range(200):\n    with bd.locked(d):\n        log = bd.read_log(d)\n"
              "        bd.append(d, log, [bd.envelope('note', 'P1', {'text': sys.argv[2] + str(i)}, now)])\n") % str(HERE)
    procs = [subprocess.Popen([sys.executable, "-c", writer, str(conc), f"w{n}-"]) for n in range(8)]
    codes = [p.wait() for p in procs]
    lines = (conc / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ok("concurrency: every writer exits 0", [0] * 8, codes)
    ok("concurrency: 1,600 lines", 1600, len(lines))
    ok("concurrency: contiguous seq, every line parses", list(range(1, 1601)), [json.loads(line)["seq"] for line in lines])

    # A last line still in flight is ignored by readers.
    with (conc / "events.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"seq": 1601, "at": "2026')
    ok("a torn last line is ignored", 1600, bd.read_log(conc).seq)

    # A store from a newer schema refuses writes (mistakes D4).
    newer = tmp / "newer"
    newer.mkdir()
    (newer / "events.jsonl").write_text(json.dumps({"seq": 1, "schema": 3, "type": "board.init", "at": "2026-12-01 09:00:00",
                                                    "logged": "2026-12-01 09:00:00", "data": {}}) + "\n")
    rc, _, err = run(["--board", str(newer), "phase", "add", "P1", "x"], clock, env)
    ok("a newer schema refuses writes", (1, True), (rc, "schema 3" in err))

    # Render, the publish line, and auto-render after every event.
    out_page = tmp / "scratch" / "status-board.html"
    rc, out, _ = run(["-C", R, "render", "--out", str(out_page)], clock, env)
    has("render prints the publish line for a first publish", f'publish: {out_page} → {bd.NEW_ARTIFACT}', out)
    rc, out, _ = run(["-C", R, "published", "--url", "https://claude.ai/artifact/AbC123"], clock, env)
    ok("published records the url", (0, True), (rc, "AbC123" in out))
    rc, out, _ = run(["-C", R, "check"], clock, env)
    ok("check is silent when the page is current", "", out)
    clock.tick()
    rc, out, _ = run(["-C", R, "note", "P7", "auto-rendered"], clock, env)
    has("an event auto-renders and names the publish", "publish: " + str(out_page) + " → https://claude.ai/artifact/AbC123", out)
    has("the auto-rendered page holds the new note", "auto-rendered", out_page.read_text(encoding="utf-8"))

    check_page(out_page.read_text(encoding="utf-8"), "CLI page", bd.read_log(store).hash, ("p7", "p5", "p7-t3"))

    # =============================================================================================
    # Hooks (design §7): recorded stdin JSON per mode
    # =============================================================================================

    def hook(mode: str, payload: dict, hook_env: dict | None = None) -> tuple[int, str]:
        rc, out, _ = run(["check", "--hook", mode], clock, hook_env or env, json.dumps(payload))
        return rc, out.strip()

    ok("prompt: an unattached session is silent", (0, ""), hook("prompt", {"session_id": "s1", "cwd": R}))
    ok("post-bash: a command without board.py is ignored", (0, ""),
       hook("post-bash", {"session_id": "s1", "cwd": R, "tool_input": {"command": "ls"}}))
    ok("... and attaches nothing", {}, bd.read_json(tmp / "state" / "sessions.json", {}))
    hook("post-bash", {"session_id": "s1", "cwd": "/", "tool_input": {"command": f"python3 board.py -C {R} render"}})
    ok("post-bash: board.py -C attaches the session", str(store), bd.read_json(tmp / "state" / "sessions.json", {}).get("s1", {}).get("board_dir"))
    hook("post-bash", {"session_id": "s2", "cwd": "/", "tool_input": {"command": f"STATUS_BOARD={store} python3 board.py note P7 x"}})
    ok("post-bash: STATUS_BOARD= in the command attaches", str(store), bd.read_json(tmp / "state" / "sessions.json", {}).get("s2", {}).get("board_dir"))
    ok("post-bash: a render does not make the page's owner", None, bd.read_json(store / "publish.json", {}).get("owner"))
    before_failed = (store / "publish.json").read_text(encoding="utf-8")
    hook("post-artifact", {"session_id": "s2", "cwd": R, "tool_input": {"file_path": str(out_page), "url": "https://claude.ai/artifact/Fail1"},
                           "tool_response": {"interrupted": True}})
    ok("post-artifact: an interrupted publish records nothing and owns nothing", before_failed,
       (store / "publish.json").read_text(encoding="utf-8"))
    hook("post-artifact", {"session_id": "s2", "cwd": R, "tool_input": {"file_path": str(out_page)}},
         {**env, "STATUS_BOARD_BY": "lane"})
    ok("post-artifact: a lane session's publish is recorded, but owns nothing", (None, bd.page_meta(out_page)["hash"]),
       tuple(bd.read_json(store / "publish.json", {}).get(k) for k in ("owner", "published_hash")))
    hook("post-bash", {"session_id": "s3", "cwd": "/", "tool_input": {
        "command": f"STATUS_BOARD_BY=lane python3 board.py -C {R} note P7 from a lane"}})
    hook("post-artifact", {"session_id": "s3", "cwd": R, "tool_input": {"file_path": str(out_page)}})
    ok("post-artifact: a session attached as a lane owns nothing either", None, bd.read_json(store / "publish.json", {}).get("owner"))
    hook("post-bash", {"session_id": "s4", "cwd": "/", "tool_input": {"command": f"python3 board.py -C {R} status"},
                       "tool_response": {"stdout": "", "stderr": "", "interrupted": True}})
    ok("post-bash: an interrupted board.py command attaches nothing", False, "s4" in bd.read_json(tmp / "state" / "sessions.json", {}))
    hook("post-artifact", {"session_id": "s1", "cwd": R, "tool_input": {"file_path": str(out_page)}})
    ok("post-artifact: the publishing session owns the page", "s1", bd.read_json(store / "publish.json", {}).get("owner"))
    for variable in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID"):
        run(["-C", R, "attach"], clock, {**env, variable: f"via-{variable}"})
        ok(f"the session id comes from {variable}", str(store),
           bd.read_json(tmp / "state" / "sessions.json", {}).get(f"via-{variable}", {}).get("board_dir"))
    run(["-C", R, "attach"], clock, {**env, "CLAUDE_CODE_SESSION_ID": "new", "CLAUDE_SESSION_ID": "old"})
    ok("CLAUDE_CODE_SESSION_ID wins over CLAUDE_SESSION_ID", (True, False),
       tuple(k in bd.read_json(tmp / "state" / "sessions.json", {}) for k in ("new", "old")))
    run(["-C", R, "render"], clock, {**env, "CLAUDE_CODE_SESSION_ID": "renderer"})
    ok("a CLI render with a session id does not make the page's owner", "s1", bd.read_json(store / "publish.json", {}).get("owner"))
    run(["-C", R, "published"], clock, {**env, "CLAUDE_CODE_SESSION_ID": "publisher"})
    ok("board.py published makes its session the page's owner", "publisher", bd.read_json(store / "publish.json", {}).get("owner"))
    run(["-C", R, "published"], clock, {**env, "CLAUDE_CODE_SESSION_ID": "s1"})
    clock.tick()
    run(["-C", R, "note", "P7", "after the publish"], clock, env)
    rc, line = hook("prompt", {"session_id": "s1", "cwd": R})
    has("prompt: S1 unpublished names the events", "1 event unpublished", line)
    has("prompt: and the publish to make", "https://claude.ai/artifact/AbC123", line)
    rc, line = hook("stop", {"session_id": "s1", "cwd": R})
    ok("stop: S1 blocks the turn", "block", json.loads(line).get("decision") if line else None)
    ok("stop: never when stop_hook_active", (0, ""), hook("stop", {"session_id": "s1", "stop_hook_active": True}))
    hook("post-artifact", {"session_id": "s1", "cwd": R, "tool_input": {"file_path": str(out_page)},
                           "tool_response": {"content": [{"type": "text", "text": "Published https://claude.ai/artifact/AbC123 (v4)"}]}})
    meta = bd.page_meta(out_page)
    ok("post-artifact: records the hash the page carries", meta["hash"], bd.read_json(store / "publish.json", {}).get("published_hash"))
    ok("stop: silent once published", (0, ""), hook("stop", {"session_id": "s1", "cwd": R}))
    hook("post-artifact", {"session_id": "s1", "tool_input": {"file_path": str(out_page), "url": "https://claude.ai/artifact/New42"}})
    ok("post-artifact: the tool input's url is recorded (§7 fallback)", "https://claude.ai/artifact/New42",
       bd.read_json(store / "publish.json", {}).get("url"))
    hook("post-artifact", {"session_id": "s1", "tool_input": {"file_path": str(tmp / "other.html")}})
    ok("post-artifact: another file is ignored", "https://claude.ai/artifact/New42", bd.read_json(store / "publish.json", {}).get("url"))
    clock.tick()
    run(["-C", R, "note", "P7", "more"], clock, env)
    run(["-C", R, "published", "--unavailable"], clock, env)
    rc, line = hook("stop", {"session_id": "s1", "cwd": R})
    ok("S7: a missing Artifact tool turns the block into a warning", (False, True),
       ("decision" in json.loads(line), "systemMessage" in json.loads(line)))
    later = Clock(clock.now + datetime.timedelta(hours=3))
    rc, out, _ = run(["check", "--hook", "prompt"], later, env, json.dumps({"session_id": "s1"}))
    has("S3: silence while a phase runs", "no event for 3 h", out)
    run(["-C", R, "phase", "set", "P7", "--eta", "2026-12-01 10:00:00"], clock, env)
    rc, out, _ = run(["check", "--hook", "prompt"], later, env, json.dumps({"session_id": "s1"}))
    has("S4: overdue ETA", "P7 overdue", out)
    much_later = Clock(clock.now + datetime.timedelta(hours=9))
    rc, out, _ = run(["-C", R, "check", "--json"], much_later, env)
    codes = {s["code"] for s in json.loads(out)["signals"]}
    ok("S5: a task running 8 h with no event of its own", True, "S5" in codes)
    stale_session = Clock(clock.now + datetime.timedelta(hours=25))
    rc, out, _ = run(["check", "--hook", "prompt"], stale_session, env, json.dumps({"session_id": "s1"}))
    ok("a session idle for 24 h is detached", (0, ""), (rc, out))
    ok("a hook never fails the session on bad input", 0, run(["check", "--hook", "stop"], clock, env, "{not json")[0])

    # =============================================================================================
    # Sync: ledgers with both line shapes, and GitHub through a fake gh
    # =============================================================================================

    ledger = tmp / "lane" / ".superpowers" / "sdd" / "p7" / "progress.md"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(f"# SDD ledger — plan: {plan}\nTask 2: dispatched (BASE abc)\n"
                      "2026-12-01 09:40:00 Task 2: complete (review clean after 2 fix rounds)\nTask 9: complete\n", encoding="utf-8")
    run(["-C", R, "phase", "set", "P7", "--ledger", str(ledger)], clock, env)
    rc, out, _ = run(["-C", R, "check", "--json"], clock, env)
    ok("S2: a registered ledger that moved is drift", True, "S2" in {s["code"] for s in json.loads(out)["signals"]})
    fake = tmp / "bin"
    fake.mkdir()
    (fake / "gh").write_text("#!/bin/sh\ncat \"$GH_FIXTURE\"\n", encoding="utf-8")
    (fake / "gh").chmod(0o755)
    (tmp / "pr.json").write_text(json.dumps({"state": "MERGED", "mergedAt": "2026-12-01T09:00:00Z",
                                             "mergeCommit": {"oid": "abcdef1234567890"},
                                             "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]}))
    os.environ["PATH"] = f"{fake}{os.pathsep}{os.environ['PATH']}"
    os.environ["GH_FIXTURE"] = str(tmp / "pr.json")
    run(["-C", R, "phase", "add", "P8", "AOT"], clock, env)
    run(["-C", R, "phase", "set", "P8", "--pr", "isoline#40"], clock, env)
    run(["-C", R, "set", "--repos", "isoline=contour-terminal/isoline"], clock, env)
    clock.tick()
    rc, out, err = run(["-C", R, "sync"], clock, env)
    has("sync: the ledger's dispatched line starts P7.2", "task.start P7.2", out)
    has("sync: the dated complete line finishes it", "task.done P7.2", out)
    has("sync: a gh merge lands the phase", "phase.land P8", out)
    has("sync: a Task line the plan lacks is reported with file:line", f"{ledger}:4: Task 9 is not in P7's plan", err)
    b = bd.derive(bd.fold(bd.read_log(store)), clock.now)
    ok("sync: the done time is the line's own", (t("2026-12-01 09:40:00"), "ledger", 2),
       (b.tasks["P7.2"].end.at, b.tasks["P7.2"].end.prov, b.tasks["P7.2"].fix_rounds))
    ok("sync: the undated start is inferred from the file", "inferred", b.tasks["P7.2"].start.prov)
    ok("sync: the land is at the merge time, local", t("2026-12-01 10:00:00"), b.phases["P8"].landed.at)
    rc, out, _ = run(["-C", R, "sync"], clock, env)
    has("sync is idempotent", "sync: 0 events", out)
    with ledger.open("a", encoding="utf-8") as f:
        f.write("2026-12-01 10:30:00 Task 3: dispatched\n")
    rc, out, _ = run(["-C", R, "sync", "--ledgers"], clock, env)
    has("sync reads only the new tail", "task.start P7.3", out)
    has("... one event", "sync: 1 event\n", out)

    # =============================================================================================
    # Import: the acceptance fixture (design §11, §12)
    # =============================================================================================

    acc = tmp / "acceptance"
    shutil.copytree(ACCEPTANCE, acc)
    fixed = t("2026-12-01 16:00:00").timestamp()
    for path in acc.rglob("*"):
        os.utime(path, (fixed, fixed))
    probe = tmp / "lockprobe.py"
    probe.write_text("import fcntl, os, sys\nfd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT)\ntry:\n"
                     "    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n    print('free')\nexcept OSError:\n"
                     "    print('held')\n", encoding="utf-8")
    os.environ.update(PROBE=str(probe), PROBE_PYTHON=sys.executable)
    (fake / "gh").write_text(
        "#!/bin/sh\n[ -n \"$LOCKFILE\" ] && \"$PROBE_PYTHON\" \"$PROBE\" \"$LOCKFILE\" >> \"$PROBE_LOG\"\ncase \"$1 $2\" in\n"
        f"  \"pr list\") cat {acc}/gh/pr-list-isoline.json ;;\n"
        f"  \"pr view\") cat {acc}/gh/pr-view-$3.json ;;\n  *) exit 1 ;;\nesac\n", encoding="utf-8")
    # Two lanes are git worktrees, as on the real machine: P17a's names the branch PR isoline#12 came
    # from; P7's holds the commit its "Task 6 DONE <sha>" report line names.
    for lane, branch in (("isoline-p17a-api", "feature/c-api"), ("isoline-p07", "feature/code-memory-platform")):
        git("init", "-q", "-b", branch, cwd=acc / "projects" / lane)
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "lane",
            cwd=acc / "projects" / lane, env={**os.environ, "GIT_AUTHOR_DATE": "2026-12-01T14:20:00",
                                              "GIT_COMMITTER_DATE": "2026-12-01T14:30:06"})
    p7_ledger = next((acc / "projects" / "isoline-p07").rglob("progress.md"))
    p7_head = git("rev-parse", "--short=8", "HEAD", cwd=acc / "projects" / "isoline-p07")
    p7_ledger.write_text(p7_ledger.read_text(encoding="utf-8").replace("e5bb7064", p7_head), encoding="utf-8")
    os.utime(p7_ledger, (fixed, fixed))
    irepo = tmp / "irepo"
    irepo.mkdir()
    git("init", "-q", cwd=irepo)
    iclock = Clock(NOW)
    ienv = {**env, "STATUS_BOARD_STATE": str(tmp / "istate")}
    run(["-C", str(irepo), "init", "isoline", "--title", "Isoline, toward an engine at least as fast as Wasmtime", "--repo", "isoline"], iclock, ienv)
    import_argv = ["-C", str(irepo), "import", "--plans", str(acc / "plans"), "--match", "isoline-*",
                   "--discover", str(acc / "projects"), "--status", str(acc / "STATUS.md"),
                   "--times", str(acc / "times.jsonl"), "--gh", "contour-terminal/isoline"]
    istore = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=irepo)) / "status-board" / "isoline"
    files_before = sorted(p.name for p in istore.iterdir())
    rc, dry, err = run(import_argv + ["--dry-run"], iclock, ienv)
    ok("import --dry-run writes nothing", (0, 1, files_before), (rc, bd.read_log(istore).seq, sorted(p.name for p in istore.iterdir())))
    if os.name == "posix":
        os.environ.update(LOCKFILE=str(istore / "events.lock"), PROBE_LOG=str(tmp / "probe-import.log"))
    rc, report, err = run(import_argv, iclock, ienv)
    os.environ.pop("LOCKFILE", None)
    ok("import exits 0", (0, ""), (rc, err))
    if os.name == "posix":
        probes = (tmp / "probe-import.log").read_text(encoding="utf-8").split() if (tmp / "probe-import.log").exists() else []
        ok("import asks gh outside the board lock", (True, {"free"}), (bool(probes), set(probes)))
    ok("the dry run reports what the run appends", dry.splitlines()[0].split(" would")[0], report.splitlines()[0].split(" appended")[0])
    b = bd.derive(bd.fold(bd.read_log(istore), "isoline"), NOW)
    ok("P7 16/20", (16, 20), bd.counts(b, b.phases["P7"]))
    ok("P7.19 blocked on P5", ("blocked", ["P5"]), (b.tasks["P7.19"].state, [bl.target for bl in b.live_on.get("P7.19", [])]))
    ok("P19 ready", "ready", b.phases["P19"].state)
    p19_12 = [bl for bl in b.all_blockers if bl.holder == "P19.12"]
    ok("P19.12 unblocked by the P11 land at 12-01 10:49:20", [("P11", t("2026-12-01 10:49:20"))], [(bl.target, bl.cleared) for bl in p19_12])
    ok("P1 landed, every task done with prov inferred", ("landed", 11, {"inferred"}),
       (b.phases["P1"].state, sum(1 for r in b.phases["P1"].tasks if b.tasks[r].state == "done"),
        {b.tasks[r].end.prov for r in b.phases["P1"].tasks}))
    ok("P1 lands at the PR's merge time (gh)", (t("2026-11-26 03:50:55"), "gh"), (b.phases["P1"].landed.at, b.phases["P1"].landed.prov))
    has("P5.20 → P5.17 in the id map", "P5.20 → P5.17", report)
    ok("P12 blocked on P7 (STATUS.md row)", ("blocked", "P7"), (b.phases["P12"].state, b.phases["P12"].waits_on[0].target))
    has("P15 skipped as superseded", "plan 2026-11-26-isoline-p15-hardening-release.md superseded by P15a, P15b? (skipped)", report)
    ok("P14 kept, P17 split by its plan into P17a", (True, False, True), ("P14" in b.phases, "P17" in b.phases, "P17a" in b.phases))
    gaps = [f"{g.ref} {g.text}" for g in b.gaps.values()]
    ok("the could-not-infer list", [
        "P15 plan 2026-11-26-isoline-p15-hardening-release.md superseded by P15a, P15b? (skipped)",
        "P9 depends on \"migration session's out-of-process-everywhere work\" — kept as ext: (map it to a pr: target?)",
        "P17a.10 blocker \"P8.F1\": P8 has no task F1 (kept as ext:)",
        "None STATUS.md side-lane row \"Pace compile cache\" (landed): no time-log group names it; left out",
        "None STATUS.md side-lane row \"OpenSSF Scorecard and CI resilience\" (landed): no time-log group names it; left out",
    ], gaps)
    # discovery keeps to --match: another run's ledgers (contour's) are counted once, never listed
    has("discovery skips the ledgers of plans outside --match", "note: discover: skipped 2 ledgers whose plan does not match 'isoline-*'", report)
    ok("... and lists none of them", [], [line for line in report.splitlines() if "no such phase" in line or "names no plan" in line])
    # a merged PR lands only what it contains
    ok("P5b: PR #28 (Task 1 by its commit) lands Task 1, not the phase", (None, (1, 29), "done"),
       (b.phases["P5b"].landed, bd.counts(b, b.phases["P5b"]), b.tasks["P5b.1"].state))
    ok("... and, started ahead of P5-P7, its unstarted tasks wait on them: P5b is blocked",
       ("blocked", ["P5", "P6", "P7"], {"blocked"}),
       (b.phases["P5b"].state, [bl.target for bl in b.live_on.get("P5b.2", [])],
        {b.tasks[r].state for r in b.phases["P5b"].tasks if r != "P5b.1" and b.tasks[r].in_plan}))
    has("... said so in the report", "note: P5b: PR isoline#28 lands Task 1, not the phase", report)
    ok("... and is not P5b's landing PR, so sync never lands P5b on it", None, b.phases["P5b"].pr)
    ok("P17a: Units A and B1 merged, 9 of 24 tasks, Task 10 blocked in progress", (None, (9, 24), "blocked", "blocked"),
       (b.phases["P17a"].landed, bd.counts(b, b.phases["P17a"]), b.tasks["P17a.10"].state, b.phases["P17a"].state))
    has("... PR #9 by its title's unit", "note: P17a: PR isoline#9 lands Unit A (Tasks 1–4), not the phase", report)
    has("... PR #12 by the unit its ledger names", "note: P17a: PR isoline#12 lands Unit B1 (Tasks 5–9), not the phase", report)
    # side lanes are side lanes: matched to their STATUS.md rows, reported apart from the phases
    ok("VF and FIX are landed side lanes", [("side", "landed", "isoline#8"), ("side", "landed", "isoline#10")],
       [(b.phases[p].group, b.phases[p].state, b.phases[p].land_pr) for p in ("VF", "FIX")])
    side_at = report.splitlines().index("side lanes (3):")
    ok("... listed after the phases", ["FIX", "VF", "X"],
       sorted(line.split()[0] for n, line in enumerate(report.splitlines()) if line[:3] in ("FIX", "VF ", "X  ") and n > side_at))
    # a roadmap row with no plan is no phase of zero tasks
    has("P5c is roadmap-only in the report", "P5c  waiting no plan yet ", report)
    # a begun task that waits does not make a phase ready: P6 has nothing left that can run
    ok("P6 is blocked while Task 15 (part 1 done) and Tasks 16-17 wait on P5", ("blocked", "blocked", (14, 17)),
       (b.phases["P6"].state, b.tasks["P6.15"].state, bd.counts(b, b.phases["P6"])))
    ok("P7.6's report line (DONE <sha>, a git commit) never ends the task", ("running", None),
       (b.tasks["P7.6"].state, b.tasks["P7.6"].end))
    # a roadmap need holds only the part of a plan it applies to; activity wins over an inferred block
    p21_held = [r for r in b.phases["P21"].tasks if b.tasks[r].in_plan and b.tasks[r].state == "blocked"]
    ok("P21 runs its rebase step; Tasks 7-14 (P21a, master now) are free, 15-21 (P21b) wait on P4-P8, P12",
       ("running", "ready", [f"P21.{n}" for n in range(15, 22)], ["P5", "P6", "P7", "P8", "P12"]),
       (b.phases["P21"].state, b.tasks["P21.7"].state, p21_held, [bl.target for bl in b.live_on.get("P21.15", [])]))  # P4 has landed
    ok("... the rebase is the step it is doing", "running", b.tasks["P21.step-rebase-onto-master"].state)
    p20_held = [r for r in b.phases["P20"].tasks if b.tasks[r].in_plan and b.tasks[r].state == "blocked"]
    ok("P20's plan holds the roadmap rows P20a and P20b: one phase, Tasks 20-27 (23b too) wait, Task 7 is next",
       (False, False, "ready", "ready", ["P20.20", "P20.21", "P20.22", "P20.23", "P20.23b", "P20.24", "P20.25", "P20.26", "P20.27"]),
       ("P20a" in b.phases, "P20b" in b.phases, b.phases["P20"].state, b.tasks["P20.7"].state, p20_held))
    ok("... P20b's needs, not P20a's PR timing (P4-P8 for the PR only)", ["P5", "P6", "P7", "P8", "P5b", "P12"],
       b.phases["P20"].needs)
    # letter-suffixed log and ledger tasks are parts of their plan task; P5's final review runs Task 20
    ok("P5.2 spans its parts 2a and 2b", ("done", t("2026-11-27 04:10:12"), t("2026-11-27 12:09:16")),
       (b.tasks["P5.2"].state, b.tasks["P5.2"].start.at, b.tasks["P5.2"].end.at))
    has("... in the id map", "P5.9 → P5.2 (part 2b)", report)
    ok("P5 20/21, running its final task", ((20, 21), "running", "running"),
       (bd.counts(b, b.phases["P5"]), b.tasks["P5.20"].state, b.phases["P5"].state))
    ok("decisions from STATUS.md, rulings, ledgers and cross-plan notes", True, len(b.decisions) > 40)
    ok("follow-ups from STATUS.md", 4, len(b.followups))
    count = bd.read_log(istore).seq
    rc, again, _ = run(import_argv, iclock, ienv)
    has("a second import appends 0 events", "import: 0 events appended", again)
    ok("... and the store did not grow", count, bd.read_log(istore).seq)
    ok("the 1.x STATUS.md and time log are archived beside the store", [True, True],
       [(istore / "archive" / name).is_file() for name in ("STATUS.md", "times.jsonl")])
    ok("P7.10's done time is an estimate before", "estimate", b.tasks["P7.10"].end.prov)
    with p7_ledger.open("a", encoding="utf-8") as f:
        f.write("2026-11-29 12:30:00 Task 10: complete (stamped by the acceptance test)\n")
    rc, third, _ = run(import_argv, iclock, ienv)
    has("a new ledger done line appends exactly 1 event", "import: 1 event appended", third)
    has("... and upgrades 1 estimate", "upgraded estimates: 1", third)
    b = bd.derive(bd.fold(bd.read_log(istore), "isoline"), NOW)
    ok("P7.10 now carries the ledger's time", (t("2026-11-29 12:30:00"), "ledger"), (b.tasks["P7.10"].end.at, b.tasks["P7.10"].end.prov))
    rc, out, _ = run(["-C", str(irepo), "import", "--ack", "1"], iclock, ienv)
    b = bd.derive(bd.fold(bd.read_log(istore), "isoline"), NOW)
    ok("import --ack dismisses a gap", (0, True), (rc, b.gaps["1"].acked))
    rc, out, _ = run(["-C", str(irepo), "check", "--json"], iclock, ienv)
    ok("an import records the ledgers it read: no drift after it", False, "S2" in {s["code"] for s in json.loads(out)["signals"]})

    # sync and import read a ledger through one interpreter: the same lines, the same task events
    lane_ledger = tmp / "lane" / ".superpowers" / "sdd" / "p5" / "progress.md"
    lane_ledger.parent.mkdir(parents=True)
    lane_ledger.write_text("\n".join([
        "# SDD ledger — plan: ~/plans/2026-11-26-isoline-p05-x.md",
        "2026-11-27 04:10:12 Task 2a: dispatched",
        "2026-11-27 05:04:23 Task 2a: complete (review clean)",
        "2026-11-27 11:24:20 Task 2b: dispatched",
        "2026-11-27 12:03:19 Task 2b: implementer DONE a1d8310",
        "2026-11-27 12:09:16 Task 2b: complete (review clean after 1 fix round)",
        "2026-11-27 13:00:00 Task 9: complete",
        "2026-12-01 00:37:28 Whole-branch final review dispatched early",
    ]) + "\n", encoding="utf-8")
    shared = board_of([("phase.add", "P5", {"name": "Compiler"}, "2026-11-27 00:00:00"),
                       ("plan.import", "P5", {"path": "p5.md", "tasks": [["1", "a"], ["2", "b"], ["3", "c"]]},
                        "2026-11-27 00:00:00")])
    numbered = list(enumerate(lane_ledger.read_text(encoding="utf-8").splitlines(), 1))
    synced, unread = bd.ledger_events(shared, shared.phases["P5"], lane_ledger, numbered[1:], NOW, NOW,
                                      "sync:ledger", "p5.md")
    imp = importer.Importer(bd.Context(tmp, tmp, NOW, None, False, None, "migrate", {}, print, print),
                            log_of([("phase.add", "P5", {"name": "Compiler"}, "2026-11-27 00:00:00"),
                                    ("plan.import", "P5", {"path": "p5.md", "tasks": [["1", "a"], ["2", "b"], ["3", "c"]]},
                                     "2026-11-27 00:00:00")]), None)
    imp.import_ledger("P5", lane_ledger)

    def task_events(events: list[dict]) -> list[tuple]:
        return sorted((e["type"], e["ref"], e["at"], e["src"]) for e in events if e["type"].startswith("task.")
                      and not e["src"].endswith(":start"))
    ok("sync and import read the same ledger lines alike", task_events(imp.events), task_events(synced))
    ok("... a part maps to its plan task, the last part ends it, the final review runs the last task",
       [("task.done", "P5.2", "2026-11-27 12:09:16"), ("task.report", "P5.2", "2026-11-27 12:03:19"),
        ("task.start", "P5.2", "2026-11-27 04:10:12"), ("task.start", "P5.2", "2026-11-27 11:24:20"),
        ("task.start", "P5.3", "2026-12-01 00:37:28")],
       [e[:3] for e in task_events(synced)])
    ok("... and both name the task the plan lacks", (True, True),
       (any("Task 9 is not in P5's plan" in u for u in unread), any("no task 9" in text for _, text in imp.gaps)))
    fresh = board_of([("phase.add", "P5", {"name": "Compiler"}, "2026-11-27 00:00:00"),
                      ("plan.import", "P5", {"path": "p5.md", "tasks": [["1", "a"], ["2", "b"], ["3", "c"]]},
                       "2026-11-27 00:00:00")])
    tail, _ = bd.ledger_events(fresh, fresh.phases["P5"], lane_ledger, numbered[1:], NOW, NOW, "sync:ledger", "p5.md", 3)
    ok("sync of a tail reads the whole ledger: 2a's complete (line 3) is no end of Task 2",
       [("task.start", "P5.2"), ("task.report", "P5.2"), ("task.done", "P5.2"), ("task.start", "P5.3")],
       [(e["type"], e["ref"]) for e in tail if not e["src"].endswith(":start")])

    partial_ledger = lane_ledger.with_name("partial.md")
    partial_ledger.write_text("# SDD ledger — plan: p5.md\n2026-11-27 04:10:12 Task 1: dispatched\n2026-11-27 05:00:00 Task 1: complete", encoding="utf-8")
    imp = importer.Importer(bd.Context(tmp, tmp, NOW, None, False, None, "migrate", {}, print, print),
                            log_of([("phase.add", "P5", {"name": "Compiler"}, "2026-11-27 00:00:00"),
                                    ("plan.import", "P5", {"path": "p5.md", "tasks": [["1", "a"], ["2", "b"]]},
                                     "2026-11-27 00:00:00")]), None)
    imp.import_ledger("P5", partial_ledger)
    ok("import ignores a partial last ledger line (still being written)", ([("task.start", "P5.1")], []),
       ([(e["type"], e["ref"]) for e in imp.events if e["type"].startswith("task.")], imp.gaps))

    # A gh query the dry pass before the lock did not make is unknown, not a failure: no gap, a note.
    started_p5 = log_of([("phase.add", "P5", {"name": "Compiler"}, "2026-11-27 00:00:00"),
                         ("plan.import", "P5", {"path": "p5.md", "tasks": [["1", "a"], ["2", "b"], ["3", "c"]]}, "2026-11-27 00:00:00"),
                         ("task.start", "P5.1", {}, "2026-11-27 01:00:00")])
    merged_pr = {"number": 5, "title": "P5: compiler", "headRefName": "p5", "createdAt": "2026-11-27T00:00:00Z",
                 "mergedAt": "2026-11-28T00:00:00Z", "mergeCommit": {"oid": "abcdef1234567"}, "state": "MERGED"}
    for label, answer in (("pr list", lambda argv: importer.NOT_ASKED),
                          ("pr view", lambda argv: [merged_pr] if argv[:2] == ["pr", "list"] else importer.NOT_ASKED)):
        imp = importer.Importer(bd.Context(tmp, tmp, NOW, None, False, None, "migrate", {}, print, print), started_p5,
                                types.SimpleNamespace(gh="contour-terminal/isoline"), answer)
        imp.import_gh()
        ok(f"import: a {label} the first pass did not make is no gap, but a note", ([], True),
           (imp.gaps, any("next import" in n for n in imp.notes)))

    # The phase's own landing PR lands it when it merged, even with tasks (a release, the vendoring) closed
    # after the merge on a release branch; the STATUS.md row's undated "landed" is no second landing.
    status_p13 = tmp / "STATUS-p13.md"
    status_p13.write_text("**Last updated:** 2026-12-01 17:00:00\n\n| Phase | Tasks done | State | Where it is |\n"
                          "|---|---|---|---|\n| P13 core-cpp prerequisites | 23/23 | landed | PR #105 merged at `4c3da5a`; "
                          "v0.24.0 released |\n", encoding="utf-8")
    p13_rows = [("phase.add", "P13", {"name": "core-cpp prerequisites", "repo": "core-cpp"}, "2026-11-26 07:00:00"),
                ("plan.import", "P13", {"path": "p13.md", "tasks": [[str(n), f"t{n}"] for n in range(23)]}, "2026-11-26 07:00:00")]
    p13_rows += [("task.done", f"P13.{n}", {"start_too": True}, f"2026-11-27 {10 + n // 2:02d}:{n % 2 * 30:02d}:00") for n in range(20)]
    p13_rows += [("task.done", f"P13.{n}", {"start_too": True}, f"2026-11-28 0{n - 19}:00:00") for n in range(20, 23)]
    pr105 = {"number": 105, "title": "core-cpp prerequisites: fs, resolver, HTTP/1.1, TLS trust stores", "headRefName": "p13",
             "createdAt": "2026-11-26T08:00:00Z", "mergedAt": "2026-11-27T22:33:00Z", "mergeCommit": {"oid": "4c3da5a0000"},
             "state": "MERGED"}
    imp = importer.Importer(bd.Context(tmp, tmp, NOW, None, False, None, "migrate", {}, print, print), log_of(p13_rows),
                            types.SimpleNamespace(gh="contour-terminal/core-cpp", status=str(status_p13)),
                            lambda argv: [pr105] if argv[:2] == ["pr", "list"] else
                            {"body": "Lands Tasks 10, 11, 14, 15, 16, 18, 18a and 19.", "commits": []})
    imp.import_status()
    imp.import_gh()
    imp.status_landings()
    ok("P13: its own landing PR (core-cpp#105) lands it at its mergedAt, once, and no STATUS.md '≈ today' landing",
       [("2026-11-27 23:33:00", "gh", "core-cpp#105")],
       [(e["at"], e.get("prov"), e["data"].get("pr")) for e in imp.events if e["type"] == "phase.land"])
    imp = importer.Importer(bd.Context(tmp, tmp, NOW, None, False, None, "migrate", {}, print, print),
                            log_of(p13_rows + [("phase.set", "P13", {"pr": "core-cpp#90"}, "2026-11-26 08:00:00")]),
                            types.SimpleNamespace(gh="contour-terminal/core-cpp", status=str(status_p13)),
                            lambda argv: [pr105] if argv[:2] == ["pr", "list"] else {"body": "", "commits": []})
    imp.import_status()
    imp.import_gh()
    imp.status_landings()
    ok("... also when phase.pr holds an earlier PR from another branch", [("2026-11-27 23:33:00", "gh", "core-cpp#105")],
       [(e["at"], e.get("prov"), e["data"].get("pr")) for e in imp.events if e["type"] == "phase.land"])

    # lanes.toml
    lanes = importer.parse_toml('[P13]\nrepo = "core-cpp"  # gh key\nbranch = "feature/x"\nledgers = ["a", "b"]\n[P5]\nlanding_pr = "isoline#32"\n')
    ok("lanes.toml subset", {"P13": {"repo": "core-cpp", "branch": "feature/x", "ledgers": ["a", "b"]}, "P5": {"landing_pr": "isoline#32"}}, lanes)

    # =============================================================================================
    # The page, rendered from the migrated fixture
    # =============================================================================================

    html_text = page.render(bd.fold(bd.read_log(istore), "isoline"), NOW)
    size = len(html_text.encode())
    ok(f"page size {size // 1024} KB is within the {PAGE_BUDGET // 1024} KB budget", True, size <= PAGE_BUDGET)
    parser = check_page(html_text, "fixture page", bd.read_log(istore).hash, ("p7", "p7-t6", "p19", "p1", "decisions", "followups", "gaps"))
    has("P19's row says what unblocked it", "T12 unblocked by P11 merge · 10:49", html_text)
    has("P7.19's row says its clock stopped", "(clock stopped)", html_text)
    p5b_html = phase_html(html_text, "P5b")
    ok("a blocked phase lists its tasks, no count line", (False, True),
       ("to go · next: " in p5b_html, len(re.findall(r'<li id="p5b-t', p5b_html)) > 0))
    ok("P1 landed: its row holds totals and its 11 tasks, folded", (True, True, 11),
       ("Tasks</dt><dd>11/11" in phase_html(html_text, "P1"), '<details class="closed">' in phase_html(html_text, "P1"),
        len(re.findall(r'<li id="p1-t', phase_html(html_text, "P1")))))
    golden = ACCEPTANCE / "rows.golden"
    rows_text = "\n".join(parser.rows) + "\n"
    if os.environ.get("STATUS_BOARD_UPDATE_GOLDEN"):
        golden.write_text(rows_text, encoding="utf-8")
    ok("the collapsed rows match the golden snapshot", golden.read_text(encoding="utf-8") if golden.exists() else None, rows_text)
    (tmp / "page.html").write_text(html_text, encoding="utf-8")
    if os.environ.get("STATUS_BOARD_KEEP_PAGE"):
        shutil.copy(tmp / "page.html", os.environ["STATUS_BOARD_KEEP_PAGE"])

    # =============================================================================================
    # Review round 1 (PR #25): each case below failed before its fix
    # =============================================================================================

    # A ledger line appended while the import runs is synced after it: the import records what it read.
    real_read_ledger = bd.read_ledger
    p7_first = p7_ledger.read_text(encoding="utf-8").splitlines()[0].strip()
    appended: list[bool] = []

    def import_holds_lock() -> bool:
        if os.name != "posix":
            return True
        import fcntl  # noqa: PLC0415
        fd = os.open(istore / "events.lock", os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except OSError:
            return True
        finally:
            os.close(fd)

    def read_then_append(order, lines):
        if not appended and lines and lines[0][1].strip() == p7_first and import_holds_lock():
            appended.append(True)
            with p7_ledger.open("a", encoding="utf-8") as f:
                f.write("2026-12-01 16:30:00 Mid-import probe: dispatched (appended during the import)\n")
        return real_read_ledger(order, lines)

    bd.read_ledger = read_then_append
    try:
        run(import_argv, iclock, ienv)
    finally:
        bd.read_ledger = real_read_ledger
    rc, out, _ = run(["-C", str(irepo), "sync", "--ledgers"], iclock, ienv)
    ok("a ledger line appended during an import is synced after it", (True, True), (bool(appended), "task.start P7.step-mid-import-probe" in out))

    rclock = Clock(t("2026-12-01 09:00:00"))
    rstate = tmp / "rstate"
    renv = {**env, "STATUS_BOARD_STATE": str(rstate)}

    def fresh(name: str) -> Path:
        d = tmp / "review" / name
        run(["--board", str(d), "init", name, "--title", name], rclock, renv)
        run(["--board", str(d), "phase", "add", "P1", "One"], rclock, renv)
        return d

    def rhook(mode: str, payload: dict) -> str:
        _, out, _ = run(["check", "--hook", mode], rclock, renv, json.dumps(payload))
        return out.strip()

    def attached() -> dict:
        return bd.read_json(rstate / "sessions.json", {})

    # 1. Only a command that runs board.py itself attaches; only the page's owner is blocked at Stop.
    r1 = fresh("r1")
    board_py = HERE / "board.py"
    for n, command in enumerate((f"grep -n board.py {r1}", f"cat {board_py}", "git log --oneline -- board.py",
                                 f"echo 'python3 board.py --board {r1} note P1 x'", f"vim {board_py}")):
        rhook("post-bash", {"session_id": f"mention-{n}", "cwd": R, "tool_input": {"command": command}})
    ok("post-bash: a command that only mentions board.py attaches nothing", [], sorted(attached()))
    rhook("post-bash", {"session_id": "ctl", "cwd": "/", "tool_input": {
        "command": f"unset A B; STATUS_BOARD={r1} python3 {board_py} render --out {tmp / 'review' / 'r1.html'}"}})
    rhook("post-bash", {"session_id": "rev", "cwd": "/", "tool_input": {"command": f"cd /tmp && {board_py} --board {r1} status"}})
    ok("post-bash: python3 board.py … and board.py … attach", ["ctl", "rev"], sorted(attached()))
    # SKILL.md's documented form, copied literally: B=… once, then $B for every command.
    skill_b = 'B="python3 ${CLAUDE_PLUGIN_ROOT}/skills/status-board/board.py"   # every command below is $B …'
    has("SKILL.md still documents the $B form this case copies", skill_b, (HERE / "SKILL.md").read_text(encoding="utf-8"))
    for session, command in (
            ("doc-b", f"{skill_b}\n$B --board {r1} status"),
            ("doc-braced", f"{skill_b}\n${{B}} --board {r1} note P1 x"),
            ("doc-export", f"export B=\"python3 {board_py}\"; $B --board {r1} status"),
            ("continued", f"python3 {board_py} \\\n    --board {r1} \\\n    status"),
            ("prefixed", f"env STATUS_BOARD={r1} time python3 -u {board_py} status"),
            ("niced", f"nice -n 19 env -u X STATUS_BOARD={r1} python3 -I -X dev {board_py} status")):
        rhook("post-bash", {"session_id": session, "cwd": "/", "tool_input": {"command": command}})
        ok(f"post-bash attaches the documented and prefixed forms: {session}", str(r1), attached().get(session, {}).get("board_dir"))
    rhook("post-bash", {"session_id": "exported", "cwd": "/", "tool_input": {
        "command": f"{skill_b}\nexport STATUS_BOARD_BY=lane STATUS_BOARD={r1}; $B note P1 x"}})
    ok("export A=… B=…; $B … carries both variables (the board, and the lane)", (str(r1), "lane"),
       (attached().get("exported", {}).get("board_dir"), attached().get("exported", {}).get("by")))
    for session, command in (
            ("heredoc", f"{skill_b}\ncat > /tmp/n.txt <<'EOF'\nit's a heredoc\nEOF\n$B --board {r1} status"),
            ("unclosed", f"{skill_b}\necho it's\n$B --board {r1} status"),
            ("timeout", f"{skill_b}\ntimeout -k 5 600 $B --board {r1} status"),
            ("if", f"{skill_b}\nif $B --board {r1} check; then echo ok; fi"),
            ("do", f"{skill_b}\nfor n in 1 2; do $B --board {r1} note P1 $n; done"),
            ("herestring", f"{skill_b}\nread x <<< hi\n$B --board {r1} status"),
            ("arithmetic", f"{skill_b}\necho $((1<<4))\n$B --board {r1} status")):
        rhook("post-bash", {"session_id": session, "cwd": "/", "tool_input": {"command": command}})
        ok(f"post-bash attaches through a statement that does not lex, and after timeout/if/do: {session}",
           str(r1), attached().get(session, {}).get("board_dir"))
    for session, command in (("unset-b", f"$B --board {r1} status # board.py"),
                             ("module", f"python3 -m board.py --board {r1} status"),
                             ("comment", f"ls  # python3 {board_py} --board {r1} status")):
        rhook("post-bash", {"session_id": session, "cwd": "/", "tool_input": {"command": command}})
        ok(f"post-bash: no board.py program, no attach: {session}", False, session in attached())
    run(["--board", str(r1), "render", "--out", str(tmp / "review" / "r1.html")], rclock, renv)
    rhook("post-artifact", {"session_id": "ctl", "cwd": "/", "tool_input": {"file_path": str(tmp / "review" / "r1.html")}})
    rhook("post-bash", {"session_id": "rev", "cwd": "/", "tool_input": {"command": f"{board_py} --board {r1} render"}})
    rclock.tick()
    run(["--board", str(r1), "note", "P1", "unpublished"], rclock, renv)
    rhook("post-bash", {"session_id": "lane1", "cwd": "/", "tool_input": {
        "command": f"STATUS_BOARD_BY=lane python3 {board_py} --board {r1} note P1 from a lane"}})
    owner_stop = rhook("stop", {"session_id": "ctl", "cwd": "/"})
    other_stop = rhook("stop", {"session_id": "rev", "cwd": "/"})
    lane_stop = rhook("stop", {"session_id": "lane1", "cwd": "/"})
    ok("stop: the session that published the page is blocked while it is stale (a later render elsewhere owns nothing)", "block",
       json.loads(owner_stop).get("decision") if owner_stop else None)
    ok("stop: any other attached session, a lane's too, hears nothing", ("", ""), (other_stop, lane_stop))
    ok("prompt: only the owner is nagged", (True, ""),
       (bool(rhook("prompt", {"session_id": "ctl"})), rhook("prompt", {"session_id": "rev"})))

    # A page with no owner (a controller restarted under a new session id) reminds the most recently
    # attached non-lane session, warning, never blocking, until it publishes; lanes and older ones hear nothing.
    rn = fresh("rn")
    page_n = tmp / "review" / "rn.html"
    run(["--board", str(rn), "render", "--out", str(page_n)], rclock, renv)
    for session, prefix in (("old-ctl", ""), ("new-ctl", ""), ("lane-n", "STATUS_BOARD_BY=lane ")):
        rclock.tick()
        rhook("post-bash", {"session_id": session, "cwd": "/", "tool_input": {
            "command": f"{prefix}python3 {board_py} --board {rn} note P1 from {session}"}})
    rclock.tick()
    run(["--board", str(rn), "note", "P1", "unpublished"], rclock, renv)
    stops = {k: rhook("stop", {"session_id": k, "cwd": "/"}) for k in ("old-ctl", "new-ctl", "lane-n")}
    ok("no owner: the latest non-lane session is warned at Stop, not blocked; lanes and older sessions hear nothing",
       ("", True, False, ""), (stops["old-ctl"], "systemMessage" in json.loads(stops["new-ctl"] or "{}"),
                               "decision" in json.loads(stops["new-ctl"] or "{}"), stops["lane-n"]))
    ok("no owner: ... and gets the prompt line", (True, ""),
       (bool(rhook("prompt", {"session_id": "new-ctl"})), rhook("prompt", {"session_id": "lane-n"})))
    rhook("post-artifact", {"session_id": "new-ctl", "cwd": "/", "tool_input": {"file_path": str(page_n)}})
    rclock.tick()
    run(["--board", str(rn), "note", "P1", "after its publish"], rclock, renv)
    ok("no owner: once it publishes it owns the page, and a stale page blocks it", "block",
       json.loads(rhook("stop", {"session_id": "new-ctl", "cwd": "/"}) or "{}").get("decision"))

    # 3. Crash-safe append: a torn last line is repaired under the lock, and short writes loop.
    r3 = fresh("r3")
    with (r3 / "events.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"seq": 3, "at": "2026-12-01 09:0')
    rclock.tick()
    torn = (r3 / "events.jsonl").read_bytes()
    oversized = bd.envelope("note", "P1", {"text": "x" * bd.LINE_LIMIT}, rclock.now)
    with bd.locked(r3):
        try:
            bd.append(r3, bd.read_log(r3), [oversized])
            refused = False
        except bd.Refused:
            refused = True
    ok("an oversized append is refused before the torn tail is cut: the store is untouched", (True, torn),
       (refused, (r3 / "events.jsonl").read_bytes()))
    rc, _, err = run(["--board", str(r3), "note", "P1", "after a crash"], rclock, renv)
    log = bd.read_log(r3)
    ok("a torn last line is cut before the next append", (0, [], [1, 2, 3, 4]), (rc, log.problems, [e["seq"] for e in log.events]))
    ok("... and the bytes it lost are recorded as a gap", True,
       any(e["type"] == "import.unresolved" and "torn" in e["data"]["text"] and "2026-12-01 09:0" in e["data"]["text"] for e in log.events))
    real_write = bd.os.write
    bd.os.write = lambda fd, data: real_write(fd, bytes(data[:7]))
    try:
        rclock.tick()
        rc, _, err = run(["--board", str(r3), "note", "P1", "written seven bytes at a time"], rclock, renv)
    finally:
        bd.os.write = real_write
    ok("a short os.write is looped until the line is whole", (0, 5, []), (rc, bd.read_log(r3).seq, bd.read_log(r3).problems))

    # 5. Publishing: PreToolUse snapshots the page; PostToolUse commits that snapshot, not the file now.
    r5 = fresh("r5")
    page5 = tmp / "review" / "r5.html"
    run(["--board", str(r5), "render", "--out", str(page5)], rclock, renv)
    rhook("post-bash", {"session_id": "ctl5", "cwd": "/", "tool_input": {"command": f"python3 {board_py} --board {r5} render"}})
    published_hash = bd.page_meta(page5)["hash"]
    rhook("pre-artifact", {"session_id": "ctl5", "tool_use_id": "tu-5", "tool_input": {"file_path": str(page5)}})
    rclock.tick()
    run(["--board", str(r5), "note", "P1", "written while the Artifact call ran"], rclock, renv)
    ok("the page moved on while the call ran", True, bd.page_meta(page5)["hash"] != published_hash)
    rhook("post-artifact", {"session_id": "ctl5", "tool_use_id": "tu-5", "tool_input": {
        "file_path": str(page5), "url": "https://claude.ai/artifact/Snap5"}})
    ok("post-artifact records the hash the pre-hook saw", published_hash, bd.read_json(r5 / "publish.json", {}).get("published_hash"))
    rc, out, _ = run(["--board", str(r5), "check", "--json"], rclock, renv)
    ok("... so the newer event still reads as unpublished", True, "S1" in {s["code"] for s in json.loads(out)["signals"]})

    # 6. Ruling 2 covers every writing command.
    r6 = fresh("r6")
    lane_env = {**renv, "STATUS_BOARD_BY": "lane"}
    for name, argv in (("undo", ["undo", "2", "x"]), ("published --unavailable", ["published", "--unavailable"]),
                       ("sync", ["sync", "--ledgers"]), ("render --out", ["render", "--out", str(tmp / "review" / "lane.html")])):
        rc, _, err = run(["--board", str(r6)] + argv, rclock, lane_env)
        ok(f"a lane session may not {name}", (1, True), (rc, "may only note and block" in err))
    ok("... and nothing was written", (2, False), (bd.read_log(r6).seq, (r6 / "publish.json").exists()))

    # 8. The lock: gh is asked outside it; hooks never wait for it.
    if os.name == "posix":
        r8 = fresh("r8")
        run(["--board", str(r8), "phase", "set", "P1", "--pr", "isoline#40"], rclock, renv)
        run(["--board", str(r8), "set", "--repos", "isoline=contour-terminal/isoline"], rclock, renv)
        (fake / "gh").write_text("#!/bin/sh\n[ -n \"$LOCKFILE\" ] && \"$PROBE_PYTHON\" \"$PROBE\" \"$LOCKFILE\" >> \"$PROBE_LOG\"\n"
                                 "cat \"$GH_FIXTURE\"\n", encoding="utf-8")
        os.environ.update(LOCKFILE=str(r8 / "events.lock"), PROBE_LOG=str(tmp / "probe-sync.log"), GH_FIXTURE=str(tmp / "pr.json"))
        rc, out, _ = run(["--board", str(r8), "sync", "--gh"], rclock, renv)
        os.environ.pop("LOCKFILE", None)
        probes = (tmp / "probe-sync.log").read_text(encoding="utf-8").split() if (tmp / "probe-sync.log").exists() else []
        ok("sync asks gh outside the board lock, then lands under it", ({"free"}, True), (set(probes), "phase.land P1" in out))
        import fcntl  # noqa: PLC0415
        run(["--board", str(r8), "render", "--out", str(tmp / "review" / "r8.html")], rclock, renv)
        rhook("post-bash", {"session_id": "ctl8", "cwd": "/", "tool_input": {"command": f"python3 {board_py} --board {r8} render"}})
        before = (r8 / "publish.json").read_text(encoding="utf-8")
        held = os.open(r8 / "events.lock", os.O_RDWR)
        fcntl.flock(held, fcntl.LOCK_EX)
        payload = json.dumps({"session_id": "ctl8", "tool_use_id": "tu-8", "tool_input": {
            "file_path": str(tmp / "review" / "r8.html"), "url": "https://claude.ai/artifact/Busy8"}})
        outs = []
        try:
            for _ in range(2):
                try:
                    proc = subprocess.run([sys.executable, str(board_py), "check", "--hook", "post-artifact"], input=payload,
                                          capture_output=True, text=True, timeout=10, env={**os.environ, **renv})
                    outs.append((proc.returncode, proc.stdout.strip()))
                except subprocess.TimeoutExpired:
                    outs.append(("timeout", ""))
        finally:
            fcntl.flock(held, fcntl.LOCK_UN)
            os.close(held)
        ok("a hook never waits for the lock: it skips the write", ([0, 0], before),
           ([rc for rc, _ in outs], (r8 / "publish.json").read_text(encoding="utf-8")))
        ok("... and warns once", (True, ""), ("busy" in outs[0][1], outs[1][1]))
    else:
        skipped.append("lock-scope cases (no fcntl)")

    # 10. sessions.json read-modify-write is locked: 8 writers × 40 sessions, none lost.
    sstate = tmp / "sstate"
    attacher = ("import sys, datetime; sys.path.insert(0, %r); import board as bd\nfrom pathlib import Path\n"
                "env = {'STATUS_BOARD_STATE': sys.argv[1]}\nnow = datetime.datetime(2026, 12, 1, 9)\n"
                "for i in range(40):\n    bd.attach_session(env, sys.argv[2] + str(i), Path(sys.argv[1]), now)\n") % str(HERE)
    procs = [subprocess.Popen([sys.executable, "-c", attacher, str(sstate), f"w{n}-"]) for n in range(8)]
    ok("sessions.json: concurrent attaches all exit 0", [0] * 8, [p.wait() for p in procs])
    ok("sessions.json: no attach is lost", 320, len(bd.read_json(sstate / "sessions.json", {})))

    # 12. The fold cache: state.json, keyed by the log's length and hash, never authoritative.
    r12 = fresh("r12")
    for n in range(3):
        rclock.tick()
        run(["--board", str(r12), "note", "P1", f"note {n}"], rclock, renv)
    run(["--board", str(r12), "status"], rclock, renv)
    cache = bd.read_json(r12 / "state.json", {})
    log = bd.read_log(r12)
    ok("a read writes state.json keyed by the log's length and hash", (log.length if hasattr(log, "length") else None, log.hash),
       (cache.get("length"), cache.get("hash")))
    full = page.render(bd.fold(bd.read_log(r12), "r12"), rclock.now)
    ok("a fold from the cache renders the same page", full, page.render(bd.load(r12) if hasattr(bd, "load") else None, rclock.now)
       if hasattr(bd, "load") else None)
    (r12 / "state.json").write_text(json.dumps({**cache, "board": {"garbage": True}}), encoding="utf-8")
    ok("a corrupt cache with the right key is rebuilt, never trusted", full,
       page.render(bd.load(r12), rclock.now) if hasattr(bd, "load") else None)
    bd.load(r12)
    real_code_version = bd.code_version
    bd.code_version = lambda: "other-code"
    try:
        ok("a cache written by other code is not read, even at the same schema", (True, None),
           (bd.read_json(r12 / "state.json", {}).get("code") == real_code_version(),
            bd.read_cache(r12, bd.read_log(r12), "r12")))
    finally:
        bd.code_version = real_code_version
    rclock.tick()
    run(["--board", str(r12), "note", "P1", "one more"], rclock, renv)
    ok("an append retires the cache it outdated", False, bd.read_json(r12 / "state.json", {}).get("hash") == cache.get("hash"))

    # Offline mode: `render --local` writes a Markdown status list to a local file; writing it is the publish,
    # so no artifact is ever asked for. The artifact stays the default: a plain render switches back.
    rl = fresh("rl")
    md = tmp / "review" / "rl.md"
    for argv in (["phase", "add", "P2", "Two"], ["land", "P2"], ["start", "P1.a", "--extra", "Alpha"],
                 ["done", "P1.a"], ["start", "P1.b", "--extra", "Beta"],
                 ["block", "P1", "--on", "owner:badge registration", "needs the badge"],
                 ["followup", "add", "pool over arena", "--phase", "P1"], ["decide", "go easy on RAM"],
                 ["followup", "add", "old idea"], ["followup", "close", "F2"],
                 ["phase", "add", "P3", "Three"], ["start", "P3.a", "--title", "Gamma"], ["park", "P3", "--why", "night rule"],
                 ["phase", "add", "P4", "Four"], ["start", "P4.a", "--title", "Delta"],
                 ["block", "P4.a", "waits on vendor", "--on", "ext:vendor"],
                 ["start", "P4.b", "--title", "Epsilon"], ["drop", "P4.b", "not needed"],
                 ["phase", "add", "P5", "Five"], ["start", "P5.a", "--title", "Eta"], ["done", "P5.a"],
                 ["phase", "add", "P6", "Six"]):
        rclock.tick()
        rc, _, err = run(["--board", str(rl), *argv], rclock, renv)
        ok(f"local board: {' '.join(argv[:2])}", (0, ""), (rc, err))
    rclock.tick()
    rc, out, err = run(["--board", str(rl), "render", "--out", str(md), "--local"], rclock, renv)
    ok("render --local: exit 0, one 'local:' line naming the file", (0, f"local: {md.resolve()}", ""),
       (rc, out.strip().rsplit(" (seq", 1)[0], err))
    text = md.read_text(encoding="utf-8") if md.is_file() else ""
    # every state is one leading emoji instead of a checkbox, so "in progress" shows at a glance
    for needle in ("# rl\n", "\n✅ done · 🔄 running · ⛔ blocked · 🟢 ready · ⏸️ parked · ⬜ not started · 🗑️ dropped\n",
                   "- ✅ P2 Two — landed", "- 🔄 P1 One\n", "  - ✅ P1.a Alpha\n", "  - 🔄 P1.b Beta\n",
                   "- ⏸️ P3 Three — 0/1\n", "  - ⏸️ P3.a Gamma\n", "- ⛔ P4 Four", "  - ⛔ P4.a Delta — waits on vendor\n",
                   "  - 🗑️ ~~P4.b Epsilon~~\n", "- 🟢 P5 Five — 1/1\n", "- ⬜ P6 Six\n",
                   "## Waiting on you", "- 👉 B1 badge registration (P1)", "## Follow-ups",
                   "- ⬜ F1 pool over arena (P1)", "- ✅ F2 old idea", "go easy on RAM"):
        has(f"local page has {needle!r}", needle, text)
    ok("the legend sits right under the summary line", True,
       text.split("\n")[4].startswith("✅ done ·") and "phases landed" in text.split("\n")[2])
    ok("the local page has no checkboxes left", (False, False), ("[ ]" in text, "[x]" in text))
    ok("the local page is plain Markdown, no HTML", False, "<html" in text or "<div" in text)
    rc, out, _ = run(["--board", str(rl), "check"], rclock, renv)
    ok("check: a local page is never stale", (0, ""), (rc, out))
    rclock.tick()
    rc, out, _ = run(["--board", str(rl), "done", "P1.b"], rclock, renv)
    ok("an event rewrites the local page and asks for no artifact", (0, False, True),
       (rc, "publish:" in out, "  - ✅ P1.b Beta\n" in md.read_text(encoding="utf-8")))
    ok("…and its 'local:' line", True, f"local: {md.resolve()}" in out)
    rc, out, _ = run(["--board", str(rl), "check"], rclock, renv)
    ok("check stays quiet after the event", (0, ""), (rc, out))
    rc, out, _ = run(["--board", str(rl), "status", "--markdown"], rclock, renv)
    ok("status --markdown prints the local page", (0, md.read_text(encoding="utf-8")), (rc, out))
    rhook("post-bash", {"session_id": "local-ctl", "cwd": "/", "tool_input": {
        "command": f"python3 {board_py} --board {rl} note P1 x"}})
    ok("stop: a local board never blocks its session", "", rhook("stop", {"session_id": "local-ctl", "cwd": "/"}))
    rclock.tick()
    rc, out, _ = run(["--board", str(rl), "render", "--out", str(tmp / "review" / "rl.html")], rclock, renv)
    ok("a plain render switches back to the artifact (the default)", (0, True), (rc, out.startswith("publish:")))
    ok("…and writes HTML again", True, "<html" in (tmp / "review" / "rl.html").read_text(encoding="utf-8").lower())

    # A board never rendered with --local stays an artifact board: status --markdown still works for the chat.
    rc, out, _ = run(["--board", str(r1), "status", "--markdown"], rclock, renv)
    ok("status --markdown works on an artifact board too", (0, True), (rc, out.startswith("# r1\n")))

    # =============================================================================================
    # Reliability: tick, the publish-lag hook, unblock by ref, release conditions, tracked
    # follow-ups, park, and overlong steps
    # =============================================================================================

    kclock = Clock(t("2026-12-02 09:00:00"))
    kstate = tmp / "kstate"
    kenv = {**env, "STATUS_BOARD_STATE": str(kstate)}
    items = tmp / "gh-items"
    items.mkdir()
    kbin = tmp / "kbin"
    kbin.mkdir()
    # gh api repos/O/R/issues/N → $GH_ITEMS/repos_O_R_issues_N.json, or exit 1 (offline, unknown); every call logged
    (kbin / "gh").write_text('#!/bin/sh\necho "$2" >> "$GH_ITEMS/calls"\nf="$GH_ITEMS/$(echo "$2" | tr / _).json"\n'
                             '[ -f "$f" ] && cat "$f" || exit 1\n', encoding="utf-8")
    (kbin / "gh").chmod(0o755)
    saved_path = os.environ["PATH"]
    os.environ["PATH"] = f"{kbin}{os.pathsep}{saved_path}"
    os.environ["GH_ITEMS"] = str(items)

    def gh_item(slug: str, number: int, body: dict) -> None:
        (items / f"repos_{slug.replace('/', '_')}_issues_{number}.json").write_text(json.dumps(body), encoding="utf-8")

    def gh_calls() -> list[str]:
        calls = items / "calls"
        return calls.read_text(encoding="utf-8").split() if calls.exists() else []

    def k(board: Path, *argv: str) -> tuple[int, str, str]:
        kclock.tick()
        return run(["--board", str(board), *argv], kclock, kenv)

    kplan = tmp / "k-plan.md"
    kplan.write_text("# K\n### Task 1: One\n### Task 2: Two\n### Task 3: Three\n", encoding="utf-8")

    def kboard(name: str) -> tuple[Path, Path]:
        d = tmp / "reliability" / name
        k(d, "init", name, "--title", name)
        k(d, "phase", "add", "P1", "One", "--plan", str(kplan))
        k(d, "import-plan", "P1")
        k(d, "phase", "add", "P2", "Two")
        page_file = tmp / "reliability" / f"{name}.html"
        k(d, "render", "--out", str(page_file))
        k(d, "published", "--url", f"https://claude.ai/artifact/{name}")
        return d, page_file

    # 1. tick: silent when current; one line and exit 2 when a publish is due; exit 1 for a warning alone.
    k1, k1_page = kboard("k1")
    ok("tick: silent and 0 on a current, published board", (0, "", ""), k(k1, "tick"))
    k(k1, "start", "P1.1")
    rc, out, _ = k(k1, "tick")
    ok("tick: a publish due exits 2 on one line", (2, 1), (rc, len(out.splitlines())))
    has("tick: the line names the publish", f"publish: {k1_page} → https://claude.ai/artifact/k1", out)
    k(k1, "published")
    ok("tick: silent again once published", (0, ""), k(k1, "tick")[:2])
    ledger = tmp / "reliability" / "k1-progress.md"
    ledger.write_text("Task 1: complete\n", encoding="utf-8")
    k(k1, "phase", "set", "P1", "--ledger", str(ledger))
    k(k1, "published")
    rc, out, _ = k(k1, "tick")
    ok("tick: syncs the ledger (P1.1 done) and asks for the publish", (2, "done"),
       (rc, bd.load(k1).tasks["P1.1"].end and "done"))
    has("tick: names what it logged", "1 new: task.done P1.1", out)
    k(k1, "published")
    k(k1, "block", "P1.2", "waits", "--on", "ext:a vendor fix")
    k(k1, "published")
    kclock.tick(13 * 60)
    rc, out, _ = k(k1, "tick")
    ok("tick: a warning alone exits 1, no publish named", (1, False), (rc, "publish:" in out))
    has("tick: a block open past 12 h (S9)", "B1 on P1.2 open 13 h", out)

    # 2. The publish-lag hook: one line only when unpublished events are >30 min newer than the page.
    def lag_hook(board: Path, command: str | None = None, hook_env: dict | None = None) -> str:
        payload = {"session_id": "k", "cwd": "/", "tool_input": {"command": command or f"python3 board.py --board {board} note P1 x"}}
        return run(["check", "--hook", "post-bash-publish"], kclock, hook_env or kenv, json.dumps(payload))[1].strip()

    k2, k2_page = kboard("k2")
    ok("lag hook: silent when the page is current", "", lag_hook(k2))
    k(k2, "note", "P1", "ten minutes on")
    ok("lag hook: silent while the lag is under 30 min", "", lag_hook(k2))
    kclock.tick(40)
    k(k2, "note", "P1", "forty minutes on")
    line = lag_hook(k2)
    ok("lag hook: one JSON line for Claude", 1, len(line.splitlines()))
    context = json.loads(line or "{}").get("hookSpecificOutput", {}).get("additionalContext", "")
    has("lag hook: names the lag, the path and the url",
        f"status board page is 42 min behind its events: publish {k2_page} → https://claude.ai/artifact/k2", context)
    ok("lag hook: a command without board.py is silent", "", lag_hook(k2, "ls -l"))
    k2_publish = bd.read_json(k2 / bd.PUBLISH, {})
    bd.write_json(k2 / bd.PUBLISH, {**k2_publish, "mode": bd.LOCAL_MODE})
    ok("lag hook: a local board is never reminded (writing its file is the publish)", "", lag_hook(k2))
    bd.write_json(k2 / bd.PUBLISH, k2_publish)
    ok("lag hook: a lane is never reminded", "", lag_hook(k2, f"STATUS_BOARD_BY=lane python3 board.py --board {k2} note P1 x"))
    ok("lag hook: silent while the Artifact tool is marked missing", "",
       (k(k2, "published", "--unavailable"), lag_hook(k2))[1])
    k(k2, "published")
    ok("lag hook: silent once published", "", lag_hook(k2))
    ok("lag hook: reads only the store's ends", ({"seq": 1}, None),
       ({"seq": (bd.event_line(k2, last=False) or {}).get("seq")}, bd.event_line(tmp / "nowhere", last=True)))

    # 3. unblock by ref closes that ref's open blocks and only those; an id on another ref is refused.
    k3, _ = kboard("k3")
    k(k3, "start", "P1.1")
    k(k3, "block", "P1.1", "first", "--on", "ext:x")
    k(k3, "block", "P1.1", "second", "--on", "owner:y")
    k(k3, "block", "P1.2", "third", "--on", "ext:z")
    k(k3, "block", "P1", "phase-wide", "--on", "ext:w")
    rc, out, _ = k(k3, "--quiet", "unblock", "P1.1", "--note", "vendor shipped")
    ok("unblock REF: closes both of its blocks, says so even with --quiet", (0, 2), (rc, out.count("closed B")))
    has("unblock REF: names id, ref and what", "closed B1 on P1.1: first (vendor shipped)", out)
    has("... and the second", "closed B2 on P1.1: second", out)
    b3 = bd.load(k3)
    ok("unblock REF: P1.2's and P1's blocks stay open", (None, None), (b3.blockers["B3"].manual, b3.blockers["B4"].manual))
    seq = bd.read_log(k3).seq
    rc, _, err = k(k3, "unblock", "B3", "--ref", "P1.1")
    ok("unblock ID --ref OTHER: refused, says where the block is", (1, True), (rc, "B3 is on P1.2, not P1.1: third" in err))
    rc, _, err = k(k3, "unblock", "P1.1")
    ok("unblock REF with nothing open: refused", (1, True), (rc, "no open block on P1.1" in err))
    rc, _, err = k(k3, "unblock", "B99")
    ok("unblock of an unknown id: refused", (1, True), (rc, "no blocker B99" in err))
    ok("refused unblocks wrote nothing", seq, bd.read_log(k3).seq)
    rc, out, _ = k(k3, "unblock", "B3", "--ref", "P1.2")
    ok("unblock ID --ref SAME: closes it", (0, True), (rc, "closed B3 on P1.2: third" in out))

    # 4. Release conditions: --until-pr/--until-issue close on GitHub's word; done and land close their own.
    k4, k4_page = kboard("k4")
    k(k4, "set", "--repos", "iso=o/iso")
    k(k4, "start", "P1.1")
    rc, out, _ = k(k4, "block", "P1.1", "needs the fix", "--until-pr", "o/r#5")
    ok("block --until-pr: no --on needed", 0, rc)
    b4 = bd.load(k4)
    ok("block --until-pr: the release condition is on the block",
       ("ext:PR o/r#5 merges", "PR o/r#5 merges", "pr:o/r#5"),
       (b4.blockers["B1"].target, b4.blockers["B1"].until, b4.blockers["B1"].until_ref))
    k(k4, "block", "P1.1", "the issue", "--until-issue", "iso#9")
    ok("block --until-issue: a repo key resolves through --repos", "issue:o/iso#9", bd.load(k4).blockers["B2"].until_ref)
    k(k4, "block", "P1.2", "waits", "--on", "ext:vendor", "--until", "vendor ships 2.1")
    has("block --until: the page shows the condition", "until vendor ships 2.1", k4_page.read_text(encoding="utf-8"))
    for argv, message in ((["block", "P1.1", "x", "--until-pr", "nonsense"], "'nonsense' is not owner/repo#N"),
                          (["block", "P1.1", "x", "--until-pr", "nokey#3"], "no repository for nokey#3"),
                          (["block", "P1.1", "x", "--until-pr", "o/r#1", "--until-issue", "o/r#2"], "exclusive"),
                          (["block", "P1.1", "x"], "needs --on TARGET")):
        rc, _, err = k(k4, *argv)
        has(f"block refused: {message}", message, err)
    gh_item("o/r", 5, {"state": "closed", "closed_at": "2026-12-02T10:00:00Z",
                       "pull_request": {"merged_at": "2026-12-02T10:00:00Z"}})
    gh_item("o/iso", 9, {"state": "open"})
    rc, out, _ = k(k4, "tick")
    has("tick: closes the block whose PR merged", "closed B1 on P1.1: needs the fix (PR o/r#5 merged)", out)
    b4 = bd.load(k4)
    ok("tick: ... at the merge time, never before the block itself, and leaves the open issue's block alone",
       (b4.blockers["B1"].since, "gh", None), (b4.blockers["B1"].manual.at, b4.blockers["B1"].manual.prov, b4.blockers["B2"].manual))
    k(k4, "start", "P1.2")
    rc, out, _ = k(k4, "done", "P1.2")
    has("done closes the open blocks on its ref, with a note", "closed B3 on P1.2: waits (P1.2 done)", out)
    k(k4, "block", "P1", "phase block", "--on", "ext:q")
    rc, out, _ = k(k4, "land", "P1")
    has("land closes the blocks on the phase ...", "closed B4 on P1: phase block (P1 landed)", out)
    has("... and on its tasks", "closed B2 on P1.1: the issue (P1 landed)", out)
    on_done = board_of(BASE + [("task.start", "P1.1", {}, "2026-12-01 09:00:00"),
                               ("block", "P1.1", {"id": "B1", "on": "ext:x", "what": "w"}, "2026-12-01 09:30:00"),
                               ("task.done", "P1.1", {}, "2026-12-01 10:00:00"),
                               ("block", "P1.2", {"id": "B2", "on": "ext:y", "what": "w"}, "2026-12-01 10:00:00")])
    ok("check: a block on a finished ref (S10), and one open past 12 h (S9) only when it is not",
       [("S10", "B1 still open on P1.1 (P1.1 done) — board.py tick closes it")],
       [(s.code, s.text) for s in bd.block_signals(on_done, t("2026-12-01 21:00:00"))])
    ok("... S9 after 12 h", ["S10", "S9"], [s.code for s in bd.block_signals(on_done, t("2026-12-01 22:30:00"))])
    ok("the hooks never speak of S8–S10", set(), {"S8", "S9", "S10"} & bd.HOOK_SIGNALS)

    # 5. Follow-ups that track a PR or issue, through a cached gh that fails soft.
    k5, _ = kboard("k5")
    k(k5, "followup", "add", "fix the vendor bug", "--tracks", "o/r#7")
    k(k5, "followup", "add", "offline one", "--tracks", "o/r#8")
    k(k5, "published")
    gh_item("o/r", 7, {"state": "closed", "closed_at": "2026-12-02T09:00:00Z"})
    before_calls = len(gh_calls())
    rc, out, _ = k(k5, "tick")
    has("tick: closes the follow-up whose issue closed", "followup.close F1 o/r#7 closed", out)
    ok("tick: an unanswered item says nothing", False, "o/r#8" in out)
    b5 = bd.load(k5)
    ok("follow-ups: F1 closed with a note, F2 open", ("o/r#7 closed", None), (b5.followups["F1"].note, b5.followups["F2"].closed))
    ok("gh: one call per item", 2, len(gh_calls()) - before_calls)
    k(k5, "published")
    ok("tick: within the hour, no gh call and no output", ((0, ""), 2), (k(k5, "tick")[:2], len(gh_calls()) - before_calls))
    kclock.tick(61)
    k(k5, "tick")
    ok("tick: after an hour the open item is asked again, the closed one never", ["repos/o/r/issues/8"],
       gh_calls()[before_calls + 2:])
    ok("the gh cache lives in the board dir", True, (k5 / "gh-cache.json").is_file())

    # 6. park: idle, not running; work on it unparks it.
    parked_rows = BASE + [("task.start", "P1.1", {}, "2026-12-01 09:00:00"),
                          ("park", "P1", {"until": "08:00", "why": "night rule"}, "2026-12-01 10:00:00")]
    pb = board_of(parked_rows, t("2026-12-01 12:00:00"))
    ok("park: the phase and its running task read parked", ("parked", "parked"), (pb.phases["P1"].state, pb.tasks["P1.1"].state))
    ok("park: its time is idle, not active", (3600.0, [(t("2026-12-01 10:00:00"), t("2026-12-01 12:00:00"))]),
       (pb.phases["P1"].active, [(i.since, i.until) for i in pb.phases["P1"].parked_spans]))
    for kind, ref in (("note", "P1"), ("task.done", "P1.1"), ("task.step", "P1.1")):
        rows = parked_rows + [(kind, ref, {"text": "back", "step": "s"}, "2026-12-01 11:00:00")]
        ub = board_of(rows, t("2026-12-01 12:00:00"))
        ok(f"park: a {kind} on it unparks it", (None, t("2026-12-01 11:00:00")),
           (bd.parked(ub.phases["P1"].parks), ub.phases["P1"].parks[0].end))
    k6, k6_page = kboard("k6")
    k(k6, "start", "P1.1")
    rc, out, _ = k(k6, "park", "P1", "--until", "08:00", "--why", "night rule")
    ok("park: logged", (0, True), (rc, "park P1 night rule" in out))
    rc, _, err = k(k6, "park", "P1", "--why", "again")
    ok("park: twice is refused", (1, True), (rc, "already" in err or "is parked since" in err))
    rc, out, _ = k(k6, "status")
    has("status: parked, distinct from running", "parked: P1 (until 08:00)", out)
    ok("status: P1 is not running", False, "running: P1" in out)
    html_text = k6_page.read_text(encoding="utf-8")
    has("page: a Parked group", ">Parked <span", html_text)
    has("page: the park's reason and time", "parked until 08:00 — night rule", html_text)
    rc, _, _ = k(k6, "unpark", "P1")
    ok("unpark: P1 runs again", (0, "running"), (rc, bd.derive(bd.load(k6), kclock.now).phases["P1"].state))
    rc, _, err = k(k6, "unpark", "P1")
    ok("unpark of a ref not parked: refused", (1, True), (rc, "is not parked" in err))
    k(k6, "park", "P1.1", "--why", "owner asleep")
    k(k6, "note", "P1.1", "picked up again")
    ok("park: a note on the task unparks it", None, bd.parked(bd.load(k6).tasks["P1.1"].parks))
    rc, _, err = k(k6, "park", "P2.9", "--why", "x")
    ok("park: an unknown task is refused", (1, True), (rc, "no task P2.9" in err))

    # 7. check: a step past max(6 h, 3x its phase's median finished step).
    def stepped(hours: list[int], open_hours: int) -> list[str]:
        rows = list(BASE) + [("task.start", "P1.1", {}, "2026-12-01 00:00:00")]
        clock_at = t("2026-12-01 00:00:00")
        for n, h in enumerate(hours):
            rows.append(("task.step", "P1.1", {"step": f"s{n}", "title": f"s{n}"}, bd.when(clock_at)))
            clock_at += datetime.timedelta(hours=h)
            rows.append(("task.step-done", "P1.1", {"step": f"s{n}"}, bd.when(clock_at)))
        rows.append(("task.step", "P1.1", {"step": "gate", "title": "Gate", "kind": "gate"}, bd.when(clock_at)))
        sb = board_of(rows, clock_at + datetime.timedelta(hours=open_hours))
        return [s.text for s in bd.overlong_steps(sb, clock_at + datetime.timedelta(hours=open_hours))]

    ok("S8: 7 h past a 6 h floor (median 1 h)", ["P1.1 step gate running 7 h 00 m (limit 6.0 h) — step-done, or note why"],
       stepped([1, 1, 1], 7))
    ok("S8: 7 h is within 3x a 3 h median", [], stepped([3, 3, 3], 7))
    ok("S8: 10 h is past 3x a 3 h median", 1, len(stepped([3, 3, 3], 10)))
    ok("S8: two samples are no median: the 6 h floor holds", 1, len(stepped([3, 3], 7)))

    # 8. top priority and milestones: set --top, phase set --milestone, a milestone name as a ref.
    k8, _ = kboard("k8")
    rc, _, err = k(k8, "phase", "set", "P1", "--milestone", "P1a=2", "--milestone", "P1b=3")
    ok("milestone: phase set --milestone, twice in one call", (0, ""), (rc, err))
    ok("milestone: stored in plan order", [["P1a", "2"], ["P1b", "3"]], bd.load(k8).phases["P1"].milestones)
    rc, _, err = k(k8, "phase", "set", "P1", "--milestone", "P2=3")
    ok("milestone: a phase's id is refused", (1, True), (rc, "a phase has that id" in err))
    rc, _, err = k(k8, "phase", "set", "P1", "--milestone", "P1c=9")
    ok("milestone: a gate outside the plan is refused", (1, True), (rc, "has no task 9" in err))
    rc, _, err = k(k8, "phase", "add", "P1a", "Clash")
    ok("milestone: a new phase cannot take a milestone's name", (1, True), (rc, "is a milestone of P1" in err))
    rc, _, err = k(k8, "set", "--why", "alone")
    ok("top: --why without --top is a usage error", 2, rc)
    rc, _, err = k(k8, "set", "--top", "P9")
    ok("top: an unknown phase is refused", (1, True), (rc, "no such phase or milestone" in err))
    rc, _, err = k(k8, "set", "--top", "P1a", "--why", "the owner's first")
    ok("top: a milestone names its phase", (0, ["P1"], "the owner's first"),
       (rc, bd.load(k8).top, bd.load(k8).top_why))
    rc, out, _ = k(k8, "status")
    ok("status: the top line comes first, with the current milestone",
       "top: P1 P1a 0/2 · queued — the owner's first", out.splitlines()[0])
    rc, out, _ = k(k8, "status", "P1a")
    has("status P1a resolves to P1, with its milestone and the top mark", "P1 One: queued 0/3 · P1a 0/2 · top", out)
    rc, _, err = k(k8, "start", "P1a.1")
    ok("start P1a.1 starts P1.1", (0, True), (rc, bd.load(k8).tasks["P1.1"].start is not None))
    k(k8, "done", "P1.1")
    rc, _, err = k(k8, "done", "P1a.2", "--start-too")
    ok("done P1a.2 closes P1.2", (0, ""), (rc, err))
    b8 = bd.derive(bd.load(k8), kclock.now)
    ok("milestone: P1a done, P1b is current", ("P1b", 0, 1), bd.current_milestone(b8, b8.phases["P1"]))
    ok("milestone: spans cover after the previous gate up to and including its own",
       [("P1a", ["1", "2"]), ("P1b", ["3"])],
       [(name, [task.id for task in tasks]) for name, tasks in bd.milestone_spans(b8, b8.phases["P1"])])
    ok("S11: a top phase nothing runs (ready)",
       [("S11", "stale", "top phase P1 (P1b 0/1) has no running task — start its next task, block it, or change --top")],
       [(s.code, s.severity, s.text) for s in bd.top_signals(b8)])
    rc, out, _ = k(k8, "check")
    has("check names S11", "top phase P1 (P1b 0/1) has no running task", out)
    html8 = page.render(bd.load(k8), kclock.now)
    has("page: the top phase's card carries a TOP badge", '<span class="badge top"', html8)
    has("page: the card counts the current milestone", "P1b 0/1 · 2/3", html8)
    ok("page: the top phase sorts first", ["P1", "P2"], [p.id for p in page.ordered_phases(bd.load(k8))])
    k(k8, "set", "--top", "P2")
    ok("page: ... whichever it is", ["P2", "P1"], [p.id for p in page.ordered_phases(bd.load(k8))])
    has("markdown: the top phase says so", "P2 Two — TOP", page.render_markdown(bd.load(k8), kclock.now))
    k(k8, "park", "P1", "--why", "night")
    k(k8, "set", "--top", "P1")
    ok("S11: a parked top phase is not flagged", [], bd.top_signals(bd.derive(bd.load(k8), kclock.now)))
    rc, _, _ = k(k8, "set", "--top", "none")
    ok("top: --top none clears", (0, []), (rc, bd.load(k8).top))
    ok("the hooks speak of S11 and S13, never S12", ({"S11", "S13"}, set()),
       ({"S11", "S13"} & bd.HOOK_SIGNALS, {"S12"} & bd.HOOK_SIGNALS))

    # 9. reality checks: the worktree's processes (an injected lister) and its git files' mtimes.
    real_now = t("2026-12-10 12:00:00")

    def fake_tree(path: Path, at: datetime.datetime) -> Path:
        (path / ".git" / "logs").mkdir(parents=True, exist_ok=True)
        for name in ("HEAD", "index", "logs/HEAD"):
            (path / ".git" / name).write_text("x\n")
            os.utime(path / ".git" / name, (at.timestamp(), at.timestamp()))
        return path

    tree1 = fake_tree(tmp / "real" / "wt1", real_now - datetime.timedelta(days=9))
    tree2 = fake_tree(tree1 / "nested", real_now - datetime.timedelta(days=9))
    linked = tmp / "real" / "linked"
    linked.mkdir(parents=True)
    (linked / ".git").write_text(f"gitdir: {tree2 / '.git'}\n")
    ok("git_dir_of: a .git file points at the worktree's git dir", tree2 / ".git", bd.git_dir_of(linked))

    def real_rows(*extra: tuple) -> list[tuple]:
        return list(BASE) + [("phase.set", "P1", {"worktree": str(tree1)}, "2026-12-01 08:00:00"),
                             ("phase.set", "P2", {"worktree": str(tree2)}, "2026-12-01 08:00:00"),
                             ("task.start", "P1.1", {}, "2026-12-01 09:00:00"),
                             ("task.start", "P2.1", {}, "2026-12-01 09:00:00"),
                             ("task.done", "P2.1", {}, "2026-12-01 10:00:00"), *extra]

    def real(rows: list[tuple], cwds: list[str] | None, now: datetime.datetime = real_now) -> list[tuple]:
        return [(s.code, s.text) for s in bd.reality_signals(board_of(rows, now), now, cwds)]

    ok("S12: a running phase with an idle worktree for 9 days",
       [("S12", "P1 shows running but its worktree is idle 9 d 0 h — park it, or note why")],
       real(real_rows(), []))
    ok("S12: a process in the tree (a nested one counts for its own tree only)", ["S13"],
       [code for code, _ in real(real_rows(), [str(tree1 / "src"), str(tree2 / "build")])])
    ok("S12: a note within the limit says why", [],
       real(real_rows(("note", "P1", {"text": "waits on review"}, "2026-12-10 10:30:00")), []))
    night_rows = real_rows(("board.set", None, {"night": {"from": "22:00", "to": "08:00", "minutes": 240}}, "2026-12-01 08:00:00"),
                           ("note", "P1", {"text": "x"}, "2026-12-10 18:00:00"))
    ok("S12: 5 h idle is within the night's 8 h", [], real(night_rows, [], t("2026-12-10 23:00:00")))
    ok("S12: ... but past the day's 3 h", ["S12"], [c for c, _ in real(night_rows, [], t("2026-12-10 21:30:00"))])
    ok("S12, S13: off Linux (no lister) nothing", [], real(real_rows(), None))
    ok("S13: a process in a ready phase's tree",
       [("S13", "work in P2's worktree (1 process) but no running task — start the task (or a step) it belongs to, or unpark")],
       [s for s in real(real_rows(), [str(tree2), str(tree1)]) if s[0] == "S13"])
    os.utime(tree2 / ".git" / "logs" / "HEAD", ((real_now - datetime.timedelta(minutes=10)).timestamp(),) * 2)
    ok("S13: a branch moved 10 minutes ago, no process",
       ["work in P2's worktree (branch moved 10 m ago) but no running task — start the task (or a step) it belongs to, or unpark"],
       [text for code, text in real(real_rows(), [str(tree1)]) if code == "S13"])
    ok("S13: parked counts too", ["S13"],
       [c for c, _ in real(real_rows(("task.start", "P2.2", {}, "2026-12-10 11:00:00"),
                                     ("park", "P2", {"why": "night"}, "2026-12-10 11:10:00")), [str(tree1)]) if c == "S13"])
    shared = list(BASE) + [("phase.set", "P1", {"worktree": str(tree2)}, "2026-12-01 08:00:00"),
                           ("phase.set", "P2", {"worktree": str(tree2)}, "2026-12-01 08:00:00"),
                           ("task.start", "P1.1", {}, "2026-12-10 11:00:00"),
                           ("task.start", "P2.1", {}, "2026-12-01 09:00:00"), ("task.done", "P2.1", {}, "2026-12-01 10:00:00")]
    ok("S13: a tree another of its phases runs in is covered", [], real(shared, [str(tree2)]))

    def on_branches(head: str) -> list[str]:
        """What is said of both phases, each with a branch of its own, while both trees have `head` in HEAD."""
        for tree in (tree1, tree2):
            (tree / ".git" / "HEAD").write_text(head)
            os.utime(tree / ".git" / "HEAD", ((real_now - datetime.timedelta(days=9)).timestamp(),) * 2)
        rows = real_rows(("phase.set", "P1", {"branch": "feature/one"}, "2026-12-01 08:00:00"),
                         ("phase.set", "P2", {"branch": "feature/two"}, "2026-12-01 08:00:00"))
        return [s.ref + " " + s.code for s in bd.reality_signals(board_of(rows, real_now), real_now, [str(tree2)])]

    ok("S13: the phase's own branch in its tree still counts", ["P2 S13"], on_branches("ref: refs/heads/feature/two\n"))
    ok("S12: the phase's own branch in its tree still counts", ["P1 S12"], on_branches("ref: refs/heads/feature/one\n"))
    ok("S12, S13: a tree handed on to another branch says nothing", [], on_branches("ref: refs/heads/other\n"))
    ok("S12, S13: a detached HEAD (a rebase) stays the phase's", ["P1 S12", "P2 S13"], on_branches("0123abcd\n"))
    rboard = tmp / "real" / "board"
    rboard.mkdir()
    via = bd.signals(rboard, board_of(real_rows(), real_now), real_now, with_git=False, processes=lambda: [str(tree2)])
    ok("signals: the injected lister feeds S13", True, any(s.code == "S13" and s.ref == "P2" for s in via))
    s13 = bd.Signal("S13", "stale", "work", "P2")
    s1 = bd.Signal("S1", "stale", "unpublished")
    ok("said_once: S13 the first time", ["S1", "S13"], [s.code for s in bd.said_once(rboard, [s1, s13], real_now)])
    ok("said_once: not again within the hour", ["S1"],
       [s.code for s in bd.said_once(rboard, [s1, s13], real_now + datetime.timedelta(minutes=59))])
    ok("said_once: again after it", ["S13"], [s.code for s in bd.said_once(rboard, [s13], real_now + datetime.timedelta(minutes=61))])
    ok("said_once: per phase", ["P1"], [s.ref for s in bd.said_once(rboard, [bd.Signal("S13", "stale", "w", "P1")], real_now)])
    with bd.locked(rboard):
        ok("said_once: a busy store says no S13 (fails quiet)", [],
           bd.said_once(rboard, [bd.Signal("S13", "stale", "w", "P5")], real_now))
    listed = bd.proc_cwds()
    ok("proc_cwds: a list on Linux, None elsewhere", True,
       isinstance(listed, list) if sys.platform.startswith("linux") else listed is None)
    own = bd.ancestors(os.getpid())
    ok("ancestors: this process and its parent", True, {os.getpid(), os.getppid()} <= own or not sys.platform.startswith("linux"))

    os.environ["PATH"] = saved_path
except StopIteration:
    pass
finally:
    shutil.rmtree(tmp, ignore_errors=True)

# =================================================================================================
# hooks.json, the grammar, and the 1.x suite
# =================================================================================================

hooks = json.loads((HERE.parent.parent / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
wanted = {("UserPromptSubmit", None, "prompt"), ("Stop", None, "stop"), ("PostToolUse", "Bash", "post-bash"),
          ("PostToolUse", "Bash", "post-bash-publish"),
          ("PreToolUse", "Artifact", "pre-artifact"), ("PostToolUse", "Artifact", "post-artifact")}
found = set()
board_hooks = []
for event, groups in hooks.items():
    for group in groups:
        for h in group.get("hooks", []):
            m = re.search(r"check --hook (\S+)", h.get("command", ""))
            if m and "status-board/board.py" in h.get("command", ""):
                found.add((event, group.get("matcher"), m.group(1)))
                board_hooks.append(h["command"])
                ok(f"hooks.json: {event} {m.group(1)} times out at 3 s", 3, h.get("timeout"))
ok("hooks.json wires the six modes", wanted, found)
# The hooks fail open: no python3, no script, or any exception is a silent exit 0.
bash = shutil.which("bash")
if bash and os.name == "posix":
    for command in board_hooks:
        mode = re.search(r"check --hook (\S+)", command).group(1)
        no_python = subprocess.run([bash, "-c", command], input="{}", capture_output=True, text=True, timeout=10,
                                   env={"CLAUDE_PLUGIN_ROOT": str(HERE.parent.parent), "PATH": "/nonexistent"})
        ok(f"hooks.json {mode}: no python3 on PATH exits 0 silently", (0, "", ""), (no_python.returncode, no_python.stdout, no_python.stderr))
        no_script = subprocess.run([bash, "-c", command], input="{}", capture_output=True, text=True, timeout=10,
                                   env={"CLAUDE_PLUGIN_ROOT": "/nonexistent", "PATH": os.environ.get("PATH", "")})
        ok(f"hooks.json {mode}: a missing script exits 0 silently", (0, "", ""), (no_script.returncode, no_script.stdout, no_script.stderr))
else:
    skipped.append("hooks.json shell guards (no bash)")
real_run_hook = bd.run_hook


def exploding_hook(*args, **kwargs):
    raise RuntimeError("boom")


bd.run_hook = exploding_hook
try:
    hook_out, hook_err = io.StringIO(), io.StringIO()
    hook_rc = bd.main(["check", "--hook", "stop"], env={"STATUS_BOARD_STATE": tempfile.gettempdir()},
                      stdin=io.StringIO("{}"), stdout=hook_out, stderr=hook_err)
finally:
    bd.run_hook = real_run_hook
ok("a hook that raises exits 0 with no output at all", (0, "", ""), (hook_rc, hook_out.getvalue(), hook_err.getvalue()))

SOURCES = [HERE / "board.py", Path(__file__).resolve()]
SOURCES.append(HERE / "page.py")
SOURCES.append(HERE / "importer.py")
for source in SOURCES:
    try:
        ast.parse(source.read_text(encoding="utf-8"), feature_version=(3, 9))
        ok(f"{source.name} parses as Python 3.9", True, True)
    except SyntaxError as exc:
        ok(f"{source.name} parses as Python 3.9", "no error", str(exc))

legacy = subprocess.run([sys.executable, str(HERE / "legacy" / "selftest.py")], capture_output=True, text=True)
m = re.search(r"(\d+) passed, (\d+) failed", legacy.stdout)
if m is None and "markdown" in legacy.stdout + legacy.stderr:
    skipped.append("the 1.x suite (pip install markdown)")
else:
    ok("the 1.x suite (legacy/selftest.py) passes", (0, "0"), (legacy.returncode, m.group(2) if m else legacy.stderr[-500:]))
    if m:
        passed += int(m.group(1))

for note in skipped:
    print(f"skipped: {note}")
print(f"status-board self-test: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
