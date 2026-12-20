"""Megalith-10m's Drawthings mirror: 1024px JPEGs in tar shards, read one member at a time.

Flickr photos that owners have since deleted return 404/410; the mirror stands in
for those. A 403 (made private or restricted) is the owner withdrawing the photo,
so ingest never lands it from here. ``drawthingsai/megalith-10m`` holds ~9.4M of the 9.58M images as 1024px
JPEGs in 959 tar shards (~1.9 GB each). Hugging Face serves byte ranges, so one
image costs one ranged GET once its member's offset in the shard is known.

The offset index is built here, under ``$ARGUS_QUARRY_HOME/cache/archives/``:

    megalith-mirror/REVISION       the dataset revision the offsets belong to
    megalith-mirror/shards/N.tsv   key, offset, size of every image member of shard N
    megalith-mirror.duckdb         members(url, shard, key, offset, size), the lookup table

Scanning a shard walks its tar headers with range reads (about one ~8 KB read
per sample: each sample is a ``.jpg``, ``.json`` and ``.txt`` member, each with
a PAX header in front). A shard's ``.tsv`` is written atomically once the whole
shard is scanned, so an interrupted build resumes at the first unscanned shard.
The lookup table joins those offsets to the archived ``drawthings/*.parquet``
(``url`` -> ``key`` per shard) and is rebuilt atomically after every run.

The offsets are only valid for one revision of the dataset, so the revision is
pinned from the ``SOURCE.json`` the metadata script wrote, and shards scanned
for another revision are discarded.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

from argus_quarry.archives.base import ArchiveUnavailable, _duckdb
from argus_quarry.config import QuarryConfig
from argus_quarry.net import NetClient, RemoteGone, byte_range_url

logger = structlog.get_logger()

MIRROR_REPO = "drawthingsai/megalith-10m"
#: Rate-limit bucket for the mirror (``NetClient`` paces each source separately).
RATE_SOURCE = "megalith-mirror"
IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp"})
#: Bytes per range read while scanning headers: covers a sample's small .json/.txt
#: members and the next image's headers, so a sample costs about one request.
SCAN_WINDOW = 8192

_BLOCK = 512
#: Largest PAX / GNU long-name payload read: real ones are a few hundred bytes, and the
#: size field is untrusted, so a bigger one is a corrupt or hostile archive, not a name.
MAX_EXT_HEADER = 1 << 20


#: A dataset revision is pinned only as a full commit SHA: a branch or tag name could serve other bytes later.
_REVISION = re.compile(r"[0-9a-f]{40}")
#: Shard names are the archived parquet stems: ASCII digits only (``00000`` … ``00958``).
_SHARD = re.compile(r"[0-9]{1,6}")


def shard_url(revision: str, shard: str) -> str:
    """The pinned Hugging Face URL of one tar shard.

    Both parts are checked, never escaped: a revision that isn't a commit SHA, or a shard with a ``/``, ``..``,
    ``?`` or ``#``, would point the URL at other content.
    """
    if not _REVISION.fullmatch(revision):
        raise ValueError(f"mirror revision {revision!r} is not a 40-character commit SHA")
    if not _SHARD.fullmatch(shard):
        raise ValueError(f"mirror shard {shard!r} is not a shard number")
    return f"https://huggingface.co/datasets/{MIRROR_REPO}/resolve/{revision}/{shard}.tar"


# ── tar header scan ──────────────────────────────────────────────────


@dataclass(frozen=True)
class TarMember:
    name: str
    offset: int  # of the member's data, not its header
    size: int


def _octal(field: bytes) -> int:
    if field and field[0] in (0x80, 0xFF):  # GNU base-256 (sizes past 8 GB); 0xFF marks a negative
        n = int.from_bytes(field[1:], "big")
        return n - 256 ** (len(field) - 1) if field[0] == 0xFF else n  # as tarfile.nti does
    text = field.rstrip(b"\0 ").strip()
    return int(text, 8) if text else 0


def _checksum_ok(header: bytes) -> bool:
    try:
        stored = _octal(header[148:156])
    except ValueError:  # not octal: not a header at all (a misaligned read)
        return False
    unsigned = sum(header[:148]) + 8 * 32 + sum(header[156:])
    return stored == unsigned


def _pax_records(data: bytes) -> dict[str, str]:
    """``"<len> key=value\\n"`` records of a PAX extended header.

    A malformed record raises ``ValueError`` (the shard fails, and is retried next run) rather than yield a
    truncated or misaligned key or value: ``path`` and ``size`` come from here. Keys and values must be UTF-8
    (``UnicodeDecodeError`` is a ``ValueError``): a replaced byte would name another member. Trailing NUL
    padding ends it.
    """
    out: dict[str, str] = {}
    pos = 0
    while pos < len(data) and data[pos] != 0:
        space = data.find(b" ", pos)
        end = pos + int(data[pos:space]) if space > pos and data[pos:space].isdigit() else -1
        if end <= space + 1 or end > len(data) or data[end - 1] != ord("\n") or b"=" not in data[space + 1 : end]:
            raise ValueError(f"malformed PAX record at byte {pos} of its header")
        key, _, value = data[space + 1 : end - 1].partition(b"=")
        out[key.decode("utf-8")] = value.decode("utf-8")
        pos = end
    return out


def scan_tar(read: Callable[[int, int], bytes], *, window: int = SCAN_WINDOW) -> Iterator[TarMember]:
    """Yield every regular-file member of a tar, reading only headers.

    ``read(offset, length)`` returns up to ``length`` bytes at ``offset`` (fewer,
    or ``b""``, at the end of the file). Reads are made ``window`` bytes at a
    time and member data is skipped, never read, so a remote scan costs about
    one request per member whose data outgrows the window.
    """
    buf_start, buf = 0, b""

    def get(pos: int, n: int) -> bytes:
        nonlocal buf_start, buf
        if not (buf_start <= pos and pos + n <= buf_start + len(buf)):
            buf_start, buf = pos, read(pos, max(window, n))
        return buf[pos - buf_start : pos - buf_start + n]

    pos = 0
    pending: dict[str, str] = {}  # PAX / GNU long-name overrides for the next member
    while True:
        header = get(pos, _BLOCK)
        if len(header) < _BLOCK or header == bytes(_BLOCK):
            return  # end of archive (two zero blocks) or end of file
        if not _checksum_ok(header):
            raise ValueError(f"bad tar header checksum at offset {pos}")
        size = _octal(header[124:136])
        if size < 0:
            raise ValueError(f"negative tar member size at offset {pos}")
        typeflag = header[156:157]
        data = pos + _BLOCK
        if typeflag in (b"x", b"L") and size > MAX_EXT_HEADER:
            raise ValueError(f"tar extended header of {size} bytes at offset {pos} (max {MAX_EXT_HEADER})")
        if typeflag == b"x":
            pending.update(_pax_records(get(data, size)))
        elif typeflag == b"L":
            pending["path"] = _legacy_tar_name(get(data, size))
        elif typeflag in (b"0", b"\0", b"7"):
            name = _legacy_tar_name(header[:100])
            if header[257:263] == b"ustar\0" and header[345:500].strip(b"\0"):  # POSIX only: GNU puts atime here
                name = _legacy_tar_name(header[345:500]) + "/" + name
            try:
                size = int(pending.get("size", size))
            except ValueError:
                raise ValueError(f"bad PAX size at offset {pos}") from None
            if size < 0:
                raise ValueError(f"negative tar member size at offset {pos}")
            yield TarMember(pending.get("path", name), data, size)
            pending = {}
        elif typeflag != b"g":  # directories, links, …: nothing to fetch
            pending = {}
        pos = data + -(-size // _BLOCK) * _BLOCK


def _legacy_tar_name(raw: bytes) -> str:
    """A ustar or GNU long name. Those fields have no encoding, so one odd byte must not end the scan.

    PAX headers stay strict UTF-8 (the spec requires it) and are decoded in ``_pax_records``.
    ``surrogateescape`` keeps the original bytes reversible and never raises.
    """
    return raw.rstrip(b"\0").decode("utf-8", "surrogateescape")


def _tsv_safe(key: str) -> bool:
    return bool(key) and key.isprintable() and '"' not in key and "\\" not in key


# ── offset index ─────────────────────────────────────────────────────


class MegalithMirror:
    """Builds and reads the member-offset index for Megalith's Drawthings mirror."""

    def __init__(self, config: QuarryConfig) -> None:
        self.config = config

    # ── locations ─────────────────────────────────────────────────────
    @property
    def root(self) -> Path | None:
        return self.config.archive_dirs.get("megalith")

    @property
    def work_dir(self) -> Path:
        return self.config.archive_index_dir / "megalith-mirror"

    @property
    def shards_dir(self) -> Path:
        return self.work_dir / "shards"

    @property
    def db_path(self) -> Path:
        return self.config.archive_index_dir / "megalith-mirror.duckdb"

    def _drawthings(self) -> Path:
        root = self.root
        if root is None or not (root / "drawthings").is_dir():
            raise ArchiveUnavailable(
                "megalith mirror: set ARGUS_QUARRY_MEGALITH_DIR to archived metadata that includes drawthings/"
            )
        return root / "drawthings"

    def revision(self) -> str:
        """The dataset revision the archived ``drawthings/`` metadata was fetched at."""
        manifest = self._drawthings().parent / "SOURCE.json"
        try:
            revision = json.loads(manifest.read_text())["parts"]["drawthings"]["revision"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ArchiveUnavailable(
                f"megalith mirror: no drawthings revision in {manifest}; re-run "
                "scripts/fetch_public_domain_metadata.py --source megalith --megalith-parts drawthings"
            ) from exc
        if not isinstance(revision, str) or not _REVISION.fullmatch(revision):
            raise ArchiveUnavailable(
                f"megalith mirror: drawthings revision {revision!r} in {manifest} is not a commit SHA; re-run "
                "scripts/fetch_public_domain_metadata.py"
            )
        return revision

    def shards(self) -> list[str]:
        """Every shard the archived metadata lists (``00000`` … ``00958``)."""
        return sorted(p.stem for p in self._drawthings().glob("*.parquet") if p.stem.isdigit())

    def scanned(self) -> set[str]:
        return {p.stem for p in self.shards_dir.glob("*.tsv")}

    # ── build (CLI-driven; writes only under $ARGUS_QUARRY_HOME) ────────────
    def scan_shard(self, net: NetClient, shard: str, revision: str) -> int:
        """Walk one shard's tar headers and write its offsets; returns the image-member count."""
        url = shard_url(revision, shard)
        cdn = net.resolve_redirect(url, source=RATE_SOURCE)

        def read(offset: int, length: int) -> bytes:
            nonlocal cdn
            try:
                return net.read_range(cdn, offset, length, source=RATE_SOURCE)
            except RemoteGone:  # the signed CDN URL expired mid-shard: resolve it again
                cdn = net.resolve_redirect(url, source=RATE_SOURCE)
                return net.read_range(cdn, offset, length, source=RATE_SOURCE)

        seen: dict[str, tuple[int, int]] = {}
        duplicates: set[str] = set()
        for m in scan_tar(read):
            if m.size <= 0 or Path(m.name).suffix.lower() not in IMAGE_SUFFIXES:
                continue
            key = Path(m.name).stem
            if not _tsv_safe(key):  # a tab, newline or quote would break the whole lookup build
                logger.warning("mirror_member_skipped", shard=shard, name=m.name)
                continue
            if key in duplicates:
                logger.warning("mirror_duplicate_key", shard=shard, key=key, name=m.name)
                continue
            if key in seen:
                seen.pop(key)
                duplicates.add(key)
                logger.warning("mirror_duplicate_key", shard=shard, key=key, name=m.name)
                continue
            seen[key] = (m.offset, m.size)
        rows = [(k, o, s) for k, (o, s) in seen.items()]
        self.shards_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.shards_dir / f".{shard}.{os.getpid()}-{uuid.uuid4().hex[:8]}.part"
        tmp.write_text("key\toffset\tsize\n" + "".join(f"{k}\t{o}\t{s}\n" for k, o, s in rows))
        os.replace(tmp, self.shards_dir / f"{shard}.tsv")
        return len(rows)

    def _live_index(self) -> tuple[str | None, int]:
        """The published index's revision and member count, or ``(None, 0)`` when there is nothing to keep."""
        if not self.db_path.is_file():
            return None, 0
        try:
            with _duckdb().connect(str(self.db_path), read_only=True) as con:
                rev = con.execute("SELECT revision FROM meta").fetchone()
                n = con.execute("SELECT count(*) FROM members").fetchone()[0]
        except Exception:  # half-written or foreign file: nothing worth keeping
            return None, 0
        return (None if rev is None else rev[0]), int(n)

    def _offsets_revision(self) -> str | None:
        """The revision the scanned ``.tsv`` offsets belong to (``None`` when unrecorded)."""
        try:
            return (self.work_dir / "REVISION").read_text().strip() or None
        except OSError:
            return None

    def build(
        self,
        net: NetClient,
        *,
        shards: Iterable[str] | None = None,
        workers: int = 4,
        progress: Callable[[str, int | None, str | None], None] | None = None,
    ) -> dict[str, Any]:
        """Scan every shard not yet scanned (resumable), then rebuild the lookup table.

        ``progress(shard, members, error)`` is called as each shard finishes. A shard
        that fails is reported and left for the next run; it never aborts the others.
        """
        revision = self.revision()
        known = self.shards()
        wanted = known if shards is None else sorted(set(shards) & set(known))
        marker = self.work_dir / "REVISION"
        scanned_at = self._offsets_revision()
        if scanned_at != revision and self.scanned():
            # Offsets of another (or an unrecorded) revision point at other bytes: rescan.
            logger.warning("mirror_revision_changed", old=scanned_at, new=revision)
            shutil.rmtree(self.shards_dir, ignore_errors=True)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        marker.write_text(revision + "\n")

        done = self.scanned()
        todo = [s for s in wanted if s not in done]
        failed: list[str] = []
        pool = ThreadPoolExecutor(max_workers=max(1, workers))
        try:
            futures = {pool.submit(self.scan_shard, net, s, revision): s for s in todo}
            for future in as_completed(futures):
                shard = futures[future]
                try:
                    n = future.result()
                except Exception as exc:  # network, or a malformed shard: retry next run
                    failed.append(shard)
                    logger.warning("mirror_shard_failed", shard=shard, error=str(exc))
                    if progress:
                        progress(shard, None, str(exc))
                else:
                    if progress:
                        progress(shard, n, None)
        except BaseException:
            # Ctrl-C: drop the queued shards (in-flight ones finish and keep their .tsv) instead of
            # scanning every remaining shard before the interrupt takes effect.
            pool.shutdown(wait=True, cancel_futures=True)
            raise
        pool.shutdown(wait=True)
        members = self.consolidate()
        return {
            "revision": revision,
            "shards": len(known),
            "scanned": len(self.scanned() & set(known)),
            "this_run": len(todo) - len(failed),
            "failed": sorted(failed),
            "members": members,
        }

    def consolidate(self) -> int:
        """Rebuild the ``members`` lookup table from the scanned shards, atomically."""
        revision = self.revision()
        drawthings = self._drawthings()
        duckdb = _duckdb()
        scanned_at = self._offsets_revision()
        if scanned_at != revision and any(self.shards_dir.glob("*.tsv")):
            # Never stamp offsets scanned at another revision with this one: they'd range-read other bytes. Nor
            # replace the live index with an empty one: it is self-consistent (its meta revision is its offsets'),
            # so it keeps serving until `build` rescans.
            logger.warning("mirror_offsets_stale", scanned_at=scanned_at, revision=revision)
            raise ArchiveUnavailable(
                f"megalith mirror: offsets were scanned at revision {scanned_at!r}, the archive is pinned at "
                f"{revision!r}: run the mirror build to rescan (the current index is kept)"
            )
        # A revision change deletes the old offsets before the rescan. Until that rescan has a .tsv for
        # every shard, the live index (its own revision, its own offsets) keeps serving. Swapping in the
        # empty or partial table would drop the fallback for every photo the new run has not reached.
        live_rev, live_n = self._live_index()
        scanned = self.scanned()
        incomplete = bool(live_rev) and live_rev != revision and scanned != set(self.shards())
        if self.db_path.is_file() and live_n and (not scanned or incomplete):
            logger.warning(
                "mirror_index_kept", published=live_rev, revision=revision, scanned=len(scanned), members=live_n
            )
            return live_n
        self.config.archive_index_dir.mkdir(parents=True, exist_ok=True)
        token = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
        tmp = self.config.archive_index_dir / f".megalith-mirror.{token}.building.duckdb"
        con = duckdb.connect(str(tmp))
        built = False
        try:
            tsv_glob = str(self.shards_dir / "*.tsv")
            parquet_glob = str(drawthings / "*.parquet")
            parquet_cols = {
                r[0]
                for r in con.execute(
                    "DESCRIBE SELECT * FROM read_parquet(?, union_by_name = true)",
                    [parquet_glob],
                ).fetchall()
            }
            has_tsv = any(self.shards_dir.glob("*.tsv"))
            has_sha = "sha256" in parquet_cols
            # A url archived twice (two shards) keeps one copy: the lowest shard, then key, offset, size.
            # Each query is a literal. Paths are bound; sha256 is read only when DESCRIBE found the column.
            if has_tsv and has_sha:
                members_sql = """
                CREATE TABLE members AS
                SELECT DISTINCT ON (p.url) p.url, o.shard, o.key, o."offset", o.size, p.sha256
                FROM (
                    SELECT shard, key, "offset", size FROM (
                        SELECT regexp_extract(filename, '([0-9]+)\\.tsv$', 1) AS shard, key, "offset", size
                        FROM read_csv(?, header = true, delim = '\t',
                                      filename = true,
                                      columns = {'key': 'VARCHAR', 'offset': 'BIGINT', 'size': 'BIGINT'})
                    )
                    QUALIFY count(*) OVER (PARTITION BY shard, key) = 1
                ) o
                JOIN (
                    SELECT url, CAST(key AS VARCHAR) AS key,
                           regexp_extract(filename, '([0-9]+)\\.parquet$', 1) AS shard,
                           NULLIF(lower(trim(CAST(sha256 AS VARCHAR))), '') AS sha256
                    FROM read_parquet(?, filename = true, union_by_name = true)
                    WHERE status = 'success'
                ) p ON p.shard = o.shard AND p.key = o.key
                ORDER BY p.url, o.shard, o.key, o."offset", o.size, p.sha256 NULLS LAST
                """
                members_args = [tsv_glob, parquet_glob]
            elif has_tsv:
                members_sql = """
                CREATE TABLE members AS
                SELECT DISTINCT ON (p.url) p.url, o.shard, o.key, o."offset", o.size, p.sha256
                FROM (
                    SELECT shard, key, "offset", size FROM (
                        SELECT regexp_extract(filename, '([0-9]+)\\.tsv$', 1) AS shard, key, "offset", size
                        FROM read_csv(?, header = true, delim = '\t',
                                      filename = true,
                                      columns = {'key': 'VARCHAR', 'offset': 'BIGINT', 'size': 'BIGINT'})
                    )
                    QUALIFY count(*) OVER (PARTITION BY shard, key) = 1
                ) o
                JOIN (
                    SELECT url, CAST(key AS VARCHAR) AS key,
                           regexp_extract(filename, '([0-9]+)\\.parquet$', 1) AS shard,
                           CAST(NULL AS VARCHAR) AS sha256
                    FROM read_parquet(?, filename = true, union_by_name = true)
                    WHERE status = 'success'
                ) p ON p.shard = o.shard AND p.key = o.key
                ORDER BY p.url, o.shard, o.key, o."offset", o.size, p.sha256 NULLS LAST
                """
                members_args = [tsv_glob, parquet_glob]
            elif has_sha:
                members_sql = """
                CREATE TABLE members AS
                SELECT DISTINCT ON (p.url) p.url, o.shard, o.key, o."offset", o.size, p.sha256
                FROM (
                    SELECT NULL::VARCHAR AS shard, NULL::VARCHAR AS key, NULL::BIGINT AS "offset",
                           NULL::BIGINT AS size WHERE false
                ) o
                JOIN (
                    SELECT url, CAST(key AS VARCHAR) AS key,
                           regexp_extract(filename, '([0-9]+)\\.parquet$', 1) AS shard,
                           NULLIF(lower(trim(CAST(sha256 AS VARCHAR))), '') AS sha256
                    FROM read_parquet(?, filename = true, union_by_name = true)
                    WHERE status = 'success'
                ) p ON p.shard = o.shard AND p.key = o.key
                ORDER BY p.url, o.shard, o.key, o."offset", o.size, p.sha256 NULLS LAST
                """
                members_args = [parquet_glob]
            else:
                members_sql = """
                CREATE TABLE members AS
                SELECT DISTINCT ON (p.url) p.url, o.shard, o.key, o."offset", o.size, p.sha256
                FROM (
                    SELECT NULL::VARCHAR AS shard, NULL::VARCHAR AS key, NULL::BIGINT AS "offset",
                           NULL::BIGINT AS size WHERE false
                ) o
                JOIN (
                    SELECT url, CAST(key AS VARCHAR) AS key,
                           regexp_extract(filename, '([0-9]+)\\.parquet$', 1) AS shard,
                           CAST(NULL AS VARCHAR) AS sha256
                    FROM read_parquet(?, filename = true, union_by_name = true)
                    WHERE status = 'success'
                ) p ON p.shard = o.shard AND p.key = o.key
                ORDER BY p.url, o.shard, o.key, o."offset", o.size, p.sha256 NULLS LAST
                """
                members_args = [parquet_glob]
            con.execute(members_sql, members_args)
            con.execute(
                "CREATE TABLE meta AS SELECT ? AS repo, ? AS revision, ? AS shards, now() AS built_at",
                [MIRROR_REPO, revision, len(self.scanned())],
            )
            n = con.execute("SELECT count(*) FROM members").fetchone()[0]
            built = True
        except duckdb.Error as exc:
            raise ArchiveUnavailable(f"megalith mirror: index build failed: {exc}") from exc
        finally:
            con.close()
            if not built:
                tmp.unlink(missing_ok=True)
                tmp.with_name(tmp.name + ".wal").unlink(missing_ok=True)
        os.replace(tmp, self.db_path)
        return n

    # ── read path ─────────────────────────────────────────────────────
    def lookup_entries(self, urls: Iterable[str]) -> dict[str, tuple[str, str | None]]:
        """``Flickr url -> (mirror URL with its #bytes= range, expected sha256 or None)``, for mirrored urls.

        Empty when no offset index has been built: a slice then simply has no fallback.
        """
        urls = list(dict.fromkeys(urls))
        if not urls or not self.db_path.is_file():
            return {}
        duckdb = _duckdb()
        try:
            with duckdb.connect(str(self.db_path), read_only=True) as con:
                revision = con.execute("SELECT revision FROM meta").fetchone()[0]
                cols = {r[0] for r in con.execute("DESCRIBE members").fetchall()}
                sha_col = "sha256" if "sha256" in cols else "NULL AS sha256"
                rows = con.execute(
                    # A row naming no bytes has no range to fetch: it is no fallback, like a URL the mirror lacks.
                    f'SELECT url, shard, "offset", size, {sha_col} FROM members WHERE "offset" >= 0 AND size > 0 '
                    f"AND url IN ({', '.join('?' * len(urls))})",
                    urls,
                ).fetchall()
        except duckdb.Error as exc:
            raise ArchiveUnavailable(
                f"megalith mirror: index is unreadable ({exc}) — rebuild with `argus-quarry archives mirror-index`"
            ) from exc
        return {
            url: (byte_range_url(shard_url(revision, shard), offset, size), sha256)
            for url, shard, offset, size, sha256 in rows
        }

    def lookup(self, urls: Iterable[str]) -> dict[str, str]:
        """``Flickr url -> mirror URL with its #bytes= range``, for the urls the mirror holds.

        Empty when no offset index has been built: a slice then simply has no fallback.
        """
        return {url: mirror_url for url, (mirror_url, _sha) in self.lookup_entries(urls).items()}

    def status(self) -> dict[str, Any]:
        info: dict[str, Any] = {"repo": MIRROR_REPO, "indexed": self.db_path.is_file(), "members": None}
        try:
            info["revision"] = self.revision()
            info["shards"] = len(self.shards())
        except ArchiveUnavailable:
            info["revision"], info["shards"] = None, 0
        info["scanned"] = len(self.scanned())
        if info["indexed"]:
            try:
                with _duckdb().connect(str(self.db_path), read_only=True) as con:
                    info["members"] = con.execute("SELECT count(*) FROM members").fetchone()[0]
            except Exception:  # half-written or foreign file
                info["indexed"] = False
        return info
