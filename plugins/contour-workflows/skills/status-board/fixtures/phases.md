# isoline — status

**Last updated:** 2026-03-21 17:40:05

## Current plan: a WebAssembly runtime of our own, phase by phase

Each phase lands as one pull request. Done means every phase merged and the extension host running
on it.

| Phase | Tasks done | State | Needs | Bar |
|---|---|---|---|---|
| P1: Foundation | 4/4 | merged | — | the scalar spec suite passes |
| P2: Fast interpreter | 9/11 | running | P1 | faster than the reference on every benchmark |
| P3: Compiler core | 1/3 | blocked — on the register-allocator ruling | P2 | |
| P4: Embedding API | 0/2 | queued | P1 | |

## Tasks

### P1

Decode, validate and run the scalar core language.

- 1 done: Repository scaffold, build, CI
- 2 done: `ByteReader` and LEB128
- 3 done: Decoder and validator
- 4 merged: Reference interpreter

### P2

Lower validated code once at load into a register form and run it by threaded dispatch.

- 1 done: Runtime vocabulary for a second executor
- 2 done: Shared scalar numerics
- 3 done: The one-load poll
- 4 done: Code model and slot codec
- 5 done: Lowering — locals, constants, numeric operations
- 6 done: Lowering — control flow
- 7 done: Dispatch backends and the executor core
- 8 done: Calls, host calls and frames
- 9 done: Memory access and growth
- 10 in review: Threaded dispatch for every compiler
    - fix round 1 at `9eb3a7c`: the Spectre check on every dispatch
- 11 queued: Coverage, documentation, final verification, PR

### P3

Compile hot functions to x86-64.

- 1 done: The machine-code buffer
- 2 blocked: Register allocation
    - waits on the ruling between linear scan and graph colouring
- 3 queued: Instruction selection

### P4

The public `Engine → Module → Store → Instance` API.

- 1 queued: Limits and refusals
- 2 queued: Host functions
