"""Export — publish a clean, curator-ready ``<category>/<subject>/`` tree into ``DATASET_DIR``.

Quarry fetches into a raw pool it fully owns; ``export`` then publishes a
filtered view (symlink by default, ``--copy`` when a mount can't cross the
boundary). Because the pool stays separate, a subset (e.g. only ``CC0``, or a
single category) can be re-published without re-downloading, and a curator scan
only ever sees clean images sorted by category.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import structlog
from argus_cortex.provenance import Provenance

from argus_quarry.config import QuarryConfig
from argus_quarry.models import SUBJECT_CATEGORIES, Photograph, normalise_licence
from argus_quarry.store import ProvenanceStore

logger = structlog.get_logger()


@dataclass
class ExportResult:
    dest: str
    mode: str
    published: int = 0
    skipped: int = 0
    missing: int = 0
    subjects: set[str] = field(default_factory=set)


#: Who wrote a sidecar. Darkroom records share the ``<stem>.json`` naming, so a reader checks this first.
PRODUCER = "argus-quarry"
#: Version of the sidecar shape; bump it when a field changes meaning or goes away.
SIDECAR_SCHEMA = "argus-quarry.provenance/1"
#: Categories whose photos show a real person. Their subjects never consented to their likeness being used.
LIKENESS_CATEGORIES = frozenset({"identity"})
#: The categories known to show no person. The mark fails closed: any other category (a new one, a variant
#: spelling) is marked like a person category, since an absent mark must never read as "no person here".
NO_LIKENESS_CATEGORIES = frozenset(SUBJECT_CATEGORIES) - LIKENESS_CATEGORIES
#: The row fields a sidecar carries: licence, where the bytes came from, who made them, and their hash.
_PROVENANCE_FIELDS = (
    "category", "subject", "title", "photographer", "year", "source", "source_url", "licence",
    "attribution", "remote_url", "fetched_from", "sha256", "width", "height", "file_size", "downloaded_at",
    "captured_at", "captured_at_source", "camera_make", "camera_model", "capture_medium",
)  # fmt: skip


def provenance_path(dst: Path) -> Path:
    """The sidecar beside a published file: ``a.jpg`` -> ``a.json``, the name curator's ``--carry-sidecars`` carries."""
    return dst.with_suffix(".json")


def provenance_record(ph: Photograph) -> dict:
    """The sidecar for *ph*: its row's provenance, the suite's shared ``Provenance`` and the likeness mark.

    A licence covers the photo, not the person in it. Every photo in a person category is marked
    ``likeness_consent: false`` explicitly (argus-mask#19), so curator and mask refuse it as a face
    source rather than read consent into a missing field. Other categories carry no mark.
    """
    record: dict = {"producer": PRODUCER, "schema": SIDECAR_SCHEMA, **ph.model_dump(include=set(_PROVENANCE_FIELDS))}
    record["provenance"] = Provenance(
        kind="stock",
        source=ph.source_url or ph.remote_url or ph.source,
        license=ph.licence or "",
        notes=ph.attribution or "",
    ).model_dump(mode="json")
    record.update(likeness_mark(ph.category))
    return record


def likeness_mark(category: str) -> dict:
    """``likeness_consent: false`` and its note unless ``category`` is one known to show no person
    (:data:`NO_LIKENESS_CATEGORIES`, compared case- and space-insensitively): an unknown category is marked.
    The sidecar and the ``/photos`` API both carry it, so a consumer reading either one sees the same mark."""
    # Collapse internal whitespace too: the docstring's space-insensitive match, not only strip().
    key = " ".join((category or "").split()).casefold()
    known = {" ".join(name.split()).casefold() for name in NO_LIKENESS_CATEGORIES}
    if key in known:
        return {}
    return {
        "likeness_consent": False,
        "likeness_note": "a real, possibly named person; the licence covers the photo, not consent to use their likeness",
    }


def _safe_part(value: str | None) -> bool:
    """True if ``value`` is a single path component (no separator, ``..``, NUL or absolute path)."""
    return bool(value) and value not in {".", ".."} and not any(c in value for c in "/\\\0")


def _within(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def _write_provenance(ph: Photograph, dst: Path) -> None:
    """Write ``dst``'s provenance sidecar atomically, so a reader never sees half of one."""
    sidecar = provenance_path(dst)
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    tmp = sidecar.with_name(f".{sidecar.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(provenance_record(ph), indent=2, sort_keys=True) + "\n")
        os.replace(tmp, sidecar)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _publish_one(src: Path, dst: Path, mode: str) -> None:
    """Publish ``src`` at ``dst`` atomically: stage it under a temp name, then swap it in.

    A failure leaves whatever ``dst`` was before (an earlier export's file) untouched.
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    staged = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    try:
        staged.unlink(missing_ok=True)
        if mode == "copy":
            shutil.copy2(src, staged)
        else:  # symlink
            staged.symlink_to(src.resolve())
        os.replace(staged, dst)  # replaces a symlink itself, never its target
    except BaseException:
        staged.unlink(missing_ok=True)
        raise


#: Sidecar suffixes that share a published file's stem without being another published file.
_SIDECAR_SUFFIXES = frozenset({".json", ".txt", ".xmp", ".tmp"})


def _stem_taken(dst: Path, claimed: dict[Path, str]) -> bool:
    """True if another published file already owns ``dst``'s ``<stem>.json`` sidecar.

    ``a.jpg`` and ``a.tif`` in one subject would share ``a.json``; the second would overwrite the
    first's licence record. Checks this run's claims and files an earlier export left behind.
    Only a file that passes both claims the sidecar, so a skipped file never locks out the one an
    earlier export published (whatever order this run meets them in).
    """
    sidecar = provenance_path(dst)
    if claimed.get(sidecar, dst.name) != dst.name:
        return True
    try:
        siblings = list(dst.parent.iterdir())
    except OSError:  # no dest dir yet: nothing published there
        siblings = []
    if any(
        p.name != dst.name and not p.name.startswith(".") and p.stem == dst.stem
        and p.suffix.lower() not in _SIDECAR_SUFFIXES
        for p in siblings
    ):  # fmt: skip
        return True
    claimed[sidecar] = dst.name
    return False


def export_tree(
    config: QuarryConfig,
    store: ProvenanceStore,
    dest: str | Path,
    *,
    mode: str = "symlink",
    licences: list[str] | None = None,
    subject: str | None = None,
    category: str | None = None,
) -> ExportResult:
    """Publish complete photographs into ``dest`` as ``<category>/<subject>/<file>``.

    Each published file gets a ``<stem>.json`` sidecar (:func:`provenance_record`), written first:
    a photo whose provenance can't be written is not published. A second file with the same stem in
    one subject is skipped, since it would share (and overwrite) that sidecar.
    """
    dest_root = Path(dest)
    # The raw pool and the published tree stay apart: curator scans dest, and must never see the pool's
    # side-car dirs (or publish into them).
    home = config.home
    if _within(dest_root, home) or _within(home, dest_root):
        raise ValueError(f"export dest {dest_root} overlaps $ARGUS_QUARRY_HOME {home}; publish outside the raw pool")
    result = ExportResult(dest=str(dest_root), mode=mode)
    claimed: dict[Path, str] = {}  # sidecar -> the filename that owns it this run

    photos = store.iter_photographs(status="complete", licences=licences, subject=subject, category=category)
    for ph in photos:
        if not ph.filename:
            continue
        if normalise_licence(ph.licence) is None:
            # A landed row always stores the licence the gate accepted; one that doesn't (blank, or edited since)
            # has no provenance to publish, so it never publishes without it.
            logger.warning("export_unlicensed", subject=ph.subject, filename=ph.filename, licence=ph.licence)
            result.skipped += 1
            continue
        parts = (ph.category, ph.subject, ph.filename)
        src = config.images_dir.joinpath(*parts)
        dst = dest_root.joinpath(*parts)
        # Rows come from third-party metadata: never read or write outside the pool / dest.
        # dst's parent, not dst: an earlier symlink export left dst pointing into the pool by design.
        if (
            not all(_safe_part(p) for p in parts)
            or not _within(src, config.images_dir)
            or not _within(dst.parent, dest_root)
        ):
            logger.warning("export_unsafe_path", category=ph.category, subject=ph.subject, filename=ph.filename)
            result.skipped += 1
            continue
        if not src.exists():
            logger.warning("export_source_missing", subject=ph.subject, filename=ph.filename)
            result.missing += 1
            continue
        if _stem_taken(dst, claimed):
            logger.warning("export_stem_collision", subject=ph.subject, filename=ph.filename)
            result.skipped += 1
            continue
        sidecar = provenance_path(dst)
        had_sidecar = sidecar.exists()
        try:
            _write_provenance(ph, dst)
            _publish_one(src, dst, mode)
            result.published += 1
            result.subjects.add(f"{ph.category}/{ph.subject}")
        except Exception as exc:
            # Only remove a sidecar this run created for a file that never published: on a re-export the
            # earlier file is still in place (_publish_one swaps atomically) and keeps its provenance.
            if not had_sidecar and not (dst.exists() or dst.is_symlink()):
                sidecar.unlink(missing_ok=True)
            logger.warning("export_failed", filename=ph.filename, error=str(exc))
            result.skipped += 1

    logger.info(
        "export_done",
        dest=str(dest_root),
        mode=mode,
        published=result.published,
        subjects=len(result.subjects),
    )
    return result
