"""argus-quarry CLI (Typer): run / fetch / export / list / stats / verify / subjects / serve / archives.

Everything is idempotent — reruns resume partials and skip completed work. The
``run`` command is the compose entrypoint: fetch into the raw pool, then publish
a filtered, category-sorted tree into ``DATASET_DIR``.
"""

from __future__ import annotations

import sys
from contextlib import contextmanager
from itertools import chain
from pathlib import Path

try:
    import typer
    from typer import Option
except ImportError as _exc:  # pragma: no cover
    print("CLI requires: pip install argus-quarry[cli]", file=sys.stderr)
    raise SystemExit(1) from _exc

from argus_quarry.archives.base import DEFAULT_BUILD_MEMORY  # duckdb itself stays a lazy import

app = typer.Typer(
    name="argus-quarry",
    help="Provenance-first acquisition of public-domain / CC0 images (identity / wardrobe / setting / concept).",
    no_args_is_help=True,
)


def _split_csv(value: str | None) -> list[str] | None:
    if not value:
        return None
    return [v.strip() for v in value.split(",") if v.strip()]


def _open_reader(config):
    """Open the pool for a read-only command, tolerating a `:ro` $ARGUS_QUARRY_HOME.

    `list`/`stats`/`export`/`verify` never write, so they must not fail just
    because the pool is mounted read-only (issue #5). Only an absent DB falls
    back to a normal open (the fresh-pool behaviour: created and reported as
    empty). A DB that exists but can't be read safely (``ProvenanceUnavailable``:
    locked, or an un-checkpointed WAL on a read-only mount) is an error, never a
    read-write open: that would migrate or checkpoint a pool the read path must
    not change (DESIGN.md section 9, issue #87).
    """
    from argus_quarry.store import ProvenanceStore, ProvenanceUnavailable

    try:
        return ProvenanceStore.open_readable(config.db_path)
    except FileNotFoundError:
        return ProvenanceStore(config.db_path)
    except ProvenanceUnavailable as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc


def _harvest_records(config, net, sources: list[str], subjects, per_subject_limit: int):
    """Flatten (source x subject) harvests into one SourceRecord stream."""
    from argus_quarry.downloaders import get_downloader

    streams = []
    for source in sources:
        downloader = get_downloader(source)(config, net)
        for subject in subjects:
            streams.append(downloader.harvest(subject, per_subject_limit))
    return chain.from_iterable(streams)


def _do_fetch(config, sources: list[str], subjects, per_subject_limit: int):
    from argus_quarry.ingest import IngestEngine, fetch
    from argus_quarry.net import NetClient
    from argus_quarry.store import ProvenanceStore

    with ProvenanceStore(config.db_path) as store, NetClient(config) as net:
        engine = IngestEngine(config, store, net)
        records = _harvest_records(config, net, sources, subjects, per_subject_limit)
        summary = fetch(engine, records)
    return summary


@app.command()
def run(
    source: str = Option("commons", "--source", help="Comma-separated source(s), e.g. commons"),
    limit: int = Option(50, "--limit", help="Max candidates to harvest per subject per source"),
    category: str | None = Option(None, "--category", help="Only this category (identity/wardrobe/setting/concept)"),
    subject_limit: int | None = Option(None, "--subject-limit", help="Cap the number of seed subjects used"),
    seed: Path | None = Option(None, "--seed", help="Override the seed YAML path (single category)"),
    from_wikidata: bool = Option(False, "--from-wikidata", help="(Phase 2) harvest identity from Wikidata SPARQL"),
    export: bool = Option(False, "--export", help="Publish DATASET_DIR after fetching"),
    dest: Path | None = Option(None, "--dest", help="Publish destination (default: $DATASET_DIR or ./data)"),
    copy: bool = Option(False, "--copy", help="Copy instead of symlink when exporting"),
    licence: str | None = Option(None, "--licence", help="Only publish these licences (e.g. CC0,PD)"),
) -> None:
    """Fetch into the raw pool, then (optionally) publish a curator-ready tree."""
    from argus_quarry.config import QuarryConfig
    from argus_quarry.subjects import load_subjects

    config = QuarryConfig.from_env()
    sources = _split_csv(source) or ["commons"]
    subjects = load_subjects(category=category, from_wikidata=from_wikidata, seed_path=seed, limit=subject_limit)

    typer.echo(f"Fetching: sources={sources} subjects={len(subjects)} limit/subject={limit}")
    summary = _do_fetch(config, sources, subjects, limit)
    _print_fetch_summary(summary)

    if export:
        _do_export(config, dest, copy=copy, licences=_split_csv(licence), category=category)


@app.command()
def fetch(
    source: str = Option("commons", "--source", help="Comma-separated source(s)"),
    limit: int = Option(50, "--limit", help="Max candidates per subject per source"),
    category: str | None = Option(None, "--category", help="Only this category (identity/wardrobe/setting/concept)"),
    subject_limit: int | None = Option(None, "--subject-limit", help="Cap the number of seed subjects used"),
    seed: Path | None = Option(None, "--seed", help="Override the seed YAML path (single category)"),
) -> None:
    """Fetch candidates into the raw pool (no publish)."""
    from argus_quarry.config import QuarryConfig
    from argus_quarry.subjects import load_subjects

    config = QuarryConfig.from_env()
    sources = _split_csv(source) or ["commons"]
    subjects = load_subjects(category=category, seed_path=seed, limit=subject_limit)
    typer.echo(f"Fetching: sources={sources} subjects={len(subjects)} limit/subject={limit}")
    summary = _do_fetch(config, sources, subjects, limit)
    _print_fetch_summary(summary)


@app.command()
def export(
    dest: Path | None = Option(None, "--dest", help="Publish destination (default: $DATASET_DIR or ./data)"),
    copy: bool = Option(False, "--copy", help="Copy instead of symlink"),
    licence: str | None = Option(None, "--licence", help="Only publish these licences (e.g. CC0,PD)"),
    category: str | None = Option(None, "--category", help="Only publish one category"),
    subject: str | None = Option(None, "--subject", help="Only publish one subject (folder name)"),
) -> None:
    """Publish a filtered <category>/<subject>/ tree into DATASET_DIR from the raw pool."""
    from argus_quarry.config import QuarryConfig

    config = QuarryConfig.from_env()
    _do_export(config, dest, copy=copy, licences=_split_csv(licence), subject=subject, category=category)


@app.command("list")
def list_cmd(
    source: str | None = Option(None, "--source", help="Filter by source"),
    licence: str | None = Option(None, "--licence", help="Filter by licence (e.g. CC0,PD)"),
    category: str | None = Option(None, "--category", help="Filter by category"),
    subject: str | None = Option(None, "--subject", help="Filter by subject (folder name)"),
    status: str = Option("complete", "--status", help="Filter by status"),
    limit: int = Option(50, "--limit", help="Max rows to print"),
) -> None:
    """List landed photographs with provenance."""
    from argus_quarry.config import QuarryConfig

    config = QuarryConfig.from_env()
    with _open_reader(config) as store:
        photos = store.iter_photographs(
            status=status, source=source, licences=_split_csv(licence), subject=subject, category=category
        )
    for ph in photos[:limit]:
        year = ph.year or "----"
        typer.echo(
            f"  [{ph.licence:<4}] {ph.category:<9} {ph.subject:<22} {year}  "
            f"{ph.source:<10} {ph.filename or ph.remote_url}"
        )
    typer.echo(f"\n{len(photos)} row(s) (showing up to {limit}).")


@app.command()
def stats() -> None:
    """Summarise the provenance DB: counts by status/category/source/licence + pool size."""
    from argus_quarry.config import QuarryConfig

    config = QuarryConfig.from_env()
    with _open_reader(config) as store:
        s = store.stats()

    gb = s["total_bytes"] / (1024**3)
    typer.echo("=" * 48)
    typer.echo(f"  Subjects:      {s['subjects']}")
    typer.echo(f"  Photographs:   {s['photographs']}")
    typer.echo(f"  Pool size:     {gb:.2f} GB ({s['total_bytes']} bytes)")
    typer.echo("=" * 48)
    for title, key in (
        ("By status", "by_status"),
        ("By category", "by_category"),
        ("By source", "by_source"),
        ("By licence", "by_licence"),
    ):
        if s[key]:
            typer.echo(f"\n{title}:")
            for k, n in sorted(s[key].items(), key=lambda kv: -kv[1]):
                typer.echo(f"  {n:6d}  {k}")


@app.command()
def verify(
    repair: bool = Option(
        False, "--repair", help="Mark rows whose files are missing, corrupt or SHA256-mismatched as failed"
    ),
    recheck_mirror: bool = Option(
        False,
        "--recheck-mirror",
        help="Also ask each mirror-landed photo's primary again (network): a 403 means its owner restricted it "
        "(0.4.0 and 0.5.0 landed those from the mirror). With --repair such rows are marked failed",
    ),
) -> None:
    """Verify landed files still exist, decode, and match their recorded SHA256.

    Exits 1 when a problem is found and not repaired, so it can gate scripts and CI.
    """
    import hashlib

    from argus_cortex.fs import safe_join
    from PIL import Image

    from argus_quarry.config import QuarryConfig
    from argus_quarry.store import ProvenanceStore

    config = QuarryConfig.from_env()
    ok = missing = corrupt = mismatch = 0
    # --repair writes, so it needs a read-write pool; a plain verify does not.
    store_cm = ProvenanceStore(config.db_path) if repair else _open_reader(config)
    with store_cm as store:
        for ph in store.iter_photographs(status="complete"):
            if not ph.filename:
                continue
            # The row's category, subject and filename are stored text. A value
            # that leaves the images directory is a missing file, not a path to open.
            try:
                path = safe_join(config.images_dir, f"{ph.category}/{ph.subject}/{ph.filename}")
            except ValueError:
                path = None
            if path is None or not path.exists():
                missing += 1
                if repair and ph.id:
                    store.set_status(ph.id, "failed")
                continue
            try:
                with Image.open(path) as im:
                    im.verify()
            except Exception:
                corrupt += 1
                if repair and ph.id:
                    store.set_status(ph.id, "failed")
                continue
            h = hashlib.sha256()
            with path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            if ph.sha256 and h.hexdigest() != ph.sha256:
                mismatch += 1
                if repair and ph.id:  # the bytes no longer match their provenance: re-fetch them
                    store.set_status(ph.id, "failed")
            else:
                ok += 1

    typer.echo(f"ok={ok} missing={missing} corrupt={corrupt} sha_mismatch={mismatch}")
    restricted = 0
    if recheck_mirror:
        from argus_quarry.ingest import recheck_mirror_landed
        from argus_quarry.net import NetClient

        with ProvenanceStore(config.db_path) if repair else _open_reader(config) as store, NetClient(config) as net:
            summary = recheck_mirror_landed(store, net, repair=repair)
        restricted = len(summary.restricted)
        typer.echo(
            f"mirror_landed={summary.checked} restricted_by_owner={restricted} primary_unknown={len(summary.unknown)}"
        )
    if (missing or corrupt or mismatch or restricted) and not repair:
        typer.echo("(run with --repair to mark broken or owner-restricted rows as failed)")
        raise typer.Exit(code=1)


@app.command()
def subjects(
    category: str | None = Option(None, "--category", help="Only this category (default: all)"),
    seed: Path | None = Option(None, "--seed", help="Override the seed YAML path (single category)"),
    from_wikidata: bool = Option(False, "--from-wikidata", help="(Phase 2) harvest identity from Wikidata SPARQL"),
) -> None:
    """List the subject seed(s) downloaders harvest around."""
    from argus_quarry.subjects import load_subjects

    try:
        rows = load_subjects(category=category, from_wikidata=from_wikidata, seed_path=seed)
    except NotImplementedError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    for s in rows:
        extra = ""
        if s.category == "identity":
            life = f"{s.birth_year or '?'}–{s.death_year or '?'}"
            wd = f" [{s.wikidata_id}]" if s.wikidata_id else ""
            extra = f"{life:<11} {s.occupation or ''}{wd}"
        else:
            extra = f'search="{s.query}"'
        typer.echo(f"  {s.category:<9} {s.folder:<24} {extra}")
    typer.echo(f"\n{len(rows)} subject(s).")


@app.command()
def serve(
    port: int = Option(8102, "--port", "-p", help="Port to listen on"),
    host: str = Option(
        "127.0.0.1",
        "--host",
        help="Host to bind to: loopback by default (cortex ADR-0012). Writes need ARGUS_QUARRY_API_TOKEN on every host.",
    ),
    open_without_token: bool = Option(
        False,
        "--open-without-token",
        help="On a loopback --host only, allow writes with no ARGUS_QUARRY_API_TOKEN. A request that sends Origin is still refused.",
    ),
    cors: bool = Option(False, "--cors", help="Enable CORS (allow all origins, read-only)"),
    cors_origin: list[str] = Option(
        [],
        "--cors-origin",
        help="Allowed CORS origin (repeatable; implies CORS; or ARGUS_QUARRY_CORS_ORIGINS). "
        "Needed for the studio to POST archive fetches, which are never granted to '*'.",
    ),
) -> None:
    """Start the provenance API (FastAPI) on :8102.

    The pool root comes from $ARGUS_QUARRY_HOME (default ./quarry), same as every
    other command. Read-only except the opt-in archive slice fetch (ARGUS_QUARRY_ALLOW_FETCH=1), which, like any
    route that is not a read, needs Authorization: Bearer $ARGUS_QUARRY_API_TOKEN, including on loopback.
    --open-without-token is the explicit exception, and only for a loopback --host — see DESIGN.md section 9.
    """
    try:
        import uvicorn
        from argus_cortex.server import api_token_required, is_loopback_host

        from argus_quarry.server import create_app
        from argus_quarry.server.app import API_TOKEN
    except ImportError as _exc:  # pragma: no cover
        typer.echo("Server requires: pip install argus-quarry[server]", err=True)
        raise typer.Exit(1) from _exc

    # Without the token a write is closed on every host. The opt-in is loopback only, and still refuses Origin.
    loopback = is_loopback_host(host)
    if open_without_token and not loopback:
        typer.echo(f"--open-without-token applies only to a loopback --host, not {host}", err=True)
        raise typer.Exit(2)
    opened = open_without_token and loopback
    # api_token_required is true whenever the server is closed, even with no token. Ask it as if open,
    # so this is "the token is unset".
    token_set = api_token_required(API_TOKEN, open_without_token=True)
    if not token_set and not opened:
        typer.echo(
            f"{API_TOKEN.name} is not set: POST /archives/{{name}}/fetch answers 503 until it is set. "
            "Callers send it as Authorization: Bearer.",
            err=True,
        )
    application = create_app(cors=cors, cors_origins=list(cors_origin) or None, open_without_token=opened)
    uvicorn.run(application, host=host, port=port)


# ── archives: search + slice large public-domain metadata archives ───
@contextmanager
def _archive_errors():
    """Turn the expected archive failures (unknown name, no index, bad slice file) into a
    one-line message and exit code 2 instead of a traceback."""
    from pydantic import ValidationError

    from argus_quarry.archives import ArchiveUnavailable

    try:
        yield
    except (ArchiveUnavailable, ValidationError, OSError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from exc
    except LookupError as exc:  # get_archive: unknown archive name; ItemNotFound: unknown similar_to id
        typer.echo(f"error: {exc.args[0] if exc.args else exc}", err=True)
        raise typer.Exit(2) from exc


archives_app = typer.Typer(
    help="Search and slice local metadata archives (PD12M, Megalith-10m) into the raw pool.",
    no_args_is_help=True,
)
app.add_typer(archives_app, name="archives")


@archives_app.command("status")
def archives_status() -> None:
    """Show which archives are configured (ARGUS_QUARRY_<NAME>_DIR) and indexed."""
    from argus_quarry.archives import available_archives, get_archive
    from argus_quarry.config import QuarryConfig

    config = QuarryConfig.from_env()
    for name in available_archives():
        info = get_archive(name, config).status()
        where = config.archive_dirs.get(name) or f"unset (ARGUS_QUARRY_{name.upper()}_DIR)"
        items = f"{info['items']:,} items" if info["items"] is not None else "not indexed"
        semantic = info.get("semantic")
        vectors = ""
        if semantic:
            vectors = f"  [{semantic['vectors']:,} vectors]" if semantic["indexed"] else "  [embeddings not indexed]"
        era = info.get("era")
        if era:
            if era["scored"] is None:
                vectors += "  [no CLIP era]"
            else:
                stale = "" if era["current"] else ", from an older prompt set: rerun `archives era`"
                vectors += f"  [CLIP era {era['scored']:,}/{era['of']:,}{stale}]"
        typer.echo(f"  {name:<9} {items:<18} {where}{vectors}")
    if "megalith" in config.archive_dirs:
        from argus_quarry.archives.mirror import MegalithMirror

        mirror = MegalithMirror(config).status()
        members = f"{mirror['members']:,} members" if mirror["members"] is not None else "no lookup table"
        typer.echo(
            f"  {'mirror':<9} {members:<18} {mirror['scanned']}/{mirror['shards']} shards scanned "
            f"({mirror['repo']}@{(mirror['revision'] or 'unknown')[:10]})"
        )


def _parse_shards(spec: str) -> list[str]:
    """``"0-9,42"`` -> ``["00000", …, "00009", "00042"]``."""
    out: list[str] = []
    for part in (p.strip() for p in spec.split(",")):
        if not part:
            continue
        lo, sep, hi = part.partition("-")
        try:
            first, last = int(lo), int(hi) if sep else int(lo)
        except ValueError:
            raise typer.BadParameter(f"{part!r} is not a shard number or range like 0-99") from None
        if last < first:
            raise typer.BadParameter(f"{part!r} is an empty range (write it low-high)")
        out += [f"{n:05d}" for n in range(first, last + 1)]
    return out


@archives_app.command("mirror-index")
def archives_mirror_index(
    shards: str | None = Option(None, "--shards", help="Shards to scan, e.g. 0-99,500 (default: all)"),
    workers: int = Option(4, "--workers", min=1, help="Shards scanned in parallel"),
    rps: float = Option(20.0, "--rps", min=0.1, help="Range requests per second to the mirror, across workers"),
) -> None:
    """Index tar-member offsets in Megalith's Drawthings mirror (resumable), so slices can
    fall back to it when a Flickr photo is deleted (never when its owner restricted it). About one range read per image."""
    from argus_quarry.archives.mirror import RATE_SOURCE, MegalithMirror
    from argus_quarry.config import QuarryConfig, SourceRate
    from argus_quarry.net import NetClient

    config = QuarryConfig.from_env()
    config.rates[RATE_SOURCE] = SourceRate(rate_per_sec=rps, burst=max(1, int(rps)))
    mirror = MegalithMirror(config)
    wanted = _parse_shards(shards) if shards else None

    def progress(shard: str, members: int | None, error: str | None) -> None:
        typer.echo(f"  {shard}: " + (f"FAILED {error}" if error else f"{members:,} images"))

    with _archive_errors(), NetClient(config) as net:
        typer.echo(f"Scanning {mirror.shards_dir} (already scanned: {len(mirror.scanned())}) …")
        result = mirror.build(net, shards=wanted, workers=workers, progress=progress)
    typer.echo(
        f"  {result['scanned']}/{result['shards']} shards scanned, {result['members']:,} members -> {mirror.db_path}"
    )
    if result["failed"]:
        typer.echo(f"  {len(result['failed'])} shard(s) failed; re-run to retry them", err=True)
        raise typer.Exit(1)


@archives_app.command("index")
def archives_index(
    names: list[str] = typer.Argument(None, help="Archives to index (default: every configured one)"),
    threads: int | None = Option(None, "--threads", help="DuckDB threads (default: all cores)"),
    memory_limit: str = Option(
        DEFAULT_BUILD_MEMORY, "--memory-limit", help="DuckDB memory ceiling for the build; past it, joins spill to disk"
    ),
    embeddings: bool = Option(
        False,
        "--embeddings",
        help="Also build the vector index for semantic / similar_to search from the archive's published "
        "embeddings (PD12M only; needs the [embeddings] extra, ~20 GB of disk and ~1 h for the full set)",
    ),
    embeddings_only: bool = Option(
        False, "--embeddings-only", help="Build only the vector index, reusing the current metadata index"
    ),
) -> None:
    """Build (or rebuild) the search index for each archive under $ARGUS_QUARRY_HOME/cache/archives/."""
    import time

    from argus_quarry.archives import get_archive
    from argus_quarry.config import QuarryConfig

    config = QuarryConfig.from_env()
    targets = names or sorted(config.archive_dirs)
    if not targets:
        typer.echo("No archives configured: set ARGUS_QUARRY_PD12M_DIR and/or ARGUS_QUARRY_MEGALITH_DIR.", err=True)
        raise typer.Exit(2)
    for name in targets:
        with _archive_errors():
            archive = get_archive(name, config)
            started = time.monotonic()
            if not embeddings_only:
                typer.echo(f"Indexing {name} from {archive.root} …")
                n = archive.build_index(threads=threads, memory_limit=memory_limit)
                typer.echo(f"  {n:,} items -> {archive.index_path} ({time.monotonic() - started:.0f}s)")
            if not (embeddings or embeddings_only):
                continue
            if not archive.embedding_model:
                typer.echo(f"  {name}: publishes no embeddings, skipped")
                continue
            started = time.monotonic()
            typer.echo(f"Indexing {name} embeddings …")

            def progress(done: int, total: int, *, _t0: float = started, _last: list[float] = [0.0]) -> None:  # noqa: B006
                now = time.monotonic()
                if now - _last[0] >= 30 or done == total:
                    _last[0] = now
                    typer.echo(f"  {done:,}/{total:,} vectors ({now - _t0:.0f}s)")

            meta = archive.build_embeddings(threads=threads, progress=progress)
            typer.echo(
                f"  {meta['rows']:,} vectors ({meta['factory']}) -> {config.archive_index_dir / meta['dir']} "
                f"({time.monotonic() - started:.0f}s)"
            )


@archives_app.command("era")
def archives_era(
    name: str = typer.Argument("pd12m", help="Archive whose published embeddings to score (PD12M)"),
    chunk_rows: int = Option(65_536, "--chunk-rows", min=1024, help="Rows scored per chunk (~200 MB at 65,536)"),
    limit_rows: int | None = Option(
        None, "--limit-rows", min=1, help="Score only the first N rows (a sample run; the rest stay unscored)"
    ),
    reindex: bool = Option(True, "--reindex/--no-reindex", help="Rebuild the metadata index to pick the scores up"),
    memory_limit: str = Option(DEFAULT_BUILD_MEMORY, "--memory-limit", help="DuckDB memory ceiling for the reindex"),
) -> None:
    """Estimate each image's era and kind (photo / artwork / document) zero-shot from its CLIP embedding.

    Streams the embeddings a chunk at a time against the committed prompt vectors (no text
    model; needs the [embeddings] extra). Resumable: an interrupted run picks up where it
    stopped. Reads the local float16 copy from `archives index --embeddings` when there is
    one, else the archived .npy files.
    """
    import time

    from argus_quarry.archives import get_archive
    from argus_quarry.config import QuarryConfig

    config = QuarryConfig.from_env()
    with _archive_errors():
        archive = get_archive(name, config)
        started = time.monotonic()
        files = archive.era_vector_files()
        typer.echo(f"Scoring {name} eras from {files[0].parent} ({len(files)} file(s)) …")

        def progress(done: int, total: int, *, _last: list[float] = [0.0]) -> None:  # noqa: B006
            now = time.monotonic()
            if now - _last[0] >= 30 or done == total:
                _last[0] = now
                typer.echo(f"  {done:,}/{total:,} rows ({now - started:.0f}s)")

        result = archive.build_era(chunk_rows=chunk_rows, limit_rows=limit_rows, files=files, progress=progress)
        typer.echo(f"  {result['rows']:,} of {result['total']:,} rows scored ({time.monotonic() - started:.0f}s)")
        if reindex:
            started = time.monotonic()
            n = archive.build_index(memory_limit=memory_limit)
            typer.echo(f"  reindexed {n:,} items -> {archive.index_path} ({time.monotonic() - started:.0f}s)")


@archives_app.command("museum")
def archives_museum(
    name: str = typer.Argument("pd12m", help="Archive to match museum objects onto (PD12M)"),
    limit: int | None = Option(None, "--limit", min=1, help="Ask for at most N more objects this run (a sample)"),
    rate: float | None = Option(
        None,
        "--rate",
        min=0.1,
        max=80,
        help="Requests per second to the museum API (overrides a configured Met rate; otherwise 1/s)",
    ),
    block_wait: float = Option(
        300, "--block-wait", min=0, help="Seconds to pause when the Met's firewall refuses us, then resume (0 = stop)"
    ),
    refresh_ids: bool = Option(False, "--refresh-ids", help="Re-fetch the museum's object id list"),
    reindex: bool = Option(True, "--reindex/--no-reindex", help="Rebuild the metadata index to pick the dates up"),
    memory_limit: str = Option(DEFAULT_BUILD_MEMORY, "--memory-limit", help="DuckDB memory ceiling for the reindex"),
) -> None:
    """Match PD12M items to the Met's catalogue and record each object's date (the Met first, #52).

    Harvests the Met's open API (no key) one object at a time into a resumable cache under
    $ARGUS_QUARRY_HOME/cache/archives/, compiles the image -> object table, then reindexes. PD12M names
    each image uuid5(URL, the museum's image URL), so matches are exact and need no image download.
    The whole collection is ~500k objects, several days at the default 1 request/s; the Met's
    firewall also refuses an IP for a while after a few hundred quick requests, and the harvest
    waits those blocks out (--block-wait). Stop and re-run at any time: it resumes from the cache.
    """
    import time

    from argus_quarry.archives import get_archive
    from argus_quarry.archives import museum as mu
    from argus_quarry.config import QuarryConfig, SourceRate
    from argus_quarry.net import NetClient

    config = QuarryConfig.from_env()
    if rate is not None:
        # An explicit --rate wins over a rate already configured for the Met. setdefault would
        # keep the configured one and drop the flag with no message.
        config.rates[mu.MET_RATE_SOURCE] = SourceRate(rate_per_sec=rate, burst=max(1, int(rate)))
    else:
        config.rates.setdefault(
            mu.MET_RATE_SOURCE, SourceRate(rate_per_sec=mu.DEFAULT_RATE, burst=max(1, int(mu.DEFAULT_RATE)))
        )
    with _archive_errors():
        archive = get_archive(name, config)
        if mu.MET not in archive.museums:
            typer.echo(f"error: no museum maps onto {name}", err=True)
            raise typer.Exit(2)
        index_dir = config.archive_index_dir
        started = time.monotonic()
        with NetClient(config) as net:
            client = mu.MetClient(net)
            ids = mu.object_ids(client, index_dir, name, refresh=refresh_ids)
            typer.echo(f"Harvesting the Met: {len(ids):,} objects in the collection …")

            def progress(done: int, total: int, *, _last: list[float] = [0.0]) -> None:  # noqa: B006
                now = time.monotonic()
                if now - _last[0] >= 30 or done == total:
                    _last[0] = now
                    typer.echo(f"  {done:,}/{total:,} objects ({now - started:.0f}s)")

            def on_block(n: int, wait: float) -> None:
                typer.echo(f"  the Met refused requests (block {n}); pausing {wait:.0f}s, then resuming …")

            counts = mu.harvest_patiently(
                client, index_dir, name, ids, limit=limit, block_wait=block_wait, progress=progress, on_block=on_block
            )
        typer.echo(
            f"  asked {counts['asked']:,} ({counts['gone']:,} gone, {counts['failed']:,} failed; "
            f"{counts['cached']:,} already cached)"
        )
        if counts["blocked"]:
            typer.echo("  stopped: the Met kept refusing requests. Re-run later; cached answers are kept.", err=True)
        table = mu.compile_table(index_dir, name)
        typer.echo(f"  {table['images']:,} public-domain images from {table['objects']:,} objects")
        if reindex:
            started = time.monotonic()
            n = archive.build_index(memory_limit=memory_limit)
            typer.echo(f"  reindexed {n:,} items -> {archive.index_path} ({time.monotonic() - started:.0f}s)")


@archives_app.command("era-prompts", hidden=True)
def archives_era_prompts(
    model_dir: Path = typer.Argument(..., help="Local snapshot of openai/clip-vit-large-patch14"),
    out: Path | None = Option(None, "--out", help="Default: the package's data/era_prompts.json (a source checkout)"),
) -> None:
    """Re-encode the era prompts with the CLIP text tower (offline, CPU; needs [search]). Maintainers only:
    update era.PROMPTS_SHA256 with the printed sha256, then re-run scripts/calibrate_era.py --write-bias."""
    from argus_quarry.archives import era

    target = out or Path(era.__file__).parent / "data" / era.PROMPTS_FILE
    with _archive_errors():
        try:
            digest = era.export_prompts(model_dir, target)
        except era.EraUnavailable as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from exc
    typer.echo(f"{target}  sha256 {digest}")


@archives_app.command("search")
def archives_search(
    name: str = typer.Argument(..., help="pd12m or megalith"),
    q: str | None = Option(None, "--q", help='Caption terms (all must match; "phrases", -term excludes)'),
    exclude: str | None = Option(None, "--exclude", help="Caption terms none of which may appear"),
    collection: list[str] | None = Option(
        None,
        "--collection",
        help="Institution / Flickr owner (repeatable, or comma-joined with no space after the comma)",
    ),
    min_short_side: int | None = Option(None, "--min-short-side", help="Minimum short side in px"),
    semantic: str | None = Option(None, "--semantic", help="Rank by meaning (CLIP text query; needs [search])"),
    similar_to: str | None = Option(None, "--similar-to", help="Rank by likeness to this item id"),
    clip_era: list[str] | None = Option(None, "--clip-era", help="CLIP zero-shot era, e.g. 2000-now (repeatable)"),
    clip_kind: list[str] | None = Option(None, "--clip-kind", help="CLIP zero-shot kind: photo, artwork, document"),
    clip_era_min_conf: float | None = Option(None, "--clip-era-min-conf", min=0, max=1, help="Era probability >="),
    upload_year_min: int | None = Option(
        None, "--upload-year-min", help="Year UPLOADED >= (Megalith, from the Flickr id; not when it was taken)"
    ),
    upload_year_max: int | None = Option(None, "--upload-year-max", help="Year uploaded <="),
    museum_year_min: int | None = Option(None, "--museum-year-min", help="Museum catalogue date begins >= (PD12M)"),
    museum_year_max: int | None = Option(None, "--museum-year-max", help="Museum catalogue date ends <="),
    limit: int = Option(20, "--limit", help="Rows to print"),
) -> None:
    """Print a page of matches — a quick terminal check before saving a slice."""
    from argus_quarry.archives import ArchiveQuery, get_archive, split_collections
    from argus_quarry.config import QuarryConfig

    with _archive_errors():
        query = ArchiveQuery(
            q=q,
            exclude=exclude,
            collections=split_collections(collection),
            min_short_side=min_short_side,
            semantic=semantic,
            similar_to=similar_to,
            clip_eras=clip_era or [],
            clip_kinds=clip_kind or [],
            clip_era_min_conf=clip_era_min_conf,
            upload_year_min=upload_year_min,
            upload_year_max=upload_year_max,
            museum_year_min=museum_year_min,
            museum_year_max=museum_year_max,
        )
        page = get_archive(name, QuarryConfig.from_env()).search(query, limit=limit)
    for item in page["items"]:
        size = f"{item['width']}x{item['height']}" if item["width"] else "?x?"
        score = f"{item['score']:.3f} " if "score" in item else ""
        typer.echo(
            f"  {score}{item['id']:<36} {size:<11} {(item['collection'] or '')[:24]:<24} {(item['caption'] or '')[:70]}"
        )
    typer.echo(f"\n{page['total']:,} match(es).")


@archives_app.command("fetch")
def archives_fetch(
    spec: Path = typer.Argument(..., help="slice.json saved from the studio's Sources view (or written by hand)"),
    dry_run: bool = Option(False, "--dry-run", help="List what would be fetched without downloading"),
) -> None:
    """Land a saved slice in the raw pool through the normal ingest pipeline."""
    from argus_quarry.archives import SliceSpec, get_archive
    from argus_quarry.config import QuarryConfig
    from argus_quarry.ingest import IngestEngine, fetch
    from argus_quarry.net import NetClient
    from argus_quarry.store import ProvenanceStore

    with _archive_errors():
        slice_spec = SliceSpec.model_validate_json(spec.read_text())
        config = QuarryConfig.from_env()
        archive = get_archive(slice_spec.archive, config)
        matches = archive.count(slice_spec.query)
    n = min(matches, slice_spec.limit)
    typer.echo(
        f"Slice: {slice_spec.archive} -> {slice_spec.category}/{slice_spec.subject}, {n} of {matches:,} match(es)"
    )
    if dry_run:
        with _archive_errors():
            for record in archive.records(slice_spec):
                typer.echo(f"  {record.remote_url}")
        return
    with _archive_errors(), ProvenanceStore(config.db_path) as store, NetClient(config) as net:
        summary = fetch(IngestEngine(config, store, net), archive.records(slice_spec))
    _print_fetch_summary(summary)


# Backward-compatible alias for the pre-0.2 `people` command (identity only).
@app.command("people", hidden=True)
def people(
    seed: Path | None = Option(None, "--seed", help="Override the identity seed YAML path"),
    from_wikidata: bool = Option(False, "--from-wikidata", help="(Phase 2) harvest from Wikidata SPARQL"),
) -> None:
    """Deprecated alias for `subjects --category identity`."""
    subjects(category="identity", seed=seed, from_wikidata=from_wikidata)


# ── shared output / export plumbing ──────────────────────────────────
def _print_fetch_summary(summary) -> None:
    typer.echo("-" * 40)
    typer.echo(f"  landed:       {summary.complete}")
    typer.echo(f"  skipped:      {summary.skipped}")
    typer.echo(f"  duplicate:    {summary.duplicate}")
    typer.echo(f"  quarantined:  {summary.quarantined}")
    if summary.oversize:
        typer.echo(f"  oversize:     {summary.oversize}  (over ARGUS_QUARRY_MAX_FILE_MB; raise it and rerun to retry)")
    typer.echo(f"  failed:       {summary.failed}")
    if summary.budget_reached:
        typer.echo("  ** budget cap reached — run stopped cleanly (rerun to resume) **")
    typer.echo("-" * 40)


def _do_export(config, dest: Path | None, *, copy: bool, licences=None, subject=None, category=None) -> None:
    from argus_quarry.export import export_tree
    from argus_quarry.settings import DATASET_DIR

    if dest is None:
        dest = Path(DATASET_DIR.get())
    mode = "copy" if copy else "symlink"
    with _open_reader(config) as store:
        try:
            result = export_tree(config, store, dest, mode=mode, licences=licences, subject=subject, category=category)
        except ValueError as exc:  # dest overlaps the raw pool
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(code=2) from None
    typer.echo(
        f"Published {result.published} image(s) ({mode}) across {len(result.subjects)} "
        f"subject(s) -> {result.dest}  (missing={result.missing}, skipped={result.skipped})"
    )


if __name__ == "__main__":
    app()
