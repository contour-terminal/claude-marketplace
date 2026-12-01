# Isoline P19: C++26 Reflection, Annotations and Contracts, with a Fallback — Implementation Plan

### Task 1: One C++23 checker for enum-indexed tables, every existing check on it, and the missing checks
### Task 2: The probe table, the options, the consumer floor, the presets and the C++23 header check
### Task 3: The registry, discovery, and the exhaustive reflection checks
### Task 4: `Opcodes.def`: names checked on every compiler, the enum's identity by reflection
### Task 5: The contracts seam: the noexcept-proving macros, the refused overrides, the canary on both paths
### Task 6: The sweep, the side-effect rule, and the lint that keeps it so
### Task 7: Annotations, rehearsed: `FixedText` and rows derived from enumerator annotations
### Task 8: The GCC 16 CI lane; end of P19a
### Task 9: P18: modules, the internal namespace, pinned tools, and the reflected module surface
### Task 9b: Declaration contracts now — `ISOLINE_PRE`/`ISOLINE_POST`, fixed per installed package (owner ruling 2026-11-27)
### Task 10: P5: ContextLayout member by member, and the compiler's tables
### Task 11: P10: the text format's tables and the CLI's
### Task 12: P11: component tables, and variant-indexed rows that name their alternative
### Task 13: P17: C enum mirrors, C struct members, and the reach lint's sink
### Task 14: P14: generated bindings against their WIT descriptors
### Task 15: The reflection switch: annotations become the source, the fallback is deleted
### Task 16: The contracts switch: preconditions move into `pre`, `Require` leaves where it can
