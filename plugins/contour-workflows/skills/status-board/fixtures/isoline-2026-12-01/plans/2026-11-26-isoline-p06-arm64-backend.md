# Isoline P6: arm64 Backend Implementation Plan
### Task 1: arm64 rows on P5's seams
- [ ] **Step 5: Commit** `feat(compiler): arm64 fixup, convention and code-limit rows`.
### Task 2: arm64 execution by cross-compilation and qemu, and the CI jobs
- [ ] **Step 4: Commit** `ci: run the suites on arm64 natively, and locally by cross-compilation under qemu`.
### Task 3: Register file, the convention row and the frame rule
- [ ] **Step 5: Commit** `feat(compiler): arm64 register file and the AAPCS64 convention row`.
### Task 4: Logical immediates and constant synthesis
- [ ] **Step 5: Commit** `feat(compiler): arm64 logical immediates generated from DecodeBitMasks and table-driven constant synthesis`.
### Task 5: The encoding table, encoder, samples and the `llvm-mc` oracle
- [ ] **Step 5: Commit** `feat(compiler): a table-driven arm64 encoder checked against llvm-mc's reading of its intent`.
### Task 6: Branch layout and relaxation
- [ ] **Step 5: Commit** `feat(compiler): relax arm64 conditional branches to a fixed point`.
### Task 7: arm64 CPU feature probes
- [ ] **Step 5: Commit** `feat(execution): arm64 CPU feature probes per OS`.
### Task 8: Selection table — integer, constants, compares and control flow
- [ ] **Step 5: Commit** `feat(compiler): table-driven arm64 selection for integer, constant and control-flow operations`.
### Task 9: Frames, polls, calls, the trampoline and `Arm64Target`
- [ ] **Step 5: Commit** `feat(compiler): arm64 frames, polls, calls, trampoline and target`.
### Task 10: Float and conversion lowerings, executed against `numerics::`
- [ ] **Step 5: Commit** `feat(compiler): exact arm64 float, conversion and division lowerings`.
### Task 11: Memory, tables, references and the Spectre guard
- [ ] **Step 6: Commit** `feat(compiler): arm64 bounds checks with a csel and csdb clamp of the final address`.
### Task 12: BTI landing pads and PAC return-address signing
- [ ] **Step 5: Commit** `feat(compiler): BTI landing pads and PAC return-address signing as per-OS rows`.
### Task 13: The engine on arm64 — contract, spec suite, numeric edges, FP environment
- [ ] **Step 5: Commit** `feat(api): run the compiled engine on arm64, refusing hosts whose float row is unpinned`.
### Task 14: Differential lanes on arm64 and cross-host determinism
- [ ] **Step 5: Commit** `test(differential): fuzz arm64 code against both interpreters and pin cross-host determinism`.
### Task 15: Hostile caps on arm64 and benchmarks
- [ ] **Step 5: Commit** `perf(compiler): hold arm64 caps under hostile input and measure against the fast interpreter and Wasmtime`.
### Task 16: arm64 rows for P7's seams
- [ ] **Step 5: Commit** `feat(compiler): arm64 guard-page rows, the GCS trap exit and platform-sealed landing pads`.
### Task 17: Documentation, macOS execution, final verification, PR
- [ ] **Step 5: Commit** `docs(compiler): publish the arm64 backend's tables, limits and hardening`.
- [ ] **Step 6: PR.** After P5 has merged (and P7, for Task 16): rewrite the history into a few semantic commits, rebase onto `origin/master`, push, and open `feat: Isoline P6 — arm64 backend`. The description carries the spec counts per mode and per CPU, fuzz hours and findings, benchmark tables, coverage, a risk assessment, performance impact, and what emulation could not show. Locally, amend the roadmap's P5b row to name both targets.
