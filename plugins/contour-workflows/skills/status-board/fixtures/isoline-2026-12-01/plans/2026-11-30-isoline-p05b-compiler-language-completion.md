# Isoline P5b: Compiler Language Completion Implementation Plan
## Task 0: Pins and feasibility (measurement only)
### Task 1: Every null is its hierarchy's bottom, on every engine (D3)
- [ ] **Step 5:** commit `refactor(runtime): store every null as its hierarchy's bottom`.
### Task 2: Feature set in the config, the wide frame rule, 16-byte spill slots, per-type clobbers
- [ ] **Step 5:** commit `feat(compiler): carry the feature set in the compile configuration, and bound wide frames`.
### Task 3: Typed function references, both targets (D8)
- [ ] **Step 5:** commit `feat(compiler): compile typed function references on x86-64 and arm64`.
### Task 4: Wide arithmetic, both targets (D9)
- [ ] **Step 5:** commit `feat(compiler): compile wide arithmetic on x86-64 and arm64`.
### Task 5: Tail calls, shared parts (D7)
- [ ] **Step 5:** commit `feat(compiler): tail-call terminators, a callee-pop internal convention and the context slot`.
### Task 6: Tail calls on x86-64
- [ ] **Step 5:** commit `feat(compiler): tail calls on x86-64`.
### Task 7: Tail calls on arm64
- [ ] **Step 5:** commit `feat(compiler): tail calls on arm64`.
### Task 8: P5b-a on the spec suite, both lanes and hostile shapes
- [ ] **Step 5:** commit `test(compiler): P5b-a features on the spec suite, both lanes and hostile shapes`.
### Task 9: P5b-a gate
- [ ] **Step 5: PR.** Rewrite into semantic commits, rebase, and open `feat: Isoline P5b-a — typed function references, tail calls and wide arithmetic in compiled code`. The body carries the spec counts per mode and target, fuzz hours, benchmark tables, coverage, the risk assessment and the performance impact.
### Task 10: Runtime side: unwind counting, layout fields, stubs, records
- [ ] **Step 5:** commit `refactor(runtime): one unwind count for every engine, and the compiled exception records`.
### Task 11: IR and translation for `try_table`, `throw`, `throw_ref`, edges and roots
- [ ] **Step 5:** commit `feat(compiler): translate exception handling into exception edges and safepoint roots`.
### Task 12: Machine layer and allocation
- [ ] **Step 5:** commit `feat(compiler): stack maps over spill slots, and calls that may unwind clobber every register`.
### Task 13: The unwinder, the walker and the compiled roots
- [ ] **Step 5:** commit `feat(execution): unwind compiled frames by their site tables, and report their exception roots`.
### Task 14: Exceptions on x86-64
- [ ] **Step 5:** commit `feat(compiler): exception handling on x86-64`.
### Task 15: Exceptions on arm64
- [ ] **Step 5:** commit `feat(compiler): exception handling on arm64`.
### Task 16: Exceptions on the spec suite, both lanes and hostile shapes
- [ ] **Steps 3–5:** fix any failure in the code that owns it. Mutation: a stack map one opaque item short; the sweep-step comparison catches it. Commit `test(compiler): exception handling on the spec suite, both lanes and hostile shapes`.
### Task 17: P5b-b gate
### Task 18: V128 in the IR and translation; folding, conventions, host boundary, relaxed translation table
- [ ] **Step 5:** commit `feat(compiler): vectors in the intermediate representation`.
### Task 19: Relaxed choices, generator modes and lane-2 rules (D14, D21)
- [ ] **Step 5:** commit `test(numerics): relaxed SIMD's numbered choices, and lane 2's vector rules`.
### Task 20: x86-64 vector encodings and VEX, the oracle, CPU features
- [ ] **Step 5:** commit `feat(compiler): x86-64 vector and VEX encodings, oracle-checked`.
### Task 21: x86-64 integer SIMD selection
- [ ] **Step 5:** commit `feat(compiler): x86-64 integer SIMD`.
### Task 22: x86-64 float SIMD and conversions
- [ ] **Step 5:** commit `feat(compiler): x86-64 float SIMD and conversions`.
### Task 23: x86-64 memory, lanes, shuffles, constants, relaxed rows, guard mode
- [ ] **Step 5:** commit `feat(compiler): x86-64 vector memory, lanes, shuffles and relaxed SIMD`.
### Task 24: arm64 NEON encodings, the oracle, modified immediates
- [ ] **Step 5:** commit `feat(compiler): arm64 NEON encodings, oracle-checked`.
### Task 25: arm64 integer and float SIMD
- [ ] **Step 5:** commit `feat(compiler): arm64 integer and float SIMD`.
### Task 26: arm64 memory, lanes, shuffles, constants, relaxed rows; flip
- [ ] **Step 5:** commit `feat(compiler): arm64 vector memory, lanes, shuffles and relaxed SIMD`.
### Task 27: SIMD on the spec suite, both lanes and hostile shapes
- [ ] **Steps 3–5:** fix any failure in the code that owns it. Mutation: a production row whose recorded choice index is wrong; lane 2 finds it. Commit `test(compiler): SIMD on the spec suite, both lanes and hostile shapes`.
### Task 28: P5b-c gate
