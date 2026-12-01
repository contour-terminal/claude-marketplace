# SDD ledger — plan: ~/projects/contour/docs/superpowers/plans/2026-11-27-isoline-p19-reflection-and-contracts.md
Task 1: implementer DONE cac81b3 (front: AddressBoundTable/KnownAnnotations size checks, LiteralErrorCodes check) 3989a22 (Last enumerators) 473d314 (one checker); asan 306/306, msvc-wine 305/305; 11/11 mutations; pushed; review dispatched
Task 1: complete (commits 3444a50..f647526, review clean after 1 fix round); msvc-wine still owed → T2 gate runs it first
Task 2: dispatched (BASE f647526)
Ruling 17 (Task 2 fix round 1, M9): with AUTO, GCC 16 builds compile isoline_core as C++26 with -fcontracts (semantic enforce) and link stdc++exp PRIVATE from Task 2 on, before any contract site exists (Task 6). Accepted per Q1 (contracts on wherever supported) and R6 (a C++26 isoline_core is what isolates the header check). Recorded in docs/language-features.md.
Task 2: complete (commits f647526..5354eaa, review clean after 2 fix rounds)
Task 3: dispatched (BASE 5354eaa)
Task 3: implementer DONE 6a6270b (cpp-local tables → private headers) 20f92e7 (registry, discovery, exhaustive reflection checks; 36 rows); all gates green; 14/14 mutations; pushed; review dispatched
Ruling (coverage, ruling 13): an untouched runtime/Store.cpp's branch figure moving 83.85 → 84.34 is not committed (noise from a file this task doesn't touch); ruling 13 applies to the files this task adds or changes.
Ruling: replace the regex lint with a clang -ast-dump=json lint over compile_commands (namespace-scope/static VarDecls of std::array<Row,N> whose Row's first field is a scoped enum), on Clang trees; selftests for each form. Cost if wrong: one slower lint test.
Task 3: complete (commits 5354eaa..e511915, review clean after 2 fix rounds)
Task 4: dispatched (BASE e511915)
Task 4: implementer DONE aa9d24c (std::array outside namespace isoline fails; content-hash cache) b4e16ae (opcode names vs mnemonics, enum vs Opcodes.def); all gates green; 23 mutations; pushed; review dispatched
Ruling (amends ruling 9): delete OpcodesCheck.cpp and its CMake row; add ISOLINE_SIZED_TABLE(binary::OpcodeNames, binary::LastOpcode).
Ruling (Task 4 fix round 1, amends ruling 9): OpcodesCheck.cpp and its isoline_opcodes_check CMake row are deleted — its only check repeated T3's OpcodeTable ENUM row; OpcodeNames (and OpcodeTexts) get ISOLINE_SIZED_TABLE rows instead, the registry's due.
Task 4: complete (commits e511915..467f785, review clean after 1 fix round)
Task 5: dispatched (BASE 467f785)
Task 5: implementer DONE cc7a797 (contracts seam; GCC 16.2.1 never evaluates contract_assert inside do{}while(0) → the macro uses if(true){}else, and the canary pins it); all gates green; 11 mutations; pushed; review dispatched
Ruling (C1): the macro is do { switch (0) default: { static_assert; contract_assert } } while (false), with canaries in every loop-body position; a GCC bug draft goes to the owner.
Ruling (I3/I4): two layers — the configure scan (early feedback, recursive generator expressions) plus an authoritative build-time compile_commands.json check; native contract builds require Ninja or Makefile. The documented residual is compiler launchers and rule overrides.
Ruling: the check is linear (narrow to Isoline's entries before any JSON parse; Python when available); an unreadable response file is FATAL, and every response file read is a DEPENDS.
Task 5: complete (commits 467f785..80dc68a, 1 parked → T6 item 1)
Task 6: dispatched (BASE 80dc68a)
Task 6: implementer DONE 73ff6ac 7c801f5 c477228 5134de4 fe1ad64 (\u pre-filter, try-block lint, private headers, sweep: 9 converted / 84 kept of 97); gates green; pushed; review dispatched
Task 6: complete (commits 80dc68a..877be65, review clean after 1 fix round)
Task 7: dispatched (BASE 877be65)
Task 7: implementer DONE 8910a9c9 (named-lambda gap pinned) a27412d8 (rows derived from enumerator annotations; first-differing-row message); gates green; pushed; review dispatched
Task 7: complete (commits 877be65..31b9749e, review clean after 1 fix round)
Task 8: dispatched (BASE 31b9749e)
Task 8: implementer DONE 5743684a (RESOURCE_LOCK) 6a7663df (GCC 16 lane, pinned image digest) 526dbf95 (coverage ratchet fix for T6/T7); FULL green; CI 46019330602 10/10; review dispatched
Task 8: complete (commits 31b9749e..526dbf95; findings → final fix wave)
Task 9: implementer DONE 3fe44426 749b26b0 (the reflected module surface equals the export lint's: 75 names, 56 using-declarations not reported by members_of); 5 gates green; 13 mutations; draft PR #15; CI 46059273456; review dispatched
Task 11: dispatched in parallel with Task 9's CI wait (same branch; T9 only waits on CI, any CI fix lands on top). BASE f6786b39
2026-11-27 owner ruling (scope): P19 is done on the roadmap after T9, T9b, T10, T11, T12, T13; T14 moves into P14a; T15/T16 are parked triggers. Order on this branch: T11 (running) → T9b → T13; T10 after P5 merges, T12 after P11 merges (each then goes on PR #15, or a follow-up PR if #15 has merged).
Task 11: implementer DONE 698250df (meta::firstRepeatedKey for the CLI's name-keyed tables; 12 mutations); 4 gates green; CI 46067220321; review dispatched. Note: the text format's three keyword tables have no uniqueness check either.
Task 11: complete (commit 4f55edf2, review clean after 1 fix round)
Task 9b: dispatched (BASE 4f55edf2)
Task 9b: implementer DONE 0f009fee ea7050ed (ISOLINE_PRE on Engine::Engine, StoreLink::owner, Function::type, Tag::type; ISOLINE_POST on ByteReader::offset; noexcept proof as a separate reflection check; #error only for a native package with a non-contracts consumer); 7 gates green; CI 46073080229; review dispatched
Task 9b: complete (commits 0f009fee, 752b869a, review clean after 2 fix rounds)
Task 13: dispatched
Task 13: implementer DONE 752b869a..db0b9271 (C API libraries use language features; isoline_c_api_check covers 8 enum mirrors and the layout.def structs; 8 mutations); reach-lint sink deferred (script not on master yet → carry to P17a B2); CI 46078835249; review dispatched
Task 13: complete (commits 934d61e2..2911f51b, review clean after 1 fix round)
PR #15: MERGED → master 31978df7 (merge commit; the dispatched run 46091634757 and PR run 46091637501 green on fbb048f9). P19 remaining: Task 10 (after P5 merges), Task 12 (after P11 merges) → a follow-up PR.
