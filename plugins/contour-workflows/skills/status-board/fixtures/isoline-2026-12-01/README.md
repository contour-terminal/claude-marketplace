# Import acceptance fixture: Isoline, 2026-12-01

A trimmed copy of a real run's files, as `board.py import` finds them (design §11, §12):

- `plans/` — the roadmap and its cross-plan notes, the plans of P1 (landed, no log), P5 (log ids
  offset from plan ids), P7 (a task blocked on another phase), P12 (a blocked phase), P15 with
  P15a (a plan superseded by its split) and P19 (letter ids, partly merged), cut to their titles and
  `### Task` headings; one rulings file; one file that is not a plan.
- `projects/*/.superpowers/sdd/*/progress.md` — their SDD ledgers, two of them for P5 (a parallel
  lane's copy), cut to status, blocker, ruling and handover lines.
- `times.jsonl` — the 1.x time log's lines for those groups, up to 2026-12-01 17:10:00.
- `STATUS.md` — the 1.x board cut to its progress table, decisions, key rulings and follow-ups.
- `gh/` — recorded `gh pr list` / `gh pr view` JSON for isoline#1, #22, #23 and #32, served by a
  fake `gh` the self-test puts on PATH.
- `rows.golden` — the rendered page's collapsed rows (`STATUS_BOARD_UPDATE_GOLDEN=1` rewrites it).

Home directories are written as `~`. The self-test copies the fixture to a temp directory and pins
every file's mtime before importing it, so undated ledger lines resolve the same way on every run.
