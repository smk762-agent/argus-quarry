# Architecture decision records

argus-quarry's own decisions, one per file, in the MADR format that
[cortex ADR-0001](https://github.com/smk762/argus-cortex/blob/dev/docs/adr/0001-record-architecture-decisions.md) sets
out. Suite-wide decisions live in [argus-cortex's `docs/adr/`](https://github.com/smk762/argus-cortex/tree/dev/docs/adr);
quarry's records build on these:

- [cortex ADR-0002](https://github.com/smk762/argus-cortex/blob/dev/docs/adr/0002-share-code-through-cortex-and-talk-over-http.md):
  share code through argus-cortex; talk across repos over HTTP.
- [cortex ADR-0003](https://github.com/smk762/argus-cortex/blob/dev/docs/adr/0003-paved-roads-for-dangerous-operations.md):
  one cortex helper per dangerous operation. Quarry joins pool paths with `safe_join`.
- [cortex ADR-0005](https://github.com/smk762/argus-cortex/blob/dev/docs/adr/0005-dev-is-the-default-branch-main-only-takes-releases.md):
  `dev` is the default branch; `main` only takes releases.
- [cortex ADR-0012](https://github.com/smk762/argus-cortex/blob/dev/docs/adr/0012-services-bind-loopback-by-default-write-routes-need-a-service-token-off-loopback.md):
  services bind loopback by default; write routes need a service token off loopback.

Start a new record from [`0000-template.md`](0000-template.md) with the next free number, and add it to this table. An
accepted ADR is never edited: a change of mind is a new ADR that supersedes it, and only the old one's `status` and
`superseded-by` change.

The records below were backfilled by an agent from `DESIGN.md`, `CLAUDE.md`, `INVARIANTS.md` and the first commits
(#82). **They are drafts, `proposed` until smk762 accepts each one.**

| ADR | Title | Status | Date |
|---|---|---|---|
| [0001](0001-acquire-and-record-provenance-only.md) | Acquire public-domain and CC0 images and record provenance; leave scoring, near-dup, faces and captioning downstream | proposed | 2026-07-01 |
| [0002](0002-licence-policy-lives-only-in-the-ingest-gate.md) | Keep licence policy in the ingest gate alone; downloaders report the raw licence string | proposed | 2026-07-01 |
| [0003](0003-sha256-is-the-only-dedup-key.md) | Dedup only on `sha256`; treat `phash` as informational metadata | proposed | 2026-07-01 |
| [0004](0004-read-paths-must-not-mutate-the-pool.md) | Keep every read path from mutating the pool or reading past an un-checkpointed WAL | proposed | 2026-07-22 |
| [0005](0005-derive-the-version-from-git-tags.md) | Derive the package version from git tags; never hand-edit it | proposed | 2026-07-02 |

`0000-template.md` is cortex's template, not a decision; its link to ADR-0001 points at cortex's record.
