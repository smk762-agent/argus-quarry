---
status: proposed
date: 2026-07-22
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [store, read-only]
---

# 0004. Keep every read path from mutating the pool or reading past an un-checkpointed WAL

## Context and problem

The pool is often inspected from a read-only mount, including `$QUARRY_HOME` mounted `:ro` (issue #5). A read that
opened the database read-write, or that served rows while a WAL still held un-checkpointed commits, would either fail
on that mount or show stale data (`store.py` module docstring; `DESIGN.md` section 9).

## Decision drivers

- A `:ro` `$QUARRY_HOME` must still list, stat, export and verify (issue #5; `store.py` module docstring).
- Serving past an un-checkpointed WAL would report a pool that is not the one on disk (`store.py` module docstring).

## Considered options

1. **Read paths open through `ProvenanceStore.open_readable`.** Chosen (`store.py` module docstring).
2. **Fall back to a read-write open when the read-only open fails.** Rejected: that mutates a pool the caller asked
   only to read (`store.py` module docstring).

## Decision

`list`, `stats`, `export`, `verify` without `--repair`, and the server open through `ProvenanceStore.open_readable`
(the CLI's `_open_reader`). That open tolerates a read-only home and refuses to read past an un-checkpointed WAL
rather than serve stale data. A read path does not fall back to a read-write open (`store.py` module docstring;
`DESIGN.md` section 9). The checks are `test_server::test_read_only_home_with_a_hot_wal_is_unavailable_not_stale`,
`test_server::test_legacy_pool_served_read_only_is_unavailable_not_500` and
`test_store::test_open_readable_rejects_an_unmigrated_pool` (`INVARIANTS.md`).

## Consequences

- Good: inspection cannot rewrite the pool, and a hot WAL is an error rather than a stale listing.
- Bad: a reader of a pool that still needs migration or a checkpoint has to run a write command first.

## When to revisit

Not recorded.

## Sources

- 1833fa2, "fix(server): make the read path genuinely read-only (#5)".
- `src/argus_quarry/store.py` module docstring.
- `DESIGN.md` section 9.
- smk762/argus-quarry#5.
- `INVARIANTS.md` read-path row.
- smk762/argus-quarry#82.
