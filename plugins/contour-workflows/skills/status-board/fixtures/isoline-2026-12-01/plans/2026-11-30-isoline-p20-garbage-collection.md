# Isoline P20: Garbage Collection (Wasm 3.0 GC) Implementation Plan
- **Can start on master now:** Tasks 0–19 (P20a). They need only what is on `origin/master`: P1–P4, P10, P17a, P19a.
## P20a: on master now
### Task 0: Pins and feasibility (measurement, no library code)
### Task 1: The feature row and the type model
### Task 2: Decoding GC
### Task 3: Iso-recursive canonicalization and store interning
### Task 4: Subtyping and the supertype display
### Task 5: Validating GC instructions and constant expressions
### Task 6: The text format (P10)
### Task 7: Remove the GC cut from the spec import
### Task 8: Object layout and the heap
### Task 9: Roots and the collector seam
### Task 10: The copying collector and the stress decorator
### Task 11: The store: limits, store roots, exceptions, constant expressions
### Task 12: The reference interpreter (the oracle)
### Task 13: Host rooting, the C++ API and the C rows
### Task 14: GC module generation and the reference × Wasmtime lane
### Task 15: Fast interpreter: allocation, fields, arrays, i31, roots
### Task 16: Fast interpreter: casts, branches on casts, conversions, `call_indirect` subtyping
### Task 17: Fast interpreter: spec, s390x, the third participant
### Task 18: Benchmarks: GC guests and baselines
### Task 19: P20a gate: docs, fuzz campaign, PR
## P20b: after P5–P8 and P5b (Task 20: after P12, owned as its note says)
### Task 20: Fibers' stacks are roots (P12)
### Task 21: Compiler IR: GC operations
### Task 22: Safepoints, stack maps and the frame walker
### Task 23: x86-64 lowering
### Task 23b (contingency): elide the heap-bound check with a guard reservation
### Task 24: arm64 lowering
### Task 25: AOT cache (P8)
### Task 26: Compiled spec suite and differential lanes
### Task 27: P20b gate: bar, campaign, docs, PR
