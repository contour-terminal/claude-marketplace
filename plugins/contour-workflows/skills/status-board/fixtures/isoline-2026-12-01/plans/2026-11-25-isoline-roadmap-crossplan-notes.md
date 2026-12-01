> **2026-11-27 naming ruling:** interpreter/ → reference/, fastinterpreter/ → interpreter/, ExecutionEngine::Fast → Interpreter (P4 Task 15b).
## P16 (docs site) — controller rulings 2026-11-27
- One site from master with a version stamp until 1.0; whether 1.0 gets a frozen copy is an owner question at 1.0 (cost if wrong: one task then).
## P16 contracts (docs site) — binding on other phases, 2026-11-27
- **P18 carry (D5 of the P16 plan):** a front commit in `scripts/check-module-exports.py` exposes `walkSurface(manifest, clang, workDirectory, dumpSizeLimitBytes, visitor)` (`visitor.onDeclaration(node, qualifiedName, header, isDefinition)`, `visitor.onUsingTarget(usingNode, targetNode)`) and keeps the dump alive as an `AstIndex` (node id → node; redeclaration chains via `previousDecl`); `collectSurface` becomes one visitor over it. P16 Task 2 (Doxygen surface) and Task 8 (docs coverage) are further visitors. P16 Task 2 also waits on P18's `fetch-tools.py` rewrite and adds a `{versionWithUnderscores}` template.
## P13 → P8

## P19 contracts (C++26 reflection, annotations and contracts) — binding on other phases, 2026-11-27 (revised after the design review)
Plan: `2026-11-27-isoline-p19-reflection-and-contracts.md`. Each rule applies to a phase from the moment P19a (Tasks 1–8) is on master; a phase that lands earlier is swept by P19a's Tasks 3 and 6. Owner: contracts are ON wherever the compiler supports them, installed and packaged builds included (Q1); consumers move to C++26 when GCC, Clang, Apple Clang and MSVC all ship reflection and contracts in a released version — one consumer-floor row in `cmake/IsolineLanguageFeatures.cmake` that P19 Tasks 15 and 16 read (Q2).
## 2026-11-29 — Distribution and packaging (owner accepted)

## 2026-11-29 — frame descriptions are code ranges (P7 Task 4 ruling)

## 2026-11-30 — P20 (Wasm 3.0 GC): asks of P5b and P12

## 2026-11-30 — P21 (threads: shared memory and atomics): asks of P5, P6, P7, P11, P12 and P14

## 2026-11-30 — P5b (compiler language completion): nulls on every engine, and asks of P5, P6, P7 and P20

## 2026-11-30 20:25 — P20 × P21: one refusal for not-yet-runnable proposals

