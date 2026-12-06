# Contour Terminal — Claude Code Marketplace

The Contour Terminal organization's custom [Claude Code](https://claude.com/claude-code)
plugin marketplace. It packages the git, review, CI, and analysis workflows we use day to
day so everyone gets the same well-worn paths instead of re-deriving them per person.

Currently it hosts one plugin: **`contour-workflows`**.

## Install

Add the marketplace, then install the plugin:

```
/plugin marketplace add contour-terminal/claude-marketplace
/plugin install contour-workflows@contour-terminal
```

Or declaratively, in `~/.claude/settings.json` (user-wide) or `.claude/settings.json`
(one project):

```json
{
  "extraKnownMarketplaces": {
    "contour-terminal": {
      "source": { "source": "github", "repo": "contour-terminal/claude-marketplace" }
    }
  },
  "enabledPlugins": {
    "contour-workflows@contour-terminal": true
  }
}
```

> These two keys are all that is needed. Never paste credentials, tokens, or `mcpServers`
> blocks into a file you might later share — this repo is public.

To pick up new versions later: `/plugin marketplace update contour-terminal`.

## Skills

Invoke as `/<skill>`, or `/contour-workflows:<skill>` when a name is ambiguous.

### Git & commits

| Skill | What it does |
|---|---|
| `/commit` | Groups pending changes into atomic semantic units and makes one commit per group. |
| `/absorb` | Blames each pending hunk to the branch commit that introduced it, then folds it in via `--fixup` + autosquash rebase. Leaves unattributable changes alone; force-pushes only with `--force-with-lease`. |
| `/rewrite-branch` | Rebuilds a messy branch as one clean commit per semantic unit. Saves a backup ref first and verifies the final tree is identical. |

### Pull requests & review

| Skill | What it does |
|---|---|
| `/create-pr` | Pushes the branch and opens a PR with a changelog-quality title and a body shaped to the size of the change. |
| `/draft-pr` | The same, but opens the PR as a draft — for early CI runs and review feedback before the branch is ready. Refuses to downgrade a PR someone already marked ready. |
| `/update-pr` | Refreshes an existing PR's title, description, and labels after the branch has moved on. Preserves hand-written content. |
| `/address-review` | Works through review comments one by one: investigates, applies the valid ones, and explains why the rest are wrong. Commits the result. |
| `/review-branch` | Reviews a whole branch through a C++23 lens — idioms, const correctness, naming, coverage, performance, risk rating. |
| `/cpp-review` | Correctness-focused review of a C++ change — a PR, a diff, or pasted code. Reads outward from the diff (ownership, threading, callers, the project's real language standard) before judging, compiles stubbed reductions to verify compile-level claims, and reports severity-tiered findings. Complements `/review-branch`, which sweeps a whole branch for idiom and conventions. |
| `/fix-ci` | Pulls failing CI logs, diagnoses root causes, fixes them, amends, and pushes. Rebases onto the latest base first, so it never diagnoses a failure judged against a stale tree. |
| `/rebase` | Rebases the branch onto the latest origin base, resolving conflicts with intent and proving the result still builds and passes its suite before force-pushing with a lease. |

### Issues

| Skill | What it does |
|---|---|
| `/work-issue <n>` | Takes an issue all the way to a green PR. Reads everything it links to, challenges whether it is worth building as written, classifies it bug/feature/chore, plans it for approval, then implements phase by phase behind `/simplify` and `/code-review` gates before opening the PR and driving CI green. |

### Sprints & teams

One manager session and two or three developer sessions, coordinated through a project board.
Lanes are component ownership, so three branches cannot collide; the branch is the only record of
who holds a ticket, because a session is the least durable thing in the run.

A lane takes its tickets one at a time by default, or several onto a single branch when its queue is
a few small tickets deep — see the `/sprint-dev` and `/sprint-batch` rows below.

| Skill | What it does |
|---|---|
| `/sprint-plan` | Turns a goal, a milestone, a tracking issue or a pile of issues into a board with lanes, phases and an explicit order. Derives the lane split from `CODEOWNERS`, area labels or the source tree and confirms it before creating anything. Falls back to a milestone when there is no board or no `project` scope, and says which one it built. |
| `/sprint-run` | The manager loop: reconcile the board against the branches, check quiet lanes for unpushed work, merge in an order that will not conflict, dispatch each idle lane its next ticket — or its next run of them as a batch — and take bug reports. Assigns and merges; writes no feature code. |
| `/sprint-status` | Where the sprint stands — progress by phase, who has what, what is blocked and on what, where the board disagrees with the branches, and whether a quiet lane is sitting on uncommitted work. Read-only unless asked for a snapshot. |
| `/sprint-dev <n>` | What a developer runs: `/work-issue` plus the constraints that only exist in a parallel run — stay in lane, push early, scope every gate explicitly, report to the manager and never to the user. |
| `/sprint-batch [n]` | The same developer role over several tickets at once: one lane's next `n` tickets onto one branch, one PR, one CI cycle, one merge. Each ticket keeps its own commits and closing trailer so a bad one can be excised rather than holding the rest. The count is a ceiling. |
| `/sprint-performance` | How the sprint is trending rather than where it stands — throughput per day and per week, a burnup that shows scope changes instead of hiding them, cycle time split into queue/build/review with medians and p90, aging work in progress, integrity checks, and a forecast range rather than a date. Reconstructs the history the board does not store, from issue, commit and PR timestamps, and names what it could not determine. Renders as terminal tables and as a charted HTML report. Measures components, never people. |
| `/status-board [init\|import\|status\|publish]` | One board per run in the repository's git common dir, shared by every worktree and never committed: an append-only event log written one short command at a time (`board.py done P7.6`), from which everything else is derived — tasks done of each phase, landed, running, blocked, ready, every time total, and the graph of what waits on what. Blockers name their target (a phase, a task, a PR, a CI run, the owner) and clear themselves when it is met. One phone-friendly page at one private artifact URL, re-rendered by every event; the plugin's hooks record each publish and block the end of a turn that leaves the page behind the data. A board started late is populated from the plans, ledgers, time log, old `STATUS.md` and GitHub the run already left, with every estimate marked and every gap listed. The owner's top priority (`set --top`) and milestones inside a phase (`--milestone P21a=14`) show on the page and in `status`; reality checks against each phase's worktree flag a phase shown running that nothing runs, and work in a tree the board shows idle. For a run with no project board, or alongside one. |

| `/quiet-mode [on\|off\|status\|sweep]` | Keeps the machine quiet while work goes on — for a sleeping household, a game, a call. Nice does not quiet a fan, so it pins this user's heavy work (compilers, linkers, build tools, test runners, qemu and wine, analysis tools) onto a few CPUs at the lowest CPU and I/O priority, pauses fuzzers with `SIGSTOP`, and briefs every agent with one rule line. It touches nothing else: no browser, game or desktop, and no benchmark already pinned to its own core. A sweep at each check-in pins whatever escaped; `off` restores each process's own affinity and resumes what it paused, recognizing processes by PID and start time so a recycled PID is never touched. Linux. Works in any project. |
| `/orchestrate [rules\|gate\|wait-quiet\|stalls\|wait-pid]` | The rules for one session running several subagents or lanes on one machine: at most two code lanes at once, gates in tiers (targeted after each fix, the full suite once per task, the cross-platform matrix once per phase), long work (fuzz campaigns, CI, rebases) started early, briefs sized for one agent, predecessors stopped, stalls checked, what to catch per task rather than at the final review (measure hot rows, an independent oracle, tests that never hang), warm lane worktrees, fix waves of about five findings per agent, measurements reproducible and wall-clock rows gated on a quiet machine. `rules` prints the block every background build agent's brief carries — budget, wait by PID, hand over before the context runs out; `stalls` marks worktrees where nothing runs and nothing changed; `gate` runs a precheck on the changed files, the build and the tests as one background command and writes a short summary, so agents are woken once instead of watching builds; `wait-quiet` waits for a quiet machine; `wait-pid` waits on a process by PID. Loads on its own when a session starts orchestrating; its hooks enforce the mechanical half. |

`/sprint-status` answers "where are we"; `/sprint-performance` answers "are we speeding up or slowing
down, and which stage is slow". The first is a snapshot, the second a derivative. `/status-board`
keeps the answer to "where are we" in a local event store and one private page, for a run that has
no board — or for an owner who wants one link to check from a phone.

`/sprint-dev` and `/sprint-batch` are the same job at different granularity. Reach for the batch when
CI waits and cross-lane rebases cost more than the tickets do: the compounding cost in a parallel run
is the *merge*, because every merge moves the base under every other lane and restarts its CI, so a
batch of `n` divides that by `n`. Reach for `/sprint-dev` when a ticket is large, its design is still
open, or another lane is blocked on it — that one ships alone, since unblocking is the whole point of
shipping it.

### C++

| Skill | What it does |
|---|---|
| `/cpp-guidelines` | The C++23 standards and load-bearing design principles used across these projects — `std::expected` error handling, dependency injection, configuration at construction time, `enum class` over `bool` in API surface, binary literals for bit patterns, data-driven design, testability, zero-warning policy. Defers to each project's `.clang-tidy` and `AGENT.md`. |
| `/apply-guidelines [path…]` | Refactors existing code into conformance with those guidelines. Surveys and reports a ranked findings table before touching anything, then works module by module, bottom-up, building and testing between passes. Scopes to the paths you give it; defaults to the whole source tree. |
| `/sanitize` | Builds and runs tests under ASan/UBSan/TSan, then diagnoses each report to a root cause. Uses the project's own sanitizer preset when one exists, otherwise a disposable build tree. |

### Analysis

| Skill | What it does |
|---|---|
| `/analyze-project` | Full project analysis: scope, architecture, data and execution flow, a deep performance pass, strengths, weaknesses, suggested next features. |
| `/sloc [path…]` | Source lines of code — grand total plus per-module and per-language breakdowns, each split into project vs. test code. |

### Releases

| Skill | What it does |
|---|---|
| `/add-release-note` | Drafts changelog entries for the branch, matching the project's existing style. Finds AppStream `metainfo.xml`, `CHANGELOG.md`, or `NEWS` automatically. |
| `/draft-release [version]` | Bumps the version wherever the project actually keeps it, stamps the changelog, commits, and pushes the release branch or tag so CI builds a draft. Publishes nothing. |
| `/publish-release [version]` | The gate before going public: refuses until every CI job is green and every expected artifact is attached, then publishes, marks it latest, and opens the next development cycle in the changelog. |
| `/update-flathub [version]` | Bumps a published release into its `flathub/<app-id>` manifest — recomputes the source tarball checksum and opens the pull request. |

These four are a pipeline: add notes as you go, `/draft-release` to cut it, `/publish-release`
once CI proves the artifacts exist, and `/update-flathub` for anything shipped on Flathub.

#### How the release skills adapt per project

Our repositories do not share one release procedure, so the skills detect the one each project
actually uses rather than hardcoding any of them — via
`plugins/contour-workflows/lib/release-model.sh`, which probes for the version source
(`metainfo.xml`, a committed `version.txt`, `git describe`, or a literal `project(… VERSION …)`),
the changelog file, and how the release workflow is triggered.

Where detection is ambiguous, or a project wants to pin the answer, commit a
`.github/release.json` — its fields are merged over whatever was detected:

```json
{
  "versionSource": "metainfo.xml",
  "changelog": "metainfo.xml",
  "trigger": "release-branch-pr",
  "artifacts": ["*.deb", "*.dmg", "*.msi", "*.zip"],
  "syncVersion": ["vcpkg.json"]
}
```

`/draft-release` and `/publish-release` both refuse to run against a workflow that only builds
*after* a release is published, because that ordering makes it impossible to verify artifacts
before publishing.

## Hooks

The plugin ships three hooks.

### clang-format on edit (PostToolUse)

After Claude edits or writes a C/C++ file, the file is reformatted in place with
`clang-format`, so formatting noise never reaches review.

It is deliberately conservative and no-ops unless every condition holds:

- the edited file has a C/C++ extension,
- a `.clang-format` file exists at or above the file's directory,
- a `clang-format` is found — and, when the project declares the build it is judged by, that
  build exactly (below).

So it stays silent in non-C++ repos and in C++ repos that don't define a style.

#### Declaring the formatter build: `.clang-format-version`

Two clang-format builds can disagree about the same file — including two that print the same
release number. A CI job that installs a distribution snapshot and a developer's IDE-bundled
binary are both "22.1.x" and are not the same formatter, and a formatter at the wrong build
rewrites code the project's own style check already accepted. Every line of that diff is "just
formatting", so review does not catch it; the check does, after the push. Running such a binary
with a write on every edit is the worst place for it.

A project states which build it is judged by in a `.clang-format-version` file at or above the
edited file (the nearest one applies):

```
# The clang-format build CI checks formatting with: PyPI's clang-format==22.1.8.
version: clang-format version 22.1.8
```

| Key | Meaning |
|---|---|
| `version` | The first line of `clang-format --version`, compared **exactly** — vendor prefix and build suffix included, because the suffix is what tells two same-numbered builds apart. Repeatable; each line is one accepted build. At least one is required. |
| `binary` | A command name to try before plain `clang-format`, such as `clang-format-22`. Repeatable, tried in order. Must be `clang-format` or `clang-format-*` and resolved on `PATH` — never a path, so a committed file cannot make the hook execute something the repository ships, or something that is not a formatter. |

Blank lines and `#` comments are ignored; anything else is an error. Take the `version` line from
the formatter your CI actually runs — its log, or `clang-format --version` in the same image — not
from the one on your machine.

**Pin an exact release in CI, not a distribution's rolling package.** apt.llvm.org's
`clang-format-22`, for instance, is a snapshot that changes build under the same version number:
declare it and the declaration goes stale the next time the mirror moves, while every developer has
to chase the mirror to format at all. LLVM publishes each release on PyPI
(`pip install clang-format==22.1.8`), one build with one banner on Linux, macOS and Windows — so CI
and every developer machine can run the declared build natively. Such a build needs no `binary:`
line.

What the hook then does:

| Situation | Writes? | Tells Claude |
|---|---|---|
| Declared, and some candidate reports a declared build | yes, with that build | that it reformatted the file, and with which build (only when the file changed) |
| Declared, and no candidate reports a declared build | **no** | once per file per session: the expected builds and every binary it found with what each reported, so the session formats with the declared build itself |
| Declared, but the file cannot be used (unknown key, no `version`, a bad `binary`) | **no** | once per file per session: what is wrong with the declaration |
| No declaration | yes, with the first `clang-format` on `PATH` — the behaviour before declarations existed | that it reformatted the file, naming the build it used and that the project declares none |
| No declaration and no `clang-format` | no | nothing |

Every candidate is tried: each declared `binary`, then `clang-format`, and for each name **every**
match on `PATH`, not just the first — so a correct build further down `PATH` is still found behind
an IDE-bundled one.

A project with no declaration keeps the old behaviour on purpose: it states no build, so it cannot
be wrong about one, and switching the hook off for every project that has not adopted the file
would be a silent regression. Once a project's CI pins a formatter, though, it should declare it —
and ideally have CI assert that the formatter it installed still matches the declaration, so a
change of build on the CI side is a loud one-line update rather than a silent disagreement.

The formatter runs from the file's own directory on a relative path. A user-side wrapper on `PATH`
that forwards its arguments into another environment — for instance a `clang-format-22` script
calling `wsl.exe -e clang-format-22 "$@"` on Windows — therefore needs no path translation, and is
held to the declaration like any other candidate: its `--version` must report the declared build.
That wrapper belongs to one developer's machine, which is why the declaration itself has no way to
name one.

### kill guard (PreToolUse)

Blocks a `Bash` command that would kill the terminal by **name** — `pkill -x contour`,
`pkill -f contour`, `killall contour`, or `kill $(pgrep -x contour)`. Those select processes
by name, so a teardown aimed at a build-tree test binary
(`out/…/src/contour/contour`) also SIGKILLs a developer's daily-driver terminal
(`/usr/local/bin/contour`) — every process called `contour` dies at once. This actually
happened: a session cleaning up its live-test instances SIGKILLed the running editor terminal.

When it blocks, it explains the safe rewrite: kill the PID you spawned, or match a unique
path/socket — `pkill -f "$SOCKET"`, `pkill -f 'out/clang-*/src/contour/contour'`. Kills scoped
to a path, socket, or PID (including an explicit `pkill -f '/usr/local/bin/contour'` when you
truly mean the installed one) pass through untouched, so it never fires in a repo that has no
`contour` process. The protected names are data-driven — set `CLAUDE_KILL_GUARD_NAMES`
(space-separated) to guard a different set. Like the formatter, it fails open: any parsing
trouble allows the command rather than wedging Bash.

To opt out of either hook, disable the plugin's hooks in `/plugin` — or install the skills
without them by copying the `skills/` directory into a project.

Both GitHub and GitLab are supported where it matters (`/create-pr`, `/draft-pr`, `/update-pr`,
`/address-review`, `/fix-ci`, `/work-issue`); the platform is detected by probing `gh` and
`glab` rather than by pattern-matching the remote URL, so self-hosted GitLab works.

### orchestration guards (PreToolUse)

`skills/orchestrate/orchestrate.py guard` runs before `Bash` and before `Agent`, and fails open:

- **Bash:** refuses an `until`/`while` loop over `pgrep -f`/`pkill -f` — the pattern matches the
  waiting shell's own command line, so the loop never ends — and points at `orchestrate.py wait-pid`.
  Also refuses `git rebase --exec`/`-x`: commands there inherit `GIT_DIR`, and a test that ran git
  under it once rewrote a shared repository's config. `CLAUDE_ORCHESTRATE_ALLOW_REBASE_EXEC=1` lifts
  that one. And refuses a loop polling `gh run`/`gh pr checks`/`gh api` more often than every two
  minutes: the API limit is shared by every agent and the controller.
- **Agent:** refuses a background dispatch to a non-read-only agent whose brief mentions building or
  testing but carries neither the block `orchestrate.py rules` prints nor its two load-bearing rules
  (wait by PID, hand over). Reviewers, researchers and foreground agents are never checked.

### status-board staleness guard (UserPromptSubmit, Stop, PostToolUse)

`skills/status-board/board.py check --hook …` keeps a status board's page as current as its
data. Each runs in a few milliseconds and prints nothing unless the session has used a board in the
last 24 hours:

- **PostToolUse on Bash** attaches the session to the board its first `board.py` command used,
  and, once the published page is over 30 minutes behind the newest event, adds one line naming the
  publish to make. A shell-level match on `board.py` keeps every other command from starting Python.
- **PostToolUse on Artifact** records a publish of the board's page — the hash the page carries,
  and the URL on a first publish — so no acknowledgement step exists to forget.
- **UserPromptSubmit** adds one line of context when the page lags the data, a ledger moved, or a
  running phase has had no event for 90 minutes.
- **Stop** blocks the end of a turn that leaves events unpublished or a ledger unread, naming the
  command to run; never twice in a row, and only a warning while the Artifact tool is marked
  missing.
- Both also speak of **S11**, a top-priority phase nothing runs, blocks or parks, and **S13**, work
  in a phase's worktree (a process there on Linux, or its branch moved within the hour) while the
  board shows it ready or parked — S13 at most once per phase an hour. `check` adds **S12**, a phase
  shown running whose worktree has been idle past the limit (3 h, 8 h at night).

## Contributing

### Adding a skill

1. Create `plugins/contour-workflows/skills/<name>/SKILL.md`. The filename must be
   **uppercase `SKILL.md`** — a lowercase `skill.md` is silently ignored and the skill will
   never load.
2. Frontmatter:
   ```yaml
   ---
   name: my-skill
   description: One or two sentences covering what it does *and* when to use it. This is
     the only thing Claude sees when deciding whether to reach for the skill, so lead with
     the trigger, not the implementation. At most 1024 characters; validate.py checks it.
   argument-hint: "[optional-arg]"
   allowed-tools: Bash(git:*), Read, Grep, Glob
   ---
   ```
3. Keep `allowed-tools` as tight as the skill actually needs. The subagent tool is named
   `Agent` (not `Task`). Scoped `Bash(git:*)`-style patterns are the default; bare `Bash` is
   justified only where the command set genuinely cannot be enumerated — `/rebase` must build with
   whatever the repository uses (`cargo`, `go`, `npm`, `make`, a CMake preset), `/work-issue`
   and `/fix-ci` inherit that because they invoke it, and `/address-review` needs it for its own
   build-and-test step. If a skill invokes another, its `allowed-tools`
   has to cover what the callee runs, so widen deliberately and say why rather than by reflex.
4. Bundle supporting scripts next to `SKILL.md` and reference them via
   `${CLAUDE_PLUGIN_ROOT}` — never `~/.claude/...`. Plugins run from a cache directory, so
   absolute home paths break on install:
   ```bash
   bash "${CLAUDE_PLUGIN_ROOT}/skills/my-skill/helper.sh"
   ```
5. If the skill opens or edits a pull/merge request, do not restate the PR procedure — read
   `lib/pr-conventions.md` and cite its sections by heading. Platform detection, branch handling,
   the changelog label rule, and the title/body composition rules live there so that `/create-pr`,
   `/draft-pr`, and `/update-pr` cannot drift apart. Improvements belong in that file.
6. If the skill can turn up a real problem that is not the one it was asked about — a pre-existing
   bug, a finding in untouched code, a CI job that was already red — read
   `lib/adjacent-problems.md` and cite its sections rather than inventing another private version
   of "note it and move on". That file's own header says which skills act on the policy and which
   only borrow its *Classification* vocabulary; which group a new skill joins follows from whether
   it commits.
7. If the skill needs the branch on top of a base that may have moved, invoke `/rebase` rather than
   open-coding `git rebase` — conflict handling, verification, and the `--force-with-lease`
   semantics live there. Two git details it settles are worth knowing before you hand-roll any of
   this: a branch made with `git checkout -b x origin/master` has an `@{upstream}` but no remote
   branch of its own, so `@{upstream}` is the wrong test for "is this published"; and a bare
   `--force-with-lease` is defeated by any fetch, so name the expected SHA.
8. If the skill implements a change in stages, read `lib/phase-gates.md` for what a plan must
   contain and how a phase is closed, rather than defining your own gate.
9. If the skill publishes a branch, rewrites history, stashes, or has to separate two changes in
   one tree, read `lib/git-safety.md` and cite its sections. Every rule in it exists because four
   skills each derived it independently and at least one got it wrong.
10. If the skill coordinates a sprint across several sessions, or is one of the sessions being
   coordinated, read `lib/team-protocol.md` for the role and lane contract and `lib/sprint-board.md`
   for the board schema. Two rules there are easy to re-derive wrongly and expensive to get wrong:
   a ticket records its *component*, never the session holding it, and a ticket is Done only when
   the PR closing it merged with CI green.
11. Add it to the table above.
12. Bump `version` in **both** `plugins/contour-workflows/.claude-plugin/plugin.json` and
   the entry in `.claude-plugin/marketplace.json`. The version is pinned, so users receive
   nothing until it changes.

### Writing portable skills

This plugin is shared across an organization and published publicly. That rules out a few
habits that are fine in a personal skill:

- **No personal identity.** Use `git commit -s` so the `Signed-off-by:` trailer comes from
  whoever is actually committing. Never hardcode a name or email.
- **No hardcoded default branch.** Resolve it:
  `git symbolic-ref --short refs/remotes/origin/HEAD`, stripping `origin/`. Do not assume
  `master` or `main`.
- **No repo-specific special cases.** Detect the condition instead — check whether a
  changelog file exists, whether a label is defined — so the skill degrades gracefully
  elsewhere.
- **No secrets, ever.** No tokens, keys, internal hostnames, or credential-bearing config.
  `.gitignore` blocks the usual suspects, but it is not a substitute for looking.

### Validating

```
claude plugin validate ./plugins/contour-workflows --strict
```

A change to the clang-format hook runs its tests, which drive the real hook against fake
formatters — and `--mutants`, which breaks one property of the hook at a time and requires exactly
the cases that exist for that property to fail. CI runs both on Linux and on macOS's bash 3.2:

```
bash scripts/test-clang-format-hook.sh
bash scripts/test-clang-format-hook.sh --mutants
```

A new case for a new property gets a mutant row too; a suite that has only been seen passing has
not been seen to test anything.

A change to the status board runs its self-test: the fold's derived states and metrics table by
table, every CLI refusal in a throwaway repository and its linked worktree, eight concurrent
writers, each hook mode against recorded stdin, `sync` and `tick` against a fake `gh`, the import of a trimmed
copy of a real run (twice: the second appends nothing), and the page rendered from it — balanced,
self-contained, within its size budget, every anchor resolving. It also runs the 1.x suite in
`legacy/`, which needs `pip install markdown`:

```
python3 plugins/contour-workflows/skills/status-board/selftest.py
```

A change to quiet mode runs its self-test, which drives the script against a fake process table, so
no process of the machine is touched:

```
python3 plugins/contour-workflows/skills/quiet-mode/selftest.py
python3 plugins/contour-workflows/skills/orchestrate/selftest.py
```

Then install from a local path to try changes before pushing:

```
/plugin marketplace add /path/to/claude-marketplace
/plugin install contour-workflows@contour-terminal
```

> **This is for local development only.** `marketplace add` with a path writes a
> `directory` source into `settings.json`, pinned to an absolute path on *this*
> machine:
>
> ```json
> "contour-terminal": {
>   "source": { "source": "directory", "path": "/home/you/projects/claude-marketplace" }
> }
> ```
>
> That entry shadows the `github` source above. Carry the file to a machine where the
> path does not exist — a second workstation, a different `$HOME`, a container — and
> the marketplace silently fails to resolve: it stops appearing in
> `claude plugin marketplace list`, and every skill and hook the plugin provides stops
> loading. Nothing in `settings.json` looks wrong — the plugin is still listed under
> `enabledPlugins` — so the only symptom is that the commands are gone.
>
> Switch back before sharing or syncing `settings.json`:
>
> ```
> /plugin marketplace remove contour-terminal
> /plugin marketplace add contour-terminal/claude-marketplace
> ```

## License

Apache-2.0. See [LICENSE](LICENSE).
