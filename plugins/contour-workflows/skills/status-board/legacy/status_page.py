#!/usr/bin/env python3
"""Render a local STATUS.md into a phone-friendly status page.

The status-board skill runs this after every edit of STATUS.md and republishes the result to one
private artifact URL, so the owner keeps a single link that is always current.

    python3 status_page.py [--source FILE] [--output FILE] [--title TEXT] [--standalone]
                           [--time-log FILE]
    python3 status_page.py --url
    python3 status_page.py --remember-url URL

Every working tree of a repository — the main one and each linked worktree — has a board of its
own: its own STATUS.md, its own rendered page, its own remembered URL and its own time log, so
sessions in different worktrees run the skill in parallel without writing over each other.

--source      Defaults to STATUS.md at the root of the current working tree.
--output      Defaults to <the working tree's git dir>/status-board.html: inside .git, so it can
              never be committed, and private to the working tree (.git/worktrees/<name>/ for a
              linked one). Outside a git repository it falls back to the system temp directory.
--title       Defaults to the goal in STATUS.md's "## Current plan:" heading, else its H1.
--standalone  Wraps the page in a complete HTML document, for opening from disk. Without it the
              output is the fragment the Artifact tool wraps in its own document skeleton.
--time-log    Defaults to <the working tree's git dir>/status-board.times.jsonl, which
              time_log.py appends to at every dispatch, report, completion and step.
--url         Prints the working tree's remembered page URL, or a line saying there is none yet.
--remember-url
              Remembers URL as the working tree's page, in <git dir>/status-board.url.

A card is drawn for every row of every Markdown table that has an N/M column and a state column —
one headed State or Status, or one made of recognised state words — in the table's place. The
headline sums them. Where a table has several N/M columns, the one headed like "Tasks done" is the
count. Every card is folded; unfolded, it shows the row's other columns and, when the board has a
"## Tasks" section with a "### <row>" entry for it, its description and task list.

Every render first rebuilds the "## Time spent" section of the source from the time log, in place,
and writes the source back when that changed it: the section's own lines and nothing else. A board
without the section gains it after the plan's. Its tables are never read as progress, and the
section stays off the page: the page draws the log as a timeline figure under the progress cards,
one block per lane on a shared clock, with each task's bar split by what its time went on.

Needs Python 3.9+ and the `markdown` package; nothing else outside the standard library.
"""

from __future__ import annotations

import argparse
import codecs
import datetime
import hashlib
import html
import json
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

try:
    import markdown
except ImportError:  # --url and --remember-url work without it; rendering says what is missing
    markdown = None

MARKDOWN_MISSING = "status_page.py needs the markdown package: pip install markdown"

MARKDOWN_EXTENSIONS = ["tables", "sane_lists", "fenced_code"]

# The words a state cell or a task may start with, by the class that colours it and feeds the
# headline. The leading word becomes the card's or the task's badge, in its own wording. Tried
# longest first, so "in progress" is never read as something shorter.
STATE_WORDS = {
    "done": ("landed", "merged", "done", "complete", "completed", "finished", "shipped"),
    "running": ("running", "in progress", "in review", "review", "active", "wip"),
    "blocked": ("blocked", "on hold", "stuck"),
    "queued": ("queued", "not started", "to do", "todo", "pending", "planned", "next"),
}
PHRASES = sorted(((p, cls) for cls, ps in STATE_WORDS.items() for p in ps), key=lambda x: -len(x[0]))
CHECK_MARK = "✅"

# A row of more tasks than this draws a continuous bar on its card instead of a rung per task.
MAX_RUNGS = 20

NM = re.compile(r"^(\d+)\s*/\s*(\d+)(?![\d/])")
COUNT_HEADER = re.compile(r"(.+?)\s+(done|complete|completed|finished)$", re.I)
SEPARATOR = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
FENCE = re.compile(r"^\s{0,3}(```|~~~)")
LIST_ITEM = re.compile(r"^ {0,3}([-*+]|\d+[.)])\s")
LIST_ANY = re.compile(r"^([ \t]*)([-*+]|\d+[.)])\s")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
UPDATED = re.compile(r"^\*\*Last updated:\*\*\s*(.*?)\s*$", re.I)
STAMP = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?![\d:])")
# A date and time that stops at the minute, anywhere in the body.
MINUTE_ONLY = re.compile(r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?!\d|:\d)")
# A list item that opens with a bare date, as a dated decision does, and no time after it.
DATED_ITEM = re.compile(r"^\s*([-*+]|\d+[.)])\s+[*_]{0,2}\d{4}-\d{2}-\d{2}(?!\d|[ T]\d{2}:\d{2})")
PLAN = re.compile(r"^##\s+Current plan:\s*(.+?)\s*$", re.I | re.M)
LEADS = (("Now", "now"), ("Next", "next"), ("Blocked", "blocked"))

LIGHT = {
    "bg": "#F4F6F3", "surface": "#FFFFFF", "ink": "#17201D", "muted": "#58645F",
    "rule": "#D7DDD8", "accent": "#1C5C64", "code-bg": "#E7ECE9",
    "done": "#2D7A4D", "done-bg": "#DCEFE3", "running": "#9A5B12", "running-bg": "#F6E7CF",
    "blocked": "#A63D2F", "blocked-bg": "#F7DEDA", "todo": "#6A7571", "todo-bg": "#E8ECEA",
    "implement": "#2A6FBB", "review": "#D1477A",
}
DARK = {
    "bg": "#111614", "surface": "#19201D", "ink": "#E2E8E5", "muted": "#98A39E",
    "rule": "#2B3431", "accent": "#72B4BB", "code-bg": "#222A27",
    "done": "#7FC89C", "done-bg": "#1D3327", "running": "#E3AE62", "running-bg": "#3A2C17",
    "blocked": "#F0907F", "blocked-bg": "#3D1F1A", "todo": "#97A29D", "todo-bg": "#252D2A",
    "implement": "#4F8FD6", "review": "#DB5F94",
}


def tokens(palette: dict[str, str], indent: str) -> str:
    return "\n".join(f"{indent}--{name}: {value};" for name, value in palette.items())


# One palette per theme, emitted three times: the two dark blocks cannot drift apart because
# neither is written by hand.
THEME = f"""\
:root {{
{tokens(LIGHT, '  ')}
  --font-body: "Public Sans", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  --font-mono: "JetBrains Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
}}
@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) {{
    color-scheme: dark;
{tokens(DARK, '    ')}
  }}
}}
:root[data-theme="dark"] {{
  color-scheme: dark;
{tokens(DARK, '  ')}
}}
"""

LAYOUT = """\
body {
  background: var(--bg);
  color: var(--ink);
  font-family: var(--font-body);
  font-size: 16px;
  line-height: 1.6;
  margin: 0;
  padding-inline: max(16px, env(safe-area-inset-left, 0px)) max(16px, env(safe-area-inset-right, 0px));
  padding-block: max(20px, env(safe-area-inset-top, 0px)) max(48px, env(safe-area-inset-bottom, 0px));
}
.page { max-width: 44rem; margin-inline: auto; display: grid; gap: 28px; }

header.masthead { display: grid; gap: 14px; }
.eyebrow {
  font-size: 0.75rem; font-weight: 600; letter-spacing: 0.08em;
  text-transform: uppercase; color: var(--accent); margin: 0;
}
h1 { font-size: 1.75rem; line-height: 1.2; margin: 0; font-weight: 700; text-wrap: balance; }
.lede { margin: -4px 0 0; font-size: 1.02rem; line-height: 1.55; color: var(--muted); text-wrap: pretty; }
.headline { margin: 0; font-size: 1.1rem; font-weight: 700; font-variant-numeric: tabular-nums; text-wrap: balance; }
.updated {
  background: var(--surface); border: 1px solid var(--rule); border-radius: 8px;
  padding: 12px 14px; margin: 0; font-size: 0.95rem;
}
.updated b { display: block; font-size: 0.72rem; letter-spacing: 0.08em; text-transform: uppercase; color: var(--muted); font-weight: 600; margin-bottom: 2px; }
.missing { color: var(--blocked); font-weight: 600; }

.ladder-block { display: grid; gap: 8px; }
.ladder-caption { margin: 0; font-size: 0.9rem; color: var(--muted); font-variant-numeric: tabular-nums; }
.ladder-caption strong { color: var(--ink); }
.ladder-group { margin: 8px 0 0; font-size: 0.72rem; font-weight: 600; letter-spacing: 0.08em; text-transform: uppercase; color: var(--muted); }
.lane-name { margin: 0; font-size: 0.85rem; font-weight: 600; display: flex; justify-content: space-between; gap: 8px; }
.lane-count { color: var(--muted); font-variant-numeric: tabular-nums; font-weight: 400; white-space: nowrap; }

/* A card per lane or phase: its name, count, state and meter, with its tasks folded beneath. */
.phases { display: grid; gap: 10px; min-width: 0; }
.phase { background: var(--surface); border: 1px solid var(--rule); border-radius: 10px; min-width: 0; }
.phase.running { border-color: color-mix(in srgb, var(--running) 45%, var(--rule)); }
.phase.blocked { border-color: color-mix(in srgb, var(--blocked) 55%, var(--rule)); }
.phase > summary, .phead {
  list-style: none; padding: 12px 14px; display: grid; grid-template-columns: minmax(0, 1fr) auto;
  gap: 4px 12px; align-items: baseline;
}
.phase > summary { cursor: pointer; border-radius: 10px; }
.phase > summary::-webkit-details-marker { display: none; }
.phase > summary:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
.pid { font-family: var(--font-mono); font-size: 0.92em; font-weight: 600; color: var(--accent); margin-right: 0.3em; }
.pname { font-weight: 700; font-size: 1rem; line-height: 1.35; min-width: 0; overflow-wrap: anywhere; }
.phase > summary .pname::before, .timeline > summary .headline::before {
  content: ""; display: inline-block; width: 0.42em; height: 0.42em; margin: 0 0.55em 0.12em 0.1em;
  border: solid var(--muted); border-width: 0 2px 2px 0; transform: rotate(-45deg);
  transition: transform 0.15s;
}
.phase[open] > summary .pname::before, .timeline[open] > summary .headline::before { transform: rotate(45deg); }
.timeline > summary { list-style: none; cursor: pointer; border-radius: 6px; }
.timeline > summary::-webkit-details-marker { display: none; }
.timeline > summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.count { font-variant-numeric: tabular-nums; color: var(--muted); font-size: 0.85rem; white-space: nowrap; }
.pstate, .pdesc { grid-column: 1 / -1; min-width: 0; }
.premark { font-size: 0.85rem; color: var(--muted); }
.phase.blocked .premark { color: var(--blocked); }
.pdesc { color: var(--muted); font-size: 0.9rem; line-height: 1.45; text-wrap: pretty; }
.badge {
  display: inline-block; white-space: nowrap; font-size: 0.68rem; font-weight: 600; line-height: 1.5;
  letter-spacing: 0.05em; text-transform: uppercase; padding: 0 0.45rem; border-radius: 999px;
  border: 1px solid currentColor; vertical-align: 0.08em;
}
.badge.done { color: var(--done); }
.badge.running { color: var(--running); }
.badge.blocked { color: var(--blocked); }
.badge.queued { color: var(--todo); }
.meter, .bar { grid-column: 1 / -1; margin-top: 6px; }
.meter { display: grid; gap: 2px; }
.rung { height: 4px; border-radius: 2px; }
.rung.done { background: var(--done); }
.rung.running { background: var(--running); }
.rung.blocked { background: var(--blocked); }
.rung.todo { background: var(--todo-bg); box-shadow: inset 0 0 0 1px var(--rule); }
.bar { display: block; height: 4px; border-radius: 2px; background: var(--todo-bg); box-shadow: inset 0 0 0 1px var(--rule); overflow: hidden; }
.bar.blocked { box-shadow: inset 0 0 0 1px var(--blocked); }
.bar-fill { display: block; height: 100%; background: var(--done); }
.phase.list .pname { font-size: 0.95rem; }
.pbody { padding: 4px 14px 12px; border-top: 1px solid var(--rule); min-width: 0; }
.meta { margin: 8px 0 0; font-size: 0.85rem; color: var(--muted); max-width: 65ch; overflow-wrap: anywhere; }
.meta b { font-weight: 600; color: var(--ink); }
ol.tasks { list-style: none; margin: 8px 0 0; padding: 0; display: grid; gap: 2px; }
ol.tasks li {
  display: grid; grid-template-columns: 6rem minmax(0, 1fr); gap: 0.75rem; padding: 6px 4px;
  border-radius: 6px; align-items: baseline;
}
ol.undated li { grid-template-columns: 1rem minmax(0, 1fr); }
ol.tasks li:target { background: color-mix(in srgb, var(--accent) 14%, transparent); }
.tn { font-family: var(--font-mono); font-size: 0.8rem; font-variant-numeric: tabular-nums; min-width: 0; overflow-wrap: anywhere; }
.mark { display: inline-block; width: 1.1em; color: var(--todo); font-family: var(--font-body); }
li.done .mark { color: var(--done); }
li.running .mark { color: var(--running); }
li.blocked .mark { color: var(--blocked); }
ol.tasks li.running { background: var(--running-bg); }
ol.tasks li.blocked { background: var(--blocked-bg); }
.earlier > summary {
  cursor: pointer; margin-top: 8px; padding: 6px 4px; font-size: 0.85rem; color: var(--muted);
  border-radius: 6px;
}
.earlier > summary:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
.earlier[open] .show, .earlier:not([open]) .hide { display: none; }
.earlier > ol.tasks { margin-top: 2px; }
.tt { min-width: 0; overflow-wrap: anywhere; font-size: 0.92rem; line-height: 1.45; }
.tnote { display: block; margin-top: 2px; font-size: 0.82rem; color: var(--muted); }
li.running .tnote { color: var(--running); }
li.blocked .tnote { color: var(--blocked); }
@media (prefers-reduced-motion: reduce) {
  .phase > summary .pname::before, .timeline > summary .headline::before { transition: none; }
}
.ladder-legend { display: flex; flex-wrap: wrap; gap: 6px 14px; margin: 0; padding: 0; list-style: none; font-size: 0.8rem; color: var(--muted); }
.ladder-legend li { display: flex; align-items: center; gap: 6px; }
.swatch { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }
.swatch.done { background: var(--done); }
.swatch.running { background: var(--running); }
.swatch.blocked { background: var(--blocked); }
.swatch.todo { background: var(--todo-bg); box-shadow: inset 0 0 0 1px var(--rule); }
.note { margin: 0; font-size: 0.9rem; color: var(--muted); }

.timeline { display: block; }
.timeline[open] { display: grid; gap: 8px; }
.tl-plot { position: relative; display: grid; gap: 6px; }
.tl-grid { position: absolute; inset-block: 0; width: 1px; background: var(--rule); }
.tl-grid.now { background: var(--ink); }
.tl-lane { position: relative; display: grid; gap: 3px; }
.tl-lane .lane-name { background: var(--bg); padding-inline-end: 6px; }
.tl-track { position: relative; height: 22px; }
.tl-task {
  position: absolute; inset-block: 0; display: flex; gap: 1px; min-width: 4px; padding: 0; margin: 0;
  border: 0; border-inline-end: 2px solid transparent; background: none; color: var(--bg); cursor: pointer;
  border-radius: 4px; overflow: hidden; box-sizing: border-box; font: inherit;
}
.tl-task.running { clip-path: polygon(0 0, calc(100% - 7px) 0, 100% 50%, calc(100% - 7px) 100%, 0 100%); }
.tl-task:focus-visible { outline: 2px solid var(--ink); outline-offset: 1px; }
.tl-label {
  position: absolute; inset-inline-start: 4px; inset-block-start: 2px; font-size: 0.68rem; font-weight: 600;
  white-space: nowrap; font-variant-numeric: tabular-nums; pointer-events: none;
}
.tl-seg { display: block; min-width: 0; flex-basis: 0; }
.tl-seg.implement, .swatch.implement { background: var(--implement); }
.tl-seg.review, .swatch.review { background: var(--review); }
.tl-seg.idle, .swatch.idle, .tl-band {
  background: repeating-linear-gradient(45deg, var(--todo) 0 2px, var(--todo-bg) 2px 5px);
}
.tl-band { position: absolute; inset-block: 0; border-radius: 4px; opacity: 0.7; }
.tl-axis { position: relative; height: 2.2em; font-size: 0.72rem; color: var(--muted); font-variant-numeric: tabular-nums; }
.tl-tick { position: absolute; bottom: 0; transform: translateX(-50%); line-height: 1.15; text-align: center; white-space: nowrap; }
.tl-tick.first { transform: none; text-align: start; }
.tl-tick.last { transform: translateX(-100%); text-align: end; }
.tl-tick small { display: block; font-size: inherit; }
.tl-empty { position: absolute; inset-block: 0; display: flex; align-items: center; font-size: 0.8rem; color: var(--muted); }
.tl-readout { margin: 0; min-height: 3em; font-size: 0.85rem; font-variant-numeric: tabular-nums; }

main { display: grid; gap: 4px; min-width: 0; }
main h2 {
  font-size: 1.2rem; line-height: 1.3; margin: 28px 0 6px; font-weight: 700; text-wrap: balance;
  padding-top: 18px; border-top: 1px solid var(--rule);
}
main > h2:first-child { margin-top: 0; }
main h3 { font-size: 1rem; margin: 16px 0 4px; }
main p, main li { max-width: 65ch; }
main p { margin: 0 0 12px; }
main ul, main ol { margin: 0 0 12px; padding-left: 1.2em; display: grid; gap: 8px; }
main pre { overflow-x: auto; background: var(--code-bg); padding: 10px 12px; border-radius: 8px; }
main pre code { background: none; padding: 0; }
strong { font-weight: 700; }
a { color: var(--accent); }
code {
  font-family: var(--font-mono); font-size: 0.84em; background: var(--code-bg);
  padding: 0.1em 0.35em; border-radius: 4px; overflow-wrap: anywhere;
}
.lead {
  display: inline-block; font-size: 0.72rem; letter-spacing: 0.08em; text-transform: uppercase;
  padding: 1px 7px; border-radius: 4px; margin: 6px 6px 0 0;
}
.lead.now { background: var(--running-bg); color: var(--running); }
.lead.next { background: var(--todo-bg); color: var(--muted); }
.lead.blocked { background: var(--blocked-bg); color: var(--blocked); }

.table-wrap {
  overflow-x: auto; margin: 4px 0 16px; border: 1px solid var(--rule);
  border-radius: 8px; background: var(--surface);
}
table { border-collapse: collapse; width: 100%; font-size: 0.88rem; }
th, td { text-align: left; vertical-align: top; padding: 9px 12px; border-bottom: 1px solid var(--rule); }
tr:last-child td { border-bottom: 0; }
th { font-size: 0.72rem; letter-spacing: 0.08em; text-transform: uppercase; color: var(--muted); font-weight: 600; }
td { font-variant-numeric: tabular-nums; }
td:last-child { min-width: 12rem; }

footer { font-size: 0.8rem; color: var(--muted); border-top: 1px solid var(--rule); padding-top: 14px; }
"""

FONT_LINKS = """\
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;600&amp;family=Public+Sans:ital,wght@0,400;0,600;0,700;1,400&amp;display=swap">"""


@dataclass
class TaskItem:
    """One task of a lane or phase, from its list under "## Tasks"."""
    id: str
    state: str  # done | running | blocked | queued
    label: str  # the state word as written: "landed", "in review"
    title: str  # Markdown
    note: str = ""  # Markdown: what it does, or where it is now
    line: int = 0  # 1-based, in the file


@dataclass
class Detail:
    """A lane's or phase's entry under "## Tasks": its "### <row>" heading, the one-line
    description under it, and its tasks."""
    heading: str
    line: int
    description: str = ""
    tasks: list[TaskItem] = field(default_factory=list)


@dataclass
class Row:
    name: str
    done: int
    total: int
    state: str  # done | running | blocked | queued | other
    finished_as: str  # the word a finished row used, to choose "landed" or "done" in the headline
    group: str  # the heading the row's table sits under
    label: str = ""  # the state cell's leading state word, or the cell itself when unknown
    extras: list[tuple[str, str]] = field(default_factory=list)  # the other columns: (header, cell)
    detail: Detail | None = None
    markup: str = ""  # the name cell as written, Markdown
    remark: str = ""  # Markdown: what the state cell says after its state word


@dataclass
class Board:
    title: str
    headline: str
    rows: list[Row]
    page: str
    warnings: list[str] = field(default_factory=list)
    goal: str = ""  # the current plan's goal, the page's title: what the work in this tree is about
    summary: str = ""  # the paragraph under it, shown beside the title


# --- Markdown helpers ------------------------------------------------------------------------


def plain(cell: str) -> str:
    """A cell's text without emphasis, code ticks or link targets."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cell)
    text = re.sub(r"\*\*|__|[*`]|~~", "", text)
    return text.replace("\\|", "|").strip()


def inline(md: str) -> str:
    """Render one line of Markdown without the paragraph around it."""
    return re.sub(r"^<p>(.*)</p>$", r"\1", markdown.markdown(md), flags=re.S)


def split_cells(line: str) -> list[str]:
    """Split a table row on the pipes Python-Markdown would split it on."""
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells, current, in_code, i = [], [], False, 0
    while i < len(text):
        if text.startswith("\\|", i):
            current.append("\\|")
            i += 2
            continue
        char = text[i]
        if char == "`":
            in_code = not in_code
        if char == "|" and not in_code:
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
        i += 1
    cells.append("".join(current).strip())
    return cells


def state_of(cell: str) -> tuple[str, str] | None:
    """(class, the phrase that decided it) for a state cell, or None for words we do not know."""
    text = plain(cell).lower()
    if not text:
        return "queued", ""
    if text.startswith(CHECK_MARK):
        return "done", CHECK_MARK
    for phrase, cls in PHRASES:
        if text.startswith(phrase) and not text[len(phrase):len(phrase) + 1].isalnum():
            return cls, phrase
    return None


def plural(noun: str) -> str:
    words = noun.lower().split()
    if not words:
        return "lanes"
    last = words[-1]
    if last.endswith("s"):
        pass
    elif re.search(r"(x|ch|sh)$", last):
        last += "es"
    elif re.search(r"[^aeiou]y$", last):
        last = last[:-1] + "ies"
    else:
        last += "s"
    return " ".join(words[:-1] + [last])


# --- Reading the progress tables -------------------------------------------------------------


@dataclass
class Table:
    start: int  # line index of the header row
    header: list[str]
    rows: list[list[str]]
    group: str


def fenced(lines: list[str]) -> list[bool]:
    """For each line, whether it opens, closes or sits inside a code fence."""
    flags, fence = [], None
    for line in lines:
        m = FENCE.match(line)
        if m and fence is None:
            fence = m.group(1)
            flags.append(True)
        elif m and m.group(1) == fence:
            fence = None
            flags.append(True)
        else:
            flags.append(fence is not None)
    return flags


def separate_blocks(lines: list[str]) -> list[str]:
    """Put a blank line before a list or a table that follows a paragraph line directly.

    GitHub and most editors let either interrupt a paragraph; Python-Markdown does not. It runs
    "**Decisions:**" and the items under it into one paragraph of dashes, and a table under a
    line of text into raw pipes, with no cards drawn from it.
    """
    out: list[str] = []
    inside = fenced(lines)
    for i, line in enumerate(lines):
        prev = out[-1] if out else ""
        paragraph = (prev.strip() and "|" not in prev and not prev.startswith((" ", "\t"))
                     and not HEADING.match(prev))
        opens_list = LIST_ITEM.match(line) and not LIST_ITEM.match(prev)
        opens_table = ("|" in line and i + 1 < len(lines) and "|" in lines[i + 1]
                       and SEPARATOR.match(lines[i + 1]))
        if not inside[i] and paragraph and (opens_list or opens_table):
            out.append("")
        out.append(line)
    return out


# A line that labels what follows it rather than saying something: **Decisions:**, **Now:**.
LABEL = re.compile(r"^\*\*[^*]+:\*\*")


def plan_section(lines: list[str]) -> tuple[int | None, list[int]]:
    """The line of the Current plan heading, and the lines of the paragraph that opens its section.

    That paragraph is the plan's summary only when it is prose: a list, a table, a fence, a
    heading or a labelled line such as **Decisions:** in its place means the summary is missing.
    """
    inside = fenced(lines)
    heading = next((i for i, line in enumerate(lines) if not inside[i] and PLAN.match(line)), None)
    if heading is None:
        return None, []
    i = heading + 1
    while i < len(lines) and not lines[i].strip():
        i += 1
    summary: list[int] = []
    while (i < len(lines) and lines[i].strip() and not inside[i]
           and not (HEADING.match(lines[i]) or LIST_ITEM.match(lines[i]) or "|" in lines[i]
                    or FENCE.match(lines[i]) or lines[i].startswith((">", " ", "\t"))
                    or (not summary and LABEL.match(lines[i])))):
        summary.append(i)
        i += 1
    return heading, summary


def nested_list_warnings(lines: list[str]) -> list[str]:
    """Where a list item is indented too little to nest under the item above it.

    Python-Markdown nests at four spaces. Two, which GitHub nests, make the item a sibling of
    its parent; three under a numbered item make it literal text. Neither is visible until the
    page is read, so it is warned rather than silently flattened.
    """
    warnings: list[str] = []
    parent = None
    for n, (line, inside) in enumerate(zip(lines, fenced(lines)), 1):
        if inside:
            parent = None
            continue
        m = LIST_ANY.match(line)
        if m:
            indent = len(m.group(1).expandtabs(4))
            if parent is not None and parent < indent < parent + 4:
                warnings.append(f"line {n}: a list item indented {indent - parent} spaces under the "
                                f"one above does not nest on the page; indent it four")
            parent = indent
        elif line.strip() and not line.startswith((" ", "\t")):
            parent = None
    return warnings


def find_tables(lines: list[str]) -> list[Table]:
    """Every pipe table outside a code fence, as Python-Markdown's tables extension would see it."""
    tables: list[Table] = []
    inside = fenced(lines)
    group, i = "", 0
    while i < len(lines):
        line = lines[i]
        if inside[i]:
            i += 1
            continue
        heading = HEADING.match(line)
        if heading and len(heading.group(1)) > 1:
            group = plain(heading.group(2))
        starts_block = i == 0 or not lines[i - 1].strip() or HEADING.match(lines[i - 1])
        if (starts_block and "|" in line and i + 1 < len(lines)
                and "|" in lines[i + 1] and SEPARATOR.match(lines[i + 1])):
            header = split_cells(line)
            rows, j = [], i + 2
            while j < len(lines) and lines[j].strip() and "|" in lines[j]:
                cells = split_cells(lines[j])
                rows.append((cells + [""] * len(header))[:len(header)])
                j += 1
            tables.append(Table(i, header, rows, group))
            i = j
            continue
        i += 1
    return tables


def progress_columns(table: Table) -> tuple[int | None, int, int, bool] | None:
    """(name, count, state, guessed) when the table tracks progress, else None.

    The count column is the one whose cells are all N/M and whose header reads like "Tasks done";
    failing that, the first all-N/M column, and `guessed` says the choice was not the header's
    when there were several: a "Tests" column of 212/212 ahead of "Progress" 1/3 would otherwise
    draw a lane a third done as finished, with nothing to say so.

    The state column is the one headed State or Status, or failing that the first made only of
    recognised state words. A table of test results — "1204/1204" beside "PASS" — has an N/M
    column and a Status column, and is still not progress: its state column must hold at least
    one recognised state word.
    """
    width = len(table.header)
    columns = [[plain(row[c]) for row in table.rows] for c in range(width)]
    counts = [c for c in range(width)
              if any(columns[c]) and all(NM.match(v) for v in columns[c] if v)]
    if not counts:
        return None
    headed = [c for c in counts if COUNT_HEADER.match(plain(table.header[c]))]
    count = (headed or counts)[0]
    guessed = len(counts) > 1 and not headed
    headers = [plain(h).lower() for h in table.header]

    def recognised(c: int, headed: bool) -> bool:
        filled = [v for v in columns[c] if v]
        known = sum(1 for v in filled if state_of(v))
        if headed:
            return known > 0 or not filled
        return bool(filled) and known == len(filled)

    candidates = [c for c in range(width) if c != count]
    state = next((c for c in candidates if headers[c] in ("state", "status") and recognised(c, True)), None)
    if state is None:
        state = next((c for c in candidates if recognised(c, False)), None)
    if state is None:
        return None
    name = next((c for c in range(width) if c not in (count, state)), None)
    return name, count, state, guessed


# --- The task detail -------------------------------------------------------------------------

# An optional "## Tasks" section gives each progress row its card's text: a "### <row name>"
# heading, a one-line description under it, and a list of its tasks, each
# "- <id> <state>: <title>" with an optional note nested four spaces under it. The page draws it
# on the row's card and leaves the section out of the body. A board without it draws the cards
# with no task list.
TASKS_HEADING = re.compile(r"^##\s+Tasks\s*$", re.I)
TASK_HEADING = re.compile(r"^###\s+(.*?)\s*#*\s*$")
BULLET = re.compile(r"^( {0,3})[-*+]\s+(.*)$")
NESTED_BULLET = re.compile(r"^\s+[-*+]\s+(.*)$")
TASK_FORMAT = "write '- <id> <state>: <title>'"


def task_state(text: str) -> tuple[str, str, str] | None:
    """(class, the state word as written, the rest) for text that opens with a state word."""
    if text.startswith(CHECK_MARK):
        return "done", "done", text[len(CHECK_MARK):]
    for phrase, cls in PHRASES:
        m = re.match(r"(\*\*|__|\*|_|`)?(" + re.escape(phrase) + r")\1?(?![\w-])", text, re.I)
        if m:
            return cls, m.group(2), text[m.end():]
    return None


def section_span(lines: list[str], heading: re.Pattern) -> tuple[int, int] | None:
    """The lines of the section heading opens: its heading up to the next H1 or H2, or the end."""
    inside = fenced(lines)
    start = next((i for i, line in enumerate(lines) if not inside[i] and heading.match(line)), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if not inside[i] and TOP_HEADING.match(lines[i])),
               len(lines))
    return start, end


def task_details(lines: list[str]) -> tuple[list[Detail], list[str]]:
    """The entries of the "## Tasks" section, and a warning for every line that is not one.

    Line numbers are the file's own, so this reads the lines as written.
    """
    span = section_span(lines, TASKS_HEADING)
    if span is None:
        return [], []
    details: list[Detail] = []
    warnings: list[str] = []
    current: Detail | None = None
    task: TaskItem | None = None
    gap = False  # a blank line since the description's last line
    for i in range(span[0] + 1, span[1]):
        n, line = i + 1, lines[i]
        if not line.strip():
            gap = True
            continue
        heading = TASK_HEADING.match(line)
        bullet = BULLET.match(line)
        if heading:
            current, task, gap = Detail(plain(heading.group(1)), n), None, False
            details.append(current)
        elif HEADING.match(line):
            warnings.append(f"line {n}: under '## Tasks' a lane or phase is a '### <its name>' heading")
        elif current is None:
            warnings.append(f"line {n}: under '## Tasks' a '### <lane or phase>' heading comes first")
        elif bullet:
            m = re.match(r"(\S+)\s+(.*)$", bullet.group(2))
            state = task_state(m.group(2)) if m else None
            title = re.sub(r"^\s*(:|—|–|-)?\s*", "", state[2]) if state else ""
            if state is None or task_state(m.group(1)) is not None:
                warnings.append(f"line {n}: a task under '{current.heading}' needs an id and a state "
                                f"word; {TASK_FORMAT}")
                task = None
            elif not title:
                warnings.append(f"line {n}: task {m.group(1)} under '{current.heading}' has no title; "
                                f"{TASK_FORMAT}")
                task = None
            else:
                if any(t.id == m.group(1) for t in current.tasks):
                    warnings.append(f"line {n}: task {m.group(1)} is listed twice under '{current.heading}'")
                task = TaskItem(m.group(1), state[0], state[1], title, line=n)
                current.tasks.append(task)
        elif line.startswith((" ", "\t")) and current.tasks:
            nested = NESTED_BULLET.match(line)
            if task is not None and nested:  # a note; several are one line on the card
                task.note = f"{task.note} · {nested.group(1).strip()}" if task.note else nested.group(1).strip()
            elif task is not None and task.note:  # a line that carries on the note
                task.note += " " + line.strip()
            elif task is not None:  # or the title
                task.title += " " + line.strip()
        elif current.tasks:
            warnings.append(f"line {n}: text after the task list of '{current.heading}'; its "
                            f"description goes above the list")
        elif current.description and gap:
            warnings.append(f"line {n}: '{current.heading}' has a second paragraph; its description "
                            f"is one line")
        else:
            current.description = f"{current.description} {line.strip()}".strip()
            gap = False
    return details, warnings


# --- The time log ----------------------------------------------------------------------------

# One JSON object per line, appended by time_log.py at the moment of each event and never
# rewritten. Every record carries `logged`, the local time it was written; any other time in it
# (`at`, `since`, `first`, `last`) was taken from a record named when it was logged — a commit's
# author date, a message's time — never from memory.
TIME_LOG = "status-board.times.jsonl"
STAMP_FORMAT = "%Y-%m-%d %H:%M:%S"
TIME_HEADING = re.compile(r"^##\s+Time spent\s*$", re.I)
TOP_HEADING = re.compile(r"^#{1,2}\s")  # what ends a section that opens with an H2
NO_TIMES = "No timed work yet: the log starts at the first dispatch."


@dataclass
class Step:
    id: str
    title: str
    start: datetime.datetime
    done: datetime.datetime | None = None
    first_commit: datetime.datetime | None = None
    last_commit: datetime.datetime | None = None
    commits: int = 0
    note: str = ""


@dataclass
class Task:
    id: str
    title: str
    group: str  # the lane or phase it belongs to; "" for none
    start: datetime.datetime  # dispatched
    report: datetime.datetime | None = None  # its first commit or report
    done: datetime.datetime | None = None
    fix_rounds: int | None = None
    steps: dict[str, Step] = field(default_factory=dict)


@dataclass
class Stall:
    where: str  # a task's id, or a group's
    since: datetime.datetime  # the last record of activity before it
    until: datetime.datetime  # when it was found and logged
    what: str


@dataclass
class Times:
    groups: dict[str, str] = field(default_factory=dict)  # id -> name, in order of first appearance
    tasks: dict[str, Task] = field(default_factory=dict)  # in order of dispatch
    stalls: list[Stall] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # records that matched nothing logged before them
    began: datetime.datetime | None = None  # the first record's time


def stamp(text: object) -> datetime.datetime | None:
    """A YYYY-MM-DD HH:MM:SS time, or None for anything else."""
    if not isinstance(text, str):
        return None
    try:
        return datetime.datetime.strptime(text, STAMP_FORMAT)
    except ValueError:
        return None


def time_log_path(start: Path) -> Path | None:
    """The working tree's time log: in its own git dir, beside its page and its URL."""
    own = git_dir(start)
    return own / TIME_LOG if own is not None else None


def read_time_log(path: Path | None) -> tuple[list[dict], list[str]]:
    """The log's records in the order they were written, and a line for each one it skipped."""
    if path is None or not path.is_file():
        return [], []
    records, problems = [], []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            record = None
        if isinstance(record, dict) and stamp(record.get("logged")) is not None:
            records.append(record)
        else:
            problems.append(f"time log line {n} is not a stamped record; skipped")
    return records, problems


def fold_times(records: list[dict]) -> Times:
    """Replay the log's records, in order, into its groups, tasks, steps and stalls."""
    times = Times()
    for r in records:
        event, logged = r.get("event"), stamp(r["logged"])
        times.began = times.began or logged
        task = times.tasks.get(str(r.get("task")))
        step = task.steps.get(str(r.get("step"))) if task else None
        where = str(r.get("where"))
        if event == "group":
            times.groups[str(r.get("group", ""))] = str(r.get("name", ""))
        elif event == "start" and task is None:
            group = str(r.get("group", ""))
            times.groups.setdefault(group, "")
            times.tasks[str(r.get("task"))] = Task(str(r.get("task")), str(r.get("title", "")), group, logged)
        elif event == "report" and task is not None:
            task.report = task.report or stamp(r.get("at")) or logged  # the first one counts
        elif event == "done" and task is not None:
            task.done = stamp(r.get("at")) or logged  # a late-logged completion carries its own time
            if isinstance(r.get("fix_rounds"), int):
                task.fix_rounds = r["fix_rounds"]
        elif event == "step" and task is not None and step is None:
            task.steps[str(r.get("step"))] = Step(str(r.get("step")), str(r.get("title", "")), logged)
        elif event == "step-commits" and step is not None:
            step.first_commit, step.last_commit = stamp(r.get("first")), stamp(r.get("last"))
            step.commits = r.get("count") if isinstance(r.get("count"), int) else 0
        elif event == "step-done" and step is not None:
            step.done = logged
            step.note = str(r.get("note", step.note))
        elif (event == "idle" and (where in times.tasks or where in times.groups)
              and stamp(r.get("since")) is not None):
            times.stalls.append(Stall(where, stamp(r.get("since")), logged, str(r.get("what", ""))))
        else:
            times.problems.append(f"time log: a '{event}' record logged {r['logged']} matches nothing "
                                  f"logged before it; skipped")
    return times


def duration(seconds: float | None) -> str:
    """A span as the board shows it: hours and minutes from an hour up, minutes and seconds below."""
    if seconds is None:
        return "—"
    total = round(seconds)
    hours, rest = divmod(abs(total), 3600)
    minutes, secs = divmod(rest, 60)
    sign = "-" if total < 0 else ""
    return f"{sign}{hours}h {minutes:02d}m" if hours else f"{sign}{minutes}m {secs:02d}s"


def when(moment: datetime.datetime | None) -> str:
    return moment.strftime(STAMP_FORMAT) if moment else "—"


def table_cell(text: str) -> str:
    """Text for a table cell: one line, with its pipes escaped."""
    return " ".join(text.split()).replace("|", "\\|")


def task_spans(task: Task, now: datetime.datetime) -> tuple[float, float | None, float]:
    """(implement, review & fixes, total) in seconds. Running work counts to now; a task with no
    report is implementation throughout."""
    end = task.done or now
    implement = ((task.report or end) - task.start).total_seconds()
    review = (end - task.report).total_seconds() if task.report else None
    return implement, review, (end - task.start).total_seconds()


def covered(spans: list[tuple[datetime.datetime, datetime.datetime]]) -> float:
    """Seconds during which at least one of the spans was running."""
    total, reach = 0.0, None
    for begin, end in sorted(spans):
        if reach is None or begin > reach:
            total += (end - begin).total_seconds()
            reach = end
        elif end > reach:
            total += (end - reach).total_seconds()
            reach = end
    return total


def group_label(times: Times, group: str) -> str:
    name = times.groups.get(group, "")
    if not group:
        return name or "Ungrouped"
    return f"{group} · {name}" if name else group


def time_section(times: Times, now: datetime.datetime) -> str:
    """The board's "## Time spent" section, as Markdown, from the folded log.

    A row per lane or phase, a table of its tasks under each, a table of steps under every task
    that has them, and the idle stalls. Running work counts to now, which is stated only while
    something runs, so a finished run's section is the same at every render. None of its own
    columns is an N/M count, and render() never reads its tables as progress in any case: a log's
    ids and titles could still make one look like it.
    """
    now = now.replace(tzinfo=None)  # the log's times are local, with no offset
    out = ["## Time spent", ""]
    if not times.tasks:
        return "\n".join(out + [NO_TIMES]) + "\n"

    def label(group: str) -> str:
        return group_label(times, group)

    def idle(ids: set[str]) -> float | None:
        spans = [(s.until - s.since).total_seconds() for s in times.stalls if s.where in ids]
        return sum(spans) if spans else None

    def summary(name: str, tasks: list[Task], ids: set[str]) -> str:
        spans = [task_spans(t, now) for t in tasks]
        finished = [total for t, (_, _, total) in zip(tasks, spans) if t.done]
        reviews = [review for _, review, _ in spans if review is not None]
        wall = (max(t.done or now for t in tasks) - min(t.start for t in tasks)).total_seconds()
        running = " (running)" if len(finished) < len(tasks) else ""
        return (f"| {name}{running} | {len(finished)} | {duration(wall)} "
                f"| {duration(sum(implement for implement, _, _ in spans))} "
                f"| {duration(sum(reviews) if reviews else None)} "
                f"| {duration(sum(finished) / len(finished) if finished else None)} | {duration(idle(ids))} |")

    intro = ("From the time log, stamped as each event happened. *Implement* runs from a task's "
             "dispatch to its first commit or report, *review & fixes* from there to done, and *wall "
             "time* from the first dispatch to the last completion: less than their sum where work ran "
             "in parallel.")
    if any(t.done is None for t in times.tasks.values()):
        intro += f" Work still running counts to {when(now)}."
    out += [intro, ""]

    groups = {g: [t for t in times.tasks.values() if t.group == g] for g in times.groups}
    groups = {g: tasks for g, tasks in groups.items() if tasks}
    out += ["| Lane or phase | Finished | Wall time | Implement | Review & fixes | Mean per task | Idle |",
            "|---|---|---|---|---|---|---|"]
    for group, tasks in groups.items():
        out.append(summary(table_cell(label(group)), tasks, {group} | {t.id for t in tasks}))
    out.append(summary("**All**", list(times.tasks.values()), set(times.groups) | set(times.tasks)))

    for group, tasks in groups.items():
        out += ["", f"### {table_cell(label(group))}", "",
                "| Task | What | Started | Implement | Review & fixes | Total | Idle | Fix rounds |",
                "|---|---|---|---|---|---|---|---|"]
        for t in tasks:
            implement, review, total = task_spans(t, now)
            running = "" if t.done else " (running)"
            fix_rounds = "—" if t.fix_rounds is None else str(t.fix_rounds)
            out.append(f"| {table_cell(t.id)} | {table_cell(t.title)}{running} | {when(t.start)} "
                       f"| {duration(implement)} | {duration(review)} | {duration(total)} "
                       f"| {duration(idle({t.id}))} | {fix_rounds} |")
        for t in (t for t in tasks if t.steps):
            out += ["", f"**Task {table_cell(t.id)} by step**", "",
                    "| Step | What | Started | First commit | Last commit | Done | Took | Commits | Note |",
                    "|---|---|---|---|---|---|---|---|---|"]
            spans = []
            for s in t.steps.values():
                spans.append((s.start, s.done or now))
                running = "" if s.done else " (running)"
                out.append(f"| {table_cell(s.id)} | {table_cell(s.title)}{running} | {when(s.start)} "
                           f"| {when(s.first_commit)} | {when(s.last_commit)} | {when(s.done)} "
                           f"| {duration((spans[-1][1] - s.start).total_seconds())} | {s.commits} "
                           f"| {table_cell(s.note)} |")
            wall = (max(e for _, e in spans) - min(b for b, _ in spans)).total_seconds()
            busy = sum((e - b).total_seconds() for b, e in spans)
            union = covered(spans)
            commits = sum(s.commits for s in t.steps.values())
            parts = [f"{len(spans)} step{'s' if len(spans) != 1 else ''}, "
                     f"{commits} commit{'s' if commits != 1 else ''}",
                     f"wall time {duration(wall)}", f"step time {duration(busy)}"]
            if busy > union:
                parts.append(f"{duration(busy - union)} of it in parallel")
            if wall > union:
                parts.append(f"{duration(wall - union)} with no step running")
            out += ["", " · ".join(parts) + "."]

    if times.stalls:
        out += ["", "### Idle stalls", "", "| Where | From | To | Idle | What stalled |", "|---|---|---|---|---|"]
        for s in times.stalls:
            where = f"Task {s.where}" if s.where in times.tasks else label(s.where)
            out.append(f"| {table_cell(where)} | {when(s.since)} | {when(s.until)} "
                       f"| {duration((s.until - s.since).total_seconds())} | {table_cell(s.what)} |")
    return "\n".join(out) + "\n"


def time_section_span(lines: list[str]) -> tuple[int, int] | None:
    """The lines of the "## Time spent" section: its heading up to the next H1 or H2, or the end."""
    return section_span(lines, TIME_HEADING)


def with_time_section(text: str, section: str) -> str:
    """The board with its "## Time spent" section replaced by section, or added after the plan's
    section when it has none, or at the end without a plan. No other line changes."""
    lines = text.split("\n")
    new = section.rstrip("\n").split("\n") + [""]
    span = time_section_span(lines)
    if span is None:
        inside = fenced(lines)
        plan = next((i for i, line in enumerate(lines) if not inside[i] and PLAN.match(line)), None)
        at = len(lines) if plan is None else next(
            (i for i in range(plan + 1, len(lines)) if not inside[i] and TOP_HEADING.match(lines[i])),
            len(lines))
        if at and lines[at - 1].strip():
            new.insert(0, "")
        span = (at, at)
    start, end = span
    return "\n".join(lines[:start] + new + lines[end:])


def refresh_time_section(source: Path, section: str) -> str:
    """Rebuild the source's time section on disk, keeping its byte-order mark and line endings,
    and return its text as the renderer reads it."""
    raw = source.read_bytes()
    bom = codecs.BOM_UTF8 if raw.startswith(codecs.BOM_UTF8) else b""
    original = raw[len(bom):].decode("utf-8")
    crlf = "\r\n" in original
    text = original.replace("\r\n", "\n")
    updated = with_time_section(text, section)
    if updated != text:
        source.write_bytes(bom + (updated.replace("\n", "\r\n") if crlf else updated).encode("utf-8"))
    return updated


# --- The timeline figure ---------------------------------------------------------------------

KIND_NAMES = {"implement": "implement", "review": "review & fixes", "idle": "idle", "gap": "no step running"}
REVIEW_STEP = re.compile(r"review|fix", re.I)
TICK_STEPS = (60, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 604800, 2592000)
MAX_TICKS = 5
TIMELINE_SCRIPT = """\
<script>
document.querySelectorAll('.tl-task').forEach(function (bar) {
  ['mouseenter', 'focus', 'click'].forEach(function (name) {
    bar.addEventListener(name, function () {
      document.querySelector('.tl-readout').textContent = bar.getAttribute('aria-label');
    });
  });
});
</script>"""


# The page as written opens the timeline and folds every card. This brings each fold back as the
# viewer left it, keyed by the page's title and the fold's id, and unfolds whatever a link's
# #fragment names. It runs where it stands, after the folds and before the first paint, so nothing
# flickers. The memory is the viewer's own browser storage — cookies do not reach the artifact's
# frame — and every read and write may throw; the page then keeps its defaults.
FOLD_SCRIPT = """\
<script>
(function () {
  var prefix = 'status-board:' + %s + ':';
  document.querySelectorAll('details[data-fold]').forEach(function (fold) {
    var key = prefix + fold.id, saved = null;
    try { saved = localStorage.getItem(key); } catch (e) { saved = null; }
    if (saved === 'open') fold.open = true;
    if (saved === 'closed') fold.open = false;
    fold.addEventListener('toggle', function () {
      try { localStorage.setItem(key, fold.open ? 'open' : 'closed'); } catch (e) {}
    });
  });
  function reveal() {
    var target = location.hash && document.getElementById(location.hash.slice(1));
    if (!target) return;
    for (var e = target; e; e = e.parentElement) if (e.tagName === 'DETAILS') e.open = true;
    target.scrollIntoView({block: 'start'});
  }
  window.addEventListener('hashchange', reveal);
  reveal();
})();
</script>"""


def fold_script(title: str) -> str:
    """The script that restores the folds, with the page's title in its storage keys."""
    return FOLD_SCRIPT % json.dumps(title).replace("</", "<\\/")


def step_kind(step: Step) -> str:
    return "review" if REVIEW_STEP.search(f"{step.id} {step.title}") else "implement"


def timeline_segments(task: Task, stalls: list[Stall],
                      now: datetime.datetime) -> list[tuple[datetime.datetime, datetime.datetime, str]]:
    """What a task's time went on: ordered, non-overlapping (begin, end, kind) spans.

    Layers are painted in order, so a later one wins where they overlap: a task's own spans, or
    its steps with review over implement and a gap where no step ran, then its stalls.
    """
    end = task.done or now
    if task.steps:
        kinds = [(s, step_kind(s)) for s in task.steps.values()]
        layers = [(task.start, end, "gap")]
        for wanted in ("implement", "review"):
            layers += [(s.start, s.done or now, kind) for s, kind in kinds if kind == wanted]
    else:
        split = task.report or end
        layers = [(task.start, split, "implement"), (split, end, "review")]
    layers += [(s.since, s.until, "idle") for s in stalls if s.where == task.id]
    layers = [(max(b, task.start), min(e, end), k) for b, e, k in layers if max(b, task.start) < min(e, end)]

    points = sorted({p for b, e, _ in layers for p in (b, e)})
    out: list[tuple[datetime.datetime, datetime.datetime, str]] = []
    for begin, finish in zip(points, points[1:]):
        kind = next(k for b, e, k in reversed(layers) if b <= begin and finish <= e)
        if out and out[-1][2] == kind:
            out[-1] = (out[-1][0], finish, kind)
        else:
            out.append((begin, finish, kind))
    return out


def timeline_tracks(tasks: list[Task], now: datetime.datetime) -> list[list[Task]]:
    """Tasks by track: each, in order of start, on the first track where it overlaps nothing."""
    tracks: list[list[Task]] = []
    for task in sorted(tasks, key=lambda t: t.start):
        for track in tracks:
            if (track[-1].done or now) <= task.start:
                track.append(task)
                break
        else:
            tracks.append([task])
    return tracks


def task_readout(task: Task, stalls: list[Stall], now: datetime.datetime) -> str:
    """One line with a task's exact timings, and what the figure cannot show."""
    end = task.done or now
    parts = [f"{task.id} {plain(task.title)}".strip() + ("" if task.done else " (running)"),
             f"{when(task.start)} to {when(task.done) if task.done else 'now'}"]
    totals: dict[str, float] = {}
    for begin, finish, kind in timeline_segments(task, stalls, now):
        totals[kind] = totals.get(kind, 0) + (finish - begin).total_seconds()
    parts += [f"{name} {duration(totals[kind])}" for kind, name in KIND_NAMES.items() if kind in totals]
    if task.fix_rounds is not None:
        parts.append(f"{task.fix_rounds} fix round{'s' if task.fix_rounds != 1 else ''}")
    parts += [f"{s.id}: {s.note}" for s in task.steps.values() if s.note]
    parts += [f"stalled: {s.what}" for s in stalls
              if s.where in (task.id, task.group) and s.since < end and task.start < s.until]
    return " · ".join(parts)


def timeline(times: Times, now: datetime.datetime) -> str:
    """The figure: every lane on one clock, each task's bar split by what its time went on.

    Empty for a log with no tasks; the caller says so in a line of its own.
    """
    if not times.tasks:
        return ""
    now = now.replace(tzinfo=None)  # the log's times are local, with no offset
    tasks = list(times.tasks.values())
    begin = min(t.start for t in tasks)
    running = any(t.done is None for t in tasks)
    end = max([t.done or now for t in tasks] + [s.until for s in times.stalls])
    span = max((end - begin).total_seconds(), 1)

    def pct(moment: datetime.datetime) -> float:
        return 100 * (moment - begin).total_seconds() / span

    def bar(task: Task) -> str:
        text = html.escape(task_readout(task, times.stalls, now))
        spans = timeline_segments(task, times.stalls, now) or [(task.start, task.start, "implement")]
        segs = "".join(f'<span class="tl-seg {"idle" if kind == "gap" else kind}" '
                       f'style="flex-grow: {max((e - b).total_seconds(), 1):.0f};"></span>'
                       for b, e, kind in spans)
        left, right = pct(task.start), pct(task.done or now)
        cls = "tl-task" if task.done else "tl-task running"
        return (f'<button type="button" class="{cls}" style="left: {left:.3f}%; width: {right - left:.3f}%;" '
                f'title="{text}" aria-label="{text}">{segs}'
                f'<span class="tl-label">{html.escape(task.id)}</span></button>')

    def bands(group: str, lane: list[Task]) -> str:
        """A lane's own stalls, only where none of its tasks is running."""
        busy = sorted((t.start, t.done or now) for t in lane)
        out = []
        for stall in (s for s in times.stalls if s.where == group):
            free = stall.since
            for b, e in busy + [(stall.until, stall.until)]:
                if free < min(b, stall.until):
                    left, right = pct(free), pct(min(b, stall.until))
                    out.append(f'<span class="tl-band" style="left: {left:.3f}%; width: {right - left:.3f}%;" '
                               f'title="{html.escape(stall.what)}"></span>')
                free = max(free, e)
        return "".join(out)

    lanes = []
    for group in times.groups:
        lane = [t for t in tasks if t.group == group]
        wall = ""
        if lane:
            wall = duration((max(t.done or now for t in lane) - min(t.start for t in lane)).total_seconds())
        head = (f'<p class="lane-name">{html.escape(group_label(times, group))} '
                f'<span class="lane-count">{wall}</span></p>')
        if lane:
            rows = [f'<div class="tl-track">{bands(group, lane) if i == 0 else ""}'
                    + "".join(bar(t) for t in track) + "</div>"
                    for i, track in enumerate(timeline_tracks(lane, now))]
        else:
            rows = ['<div class="tl-track"><span class="tl-empty">not started</span></div>']
        lanes.append(f'<div class="tl-lane">{head}{"".join(rows)}</div>')

    step = next((s for s in TICK_STEPS if span / s <= MAX_TICKS), TICK_STEPS[-1])
    midnight = begin.replace(hour=0, minute=0, second=0)
    tick = midnight + datetime.timedelta(seconds=step * (int((begin - midnight).total_seconds()) // step + 1))
    dated = begin.date() != end.date()
    ticks, grid = [], []
    while tick <= end:
        left = pct(tick)
        if not (running and left > 92):  # the now label takes the right edge
            cls = "tl-tick first" if left < 8 else "tl-tick last" if left > 92 else "tl-tick"
            date = f"<small>{tick.strftime('%m-%d')}</small>" if dated else ""
            ticks.append(f'<span class="{cls}" style="left: {left:.3f}%;">{date}{tick.strftime("%H:%M")}</span>')
            grid.append(f'<span class="tl-grid" style="left: {left:.3f}%;"></span>')
        tick += datetime.timedelta(seconds=step)
    if running:
        ticks.append('<span class="tl-tick last" style="left: 100%;">now</span>')
        grid.append('<span class="tl-grid now" style="left: 100%;"></span>')

    total = duration(span) + (" so far" if running else "")
    separator = "\n        "
    return f"""    <details class="timeline" id="timeline" data-fold open aria-label="Time per lane and task">
      <summary><span class="headline">Timeline&nbsp;· {total}</span></summary>
      <div class="tl-plot">
        {"".join(grid)}
        {separator.join(lanes)}
      </div>
      <div class="tl-axis">{"".join(ticks)}</div>
      <ul class="ladder-legend">
        <li><span class="swatch implement"></span>implement</li><li><span class="swatch review"></span>review &amp; fixes</li><li><span class="swatch idle"></span>idle</li>
      </ul>
      <p class="tl-readout" aria-live="polite">Tap a task for its timings.</p>
    </details>
{TIMELINE_SCRIPT}"""


# --- Rendering -------------------------------------------------------------------------------


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", plain(text).lower()).strip("-")


def meter(r: Row) -> str:
    """A row's progress under its name: a rung per task, the next one coloured by the row's state,
    or one continuous bar for a row of more tasks than fit as rungs."""
    if r.total > MAX_RUNGS:
        pct = 0 if r.total == 0 else min(100, round(100 * r.done / r.total))
        extra = " blocked" if r.state == "blocked" else ""
        return (f'<span class="bar{extra}" aria-hidden="true"><span class="bar-fill" '
                f'style="width: {pct}%;"></span></span>')
    rungs = []
    for i in range(r.total):
        if i < r.done:
            cls = "done"
        elif i == r.done and r.state in ("running", "blocked"):
            cls = r.state
        else:
            cls = "todo"
        rungs.append(f'<span class="rung {cls}"></span>')
    return (f'<span class="meter" aria-hidden="true" style="grid-template-columns: '
            f'repeat({max(r.total, 1)}, minmax(0, 1fr));">' + "".join(rungs) + "</span>")


# --- Decisions and follow-ups ---------------------------------------------------------------

# "**Decisions:**" in the plan's section and "## Key rulings" are one card, newest first;
# "## Follow-ups" is another. Each is a list, and every item reaches its card: a long one shows
# its first LONG_KEEP and folds the rest behind a line that says how many, never drops them.
DECISIONS_LABEL = re.compile(r"^\*\*Decisions:\*\*\s*$", re.I)
RULINGS_HEADING = re.compile(r"^##\s+Key rulings\s*$", re.I)
FOLLOW_UPS_HEADING = re.compile(r"^##\s+Follow-?ups\s*$", re.I)
ENTRY_STAMP = re.compile(r"^([*_]{0,2})(\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?)\1(?:\s*\([^)]*\))?\s*[:—–-]?\s*")
LONG_KEEP = 5


@dataclass
class Entry:
    """A decision, a ruling or a follow-up: one list item, its sub-items its notes."""
    text: str  # Markdown
    notes: list[str] = field(default_factory=list)
    stamp: str = ""  # YYYY-MM-DD HH:MM[:SS], when the item opens with one
    order: int = 0  # its place in the file


def list_entries(lines: list[str], start: int, end: int) -> tuple[list[Entry], set[int]]:
    """The items of the list that opens at or after start, up to end, and the lines they took.

    A top-level item is an entry; an item nested under it is a note; any other indented line
    carries on the entry or its last note. The list ends at the first line that is none of these.
    """
    entries: list[Entry] = []
    taken: set[int] = set()
    i = start
    while i < end and not lines[i].strip():
        i += 1
    while i < end:
        line = lines[i]
        top = LIST_ITEM.match(line) and not line.startswith(" " * 4)
        nested = NESTED_BULLET.match(line)
        if not line.strip():
            following = next((j for j in range(i + 1, end) if lines[j].strip()), None)
            if following is None or not (LIST_ITEM.match(lines[following])
                                         or lines[following].startswith((" ", "\t"))) or not entries:
                break
        elif top:
            entries.append(Entry(LIST_ITEM.sub("", line, count=1).strip(), order=len(entries)))
        elif entries and nested:
            entries[-1].notes.append(nested.group(1).strip())
        elif entries and line.startswith((" ", "\t")):
            if entries[-1].notes:
                entries[-1].notes[-1] += " " + line.strip()
            else:
                entries[-1].text += " " + line.strip()
        else:
            break
        taken.add(i)
        i += 1
    for e in entries:
        m = ENTRY_STAMP.match(e.text)
        if m:
            e.stamp, e.text = m.group(2), e.text[m.end():]
    return entries, taken


def section_entries(lines: list[str], heading: re.Pattern) -> tuple[list[Entry], set[int]]:
    """A section's list and the lines it took, its heading among them when nothing else is left."""
    span = section_span(lines, heading)
    if span is None:
        return [], set()
    entries, taken = list_entries(lines, span[0] + 1, span[1])
    rest = [i for i in range(span[0] + 1, span[1]) if i not in taken and lines[i].strip()]
    if not rest:
        taken |= set(range(*span))
    return entries, taken


def decision_entries(lines: list[str], plan_line: int | None) -> tuple[list[Entry], set[int]]:
    """The plan's "**Decisions:**" list and "## Key rulings", newest first, and the lines they took.
    Entries with no time keep their order, after the dated ones."""
    entries: list[Entry] = []
    taken: set[int] = set()
    inside = fenced(lines)
    if plan_line is not None:
        end = next((i for i in range(plan_line + 1, len(lines)) if not inside[i] and TOP_HEADING.match(lines[i])),
                   len(lines))
        label = next((i for i in range(plan_line + 1, end) if not inside[i] and DECISIONS_LABEL.match(lines[i])),
                     None)
        if label is not None:
            entries, taken = list_entries(lines, label + 1, end)
            taken.add(label)
    rulings, more = section_entries(lines, RULINGS_HEADING)
    entries += rulings
    for n, e in enumerate(entries):
        e.order = n
    dated = sorted((e for e in entries if e.stamp), key=lambda e: (e.stamp, e.order), reverse=True)
    return dated + [e for e in entries if not e.stamp], taken | more


def entry_row(e: Entry, dated: bool) -> str:
    when = f"{e.stamp[5:10]} {e.stamp[11:16]}" if e.stamp else "—"
    column = f'<span class="tn">{when}</span>' if dated else '<span class="tn" aria-hidden="true">•</span>'
    notes = "".join(f'<span class="tnote">{inline(n)}</span>' for n in e.notes)
    return f"<li>{column}<span class=\"tt\">{inline(e.text)}{notes}</span></li>"


def entries_card(key: str, name: str, count: str, desc: str, entries: list[Entry], dated: bool) -> str:
    """A folded card of entries; past LONG_LIST, the ones after the first LONG_KEEP fold behind a
    nested line, so every one stays on the page without a script."""
    rows = [entry_row(e, dated) for e in entries]
    kind = "tasks entries" if dated else "tasks entries undated"
    body = f'<ol class="{kind}">' + "".join(rows[:LONG_KEEP if len(rows) > LONG_LIST else None]) + "</ol>"
    if len(rows) > LONG_LIST:
        body += (f'<details class="earlier"><summary>{len(rows) - LONG_KEEP} earlier'
                 f'<span class="show">&nbsp;· show all</span><span class="hide">&nbsp;· hide</span></summary>'
                 f'<ol class="{kind}">' + "".join(rows[LONG_KEEP:]) + "</ol></details>")
    desc_html = f'<span class="pdesc">{desc}</span>' if desc else ""
    return (f'      <details class="phase list" id="{key}" data-fold><summary><span class="pname">{name}</span>'
            f'<span class="count">{count}</span>{desc_html}</summary><div class="pbody">{body}</div></details>')


def card_name(r: Row) -> str:
    """A card's name: "P4: Fast interpreter" as its id, P4, then its name; a name with no colon
    is all name."""
    markup = r.markup or html.escape(r.name)
    pid, colon, rest = markup.partition(": ")
    if not colon or not rest.strip():
        return inline(markup)
    return f'<span class="pid">{inline(pid)}</span> {inline(rest)}'


def badge(cls: str, label: str) -> str:
    return f'<span class="badge {cls}">{html.escape(label)}</span>'


TASK_MARKS = {"done": "✓", "running": "●", "blocked": "●", "queued": "○"}
# A list longer than LONG_LIST folds away the done tasks it opens with, but the last KEEP_DONE of
# them, when that hides at least MIN_EARLIER: the reader sees where the lane is, not where it began.
LONG_LIST = 8
KEEP_DONE = 2
MIN_EARLIER = 3


def task_row(key: str, t: TaskItem) -> str:
    note = f'<span class="tnote">{inline(t.note)}</span>' if t.note else ""
    return (f'<li id="{key}-t{slug(t.id) or "x"}" class="{t.state}"><span class="tn">'
            f'<span class="mark" aria-hidden="true">{TASK_MARKS[t.state]}</span>{html.escape(t.id)}</span>'
            f'<span class="tt">{inline(t.title)} {badge(t.state, t.label)}{note}</span></li>')


def task_list(key: str, tasks: list[TaskItem]) -> str:
    """The card's tasks; a long list's opening run of done ones folded behind a line that says so."""
    opening = next((i for i, t in enumerate(tasks) if t.state != "done"), len(tasks))
    hidden = opening - KEEP_DONE if len(tasks) > LONG_LIST else 0
    out = ""
    if hidden >= MIN_EARLIER:
        out = (f'<details class="earlier"><summary>{hidden} earlier tasks done'
               f'<span class="show">&nbsp;· show all</span><span class="hide">&nbsp;· hide</span></summary>'
               '<ol class="tasks">' + "".join(task_row(key, t) for t in tasks[:hidden]) + "</ol></details>")
        tasks = tasks[hidden:]
    return out + '<ol class="tasks">' + "".join(task_row(key, t) for t in tasks) + "</ol>"


def cards(rows: list[Row]) -> str:
    """A card per progress row: its name, N/M, state and meter, and — folded until the reader
    opens it — the row's other columns and its task list. Every card starts folded; the page's
    script reopens the ones this viewer left open."""
    out, group, keys = [], None, set()
    grouped = len({r.group for r in rows}) > 1
    for r in rows:
        if grouped and r.group != group:
            group = r.group
            out.append(f'      <p class="ladder-group">{html.escape(group or "Progress")}</p>')
        key = base = "phase-" + (slug(r.name) or "row")
        suffix = 1
        while key in keys:
            suffix += 1
            key = f"{base}-{suffix}"
        keys.add(key)
        detail = r.detail or Detail(r.name, 0)
        remark = f' <span class="premark">{inline(r.remark)}</span>' if r.remark else ""
        desc = f'<span class="pdesc">{inline(detail.description)}</span>' if detail.description else ""
        head = (f'<span class="pname">{card_name(r)}</span>'
                f'<span class="count">{r.done}/{r.total}</span>'
                f'<span class="pstate">{badge(r.state if r.state != "other" else "queued", r.label)}{remark}</span>'
                f'{desc}{meter(r)}')
        extras = [f"<b>{html.escape(plain(h))}:</b> {inline(cell)}" for h, cell in r.extras if plain(cell)]
        body = [f'<p class="meta">{" · ".join(extras)}</p>'] if extras else []
        if detail.tasks:
            body.append(task_list(key, detail.tasks))
        if body:
            out.append(f'      <details class="phase {r.state}" id="{key}" data-fold><summary>{head}</summary>'
                       f'<div class="pbody">{"".join(body)}</div></details>')
        else:  # nothing to unfold
            out.append(f'      <div class="phase {r.state}" id="{key}"><div class="phead">{head}</div></div>')
    return "\n".join(out)


def short(name: str) -> str:
    """"Cache: content-hash keys" -> "Cache": the caption names lanes, not their descriptions."""
    return name.split(": ")[0]


def timestamp_warnings(lines: list[str]) -> list[str]:
    """Where a date and time is written without its seconds, or a dated entry without its time.

    Every time on the board is a full YYYY-MM-DD HH:MM:SS, so two entries made in the same
    minute keep their order and a reader can match an entry to a log line or a commit. The
    stamp line has its own warning and is skipped here; so are code fences.
    """
    warnings: list[str] = []
    for n, (line, inside) in enumerate(zip(lines, fenced(lines)), 1):
        if inside or UPDATED.match(line):
            continue
        for m in MINUTE_ONLY.finditer(line):
            warnings.append(f"line {n}: '{m.group(0)}' has no seconds; write YYYY-MM-DD HH:MM:SS")
        if DATED_ITEM.match(line):
            warnings.append(f"line {n}: a dated entry without its time; write YYYY-MM-DD HH:MM:SS")
    return warnings


def render(text: str, *, title: str | None = None, source_name: str = "STATUS.md",
           now: datetime.datetime | None = None, standalone: bool = False,
           times: Times | None = None) -> Board:
    if markdown is None:
        sys.exit(MARKDOWN_MISSING)
    # Line numbers in warnings are the file's own, so the nesting check reads it before the
    # blank lines that let a list or a table follow a paragraph line are put in.
    original = text.split("\n")
    warnings = nested_list_warnings(original) + timestamp_warnings(original)
    lines = separate_blocks(original)

    # The progress tables: collect their rows, each drawn as a card in the table's place. The time
    # section's tables are generated timings, never progress, whatever a log's ids and titles say,
    # and a table under "## Tasks" is not progress either.
    rows: list[Row] = []
    progress_tables: set[int] = set()
    count_nouns, row_nouns = set(), set()
    timings = time_section_span(lines) or (0, 0)
    detail_lines = section_span(lines, TASKS_HEADING) or (0, 0)
    for table in find_tables(lines):
        generated = timings[0] <= table.start < timings[1] or detail_lines[0] <= table.start < detail_lines[1]
        columns = None if generated else progress_columns(table)
        if columns is None:
            continue
        name_col, count_col, state_col, guessed = columns
        count_header = plain(table.header[count_col])
        if guessed:
            where = f"the table under '{table.group}'" if table.group else "a table"
            warnings.append(f"{where} has several N/M columns and none headed like 'Tasks done'; "
                            f"counting '{count_header}'")
        m = COUNT_HEADER.match(count_header)
        count_nouns.add(m.group(1).lower() if m else "tasks")
        row_nouns.add(plain(table.header[name_col]) if name_col is not None else "")
        for k, cells in enumerate(table.rows):
            nm = NM.match(plain(cells[count_col]))
            if nm is None:
                continue
            done, total = int(nm.group(1)), int(nm.group(2))
            name = plain(cells[name_col]) if name_col is not None else f"Row {k + 1}"
            state = state_of(cells[state_col])
            if done > total:
                warnings.append(f"{name}: {done}/{total} counts more tasks done than there are")
            extras = [(table.header[c], cells[c]) for c in range(len(cells))
                      if c not in (name_col, count_col, state_col)]
            if state is None:
                warnings.append(f"{name}: state '{plain(cells[state_col])}' is not one this page "
                                f"knows; it is drawn as queued")
                cls, finished_as, label = "other", "", plain(cells[state_col])
            else:
                cls, phrase = state
                finished_as = phrase if cls == "done" else ""
                label = {"": "queued", CHECK_MARK: "done"}.get(phrase, phrase)
            markup = cells[name_col] if name_col is not None else name
            said = task_state(cells[state_col].strip()) if state else None
            remark = re.sub(r"^[\s:—–-]+", "", said[2]) if said else ""
            rows.append(Row(name, done, total, cls, finished_as, table.group, label, extras,
                            markup=markup, remark=remark))
        # Its cards carry every column of the table, so the body does not repeat it.
        progress_tables.update(range(table.start, table.start + 2 + len(table.rows)))

    # The task detail: each "### <row>" under "## Tasks" goes to the card of the row it names, by
    # its full name or the short one before its colon.
    details, detail_warnings = task_details(original)
    warnings += detail_warnings
    for d in details:
        named = [r for r in rows if plain(r.name).lower() == d.heading.lower()]
        named = named or [r for r in rows if short(plain(r.name)).lower() == d.heading.lower()]
        if len(named) != 1:
            warnings.append(f"line {d.line}: '### {d.heading}' under '## Tasks' names "
                            + ("no row of a progress table" if not named else
                               f"{len(named)} rows of the progress tables; name it in full"))
            continue
        r = named[0]
        if r.detail is not None:
            warnings.append(f"line {d.line}: '{r.name}' has a second entry under '## Tasks'")
            continue
        r.detail = d
        finished = sum(1 for t in d.tasks if t.state == "done")
        if d.tasks and (finished, len(d.tasks)) != (r.done, r.total):
            warnings.append(f"line {d.line}: '{d.heading}' lists {finished} of {len(d.tasks)} tasks "
                            f"done, but its row says {r.done}/{r.total}")

    # The masthead: title, the Last-updated stamp, and the headline.
    h1 = next((i for i, line in enumerate(lines) if re.match(r"#\s", line)), None)
    stamp_line = next((i for i, line in enumerate(lines) if UPDATED.match(line)), None)
    eyebrow = (plain(HEADING.match(lines[h1]).group(2)) if h1 is not None else "") or "Status"
    updated = UPDATED.match(lines[stamp_line]).group(1) if stamp_line is not None else ""
    if stamp_line is None:
        warnings.append("no **Last updated:** line; the page says so")
    elif not STAMP.match(updated):
        warnings.append(f"Last updated '{updated}' is not YYYY-MM-DD HH:MM:SS")

    # The page's title is what the work in this tree is about: the current plan's goal, with the
    # paragraph under it beside it. The H1 names the project and the tree, above both.
    plan_line, summary_lines = plan_section(lines)
    goal = PLAN.match(lines[plan_line]).group(1) if plan_line is not None else ""
    goal = goal[:1].upper() + goal[1:] if goal[:1].islower() else goal
    summary = " ".join(lines[i].strip() for i in summary_lines)
    if plan_line is None:
        warnings.append("no '## Current plan: <goal>' heading; the page has no title saying what "
                        "the work is about")
    elif not summary:
        warnings.append("no summary paragraph right under '## Current plan:'; the title stands "
                        "alone with nothing to say more about the work")

    if rows:
        done = sum(r.done for r in rows)
        total = sum(r.total for r in rows)
        finished = [r for r in rows if r.state == "done"]
        landed = finished and all(r.finished_as in ("landed", "merged") for r in finished)
        count_noun = count_nouns.pop() if len(count_nouns) == 1 else "tasks"
        row_noun = plural(row_nouns.pop()) if len(row_nouns) == 1 else "lanes"
        headline = (f"{done} of {total} {count_noun} done · {len(finished)} of {len(rows)} "
                    f"{row_noun} {'landed' if landed else 'done'}")
    else:
        headline = plain(goal) or eyebrow

    # The body: everything but the H1, the preamble under it and the stamp, which the masthead
    # carries. The preamble is dropped only when no heading sits between it and the stamp.
    # The time section stays in the file; on the page the timeline figure stands for it.
    decisions, decision_lines = decision_entries(lines, plan_line)
    follow_ups, follow_up_lines = section_entries(lines, FOLLOW_UPS_HEADING)
    lists = []
    if decisions:
        newest = max((e.stamp for e in decisions if e.stamp), default="")
        lists.append(entries_card("decisions", "Decisions", str(len(decisions)),
                                  f"newest {newest[5:10]} {newest[11:16]}" if newest else "", decisions,
                                  dated=True))
    if follow_ups:
        lists.append(entries_card("follow-ups", "Follow-ups", f"{len(follow_ups)} open", "", follow_ups,
                                  dated=False))
    lists_html = ('    <div class="phases lists">\n' + "\n".join(lists) + "\n    </div>") if lists else ""
    drop = (set(range(*timings)) | set(range(*detail_lines)) | progress_tables | decision_lines
            | follow_up_lines)
    if h1 is not None:
        drop.add(h1)
    if stamp_line is not None:
        drop.add(stamp_line)
        if h1 is not None and h1 < stamp_line and not any(
                HEADING.match(line) for line in lines[h1 + 1:stamp_line]):
            drop.update(range(h1 + 1, stamp_line))
    if plan_line is not None:
        drop.update(summary_lines)
        rest = next((line for i, line in enumerate(lines)
                     if i > plan_line and i not in drop and line.strip()), "")
        heading = HEADING.match(rest)
        if not rest or (heading and len(heading.group(1)) <= 2):
            drop.add(plan_line)  # nothing left in the section but what the masthead now shows
        else:
            lines[plan_line] = "## Plan"
    body_md = "\n".join(line for i, line in enumerate(lines) if i not in drop)

    body = markdown.markdown(body_md, extensions=MARKDOWN_EXTENSIONS)
    body = body.replace("<table>", '<div class="table-wrap"><table>').replace("</table>", "</table></div>")
    for word, cls in LEADS:
        body = body.replace(f"<strong>{word}:</strong>", f'<br><strong class="lead {cls}">{word}</strong>')
    body = body.replace("<p><br>", "<p>")

    now = now or datetime.datetime.now().astimezone()
    offset = now.strftime("%z") or "+0000"
    generated = f"{now.strftime('%Y-%m-%d %H:%M:%S')} (UTC{offset[:3]}:{offset[3:]})"
    figure = (timeline(times, now) if times else "") or f'    <p class="note no-times">{html.escape(NO_TIMES)}</p>'
    updated_html = (inline(updated) if updated
                    else f'<span class="missing">not stated in {html.escape(source_name)}</span>')

    # A line that wraps at the dot keeps it at the end of the first line, not the start of the next.
    headline_html = html.escape(headline).replace(" · ", "&nbsp;· ")

    if rows:
        running = [short(r.name) for r in rows if r.state == "running"]
        blocked = [short(r.name) for r in rows if r.state == "blocked"]
        caption = f'In progress: <strong>{html.escape(", ".join(running) or "none")}</strong>'
        if blocked:
            caption += f' · Blocked: <strong>{html.escape(", ".join(blocked))}</strong>'
        legend = ['<li><span class="swatch done"></span>done</li>',
                  '<li><span class="swatch running"></span>current task</li>']
        if blocked:
            legend.append('<li><span class="swatch blocked"></span>blocked</li>')
        legend.append('<li><span class="swatch todo"></span>to do</li>')
        legend_html = "".join(legend)
        # The progress headline sits with the cards it sums, unless no goal took the title from it.
        headline_p = f'      <p class="headline">{headline_html}</p>\n' if goal else ""
        progress = f"""    <section class="ladder-block" aria-label="Progress">
{headline_p}      <p class="ladder-caption">{caption}</p>
      <div class="phases">
{cards(rows)}
      </div>
      <ul class="ladder-legend">
        {legend_html}
      </ul>
    </section>"""
    else:
        progress = ('    <p class="note">No progress table: a card per lane or phase is drawn from a '
                    'table with an N/M column and a State column.</p>')

    if goal:
        title_html = f"    <h1>{inline(goal)}</h1>"
        if summary:
            title_html += f'\n    <p class="lede">{inline(summary)}</p>'
    else:
        title_html = f"    <h1>{headline_html}</h1>"
    page_title = title or plain(goal) or eyebrow
    description = (plain(summary) if summary
                   else f"{page_title}: progress, what is running now, and what is next.")
    head = f"""<title>{html.escape(page_title)}</title>
<meta name="description" content="{html.escape(description)}">
<meta name="claude:viewport-fit-sides" content="cover">
{FONT_LINKS}
<style>
{THEME}
{LAYOUT}</style>"""

    content = f"""<div class="page">
  <header class="masthead">
    <p class="eyebrow">{html.escape(eyebrow)}</p>
{title_html}
    <p class="updated"><b>Last updated</b>{updated_html}<br><small>Page generated {generated}</small></p>
{progress}
{lists_html}
{figure}
{fold_script(page_title) if "data-fold" in progress + lists_html + figure else ""}
  </header>

  <main>
{body}
  </main>

  <footer>Generated from the local <code>{html.escape(source_name)}</code>, which is never committed; republished after every change.</footer>
</div>
"""

    if standalone:
        page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
{head}
</head>
<body>
{content}</body>
</html>
"""
    else:
        page = f"{head}\n\n{content}"
    return Board(page_title, headline, rows, page, warnings, goal=goal, summary=summary)


# --- Where things live -----------------------------------------------------------------------


def git(*args: str, cwd: Path) -> str | None:
    """Stdout of a git command, or None when it fails or git is missing."""
    try:
        result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return result.stdout.strip()


def git_dir(start: Path, which: str = "--absolute-git-dir") -> Path | None:
    """The working tree's own git dir, or with "--git-common-dir" the one its worktrees share."""
    out = git("rev-parse", which, cwd=start)
    if not out:
        return None
    path = Path(out)
    return (path if path.is_absolute() else start / path).resolve()


def default_source(start: Path) -> Path | None:
    """STATUS.md at the root of the working tree that start is in: each worktree has its own."""
    top = git("rev-parse", "--show-toplevel", cwd=start)
    return Path(top) / "STATUS.md" if top else None


def default_output(source: Path) -> Path:
    own = git_dir(source.resolve().parent)
    if own is not None:
        return own / "status-board.html"
    digest = hashlib.sha1(str(source.resolve()).encode("utf-8")).hexdigest()[:8]
    return Path(tempfile.gettempdir()) / f"status-board-{digest}.html"


# The URL lives in the working tree's own git dir, beside its page: `git config --local` is shared
# by every worktree, so a URL kept there sends every worktree's board to one page. Before boards
# were per worktree the URL was `git config --local status-board.url`; that one belonged to the
# board at the main working tree's root, so the main tree still reads it until it remembers a URL.
LEGACY_URL_KEY = "status-board.url"


def is_main_worktree(start: Path) -> bool:
    return git_dir(start) == git_dir(start, "--git-common-dir")


def remembered_url(start: Path) -> str | None:
    own = git_dir(start)
    if own is None:
        return None
    path = own / "status-board.url"
    if path.is_file():
        return path.read_text(encoding="utf-8").strip() or None
    if is_main_worktree(start):
        return git("config", "--local", "--get", LEGACY_URL_KEY, cwd=start) or None
    return None


def remember_url(start: Path, url: str) -> Path | None:
    own = git_dir(start)
    if own is None:
        return None
    path = own / "status-board.url"
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(url + "\n")
    if is_main_worktree(start):
        git("config", "--local", "--unset", LEGACY_URL_KEY, cwd=start)  # one place for the URL
    return path


def committable(path: Path) -> bool:
    """True when the path sits in a working tree and nothing ignores it."""
    parent = path.parent
    if not parent.is_dir() or git("rev-parse", "--show-toplevel", cwd=parent) is None:
        return False
    return git("check-ignore", "-q", str(path), cwd=parent) is None


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    parser = argparse.ArgumentParser(description="Render STATUS.md into a phone-friendly status page.")
    parser.add_argument("--source", help="the status file (default: STATUS.md at the working tree's root)")
    parser.add_argument("--output", help="where to write the page (default: <git dir>/status-board.html)")
    parser.add_argument("--title", help="the page title (default: the current plan's goal, else the H1)")
    parser.add_argument("--standalone", action="store_true",
                        help="write a complete HTML document for opening from disk")
    parser.add_argument("--time-log", help=f"the time log (default: <git dir>/{TIME_LOG})")
    parser.add_argument("--url", action="store_true", help="print the working tree's remembered page URL")
    parser.add_argument("--remember-url", metavar="URL", help="remember URL as the working tree's page")
    args = parser.parse_args(argv)

    if args.url or args.remember_url is not None:
        if git("rev-parse", "--show-toplevel", cwd=Path.cwd()) is None:
            print("error: not inside a git working tree", file=sys.stderr)
            return 1
        if args.url:
            print(remembered_url(Path.cwd()) or "(none yet; the first publish creates it)")
            return 0
        url = args.remember_url.strip()
        if not url or any(c.isspace() for c in url):
            print(f"error: {args.remember_url!r} is not a URL", file=sys.stderr)
            return 1
        print(f"remembered {url} in {remember_url(Path.cwd(), url)}")
        return 0

    if markdown is None:
        print(MARKDOWN_MISSING, file=sys.stderr)
        return 1

    source = Path(args.source) if args.source else default_source(Path.cwd())
    if source is None:
        print("error: not inside a git repository; pass --source", file=sys.stderr)
        return 1
    if not source.is_file():
        print(f"error: {source}: no such file", file=sys.stderr)
        return 1

    # The time section is rebuilt from the log at every render, so the board's timings are never
    # older than the page; running work counts to the same second as "Page generated".
    now = datetime.datetime.now().astimezone()
    log = Path(args.time_log) if args.time_log else time_log_path(source.resolve().parent)
    records, problems = read_time_log(log)
    times = fold_times(records)
    text = refresh_time_section(source, time_section(times, now))
    board = render(text, title=args.title, source_name=source.name, now=now, standalone=args.standalone,
                   times=times)
    board.warnings += problems + times.problems

    output = Path(args.output) if args.output else default_output(source)
    output.parent.mkdir(parents=True, exist_ok=True)
    with open(output, "w", encoding="utf-8", newline="\n") as f:
        f.write(board.page)

    if committable(output):
        board.warnings.append(f"{output} is inside a working tree and not ignored; it could be committed")
    for warning in board.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    # ASCII separators: this line is read through whatever code page the calling shell pipes in.
    progress = f"{len(board.rows)} progress rows" if board.rows else "no progress table"
    timed = (f"{len(times.tasks)} timed task{'s' if len(times.tasks) != 1 else ''}" if times.tasks
             else "no timed work")
    headline = board.headline.replace(" · ", ", ")
    print(f"wrote {output} ({len(board.page.encode('utf-8'))} bytes; {progress}; {timed}; {headline})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
