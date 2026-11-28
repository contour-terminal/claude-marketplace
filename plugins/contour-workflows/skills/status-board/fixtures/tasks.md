# acme — status

Local-only tracker: excluded via `.git/info/exclude`, never committed. Times are local, from `date`, to the second.

**Last updated:** 2026-03-14 16:05:41

## Current plan: streaming input for the parser, with the cache and CLI to match

Done means one pull request to `main` with all four lanes landed on the integration branch
`streaming`, CI green, and the migration guide written. No release in this plan.

| Lane | Tasks done | State | Where it is |
|---|---|---|---|
| Parser: streaming input | 3/3 | landed | on `streaming` at `4f2a91c`; 212/212 tests |
| Cache: content-hash keys | 2/4 | running | task 3 in review |
| CLI: `watch` subcommand | 1/3 | blocked — on the debounce ruling | |
| Docs: migration guide | 0/2 | queued | starts when the CLI lane lands |

**Now:** cache task 3 in review.
**Next:** cache task 4 → CLI tasks 2–3 → docs lane → one PR, CI green → merge.

## Tasks

### Parser

Reads input as it arrives instead of buffering the whole file first.

- 1 done: A `ByteSource` seam the reader takes
- 2 done: The incremental tokenizer
- 3 landed: Stream the parser over it
    - 212/212 tests; merged into `streaming` at `4f2a91c`

### Cache

Keys every entry on a hash of its content, so a moved file still hits.

- 1 done: Content hashing for every entry
- 2 done: The on-disk index
- 3 in review: Eviction under memory pressure
    - review round 1 at `9eb3a7c`
- 4 queued: Drop the path-keyed index

### CLI

A `watch` subcommand that re-parses on every change.

- 1 done: Subcommand skeleton
- 2 blocked: Debounce file events
    - waits on the ruling on how long a burst lasts
- 3 queued: Report each change once

### Docs: migration guide

- 1 queued: The guide
- 2 queued: Examples for every changed flag

## Key rulings

- A file that changes while it is streamed is read to the length it had when streaming began.
