# Isoline P21: Threads (shared memory and atomics), implementation plan
- **Can start on master now:** Tasks 0–14 (P21a). They need only what `origin/master` has: P1–P4, P10, P17a, P19a.
## P21a: on master now
### Task 0: Pins and feasibility (measurement, no library code)
### Task 1: The feature row, the type model and the opcode rows
### Task 2: Decoding and encoding
### Task 3: Validation
### Task 4: Text format
### Task 5: Spec import and the `thread`/`wait` commands
### Task 6: Atomic primitives over memory bytes
### Task 7: Shared linear memory in the runtime
### Task 8: Waiters, the clock and the wait policy
### Task 9: The reference interpreter (the oracle)
### Task 10: The C++ API and the C rows
### Task 11: The deterministic interleaving scheduler and litmus rows
### Task 12: The fast interpreter
### Task 13: The generator and differential lanes T1 and T2
### Task 14: P21a gate: benchmarks, docs, campaign, PR
## P21b: after P5–P8 (and P12 for Task 19)
### Task 15: Compiler IR and the runtime stubs
### Task 16: x86-64 selection and encoding
### Task 17: arm64: the `Lse` feature, the LSE rows and the LL/SC fallback
### Task 18: The P7 and P8 rows
### Task 19: `WaitPolicy::Suspend` on P12 fibers
### Task 20: Compiled spec suite, differential lanes and litmus on hardware
### Task 21: P21b gate: bar, campaign, docs, PR
