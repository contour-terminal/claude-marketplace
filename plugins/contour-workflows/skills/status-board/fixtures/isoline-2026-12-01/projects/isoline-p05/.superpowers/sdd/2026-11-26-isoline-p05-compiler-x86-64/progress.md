# SDD ledger — plan: ~/projects/contour/docs/superpowers/plans/2026-11-26-isoline-p05-compiler-x86-64.md
Ruling: R1–R15 adopted as written. Cross-plan R1/R2/R7/R10 for P4 are carried in P4's ledger (controller runs both lanes); P4 rebases onto master after P3 merges, at its next task boundary.
Task 1: dispatched (BASE 93cf59e) — gate LIGHT + the two cross presets (R13)
Task 1: implementer DONE 889c391 735c951 63689f2 ca9544b (+ front fixes F1–F4 8eac08b 784c7a6 8dd0de4 dca6a13 for P4 bugs the cross gates exposed); asan/wine/qemu 285/285; review dispatched (scope: the four Task 1 commits).
Ruling: P4 owns the fixes for its own bugs — P4 T8 fix rounds 1–2 already land the clang-cl float policy, the cross-emulator contract rows and the lowering-container refusals, and round 2 fixes the MSVC Debug container issue by design (no skips). So P5's F1–F4 are dropped when P5 rebases onto P4's T8 head; F4's "leave the cases out on MSVC Debug" is superseded by P4's design fix. Cost if wrong: re
Task 1: complete (commits 889c391..77bbf72 on F1–F4, review clean after 1 minors round)
Task 2a: dispatched (BASE 3e9be4e) — R2 split: the lease, dispatch rows, four view/dispatch structs, flagForGeneratedCode, prepareInstance; T2b waits for P4 T10
Task 2a: implementer DONE e6d7f88 (lease, dispatch rows, views, prepareInstance; asan/wine/qemu 298/298; 19/20 mutations, M1b equivalent); pushed; review dispatched
Task 2a: complete (commits 3e9be4e..e6d7f88, review clean)
Task 3: implementer DONE 15067ec (item 1) 0608b52; FULL gate green (no real msvc yet — checklist line added after dispatch; next FULL gate runs it); pushed; review dispatched
Ruling (R15 naming): the target enumerator is Architecture::X64 (CamelCase rule forbids X86_64); later tasks follow (X64Target etc.).
Task 3: complete (commits e6d7f88..0608b52, review clean)
Task 4: implementer DONE 0895b22 (T3 minors) 2b1b152 (P4 consteval spells() → constexpr; C7595 under real cl.exe — P4 cherry-picks) 2c73aed (SSA IR, 174 ops, Lengauer-Tarjan; 22/22 mutations; msvc 300/300); pushed; review dispatched
Task 4: complete (commits 0608b52..2c73aed, review clean)
Task 5: dispatched (BASE 2c73aed)
Task 5: implementer DONE 76156b3 (T4 findings) e12e92d (bodyUnits move) 57b1369 (translation; 30/30 mutations; msvc 302/302); pushed; review dispatched
Ruling (I1): modified-since-entry lists per open construct, propagated at the seal; edges pass only those; loop sets unchanged (stays within the Decision; no Braun rewrite).
Task 5: complete (commits 2c73aed..a72d510, review clean after 2 fix rounds)
Task 6: dispatched (BASE a72d510); T2b still waits for P4 T10's review (memoryGenerationAddress).
Task 6: implementer DONE 9cce84b (interleaved seal timing) 2903575 (front: unused resultTypes broke gcc) 12cc1ba (all 201 opcodes translate; Guards.hpp lowering contract; no-todo lint); 34/34 mutations; pushed; review dispatched
Ruling (coverage red on fastinterpreter/LoweringTable.hpp spells()): accepted until P5 rebases onto P4's branch (its test lives there); not a P5 defect.
Task 6: implementer DONE 9cce84b (item 1) 2903575 (T5 unused resultTypes) 12cc1ba (memory/table/reference translation; 34/34 mutations; asan 303+1, gcc 304, msvc 304); review — spec PASS, quality: I1–I3 + minors 1–5 → fix round 1/5.
Ruling (T6 fix round 1, minor 3): memory32 and table32 indices stay I32 in the IR; their zero-extension (an I32 index is its low 32 bits, whatever the register's high half holds) is a lowering-contract rule (intermediate/Guards.hpp, guardedIndexOf()), not an IR instruction.
Ruling (T6 fix round 1, I1): load and store carry no offset of their own; every use of a guarded pointer must come from its guard (GuardedUseTable, VerifierErrorCode::UnguardedAddress), so nothing but fixed field offsets is added after a select.
Task 6: complete (commits a72d510..9665057, review clean after 2 fix rounds)
Task 2b: dispatched (BASE 9665057), rebasing onto P4's feature/fast-interpreter head 9f1f536 first (memoryGenerationAddress, rangeMask, T11)
Task 2b: implementer DONE (rebased onto P4 9f1f536; f31c40d coverage merge) 1b65baf (MovingMemory → runtime/testing) a1d8310 (views follow every grow); 10/10 mutations; asan/msvc/qemu 344/344; pushed; review dispatched
Task 2b: complete (commits f31c40d..a1d8310, review clean)
Task 7: dispatched (BASE a1d8310)
Task 7: implementer DONE c474833 (T2b carries) ff24930 (pass manager, folding, CFG simplification, DCE; linear); 30/30 mutations; asan/msvc/qemu green; pushed; review dispatched
Ruling (I1): a verifier rule — the live countdown is stored before every trap site on every path. Ruling (I2): Verification {AtEnd = 0, AfterEachPass}; release verifies once after the pipeline; a failure is a named CompileError (refused, never run), not an abort.
Task 7: implementer DONE c474833 (T2b carries) ff24930 (passes); 30/30 mutations; asan 351, msvc 350, qemu-max 350; review — spec PASS; I1, I2 + minors M1–M4 → fix round 1/5.
Ruling (T7 fix round 1, I1): the countdown store at every trap site is a verifier rule (VerifierErrorCode::CountdownNotStored, intermediate::CountdownRuleTable): every trap site (trap, trapIf*, every MayTrap operation, every call, pollStored, enterFrame) sees the live step countdown stored on every path — a forward must-analysis of one bit per block entry; a poll unstores it, a store or reload of 
Task 7: complete (commits a1d8310..46d507f, review clean after 1 fix round)
Task 8: dispatched (BASE 46d507f)
Task 8: implementer DONE 3d74bfec (the verifier follows the live countdown across blocks) 02db6047 (bounds-check elimination; inBoundsAddress op; a grow, call or poll ends a proof); 14 mutations; asan/msvc/qemu/timing green; pushed; review dispatched. Found pre-existing: memory 0's base and bound are not reloaded after a poll whose slow path can grow memory
Task 8: complete (commits 46d507f..a892e261, review clean after 2 fix rounds)
Task 9: dispatched (BASE a892e261)
Task 9: implementer DONE 8738e705 (front: Instance::call and Instance::memoryRange refused to an observer, row by row) 9257cc59 (machine layer); asan/msvc/qemu/gcc green; 10 mutations; the coverage ratchet fails on pre-existing debt (optimization/* without baseline rows, Verifier 98.52%, api/Store.cpp:461, runtime/Store branches, P4's Simd.hpp missing); CI 46046725601; review dispatched.
Task 9: complete (commits 8738e705..3da23977, review clean after 2 fix rounds)
Task 10: dispatched (BASE 3da23977)
Task 10: implementer DONE 26ea7328 (reworded baseline reasons) 28b2c6ec (linear scan with splitting, ParallelMoves, AssignmentChecker, a 400-function random stress test, 22 mutations); FULL gate green; CI 46072598739; carries to T13: slot-to-slot moves without a spare register, edge moves before a single-successor jump, rbp in the frame; review dispatched
Task 10: implementer DONE 26ea7328 (item 1) 28b2c6ec (linear scan, parallel moves, AssignmentChecker); 22/22 mutations; gates green; CI 46072598739; review — spec PASS; I1–I4 + M1–M6 → fix round 1/5.
Task 10: complete (commits 3da23977..bc864186, review clean after 2 fix rounds)
Task 11: dispatched
CI red on every head since 3da23977: configure fails in the stacked P4 snapshot (list TRANSFORM, fastinterpreter/CMakeLists.txt:107). Ruling: rebase P5's own commits onto the current origin/feature/fast-interpreter now, and onto master after P4 merges; sent to the T11 agent
Task 11: complete (commits 1306695b..470e7b23, review clean after 1 fix round; CI 46110259356 pending)
Task 12: dispatched (quiet mode)
Task 12: DONE fad2fe38 (oracle also checks llvm-mc's reading against the intended text; --update refuses a changed row; linux-encoding-oracle CI job with --no-tests=error; llvm-mc 22.1.8 pinned in tools.lock). Re-check inline by the controller (small diff, mutation shown): accepted; the naming deviations are reasoned. Note: P19 (merged to master 31978df7) touches tools.lock/fetch-tools.py — keep b
Task 12: complete (fad2fe38)
Task 13: dispatched (quiet mode)
Task 13: implementer DONE d9363b8c (table-driven x86-64 selection, exact float lowerings; dec row; 14 mutants, one caught a real wide-imm compare bug) + Registers.hpp coverage fixed into 0c1717ba; CI 46119525490 will be coverage-red (≈350 new uncovered lines). Ruling: the coverage debt is paid in T13's fix round, not deferred to T14 — CI stays green per lane. Review dispatched.
Task 13: complete (commits d9363b8c→4e779de9, review clean after 1 fix round)
Task 14: dispatched
Task 14: implementer DONE b57b16a9 (compiled code RUNS: sealed code memory, stack bounds, 15 status-returning stubs, trampoline, trap exit; Windows xmm6–15 executed under Wine; T13's model replaced by real execution); FULL gate green; 19 mutants; CI 46136744922; review dispatched
Task 14: complete (4e779de9..e32a9952, review clean after 1 fix round)
Task 15: dispatched
Task 15: implementer DONE 1f35d5cf 7ae64889 (P6's fixes) 576507f8 (CI SEGV: UBSan function check reads before the entry) e275980f (a pre-existing GCC 16 release padding test) bc6e60a8 (Compiler/CompiledExecutor; macOS/qemu abort = the harness required the executor on arm64; MSVC _inline keyword). Calibration ≥ 8 KiB NOT applied (gcc-release x86 measures 4'040 B for 512 levels) — the reviewer judge
Task 15: complete (e32a9952..d077316e, review clean after 1 fix round)
Task 16: dispatched
Task 16: implementer DONE cf97a45d 9d5cbfda (P6 picks) 6baa39b6 (fix: br_if countdown store) 0f9ef8c2 (fix: artifact cap +1'024 B/function) 1b36827b (feat(api): compiled engine row). Spec suite on compiled code 496/496 tests; 39'158 commands passed/mode, 25'522 skipped (36 GC cut, 25'486 deferred to P5b, pinned in compiled-skips.txt). Red: GCC release nesting 2'896 > P6's tightened 2'304 row → P6 
Task 16: complete (d077316e..fc83beb0, review clean after 1 fix round)
Task 17: dispatched (fresh agent)
Task 17: implementer DONE fc83beb0..36aaae5f (compiled engine in the differential harness in both lanes; fuzz lane 2 on; 0 divergences; P4's T16 fuzz work cherry-picked 0631582c 8527f67a; a test-only selection table; a CI -L oracle fix). Gates green; 17/17 mutations. Pre-existing on fc83beb0: macOS spec-selftest + corpus shards 3/20 (Wasmtime agreement 38/40 < 41.6) → front-commit fixes in T18. Ca
Task 17: complete (fc83beb0..060a057c, review clean after 1 fix round)
Task 18: dispatched (front commits: macOS spec-selftest/spec-native-*, corpus shards 3/20 Wasmtime agreement; shard spec-compiled, 678/900 s)
Task 18: implementer DONE_WITH_CONCERNS d19086a2. Front: 25db182f macOS thread stacks rounded to whole pages (768 tests); 0688cd4b the corpus floor derived from all 24 shards' spread (no real disagreement); d8421f0b the spec suites split 4+4; c173e954/e669ad3e P6's fixes picked; 1057166b steps capped by the longest body (shared differential harness → travels to P4). T18: 47de5c82 br_table entries 
Task 18b: complete (d195f843..6efbb826 on work/p05-18b-code-dumps, review clean after 2 fix rounds); lands on feature/compiler-x86-64 by rebase after Task 18 closes; step 4 (CLI) after the rebase onto P4/master
2026-11-29 19:14:16 CI: cancelled run 46293257194 (fix round 3's early push, workflow_dispatch) — it held 9 runners while P4's merge run had 10 jobs queued; re-dispatch after P4 merges.
Task 18: complete (commits 1c279732..c82e8d6d across the rebase, 5 fix rounds, 4 Minor parked to Task 20)
2026-12-01 00:37:28 Whole-branch final review dispatched early (in parallel with the cycles window; Task 20's docs/coverage are folded into its fix wave), split in five areas at 356752bd vs merge-base c39a446a: A IR/optimization/translation, B x86_64, C register allocation + machine, D execution/runtime/api/compiler top, E tests/fuzz/benchmarks/scripts/docs/CI.
Task 19: complete (bar met — full window passed 07:10, 19/19, geomean 0.869; evidence daef19c8). Remaining for the merge belongs to Task 20 / finish: coverage ratchet on the tuning commits, green CI, history rewrite, fuzz campaign.
