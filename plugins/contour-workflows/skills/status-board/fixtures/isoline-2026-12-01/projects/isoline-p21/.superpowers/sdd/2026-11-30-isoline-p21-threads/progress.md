# SDD ledger — plan: ~/projects/contour/docs/superpowers/plans/2026-11-30-isoline-p21-threads.md
Task 0: complete (1bf82b8d; pins source.threads cc535ada + wasmtime-c-api 50.0.3). Ruling: wasm-tools' wasm3 group includes threads, so master's cut already admits shared memories — Task 1 writes the cut explicitly (Isoline's wasm3() keeps threads OFF until P21a lands; tools invoked with explicit -threads) — why: no half-supported feature may validate — cost: none. Ruling: alignment checked on base+offset (spec text + Wasmtime), not the spec interpreter's base-only. Wasmtime's wait-on-unshared OOB order divergence recorded; Isoline follows the spec.
Task 1: running
Task 1: complete (8fbae500..390c98c5, review clean after 1 fix round; 3 carries to Task 2)
Task 2: running
Task 2: complete (390c98c5..fbe57589, review clean; carries to Task 3)
Task 3: running
Task 3: complete (fbe57589..74560f46, review clean with carries to Task 4)
Task 4: running
Task 4: complete (74560f46..a9d67f04, review clean; carries to Task 5/6)
Task 5: running
Task 5: complete (a9d67f04..ed829fc0, review clean after 1 fix round; minors carried to Task 6)
Task 6: running
Task 6: complete (ed829fc0..2724495b, review clean of blockers after 1 fix round; minors carried to Task 7; backward-copy bar carried to Task 14)
Rebase onto master: running (own step, before Task 7)
2026-12-01 16:21:14 Rebase: rebased onto a283b9e0 (25 commits; 2724495b's baseline commit dropped, re-entered after the coverage run). ScriptRunner ported onto P11's runner shape. Gates running.
