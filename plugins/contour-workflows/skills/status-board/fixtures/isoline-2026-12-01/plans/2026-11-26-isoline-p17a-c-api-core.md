# Isoline P17a: the C API for core modules (`wasm.h` + `isoline.h`) — Implementation Plan
- **Unit A (Tasks 1–4): embedding-API additions** to `isoline::api` that `wasm.h` needs (instance-free
- **Unit B (Tasks 5–24): the C layer** over them.
- [ ] **Step 5: Commit** `refactor(api): one engine-choice builder for the CLI and embedders`.
### Task 1: Globals, tables, one tag accessor and exports by index
- [ ] **Step 5: Commit** `feat(api): reach globals, tables and tags, and every export by index`.
### Task 2: Instance-free memories and host-made externs
- [ ] **Step 5: Commit** `feat(api): define memories, tables and globals, and reach memories without an instance`.
### Task 3: Positional instantiation, calls with no instance, foreign handles as values everywhere — GCC + coverage
- [ ] **Step 5: Commit** `feat(api): instantiate positionally, call without an instance, report foreign handles as values`.
### Task 4: A `Store` constructor with limit overrides; Unit A review and merge
- [ ] **Step 5: Commit** `feat(api): let a store override its engine's limits`. Push; open the Unit A PR;
### Task 5: Vendored `wasm.h`, the `isoline_c` targets, library names, exports, clang-tidy configuration (wine/qemu)
- [ ] **Step 5: Commit** `build(c): add the isoline_c library, its names, export rules and the ABI version`.
### Task 6: Header lint, ABI layout rows, `bool`/enum sizes and calling convention — GCC + coverage (wine/qemu)
- [ ] **Step 5: Commit** `test(c): lint every C header alone and pin the ABI layout`.
### Task 7: `isoline_error_t`, the error-code table, the immortal OOM error and the boundary
- [ ] **Step 5: Commit** `feat(c): report errors as values with stable codes, details and a cause chain`.
### Task 8: Vectors and names
- [ ] **Step 5: Commit** `feat(c): implement wasm.h vectors`.
### Task 9: Types, v128, exnref and 64-bit limits — GCC + coverage
- [ ] **Step 5: Commit** `feat(c): implement wasm.h types, with v128, exnref and 64-bit limits`.
### Task 10: Engines and keyed engine options
- [ ] **Step 5: Commit** `feat(c): configure engines through keyed options and the shared engine choice`.
### Task 11: Stores, the interrupt handle and host info
- [ ] **Step 5: Commit** `feat(c): own stores with per-store limits, a shared interrupt and finalized host info`.
### Task 12: Modules — GCC + coverage
- [ ] **Step 5: Commit** `feat(c): load, validate, describe and share modules`.
### Task 13: Instances and externs, with a minimal `wasm_func_new`
- [ ] **Step 5: Commit** `feat(c): instantiate positionally and expose every export`.
### Task 14: Values, references and foreign objects (wine/qemu)
- [ ] **Step 5: Commit** `feat(c): convert values and references, with capped store-lifetime foreign objects`.
### Task 15: Functions, host callbacks, traps and the re-entrancy table — GCC + coverage
- [ ] **Step 5: Commit** `feat(c): host functions with env, caller access, traps that keep their identity, and re-entrancy rules`.
### Task 16: Globals, tables and memories
- [ ] **Step 5: Commit** `feat(c): globals, tables and memories, with growth refusals as values`.
### Task 17: The precondition table, derived mechanically
- [ ] **Step 5: Commit** `fix(c): refuse every reachable precondition as an error value, proved by call graph`.
### Task 18: The API-sequence fuzzer and hostile inputs — GCC + coverage
- [ ] **Step 5: Commit** `test(c): fuzz sequences of C API calls with hostile handles and sizes`.
### Task 19: Threads, shared modules and the interrupt across threads (TSan, wine)
- [ ] **Step 5: Commit** `test(c): pin the C API's threading rules`.
### Task 20: The AOT cache and serialization (wine)
- [ ] **Step 5: Commit** `feat(c): serialize modules and use the AOT cache from C`.
### Task 21: The wasm-c-api examples as tests — GCC + coverage (wine/qemu)
- [ ] **Step 5: Commit** `test(c): run the wasm-c-api examples against goldens derived from their source`.
### Task 22: The Python ctypes smoke binding
- [ ] **Step 5: Commit** `test(c): prove the C API from a Python ctypes binding`.
### Task 23: ABI versioning, symbol versions and the abidiff script (wine/qemu)
- [ ] **Step 5: Commit** `build(c): version every exported symbol and add the ABI diff for 1.0`.
### Task 24: Documentation, measurement, final verification, PR — GCC + coverage (wine/qemu)
- [ ] **Step 5: Commit** `docs(c): document the C API, its ownership, threading, re-entrancy and ABI rules`;
