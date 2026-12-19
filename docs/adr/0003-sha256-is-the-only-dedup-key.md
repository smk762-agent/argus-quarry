---
status: proposed
date: 2026-07-01
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [dedup, ingest]
---

# 0003. Dedup only on `sha256`; treat `phash` as informational metadata

## Context and problem

The same bytes can arrive from more than one URL, and a rerun must not land a second copy. Near-duplicate detection
is a different question: two photographs of one scene are not the same file, and curator already keeps the best
representative (`DESIGN.md` "Out of scope").

## Decision drivers

- Exact-duplicate ingest is a no-op (`store.py` module docstring; `DESIGN.md` section 2).
- Near-dup is argus-curator's job (`DESIGN.md` "Out of scope"; `ingest.py` module docstring).

## Considered options

1. **`sha256` is the only dedup key.** Chosen (`DESIGN.md` section 2; `ingest.py` module docstring).
2. **Dedup on `phash`.** Rejected: near-dup belongs to curator, and a matching `phash` must never drop a distinct file
   (`DESIGN.md` "Out of scope").

## Decision

`photographs.sha256` is `UNIQUE`. Ingest skips bytes the pool already has. `phash` may be recorded when cheap and
never decides a duplicate (`store.py` module docstring; `models.py` `Photograph`). The checks are
`test_ingest::test_exact_duplicate_bytes_are_deduped` and `test_ingest::test_a_matching_phash_never_dedups`
(`INVARIANTS.md`).

## Consequences

- Good: reruns are idempotent, and two different files that look alike both land.
- Bad: visually similar shots stay in the raw pool until curator selects among them.

## When to revisit

Not recorded.

## Sources

- 0bde4a1, `DESIGN.md` section 2 and "Out of scope".
- `src/argus_quarry/store.py` and `src/argus_quarry/ingest.py` module docstrings.
- `INVARIANTS.md` sha256-dedup row.
- smk762/argus-quarry#82.
