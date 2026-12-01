# Isoline P7: Code Memory and Platform Implementation Plan

### Task 1: The platform table and virtual memory
### Task 2: JIT memory and the instruction-cache synchronization seam
### Task 3: Platform code memory — W^X sealing per row, BTI, CFG alignment
### Task 4: The frame description, Windows x86-64 unwind tables and CFG call targets
### Task 5: Windows arm64 unwind encoding and PAC-signed frames
### Task 6: CET shadow-stack unwinding and IBT landing pads (x86-64)
### Task 7: GCS — the arm64 shadow-stack exit row
### Task 8: Memory layout, bounds strategies and per-memory store requirements
### Task 9: The reserved memory allocator
### Task 10: Guard-mode translation, bounds-check elimination and the whole-address clamp
### Task 11: Fault sites — the countdown operand, the fold-rule column and encoder records
### Task 12: Code registry and fault classification (pure)
### Task 13: Native fault contexts and interception, per platform
### Task 14: `FaultHandler` and the subprocess fault probe
### Task 15: Guard-page configuration and thread preparation — alternate signal stacks
### Task 16: Guard-page mode in the compiled executor — end to end
### Task 17: The api surface and the spec suite in guard mode
### Task 18: Guard mode in the differential harness and the fuzz lane
### Task 19: Benchmarks — guard mode against explicit and Wasmtime
### Task 20: Documentation, platform CI, coverage, final verification, PR
