---
status: proposed
date: 2026-07-01
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [licence, ingest]
---

# 0002. Keep licence policy in the ingest gate alone; downloaders report the raw licence string

## Context and problem

Quarry reads licence labels from archives it does not control. If a downloader filtered on its own reading of those
labels, two archives could disagree about what "free" means, and a later policy change would have to be hunted through
every source (`ingest.py` module docstring; `CLAUDE.md` "Conventions & gotchas").

## Decision drivers

- Provenance-first: a record with no accepted licence never lands (`DESIGN.md` section 11).
- A new downloader or archive must not become a second policy (`CLAUDE.md` "Conventions & gotchas").

## Considered options

1. **One gate in ingest.** Downloaders and archives report the raw licence string and never filter. Chosen
   (`ingest.py` module docstring).
2. **Per-downloader filtering.** Not recorded as a considered alternative in the sources; the ingest docstring states
   the chosen rule.

## Decision

Licence policy lives only in ingest, through `normalise_licence` / `is_accepted_licence`. A downloader or archive
reports the raw licence string on every candidate and never filters (`ingest.py` module docstring). The checks are
`test_commons::test_commons_reports_a_non_free_licence_instead_of_filtering_it`,
`test_commons::test_only_ingest_applies_licence_policy` and `test_ingest::test_non_free_licence_is_quarantined`
(`INVARIANTS.md`).

## Consequences

- Good: a policy change is one function, and every source is judged the same way.
- Bad: a downloader cannot skip a download it already knows will be quarantined; ingest still records the candidate.

## When to revisit

Not recorded.

## Sources

- 0bde4a1, `src/argus_quarry/ingest.py` module docstring.
- `CLAUDE.md` "Conventions & gotchas".
- `INVARIANTS.md` licence-policy row.
- smk762/argus-quarry#82.
