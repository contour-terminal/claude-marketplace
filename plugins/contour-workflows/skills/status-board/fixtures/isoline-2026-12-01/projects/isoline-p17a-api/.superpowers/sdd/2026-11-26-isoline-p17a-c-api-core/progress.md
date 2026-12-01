# SDD ledger — plan: ~/projects/contour/docs/superpowers/plans/2026-11-26-isoline-p17a-c-api-core.md
Scope: this ledger covers **Unit A only** (Tasks 1–4, the embedding-API additions, merged as their own PR). Unit B (Tasks 5–24, the C layer) gets its own worktree (`~/projects/isoline-p17a`, `feature/c-api`) and its own ledger, cut after Unit A, P4, P6, P8 and P8-F1 merge.
Task 1: dispatched (BASE c69819a) — gate LIGHT
Task 1: complete (commits c69819a..926e9a8, review clean after 3 fix rounds)
Task 2: dispatched (BASE 926e9a8)
Task 2: complete (commits 926e9a8..961fb4c, review clean after 2 fix rounds)
Task 3: dispatched (BASE 961fb4c) — gate GCC + coverage + [.perf] latency before/after
Task 3: complete (commits a02376a..8e09b7b, review clean after 1 fix round)
Task 4: dispatched (BASE 8e09b7b) — gate wine + qemu; then the Unit A whole-branch review, PR, merge
Task 4: complete (commits 8e09b7b..0bcfc11, review clean after 1 fix round)
Unit A: whole-branch review dispatched (opus)
Unit A: whole-branch review — NEEDS FIX WAVE: I1 no Store::function(Ref) (funcref → Function), I2 no Store::memoryType; minors M1–M8. Ruling: add both accessors in Unit A (Unit A settles the API; carrying them would reopen it). Fix wave dispatched (FULL pre-merge gate).
Unit A: fix wave → 61a4c3d (Store::function(Ref), Store::memoryType, M1–M8; FULL gate green incl. wine + qemu max/a53; 8/8 mutations); Ref carries no store — documented, Unit B binds refs to their store
Unit A: MERGED as PR #9 (merge commit b50de78), CI green on head 3410f1d.
Unit B: branch feature/c-api from b50de78; Task 5 dispatched
Ruling (amends R1): Unit B Tasks 5–9 (wasm.h vendoring, targets, header/ABI lint, errors, vectors, types) are engine-free and start now on feature/c-api from b50de78; Task 10 onward waits for P4, P6, P8 and P8-F1 per R1. Unit B stays one PR, merged after its last task. Cost if wrong: rebases of a C layer that touches no engine code.
Task 5: complete (commits b50de78..b99ba72, review clean after 1 fix round)
Task 6: dispatched (BASE b99ba72)
Task 6: complete (commits b99ba72..a74b3aa, review clean; I1 folded into T7 item 1 rather than a separate round)
Task 7: dispatched (BASE a74b3aa)
Task 7: complete (commits e9242dc..1743187, review clean after 1 fix round)
Task 8: dispatched (BASE 1743187)
Task 8: complete (commits 1743187..ccd5cb7, review clean; Importants are carries)
Task 9: dispatched (BASE ccd5cb7)
Task 9: complete (commits cad4a8b..a334b2d, review clean after 1 fix round)
Task 10: dispatched (BASE a334b2d)
Task 10: BLOCKED. It needs api::chooseEngine (P8-F1), which needs P5/P7's compiler and execution types (CpuFeatures, ICodeMemory, SpectreGuard, CompileLimits). The amended R1 ruling already said Task 10 onward waits for P8-F1, and the controller dispatched it in error; 5dfa283 (item 1) stands.
Ruling: split Unit B. B1 = Tasks 5–9 (the C library, errors, vectors, types, all engine-free) goes through the whole-branch review and lands as its own PR now, so the branch doesn't rot while P5/P7/P8 run. B2 = Tasks 10–24 starts from master once P8-F1 lands. Cost if wrong: two PRs instead of one; Unit A already landed separately, so it matches precedent.
Unit B1 whole-branch review: NEEDS FIX WAVE (light): I1 the struct_size minimum contradicts size-first; I2 the docs don't say what B1 provides, and the error details aren't published as C values; I3 the history needs a squash to 8 commits. No carry must land before B1; M4 → B2 T24; M7 (plan V128 rows) fixed by the controller.
Task 10: BLOCKED on P8-F1 (no api::chooseEngine anywhere); item 1 landed as 5dfa283 (CI 45996551628 green). Controller: B1 (Tasks 5–9 + 5dfa283) lands now as its own PR; Task 10 waits for P8-F1.
Unit B1: fix wave → 8 commits dcf2a45..9f8a833; PR #12, CI 10/10; per-commit exec green; two branch-coverage entries lowered (unreachable Requires, with reasons); scoped re-check dispatched
Unit B1: re-check — I1–I3 and all minors addressed; READY. Waits for P18 to merge, then rebases onto it (merge notes above).
Unit B1: MERGED — PR #12 → master e1455fc7 (merge commit; CI all 15 green on 3246cab0). B2 (T10–24) waits on P8-F1.
