"""SQLite provenance database — ``subjects`` + ``photographs`` (WAL mode).

Provenance-first and deliberately CV-free (no ``quality`` table — that is
argus-curator's job). ``photographs.sha256`` is ``UNIQUE`` so exact-duplicate
ingest is a no-op and reruns are idempotent. ``status`` tracks resumability.
Subjects carry a ``category`` (identity / wardrobe / setting / concept) so a
single pool can serve multiple LoRA-training workflows. WAL mode gives one
writer plus safe concurrent readers.

Read paths must not mutate the pool (DESIGN.md section 9): ``list``/``stats``/
``export``/``verify`` (without ``--repair``) and the server open through
:meth:`ProvenanceStore.open_readable` (the CLI's ``_open_reader``), which tolerates a
``:ro``-mounted ``$ARGUS_QUARRY_HOME`` (issue #5) and refuses to read past an
un-checkpointed WAL rather than serve stale data. Don't loosen that, or fall back to a
read-write open on a read path.

``_migrate`` upgrades pre-0.2 pools (people -> subjects, flat -> category layout) in
place; keep it, with the pre-0.2 aliases in :mod:`argus_quarry.models`.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from argus_cortex.fs import PathRefused, safe_join
from argus_cortex.timestamps import utc_now_iso

from argus_quarry.exif import SCAN
from argus_quarry.models import (
    CAPTURE_MEDIA,
    CAPTURED_AT_SOURCES,
    DEFAULT_CATEGORY,
    Photograph,
    Subject,
    normalise_category,
)


class ProvenanceUnavailable(RuntimeError):
    """The provenance DB is present but cannot be served read-only.

    Raised by :meth:`ProvenanceStore.open_readable` when no read-only open mode
    can return trustworthy data — an unmigrated/corrupt schema, or a read-only
    mount carrying an un-checkpointed WAL that ``immutable=1`` would silently
    read past. Callers should surface this as "unavailable", never as an empty
    or partial result.
    """


_SCHEMA = """
CREATE TABLE IF NOT EXISTS subjects (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,
    category     TEXT NOT NULL DEFAULT 'identity',
    wikidata_id  TEXT,
    birth_year   INTEGER,
    death_year   INTEGER,
    occupation   TEXT,
    UNIQUE(name, category)
);

CREATE TABLE IF NOT EXISTS photographs (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id     INTEGER NOT NULL REFERENCES subjects(id),
    category       TEXT NOT NULL DEFAULT 'identity',
    title          TEXT,
    photographer   TEXT,
    year           INTEGER,
    source         TEXT NOT NULL,
    source_url     TEXT,
    licence        TEXT,
    attribution    TEXT,
    width          INTEGER,
    height         INTEGER,
    file_size      INTEGER,
    filename       TEXT,
    sha256         TEXT UNIQUE,
    phash          TEXT,
    remote_url     TEXT NOT NULL,
    fetched_from   TEXT,
    status         TEXT NOT NULL DEFAULT 'pending',
    downloaded_at  TEXT,
    captured_at    TEXT,
    captured_at_source TEXT,
    camera_make    TEXT,
    camera_model   TEXT,
    capture_medium TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_photographs_remote ON photographs(remote_url);
CREATE INDEX IF NOT EXISTS idx_photographs_subject ON photographs(subject_id);
CREATE INDEX IF NOT EXISTS idx_photographs_status ON photographs(status);
CREATE INDEX IF NOT EXISTS idx_photographs_source ON photographs(source);
CREATE INDEX IF NOT EXISTS idx_photographs_licence ON photographs(licence);
CREATE INDEX IF NOT EXISTS idx_photographs_category ON photographs(category);
"""


#: ``PRAGMA user_version`` while a legacy pool's flat-layout files still await relocation.
_RELOCATION_PENDING = 1


def has_wal_content(db_path: Path) -> bool:
    """True if a ``-wal`` beside the DB holds, or may hold, commits an immutable open would miss.

    Only a missing sidecar or an empty one is False. A sidecar that cannot be checked
    (``stat`` fails, or the path is refused) counts as content.
    """
    try:
        # The sidecar name is the DB's own basename plus ``-wal``, joined under the DB's directory.
        wal = safe_join(db_path.parent, f"{db_path.name}-wal")
        return wal.stat().st_size > 0
    except FileNotFoundError:
        return False
    except (OSError, PathRefused, ValueError):
        return True


class ProvenanceStore:
    """Thin wrapper around the SQLite provenance DB."""

    def __init__(self, db_path: str | Path, *, read_only: bool = False, immutable: bool = False) -> None:
        """Open the provenance DB.

        Default is read-write: create the pool dir if needed, then migrate.

        ``read_only`` opens an existing DB through a ``mode=ro`` URI and skips
        both the ``mkdir`` and the migration, so a pool mounted ``:ro`` can be
        served (issue #5). ``mode=ro`` still reads a live WAL correctly, but
        SQLite must create the ``-shm`` (and, tracking the WAL, ``-wal``) sidecar
        to do so, which a read-only *directory* denies. On a *writable* mount
        that create succeeds, and a read-only connection can never checkpoint or
        unlink them, so the two sidecars persist beside the DB — reused across
        opens, not accumulated (issue #9). ``immutable`` promises the file never
        changes, which needs no sidecars — but it therefore IGNORES any ``-wal``,
        so it is only safe when there is none. Prefer :meth:`open_readable`,
        which picks between the two and refuses to read past a WAL it cannot see.
        """
        self.db_path = Path(db_path)
        self.read_only = read_only or immutable
        self.open_mode = "immutable" if immutable else "read_only" if read_only else "read_write"
        if self.read_only:
            if not self.db_path.is_file():
                raise FileNotFoundError(f"no provenance database at {self.db_path}")
            uri = self.db_path.resolve().as_uri() + "?mode=ro"
            if immutable:
                uri += "&immutable=1"
            self._conn = sqlite3.connect(uri, uri=True)
            self._conn.row_factory = sqlite3.Row
            self._probe()
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            # _migrate() reads and writes the file, so it doubles as the probe
            # that a lazy connect() to an unusable DB has not deferred its
            # failure into the first request.
            self._migrate()
        except Exception:
            self._conn.close()
            raise

    def _probe(self) -> None:
        """Fail fast if this connection cannot serve the queries callers make.

        ``connect()`` is lazy, and a read-only open skips :meth:`_migrate`, so
        neither the connection nor the schema is proven until something reads.
        Touching ``sqlite_master`` alone is not enough — it succeeds on a
        legacy, half-migrated, or zero-byte DB whose first real query then dies
        mid-request. Exercise the join and columns every query depends on, so an
        unusable pool is rejected at open time and the caller can report it as
        unavailable. Closes itself before re-raising so the caller can fall back
        to a stricter open mode.
        """
        try:
            self._conn.execute(
                "SELECT ph.id, ph.category, sub.name FROM photographs ph "
                "JOIN subjects sub ON sub.id = ph.subject_id LIMIT 1"
            ).fetchone()
        except Exception:
            self._conn.close()
            raise

    @classmethod
    def open_readable(cls, db_path: str | Path) -> ProvenanceStore:
        """Open the DB for reading without writing anything into the pool.

        The read path must never create, migrate, or relocate — those belong to
        ``fetch`` (DESIGN.md section 9: no mutation). So this never falls back to
        a read-write open, and a missing DB is an error rather than a new empty
        pool.

        Tries ``mode=ro`` first because it sees a concurrent ``fetch``'s WAL.
        Only if that fails *and* the directory is not writable (a read-only mount,
        where the ``-shm`` cannot be created) does it use ``immutable=1`` — and
        never while a non-empty ``-wal`` exists, since immutable would silently
        serve the pre-WAL file. A writable pool that fails ``mode=ro`` (locked,
        busy) is not opened immutable: the writer is still changing the file, and
        immutable skips locking.

        Raises ``FileNotFoundError`` if there is no DB, or
        :class:`ProvenanceUnavailable` if one exists but cannot be read safely.
        """
        path = Path(db_path)
        try:
            return cls(path, read_only=True)
        except FileNotFoundError:
            raise
        except (OSError, sqlite3.Error) as exc:
            ro_error: Exception = exc

        if os.access(path.parent, os.W_OK):
            raise ProvenanceUnavailable(
                f"cannot open provenance database at {path} read-only ({ro_error}); "
                "the directory is writable, so this is not a read-only mount"
            ) from ro_error

        if has_wal_content(path):
            raise ProvenanceUnavailable(
                f"{path} has (or may have) an un-checkpointed WAL that cannot be read from a read-only mount; "
                "checkpoint it, or mount the pool directory writable"
            ) from ro_error
        try:
            return cls(path, immutable=True)
        except (OSError, sqlite3.Error) as exc:
            raise ProvenanceUnavailable(f"cannot open provenance database at {path}: {exc}") from exc

    # ── schema / migration ──────────────────────────────────────────
    def _table_exists(self, name: str) -> bool:
        row = self._conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?", (name,)).fetchone()
        return row is not None

    def _column_exists(self, table: str, column: str) -> bool:
        return any(r["name"] == column for r in self._conn.execute(f"PRAGMA table_info({table})"))

    def _ensure_columns(self, table: str, columns: dict[str, str]) -> None:
        for name, coldef in columns.items():
            if not self._column_exists(table, name):
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {coldef}")

    def _subjects_unique_is_name_only(self) -> bool:
        """True if `subjects` carries the pre-0.2 UNIQUE(name) instead of UNIQUE(name, category)."""
        for idx in self._conn.execute("PRAGMA index_list(subjects)"):
            if idx["unique"]:
                # Bound, not interpolated: the index name comes from the DB file, which may not be ours.
                cols = [r["name"] for r in self._conn.execute("SELECT name FROM pragma_index_info(?)", (idx["name"],))]
                if cols == ["name"]:
                    return True
        return False

    def _rebuild_subjects_unique(self) -> None:
        """Swap the legacy UNIQUE(name) for UNIQUE(name, category).

        A column-level UNIQUE can't be dropped in place in SQLite, so recreate the
        table (ids preserved). Done with FK enforcement off since `photographs`
        references `subjects(id)` and those ids are carried over unchanged.

        The copy-drop-rename runs in one transaction (SQLite DDL is transactional):
        ``executescript`` would otherwise autocommit each statement, and a failure
        between the DROP and the RENAME would leave no `subjects` table, orphaning
        every photograph's subject.
        """
        self._conn.commit()
        self._conn.execute("PRAGMA foreign_keys=OFF")  # a no-op inside a transaction: set it before BEGIN
        try:
            self._conn.executescript(
                """
                BEGIN;
                DROP TABLE IF EXISTS subjects_new;
                CREATE TABLE subjects_new (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    name         TEXT NOT NULL,
                    category     TEXT NOT NULL DEFAULT 'identity',
                    wikidata_id  TEXT,
                    birth_year   INTEGER,
                    death_year   INTEGER,
                    occupation   TEXT,
                    UNIQUE(name, category)
                );
                INSERT INTO subjects_new (id, name, category, wikidata_id, birth_year, death_year, occupation)
                    SELECT id, name, category, wikidata_id, birth_year, death_year, occupation FROM subjects;
                DROP TABLE subjects;
                ALTER TABLE subjects_new RENAME TO subjects;
                COMMIT;
                """
            )
        except BaseException:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK")
            raise
        finally:
            self._conn.execute("PRAGMA foreign_keys=ON")

    def _rescue_half_swapped_subjects(self) -> None:
        """Finish a subjects rebuild an older version left between its DROP and its RENAME.

        Before the rebuild was transactional, a crash there left the rows in `subjects_new`
        and no `subjects`; the CREATE TABLE IF NOT EXISTS would then add an empty one and
        orphan every photograph. Rename the stranded copy back first.
        """
        if self._table_exists("subjects_new") and not self._table_exists("subjects"):
            self._conn.execute("ALTER TABLE subjects_new RENAME TO subjects")
            self._conn.commit()

    def _relocate_legacy_files(self) -> None:
        """Move landed files from flat `images/<subject>/` into `images/<category>/<subject>/`.

        Legacy pools stored every file directly under the subject folder; the new
        layout sorts by category. Relocate per recorded row so `verify`/`export`
        (which build `images/<category>/<subject>/…`) keep resolving after upgrade.
        """
        images_dir = self.db_path.parent.parent / "images"
        if not images_dir.exists():
            return
        rows = self._conn.execute(
            "SELECT ph.category AS category, ph.filename AS filename, sub.name AS subject "
            "FROM photographs ph JOIN subjects sub ON sub.id = ph.subject_id "
            "WHERE ph.filename IS NOT NULL"
        ).fetchall()
        for row in rows:
            # category, subject and filename are stored text. A ".." or absolute
            # segment must not move a file out of the pool.
            try:
                old = safe_join(images_dir, f"{row['subject']}/{row['filename']}")
                new = safe_join(images_dir, f"{row['category']}/{row['subject']}/{row['filename']}")
            except PathRefused:
                continue
            if old.exists() and not new.exists():
                new.parent.mkdir(parents=True, exist_ok=True)
                old.replace(new)

    def _migrate(self) -> None:
        # Legacy (pre-0.2) schema used `people`/`person_id`, no category, fewer
        # photograph columns, a flat image layout, and UNIQUE(name). Rename/extend
        # in place so existing pools keep their provenance, then let the CREATE
        # TABLE IF NOT EXISTS below cover fresh installs.
        self._rescue_half_swapped_subjects()
        legacy = self._table_exists("people") and not self._table_exists("subjects")
        if legacy:
            # The schema changes below persist at once (DDL), but the file moves at the end can
            # fail part-way: mark the relocation pending first, so a later open finishes it.
            self._conn.execute(f"PRAGMA user_version = {_RELOCATION_PENDING}")
            self._conn.execute("ALTER TABLE people RENAME TO subjects")
        if self._table_exists("subjects"):
            self._ensure_columns(
                "subjects",
                {
                    "category": "TEXT NOT NULL DEFAULT 'identity'",
                    "wikidata_id": "TEXT",
                    "birth_year": "INTEGER",
                    "death_year": "INTEGER",
                    "occupation": "TEXT",
                },
            )
            if self._subjects_unique_is_name_only():
                self._rebuild_subjects_unique()
        if self._table_exists("photographs"):
            if self._column_exists("photographs", "person_id") and not self._column_exists("photographs", "subject_id"):
                self._conn.execute("ALTER TABLE photographs RENAME COLUMN person_id TO subject_id")
            self._ensure_columns(
                "photographs",
                {
                    "category": "TEXT NOT NULL DEFAULT 'identity'",
                    "title": "TEXT",
                    "photographer": "TEXT",
                    "year": "INTEGER",
                    "source": "TEXT",
                    "source_url": "TEXT",
                    "licence": "TEXT",
                    "attribution": "TEXT",
                    "width": "INTEGER",
                    "height": "INTEGER",
                    "file_size": "INTEGER",
                    "filename": "TEXT",
                    "sha256": "TEXT",
                    "phash": "TEXT",
                    "fetched_from": "TEXT",
                    "status": "TEXT NOT NULL DEFAULT 'pending'",
                    "downloaded_at": "TEXT",
                    "captured_at": "TEXT",
                    "captured_at_source": "TEXT",
                    "camera_make": "TEXT",
                    "camera_model": "TEXT",
                    "capture_medium": "TEXT",
                },
            )
        self._conn.executescript(_SCHEMA)
        # A scanner's DateTimeOriginal dates the scan. Rows landed before that got its own label say
        # `exif`; relabel those whose device is a scanner. (`exif` with no device recorded stays ambiguous by design.)
        self._conn.execute(
            "UPDATE photographs SET captured_at_source = 'exif-scan' "
            "WHERE captured_at_source = 'exif' AND capture_medium = ?",
            (SCAN,),
        )
        if legacy or self._conn.execute("PRAGMA user_version").fetchone()[0] == _RELOCATION_PENDING:
            self._relocate_legacy_files()  # idempotent: rows already moved are skipped
            self._conn.execute("PRAGMA user_version = 0")
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> ProvenanceStore:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # ── subjects ────────────────────────────────────────────────────
    def upsert_subject(self, subject: Subject) -> int:
        """Insert or update a subject by (folder name, category); return its id."""
        name = subject.folder
        cur = self._conn.execute("SELECT id FROM subjects WHERE name = ? AND category = ?", (name, subject.category))
        row = cur.fetchone()
        if row is not None:
            self._conn.execute(
                """UPDATE subjects SET wikidata_id = COALESCE(?, wikidata_id),
                       birth_year = COALESCE(?, birth_year),
                       death_year = COALESCE(?, death_year),
                       occupation = COALESCE(?, occupation)
                   WHERE id = ?""",
                (subject.wikidata_id, subject.birth_year, subject.death_year, subject.occupation, row["id"]),
            )
            self._conn.commit()
            return int(row["id"])
        cur = self._conn.execute(
            "INSERT INTO subjects (name, category, wikidata_id, birth_year, death_year, occupation) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (name, subject.category, subject.wikidata_id, subject.birth_year, subject.death_year, subject.occupation),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def subject_name(self, subject_id: int) -> str | None:
        cur = self._conn.execute("SELECT name FROM subjects WHERE id = ?", (subject_id,))
        row = cur.fetchone()
        return row["name"] if row else None

    # ── photographs ─────────────────────────────────────────────────
    _PHOTO_SELECT = "SELECT ph.*, sub.name AS subject FROM photographs ph JOIN subjects sub ON sub.id = ph.subject_id"

    def get_by_remote_url(self, remote_url: str) -> Photograph | None:
        cur = self._conn.execute(self._PHOTO_SELECT + " WHERE ph.remote_url = ?", (remote_url,))
        return self._row_to_photo(cur.fetchone())

    def get_by_sha256(self, sha256: str) -> Photograph | None:
        cur = self._conn.execute(self._PHOTO_SELECT + " WHERE ph.sha256 = ?", (sha256,))
        return self._row_to_photo(cur.fetchone())

    def insert_pending(self, photo: Photograph) -> int:
        """Insert a row (status defaults to ``pending``) and return its id."""
        cur = self._conn.execute(
            """INSERT INTO photographs
                   (subject_id, category, title, photographer, year, source, source_url, licence,
                    attribution, remote_url, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                photo.subject_id,
                photo.category,
                photo.title,
                photo.photographer,
                photo.year,
                photo.source,
                photo.source_url,
                photo.licence,
                photo.attribution,
                photo.remote_url,
                photo.status or "pending",
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def set_status(self, photo_id: int, status: str) -> None:
        self._conn.execute("UPDATE photographs SET status = ? WHERE id = ?", (status, photo_id))
        self._conn.commit()

    def set_licence(self, photo_id: int, licence: str, attribution: str | None) -> None:
        """Record the licence (and credit line) this run's licence gate saw, on a row a retry reuses."""
        self._conn.execute(
            "UPDATE photographs SET licence = ?, attribution = ? WHERE id = ?", (licence, attribution, photo_id)
        )
        self._conn.commit()

    def mark_oversize(self, photo_id: int, seen_bytes: int) -> None:
        """Record a download aborted past ``max_file_bytes``. ``file_size`` holds the bytes seen, a lower bound.

        Nothing landed, so the row counts toward no budget (``total_bytes`` sums complete rows only).
        """
        self._conn.execute(
            "UPDATE photographs SET status = 'oversize', file_size = ? WHERE id = ?", (seen_bytes, photo_id)
        )
        self._conn.commit()

    def mark_complete(
        self,
        photo_id: int,
        *,
        filename: str,
        sha256: str,
        width: int | None,
        height: int | None,
        file_size: int,
        phash: str | None = None,
        fetched_from: str | None = None,
        captured_at: str | None = None,
        captured_at_source: str | None = None,
        camera_make: str | None = None,
        camera_model: str | None = None,
        capture_medium: str | None = None,
    ) -> None:
        """Record a landed file. ``fetched_from`` is the mirror URL that served the bytes, if not ``remote_url``.

        ``captured_at`` is the capture date the file itself states, with ``captured_at_source`` naming
        where it was read (``"exif"``, or ``"exif-scan"`` when a scanner wrote it and it dates the scan).
        ``camera_make`` / ``camera_model`` are the device the file's EXIF names, and ``capture_medium`` what that device says (``digital`` / ``scan``, None if unnamed).

        ``remote_url`` itself is never rewritten: it stays the full-resolution primary and the resume key.
        Both labels are closed sets (:data:`~argus_quarry.models.CapturedAtSource`, ``CaptureMedium``): a value
        outside them raises ``ValueError`` instead of being stored where a consumer would misread it.
        """
        if captured_at and captured_at_source not in CAPTURED_AT_SOURCES:
            raise ValueError(f"unknown captured_at_source {captured_at_source!r}")
        if capture_medium is not None and capture_medium not in CAPTURE_MEDIA:
            raise ValueError(f"unknown capture_medium {capture_medium!r}")
        self._conn.execute(
            """UPDATE photographs
                   SET status = 'complete', filename = ?, sha256 = ?, width = ?, height = ?,
                       file_size = ?, phash = ?, downloaded_at = ?, fetched_from = ?,
                       captured_at = ?, captured_at_source = ?,
                       camera_make = ?, camera_model = ?, capture_medium = ?
                   WHERE id = ?""",
            (
                filename,
                sha256,
                width,
                height,
                file_size,
                phash,
                utc_now_iso(),
                fetched_from,
                captured_at,
                captured_at_source if captured_at else None,
                camera_make,
                camera_model,
                capture_medium,
                photo_id,
            ),  # fmt: skip
        )
        self._conn.commit()

    def total_bytes(self, *, only_complete: bool = True) -> int:
        """Sum of landed file sizes — the raw-pool footprint (for the budget cap)."""
        q = "SELECT COALESCE(SUM(file_size), 0) AS total FROM photographs"
        if only_complete:
            q += " WHERE status = 'complete'"
        return int(self._conn.execute(q).fetchone()["total"])

    # ── queries for list / stats / export / verify / server ────────
    @staticmethod
    def _photo_where(
        *,
        status: str | None,
        source: str | None,
        licences: list[str] | None,
        subject: str | None,
        category: str | None,
    ) -> tuple[str, list[object]]:
        """Shared WHERE-clause builder for the photograph list/count queries."""
        clauses: list[str] = []
        params: list[object] = []
        if status:
            clauses.append("ph.status = ?")
            params.append(status)
        if source:
            clauses.append("ph.source = ?")
            params.append(source)
        if licences:
            placeholders = ",".join("?" for _ in licences)
            clauses.append(f"ph.licence IN ({placeholders})")
            params.extend(licences)
        if category:
            clauses.append("ph.category = ?")
            params.append(normalise_category(category))
        if subject:
            clauses.append("sub.name = ?")
            params.append(subject)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return where, params

    def iter_photographs(
        self,
        *,
        status: str | None = "complete",
        source: str | None = None,
        licences: list[str] | None = None,
        subject: str | None = None,
        category: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Photograph]:
        where, params = self._photo_where(
            status=status, source=source, licences=licences, subject=subject, category=category
        )
        q = self._PHOTO_SELECT + where + " ORDER BY ph.category, sub.name, ph.id"
        if limit is not None or offset:
            # SQLite treats a negative LIMIT as unbounded, so an offset without a limit still applies.
            q += " LIMIT ? OFFSET ?"
            params.extend([-1 if limit is None else limit, offset])
        return [self._row_to_photo(r) for r in self._conn.execute(q, params) if r is not None]

    def count_photographs(
        self,
        *,
        status: str | None = "complete",
        source: str | None = None,
        licences: list[str] | None = None,
        subject: str | None = None,
        category: str | None = None,
    ) -> int:
        """Number of photographs matching the same filters as :meth:`iter_photographs`."""
        where, params = self._photo_where(
            status=status, source=source, licences=licences, subject=subject, category=category
        )
        q = "SELECT COUNT(*) AS n FROM photographs ph JOIN subjects sub ON sub.id = ph.subject_id" + where
        return int(self._conn.execute(q, params).fetchone()["n"])

    def get_photograph(self, photo_id: int) -> Photograph | None:
        cur = self._conn.execute(self._PHOTO_SELECT + " WHERE ph.id = ?", (photo_id,))
        return self._row_to_photo(cur.fetchone())

    def subjects_with_counts(self, *, category: str | None = None) -> list[dict[str, object]]:
        """Distinct subjects with their landed (``complete``) photo counts."""
        where = ""
        params: list[object] = []
        if category:
            where = " WHERE sub.category = ?"
            params.append(normalise_category(category))
        q = (
            "SELECT sub.name AS folder, sub.category AS category, "
            "COUNT(CASE WHEN ph.status = 'complete' THEN 1 END) AS photo_count "
            "FROM subjects sub LEFT JOIN photographs ph ON ph.subject_id = sub.id"
            + where
            + " GROUP BY sub.id ORDER BY sub.category, sub.name"
        )
        return [
            {"folder": r["folder"], "category": r["category"], "photo_count": int(r["photo_count"])}
            for r in self._conn.execute(q, params)
        ]

    #: One literal query per groupable column: nothing a caller passes is ever spliced into SQL.
    #: The bound flag is "count every row", so ``only_complete`` needs no second query text.
    _COUNTS_BY = {
        "source": "SELECT source AS k, COUNT(*) AS n FROM photographs WHERE ? OR status = 'complete' GROUP BY source",
        "licence": "SELECT licence AS k, COUNT(*) AS n FROM photographs WHERE ? OR status = 'complete' GROUP BY licence",
        "status": "SELECT status AS k, COUNT(*) AS n FROM photographs WHERE ? OR status = 'complete' GROUP BY status",
        "category": (
            "SELECT category AS k, COUNT(*) AS n FROM photographs WHERE ? OR status = 'complete' GROUP BY category"
        ),
    }

    def counts_by(self, column: str, *, only_complete: bool = True) -> dict[str, int]:
        q = self._COUNTS_BY.get(column)
        if q is None:
            raise ValueError(f"unsupported group column: {column}")
        return {(r["k"] or "?"): int(r["n"]) for r in self._conn.execute(q, (not only_complete,))}

    def stats(self) -> dict[str, object]:
        total = int(self._conn.execute("SELECT COUNT(*) AS n FROM photographs").fetchone()["n"])
        subjects = int(self._conn.execute("SELECT COUNT(*) AS n FROM subjects").fetchone()["n"])
        return {
            "subjects": subjects,
            "photographs": total,
            "by_status": self.counts_by("status", only_complete=False),
            "by_category": self.counts_by("category"),
            "by_source": self.counts_by("source"),
            "by_licence": self.counts_by("licence"),
            "total_bytes": self.total_bytes(),
        }

    @staticmethod
    def _row_to_photo(row: sqlite3.Row | None) -> Photograph | None:
        if row is None:
            return None
        keys = set(row.keys())
        return Photograph(
            id=row["id"],
            subject_id=row["subject_id"],
            subject=row["subject"] if "subject" in keys else "",
            category=row["category"] if "category" in keys else DEFAULT_CATEGORY,
            title=row["title"],
            photographer=row["photographer"],
            year=row["year"],
            source=row["source"],
            source_url=row["source_url"],
            licence=row["licence"],
            attribution=row["attribution"],
            width=row["width"],
            height=row["height"],
            file_size=row["file_size"],
            filename=row["filename"],
            sha256=row["sha256"],
            phash=row["phash"],
            remote_url=row["remote_url"],
            fetched_from=row["fetched_from"] if "fetched_from" in keys else None,
            status=row["status"],
            downloaded_at=row["downloaded_at"],
            # A pool served read-only can't be migrated: tolerate one from before these columns.
            captured_at=row["captured_at"] if "captured_at" in keys else None,
            captured_at_source=row["captured_at_source"] if "captured_at_source" in keys else None,
            camera_make=row["camera_make"] if "camera_make" in keys else None,
            camera_model=row["camera_model"] if "camera_model" in keys else None,
            capture_medium=row["capture_medium"] if "capture_medium" in keys else None,
        )
