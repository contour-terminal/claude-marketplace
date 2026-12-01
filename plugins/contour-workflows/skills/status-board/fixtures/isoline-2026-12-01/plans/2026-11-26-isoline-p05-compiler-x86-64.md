# Isoline P5: Compiler Core and x86-64 Implementation Plan

### Task 1: Runtime extensions — the Compiled engine, hoisted arena and codec, raw globals, one host-call routine
### Task 2: Store-owned views, dispatch rows, the budget lease, the instance hook
### Task 3: Compiler configuration, errors, feature support and the context layout
### Task 4: The SSA IR
### Task 5: Translation — control flow, locals, numerics, calls, globals, polls, context values
### Task 6: Translation — memories, tables, references, bulk operations
### Task 7: Pass manager, constant folding, control-flow simplification, DCE
### Task 8: Bounds-check elimination (basics)
### Task 9: The machine layer — target seam, conventions, layout, liveness, frame rule
### Task 10: Register allocation — linear scan with splitting
### Task 11: x86-64 registers, the encoding table and intended-text samples
### Task 12: The independent `llvm-mc` encoding oracle
### Task 13: x86-64 instruction selection and lowering sequences
### Task 14: Code memory, stack bounds, runtime stubs, the trampoline and the trap exit
### Task 15: `Compiler`, `CompiledCode`, `CompiledExecutor` and the contract
### Task 16: The api engine, the spec suite on compiled code, numeric edges
### Task 17: The compiler in P4's differential harness — lanes 1 and 2
### Task 18: Caps under hostile input and compile-time measurement
### Task 18b: Inspecting the generated code — perf maps, jitdump and `isoline` code dumps (owner, 2026-11-28)
### Task 19: Benchmarks — the compiled engine against the fast interpreter and Wasmtime
### Task 20: Documentation, coverage, final verification, PR
