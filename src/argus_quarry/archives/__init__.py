"""Local metadata archives of large public-domain datasets, searchable and sliceable.

``name -> Archive`` registry, mirroring :mod:`argus_quarry.downloaders`. An archive
is configured by ``ARGUS_QUARRY_<NAME>_DIR`` and indexed with ``argus-quarry archives
index``; slices of it land through the shared ingest pipeline. The archive dirs are
only ever read (mount them ``:ro``); everything archives write goes under ``$ARGUS_QUARRY_HOME``.
"""

from __future__ import annotations

from argus_quarry.archives.base import (
    DEFAULT_BUILD_MEMORY,
    INT_MAX,
    PAGE_MAX,
    SEMANTIC_MAX,
    SLICE_MAX,
    Archive,
    ArchiveQuery,
    ArchiveUnavailable,
    IndexStale,
    ItemNotFound,
    SliceSpec,
    split_collections,
)
from argus_quarry.archives.megalith import MegalithArchive
from argus_quarry.archives.pd12m import PD12MArchive
from argus_quarry.config import QuarryConfig

_REGISTRY: dict[str, type[Archive]] = {
    PD12MArchive.name: PD12MArchive,
    MegalithArchive.name: MegalithArchive,
}


def available_archives() -> list[str]:
    return sorted(_REGISTRY)


def get_archive(name: str, config: QuarryConfig) -> Archive:
    factory = _REGISTRY.get(name)
    if factory is None:
        raise KeyError(f"unknown archive '{name}'; available: {', '.join(available_archives())}")
    return factory(config)  # a KeyError from inside the constructor is a real error, not "unknown"


def slice_command(spec_file: str = "slice.json") -> str:
    """The CLI invocation that lands a saved slice (what the UI shows when fetch is disabled)."""
    return f"argus-quarry archives fetch {spec_file}"


__all__ = [
    "DEFAULT_BUILD_MEMORY",
    "INT_MAX",
    "PAGE_MAX",
    "SEMANTIC_MAX",
    "SLICE_MAX",
    "Archive",
    "ArchiveQuery",
    "ArchiveUnavailable",
    "IndexStale",
    "ItemNotFound",
    "SliceSpec",
    "available_archives",
    "get_archive",
    "slice_command",
    "split_collections",
]
