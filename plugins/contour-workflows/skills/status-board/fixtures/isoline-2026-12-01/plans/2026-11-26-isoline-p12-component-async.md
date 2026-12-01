# Isoline P12: Component Model Async Implementation Plan

### Task 1: Feature flip, limits and async validation
### Task 2: Async flattening and the concurrency profile
### Task 3: Fibers — stacks, the portable backend and sanitizer annotations — GCC + coverage gate
### Task 4: Native context switches for x86-64 and arm64
### Task 5: Windows fibers
### Task 6: Shadow stacks per fiber (CET, GCS) — GCC + coverage gate
### Task 7: Execution chains — the contract, the runtime and the reference interpreter (E1)
### Task 8: Execution chains on the fast interpreter and the compiled executors
### Task 9: Threads, tasks, ready predicates and the scheduler — GCC + coverage gate
### Task 10: The driver core — bounded turns, the resume choke point, unwind on destroy
### Task 11: Waitables, waitable sets and the simple built-ins
### Task 12: Async lift — callback, stackful and sync-lift of async types — GCC + coverage gate
### Task 13: Async lower and subtasks
### Task 14: Streams and futures
### Task 15: Error context (📝) — GCC + coverage gate
### Task 16: The concurrent store — `createConcurrent`, `callAsync`, sync calls, cancellation, roots
### Task 17: Interrupt wake, lockdown hardening and the C-embedder executor (E2)
### Task 18: Async host functions — GCC + coverage gate
### Task 19: Host streams and futures, the byte path, background host tasks, typed bindings
### Task 20: The runner and the async spectest rows
### Task 21: Import the async suites and make them green — GCC + coverage gate
### Task 22: Determinism, schedule traces and fuzzing
### Task 23: Hostile inputs, benchmarks, documentation, final verification, PR — GCC + coverage gate
