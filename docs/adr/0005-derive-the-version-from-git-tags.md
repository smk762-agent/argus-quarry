---
status: proposed
date: 2026-07-02
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [release, versioning]
---

# 0005. Derive the package version from git tags; never hand-edit it

## Context and problem

A version written by hand in the tree drifts from the tag that publishes PyPI and the image. The first release
workflow made the version come from the tag (a39520e).

## Decision drivers

- PyPI and the GHCR image publish from a `v*` tag (`CLAUDE.md` "Conventions & gotchas"; `CHANGELOG.md` header).
- A hand-edited version is a gap no product test would catch unless the generator is the only writer (`CLAUDE.md`
  "Must never happen").

## Considered options

Not recorded.

## Decision

The version is derived by `hatch-vcs` from git tags. `_version.py` is generated and gitignored. A release tags
`vX.Y.Z`. Nobody edits a version field by hand (`CLAUDE.md` "Must never happen" and "Conventions & gotchas";
a39520e).

## Consequences

- Good: the installed version matches the tag that built it.
- Bad: a checkout without git history cannot derive a real version; the image build passes `VERSION` instead
  (`Dockerfile`).

## When to revisit

Not recorded.

## Sources

- a39520e, "build: tag-driven versioning + PyPI release workflow".
- `CLAUDE.md` "Must never happen" and "Conventions & gotchas".
- `pyproject.toml` `[tool.hatch.version]`.
- smk762/argus-quarry#82.
