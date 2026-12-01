# Isoline P1 — rulings and carried items (from the SDD ledger, merged as PR #1 at 2bca338)

- Ruling: Opcodes.def has 6 columns from Task 4 (Signature filled there) — avoids rewriting every row in T7 — cost if wrong: none.
- Ruling: Decoder.dataCountRequired moves from Task 5 to Task 6 — it needs instruction decoding — cost: none.
- Ruling: decode/validation/trap message texts: the pinned spec suite's expected strings win over plan text — the runner checks them — cost: table edits.
- Ruling: Task 1 step 1 (clone, empty initial commit pushed to master of the empty repo, worktree) done by controller — owner asked to create the repo for this project.
- Ruling: core-cpp modules = base;log;cli;codec;platform;async;net;testing (v0.21.0 tool requires codec+net) — plan constraint updated by fact — cost: none.
- Ruling: .clang-tidy HeaderFilterRegex adapted to Isoline — verbatim copy would check no header — cost: none.
