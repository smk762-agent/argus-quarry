"""Model-based test of the ingest status lifecycle (#129): hypothesis runs random sequences of ingests, re-ingests,
cap raises and restarts against a small model of what each should do, with a fake network client that counts
every download, and after every step checks the provenance DB, the pool on disk and the model agree.

The example tests in ``test_ingest.py`` cover each path once. This checks that no order of them breaks the rules:
- a complete, duplicate or quarantined row is never fetched again
- no row is left ``downloading`` once a call is over
- ``total_bytes()`` is the sum of the complete rows, equals the files in the pool and stays within the budget
- an oversize row is fetched again only once the file cap admits the size seen
- a row keeps the folder it was first given, and stores the licence the last gate vetted
"""

from __future__ import annotations

import hashlib
import io
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    precondition,
    rule,
    run_state_machine_as_test,
)
from PIL import Image

from argus_quarry.config import QuarryConfig
from argus_quarry.ingest import BudgetReached, IngestEngine
from argus_quarry.models import SourceRecord
from argus_quarry.net import RemoteGone, SizeCapExceeded
from argus_quarry.store import ProvenanceStore


def _png(side: int, seed: int) -> bytes:
    """A small noise PNG: PNG lands byte for byte, so its landed size and hash are the asset's own."""
    arr = np.random.default_rng(seed).integers(0, 255, size=(side, side, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, "RGB").save(buf, "PNG")
    return buf.getvalue()


_A, _B, _C, _D = _png(8, 1), _png(16, 2), _png(28, 3), _png(40, 4)
#: What each URL serves. Two URLs serve the same bytes, and one serves bytes that are no image.
ASSETS: dict[str, bytes] = {
    "https://img.example/a.png": _A,
    "https://img.example/b.png": _B,
    "https://img.example/c.png": _C,
    "https://img.example/d.png": _D,
    "https://other.example/a-again.png": _A,
    "https://img.example/broken.png": b"not an image " * 40,
}
URLS = tuple(ASSETS)
SIZES = sorted({len(data) for data in ASSETS.values()})
assert len(SIZES) == len(ASSETS) - 1  # only the repeated asset shares a size

#: The model's own licence table, not the gate's: what each label must come out as (None = refused).
LICENCES: dict[str, str | None] = {
    "CC0": "CC0",
    "cc0 1.0": "CC0",
    "Public domain": "PD",
    "No known copyright restrictions": "PD",
    "CC BY-NC 4.0": None,
    "Not CC0": None,
    "All rights reserved": None,
    "": None,
}
FOLDERS = (("identity", "Ada_Lovelace"), ("wardrobe", "Red_dress"))
#: The model's own copy of the rule: these statuses record a decision, so a rerun skips them without a request.
SETTLED = frozenset({"complete", "duplicate", "quarantined"})
#: The fake client streams in chunks this long and stops at the first chunk past the cap, as the real one does.
CHUNK = 64


class CountingNet:
    """Stands in for ``NetClient``: serves ``ASSETS`` from memory and counts every download. No network."""

    def __init__(self) -> None:
        self.downloads: list[str] = []
        self.fault: str | None = None

    def download(self, url: str, dest: Path, *, source: str = "default", max_bytes: int | None = None):
        self.downloads.append(url)
        if self.fault == "transient":
            raise RuntimeError("connection reset")
        if self.fault in ("gone", "restricted"):
            raise RemoteGone(url, 404 if self.fault == "gone" else 403)
        data = ASSETS[url]
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_suffix(dest.suffix + ".part")
        written = 0
        with part.open("wb") as fh:
            for at in range(0, len(data), CHUNK):
                written += fh.write(data[at : at + CHUNK])
                if max_bytes is not None and written > max_bytes:
                    raise SizeCapExceeded(written)
        part.replace(dest)

    def resolve_redirect(self, url: str, *, source: str = "default") -> str:  # pragma: no cover - no alternates here
        raise AssertionError("no record in this model has an alternate")

    def close(self) -> None:
        pass


def _seen_before_abort(size: int, cap: int) -> int:
    """The bytes the fake client has written when it stops a download of ``size`` bytes at ``cap``."""
    return min(size, (cap // CHUNK + 1) * CHUNK)


@dataclass
class Row:
    """What the model expects of one URL's row."""

    status: str
    folder: tuple[str, str]
    licence: str
    seen: int | None = None  # an oversize row: the bytes seen before the abort


class IngestStatus(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.home = Path(tempfile.mkdtemp(prefix="quarry-model-"))
        self.config = QuarryConfig(home=self.home / "quarry")
        self.net = CountingNet()
        self.store: ProvenanceStore | None = None
        self.engine: IngestEngine | None = None
        self.rows: dict[str, Row] = {}

    def teardown(self) -> None:
        if self.store is not None:
            self.store.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def _open(self) -> None:
        self.store = ProvenanceStore(self.config.db_path)
        self.engine = IngestEngine(self.config, self.store, self.net)

    # Caps start small enough that files of this size hit them, and only ever rise (0 lifts a cap).
    @initialize(
        file_cap=st.sampled_from([0, 100, SIZES[0], SIZES[1], SIZES[2] - 1, SIZES[-1]]),
        budget=st.sampled_from([0, SIZES[0], SIZES[1] + 1, SIZES[0] + SIZES[2], sum(SIZES)]),
    )
    def start(self, file_cap: int, budget: int) -> None:
        self.config.max_file_bytes = file_cap
        self.config.max_total_bytes = budget
        self._open()

    # ── the model ───────────────────────────────────────────────────
    def _landed_bytes(self) -> int:
        return sum(len(ASSETS[url]) for url, row in self.rows.items() if row.status == "complete")

    def _cap_admits(self, size: int) -> bool:
        return self.config.max_file_bytes == 0 or size <= self.config.max_file_bytes

    def _expect(self, url: str, licence: str, folder: tuple[str, str], fault: str | None) -> tuple[str, bool]:
        """``(outcome, fetched)`` for this ingest, updating the model's row. ``budget`` stands for BudgetReached."""
        row = self.rows.get(url)
        if row is not None and row.status in SETTLED:
            return "skipped", False
        if row is not None and row.status == "oversize" and not self._cap_admits(row.seen):
            return "skipped", False
        canon = LICENCES[licence]
        if row is None:
            row = self.rows[url] = Row(status="pending", folder=folder, licence=licence)
        if canon is None:
            row.status, row.licence = "quarantined", licence  # the raw label, as the record of what was refused
            return "quarantined", False
        row.licence = canon
        size = len(ASSETS[url])
        budget = self.config.max_total_bytes
        if fault is not None:
            row.status = "failed"
        elif not self._cap_admits(size):
            row.status, row.seen = "oversize", _seen_before_abort(size, self.config.max_file_bytes)
        elif url.endswith("broken.png"):
            row.status = "failed"
        elif any(r.status == "complete" and ASSETS[u] == ASSETS[url] for u, r in self.rows.items() if u != url):
            row.status = "duplicate"
        elif budget and self._landed_bytes() + size > budget:
            row.status = "pending"
            return "budget", True
        else:
            row.status = "complete"
        return row.status, True

    # ── rules ───────────────────────────────────────────────────────
    @rule(
        url=st.sampled_from(URLS),
        licence=st.sampled_from(sorted(LICENCES)),
        folder=st.sampled_from(FOLDERS),
        fault=st.sampled_from([None, None, None, "transient", "gone", "restricted"]),
    )
    def ingest(self, url: str, licence: str, folder: tuple[str, str], fault: str | None) -> None:
        was = self.rows.get(url)
        was_settled = was is not None and was.status in SETTLED
        expected, fetched = self._expect(url, licence, folder, fault)
        record = SourceRecord(
            subject=folder[1],
            category=folder[0],
            year=1921,
            remote_url=url,
            source="commons",
            source_url="https://example.org/page",
            licence=licence,
        )
        before = len(self.net.downloads)
        self.net.fault = fault
        try:
            outcome = self.engine.ingest_record(record).status
        except BudgetReached:
            outcome = "budget"
        finally:
            self.net.fault = None
        assert outcome == expected, (url, licence, fault)
        assert self.net.downloads[before:] == ([url] if fetched else []), (url, outcome)
        if was_settled:
            assert len(self.net.downloads) == before  # decided once: never fetched again

    @precondition(lambda self: self.config.max_file_bytes != 0)
    @rule(step=st.sampled_from([1, CHUNK, SIZES[1], SIZES[-1]]) | st.none())
    def raise_file_cap(self, step: int | None) -> None:
        self.config.max_file_bytes = 0 if step is None else self.config.max_file_bytes + step

    @precondition(lambda self: self.config.max_total_bytes != 0)
    @rule(step=st.sampled_from([1, SIZES[0], SIZES[2], sum(SIZES)]) | st.none())
    def raise_budget(self, step: int | None) -> None:
        self.config.max_total_bytes = 0 if step is None else self.config.max_total_bytes + step

    @rule()
    def restart(self) -> None:
        """A new run: the DB is reopened and the engine seeds its byte counter from it."""
        self.store.close()
        self._open()

    # ── invariants ──────────────────────────────────────────────────
    @invariant()
    def rows_match_the_model(self) -> None:
        if self.store is None:
            return
        stored = {ph.remote_url: ph for ph in self.store.iter_photographs(status=None)}
        assert set(stored) == set(self.rows)
        for url, row in self.rows.items():
            ph = stored[url]
            assert ph.status == row.status, url
            assert ph.status != "downloading", url
            assert (ph.category, ph.subject) == row.folder, url
            assert ph.licence == row.licence, url
            if row.status == "oversize":
                assert ph.file_size == row.seen, url  # the bytes seen: what the cap must rise past
            if row.status == "complete":
                assert ph.licence in ("CC0", "PD")
                assert ph.file_size == len(ASSETS[url]) and ph.sha256 == hashlib.sha256(ASSETS[url]).hexdigest()

    @invariant()
    def the_pool_holds_exactly_the_complete_rows_within_the_budget(self) -> None:
        if self.store is None:
            return
        total = self.store.total_bytes()
        assert total == self._landed_bytes() == self.engine.pool_bytes
        budget = self.config.max_total_bytes
        assert budget == 0 or total <= budget
        on_disk = {p: p.stat().st_size for p in self.config.images_dir.rglob("*") if p.is_file()}
        landed = {
            self.config.images_dir / ph.category / ph.subject / ph.filename: ph.file_size
            for ph in self.store.iter_photographs(status="complete")
        }
        assert on_disk == landed
        # Nothing half-fetched is kept: this client never leaves a resumable partial.
        assert list(self.config.cache_dir.iterdir()) == []


def test_no_sequence_of_ingests_breaks_the_status_lifecycle() -> None:
    run_state_machine_as_test(IngestStatus, settings=settings(stateful_step_count=30, deadline=None))
