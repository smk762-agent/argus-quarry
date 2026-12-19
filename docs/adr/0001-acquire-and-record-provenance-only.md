---
status: proposed
date: 2026-07-01
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [scope, suite]
---

# 0001. Acquire public-domain and CC0 images and record provenance; leave scoring, near-dup, faces and captioning downstream

## Context and problem

The Argus suite already scores, near-dups, clusters faces and captions in argus-curator and argus-lens. A new
acquisition tool that rebuilt those stages would diverge from them (`DESIGN.md` "Where it fits in the suite" and
"Scope", 0bde4a1). The quarry's job is to land public-domain and CC0 images with the provenance the rest of the suite
consumes.

## Decision drivers

- Curator already keeps the best near-dup representative and scores training suitability (`DESIGN.md` "Out of scope").
- Captioning is argus-lens's (`DESIGN.md` "Out of scope").
- The suite map in `CLAUDE.md` assigns acquisition to quarry and curation/captioning downstream.

## Considered options

1. **Acquisition and provenance only.** Chosen in the first commit (`DESIGN.md` "What this is", 0bde4a1).
2. **A second quality, face or caption stack inside quarry.** Rejected: a second stack would diverge from curator and
   lens (`DESIGN.md` "Out of scope").

## Decision

Quarry downloads public-domain and CC0 images, records provenance and licence, and lands them in a category-sorted raw
pool. It does not score quality, near-dup, detect faces or write captions (`DESIGN.md` sections 1–2; `CLAUDE.md` "What
this is"). `phash` may be stored as informational metadata and never drives a quarry decision (ADR-0003).

## Consequences

- Good: one owner for each later stage, and quarry stays a producer of `DATASET_DIR`.
- Bad: a caller who wants scores or captions has to run curator or lens after export.

## When to revisit

Not recorded.

## Sources

- 0bde4a1, `DESIGN.md` sections 1, 2 and 11.
- `CLAUDE.md` "What this is".
- smk762/argus-quarry#82.
