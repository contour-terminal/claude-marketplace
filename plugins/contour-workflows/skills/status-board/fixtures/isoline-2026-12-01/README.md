# Import acceptance fixture: Isoline, 2026-12-01

A trimmed copy of a real run's files, as `board.py import` finds them (design §11, §12):

- `plans/` — the roadmap and its cross-plan notes, the plans of P1 (landed, no log), P5 (log ids
  offset from plan ids, parts 2a/2b of Task 2, a final review running Task 20), P5b (only Task 1
  merged, by PR #28), P6 (Task 15 in progress, its part 2 waiting on P5), P7 (a task blocked on
  another phase, a `DONE <sha>` report line), P12 (a blocked phase), P15 with P15a (a plan
  superseded by its split), P17a (Units A and B1 merged as PRs #9 and #12), P19 (letter ids,
  partly merged), P20 (one plan for the roadmap rows P20a and P20b) and P21 (Tasks 0–14 on master
  now, 15–21 after P4–P8 and P12; a rebase step running), cut to their titles, `Task` headings, unit lines and commit lines; one rulings
  file; one file that is not a plan.
- `projects/*/.superpowers/sdd/*/progress.md` — their SDD ledgers, two of them for P5 (a parallel
  lane's copy), cut to status, blocker, ruling and handover lines; and two ledgers of another run
  (`projects/contour/`) that `--match` must skip.
- `times.jsonl` — the 1.x time log's lines for those groups and the VF and FIX side lanes, up to
  2026-12-01 17:10:00 (for P5b, P6, P17, P20, P21, VF and FIX only their task events, no steps, to
  keep the page within its budget).
- `STATUS.md` — the 1.x board cut to its progress table (side-lane rows included), decisions, key
  rulings and follow-ups.
- `gh/` — recorded `gh pr list` / `gh pr view` JSON for isoline#1, #9, #12, #22, #23, #28 and #32
  (bodies cut to their summary), served by a fake `gh` the self-test puts on PATH. The self-test
  makes the P17a and P7 lanes git worktrees, as they are on the real machine.
- `rows.golden` — the rendered page's collapsed rows (`STATUS_BOARD_UPDATE_GOLDEN=1` rewrites it).

Home directories are written as `~`. The self-test copies the fixture to a temp directory and pins
every file's mtime before importing it, so undated ledger lines resolve the same way on every run.
