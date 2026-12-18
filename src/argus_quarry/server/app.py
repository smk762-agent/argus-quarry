"""Provenance API for argus-quarry (peer to argus-curator on :8102).

The tiny FastAPI server DESIGN.md section 9 deferred — provenance queries, plus
search over the local public-domain metadata archives. It powers the
argus-studio ``/gallery`` view. Everything is read-only except one opt-in route,
``POST /archives/{name}/fetch``, which lands a slice through the normal ingest
pipeline and is refused (403) unless ``QUARRY_ALLOW_FETCH=1`` — the demo-safe posture forge, proof and atlas share.

Every route that is not a read (that route, and any added later) needs ``Authorization: Bearer
$ARGUS_QUARRY_API_TOKEN``, checked app-wide by cortex's ``server.api_token`` (cortex ADR-0012) before the route
runs: a missing or wrong token is 401. With no token set it is 503 naming the variable, including on loopback.
``create_app(open_without_token=True)`` is the explicit opt-in, and ``serve`` passes it only for
``--open-without-token`` on a loopback ``--host``. An open write still refuses a request that carries an
``Origin`` header. ``/health``
reports which holds as ``api_token_required``. A refused fetch still gets the slice JSON
and the CLI command from ``GET /archives/{name}/slice``. It writes only through
``IngestEngine``, one fetch at a time (409 otherwise). ``tests/test_server.py``'s
``OPT_IN_WRITE_ROUTES`` is the allow-list, so a new write route is added there on purpose.

Routes:

    GET /health                          -> liveness (always 200 while up), cortex's ServiceHealth
    GET /ready                           -> readiness (503 until the pool is serveable)
    GET /stats
    GET /subjects?category=
    GET /photos?category=&subject=&licence=&source=&status=&limit=&offset=
    GET /photos/{photo_id}
    GET /thumb?id=<photo id>&size=<px>   -> image/webp

    GET  /archives                        -> configured archives + fetch_allowed
    GET  /archives/{name}/facets          -> collections / licences / mimes with counts
    GET  /archives/{name}/search?q=&exclude=&collection=&licence=&mime=&min_width=&min_height=
                                 &min_short_side=&orientation=&sized_only=&tone=&medium=&year_min=&year_max=&clip_era=&clip_era_min_conf=
                                 &clip_kind=&clip_kind_min_conf=&upload_year_min=&upload_year_max=
                                 &museum_year_min=&museum_year_max=&ids=&sort=&limit=&offset=
                                 &semantic=<text> | &similar_to=<id>   -> ranked by CLIP similarity, each item a score
    GET  /archives/{name}/items/{id}
    GET  /archives/{name}/thumb?id=&size= -> image/webp (PD12M) or a redirect to Flickr's own small size
    GET  /archives/{name}/slice?<search filters>&category=&subject=&limit=
                                          -> {slice, matches, command, fetch_allowed}
    POST /archives/{name}/fetch  (SliceSpec body, Authorization: Bearer $ARGUS_QUARRY_API_TOKEN) -> NDJSON progress;
                                          401 without the token, 403 unless QUARRY_ALLOW_FETCH=1

The store lives under ``QUARRY_HOME`` (env var, or ``create_app(home=...)``).
A short-lived connection is opened per request, so a concurrently running
``argus-quarry fetch`` is always visible (SQLite WAL readers).
"""

from __future__ import annotations

import asyncio
import io
import ipaddress
import json
import os
import socket
import sqlite3
import threading
from collections import OrderedDict
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

try:
    from fastapi import Depends, FastAPI, HTTPException, Query, Request
    from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
except ImportError as exc:  # pragma: no cover
    raise ImportError("Server requires: pip install argus-quarry[server]") from exc

import structlog
from argus_cortex.peers import peer_token_env
from argus_cortex.server import api_token, api_token_required
from argus_cortex.service import install_health
from argus_cortex.settings import Setting
from PIL import Image, UnidentifiedImageError
from pydantic import ValidationError

from argus_quarry import __version__
from argus_quarry.archives import (
    INT_MAX,
    SLICE_MAX,
    ArchiveQuery,
    ArchiveUnavailable,
    ItemNotFound,
    SliceSpec,
    available_archives,
    get_archive,
    slice_command,
    split_collections,
)
from argus_quarry.config import QuarryConfig
from argus_quarry.export import _safe_part, likeness_mark
from argus_quarry.models import DEFAULT_CATEGORY, Photograph
from argus_quarry.store import ProvenanceStore, ProvenanceUnavailable, has_wal_content

logger = structlog.get_logger()

THUMB_DEFAULT = 384  # longest-edge px for /thumb webp output
THUMB_MAX = 1024  # requested sizes are capped here
PAGE_DEFAULT = 100  # /photos page size
PAGE_MAX = 500
ARCHIVE_THUMB_CACHE = 512  # rendered archive thumbs kept in memory (never written to disk)
ARCHIVE_THUMB_MAX_BYTES = 40 * 1024 * 1024  # skip pathological originals instead of decoding them
#: Pixel ceiling for non-JPEG originals (JPEG decodes at reduced scale via draft()).
#: A 40 MB PNG/TIFF can still expand to GBs once decoded.
ARCHIVE_THUMB_MAX_PIXELS = 50_000_000

# The wire shape for a photograph (``subject_id`` / ``phash`` stay internal).
_PHOTO_FIELDS = (
    "id",
    "subject",
    "category",
    "title",
    "photographer",
    "year",
    "source",
    "source_url",
    "licence",
    "attribution",
    "width",
    "height",
    "file_size",
    "filename",
    "sha256",
    "remote_url",
    "fetched_from",
    "status",
    "downloaded_at",
    "captured_at",
    "captured_at_source",
    "camera_make",
    "camera_model",
    "capture_medium",
)


def _photo_json(photo: Photograph) -> dict[str, Any]:
    data = photo.model_dump(mode="json")
    # A person photo carries the export sidecar's likeness mark here too, so reading the API can't skip it.
    return {**{k: data.get(k) for k in _PHOTO_FIELDS}, **likeness_mark(photo.category)}


def _split_csv(value: str | None) -> list[str] | None:
    if not value:
        return None
    return [v.strip() for v in value.split(",") if v.strip()]


_UNAVAILABLE = "provenance database unavailable"
_SERVICE = "argus-quarry"
CORS_ORIGINS_ENV = "QUARRY_CORS_ORIGINS"  # comma-separated; what compose sets
# Every route that is not a read takes Authorization: Bearer $ARGUS_QUARRY_API_TOKEN, cortex's server.api_token
# (cortex ADR-0012). Read through cortex's settings, so one suite-file line configures quarry and its callers.
API_TOKEN = Setting(
    peer_token_env("quarry"),  # ARGUS_QUARRY_API_TOKEN
    "Bearer token every route that is not a read needs (POST /archives/{name}/fetch).",
    secret=True,
)


def _make_opener(db_path: Path):
    """Build the per-request store opener, remembering the mode that worked.

    The mount's writability cannot change while the process lives, so resolving
    it once spares every later request the failed connects. The *connection* is
    still per-request, which is what keeps a concurrent ``fetch`` visible.

    An ``immutable`` mode is re-validated against the WAL on each use: it is only
    safe while no ``-wal`` exists, and a `fetch` can create one at any time.
    """
    cached: dict[str, str] = {}

    def _open() -> ProvenanceStore:
        mode = cached.get("mode")
        if mode == "read_only" or (mode == "immutable" and not has_wal_content(db_path)):
            try:
                return ProvenanceStore(db_path, **{mode: True})
            except (OSError, sqlite3.Error):
                cached.pop("mode", None)  # mount changed under us; re-resolve below
        try:
            store = ProvenanceStore.open_readable(db_path)
        except FileNotFoundError as exc:
            logger.error("provenance_db_missing", db=str(db_path), error=str(exc))
            raise HTTPException(status_code=503, detail=_UNAVAILABLE) from exc
        except ProvenanceUnavailable as exc:
            logger.error("provenance_db_unavailable", db=str(db_path), error=str(exc))
            raise HTTPException(status_code=503, detail=_UNAVAILABLE) from exc
        if cached.get("mode") != store.open_mode:
            logger.info("provenance_db_opened", db=str(db_path), mode=store.open_mode)
        cached["mode"] = store.open_mode
        return store

    return _open


def _refuse_cross_origin_open_write(open_without_token: bool):
    """When writes need no token, a browser POST (it sends ``Origin``) is refused. curl does not send one."""

    async def _check(request: Request) -> None:
        if not open_without_token or request.method in {"GET", "HEAD", "OPTIONS"}:
            return
        if request.headers.get("origin"):
            raise HTTPException(status_code=403, detail="a write with no token refuses a cross-origin request")

    return _check


def create_app(
    cors: bool = False,
    cors_origins: list[str] | None = None,
    home: str | Path | None = None,
    *,
    allow_fetch: bool | None = None,
    open_without_token: bool = False,
    net_factory=None,  # noqa: ANN001 - Callable[[QuarryConfig], NetClient]; tests inject an offline one
    thumb_fetcher=None,  # noqa: ANN001 - Callable[[str], bytes]; None = httpx GET with the polite UA
) -> FastAPI:
    """Create the quarry FastAPI application: read-only, except the opt-in archive fetch.

    ``home`` overrides the pool root; by default it is resolved from the
    ``QUARRY_HOME`` env var (falling back to ``./quarry``), exactly like the CLI.

    Every route that is not a read needs ``Authorization: Bearer $ARGUS_QUARRY_API_TOKEN`` (:data:`API_TOKEN`).
    With it unset such a route answers 503, on loopback too. *open_without_token* is an explicit opt-in
    (``serve --open-without-token``, and only on a loopback bind). With the token set it is required there too.
    An open write refuses a request that sends an ``Origin`` header, so a page cannot POST to localhost.
    """
    config = QuarryConfig.from_env(home=Path(home)) if home else QuarryConfig.from_env()
    if allow_fetch is not None:
        config.allow_fetch = allow_fetch
    if cors_origins is None:
        cors_origins = (os.environ.get(CORS_ORIGINS_ENV) or "").split(",")
    cors_origins = [o.strip().rstrip("/") for o in cors_origins if o.strip().rstrip("/")]
    # A listed "*" means the same as plain --cors: any origin, read-only, no
    # credentials. It must not become an allow-list that also grants POST.
    if "*" in cors_origins:
        cors, cors_origins = True, []

    app = FastAPI(
        title="Argus Quarry",
        description="Provenance queries over the raw public-domain/CC0 image pool (read-only, except the "
        "opt-in archive slice fetch).",
        version=__version__,
        # On every route, present and future: only reads pass without the token.
        dependencies=[
            Depends(api_token(API_TOKEN, open_without_token=open_without_token)),
            Depends(_refuse_cross_origin_open_write(open_without_token)),
        ],
    )

    if cors or cors_origins:
        from fastapi.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins or ["*"],
            # Credentials only make sense for an explicit origin list. With the
            # "*" default Starlette reflects whatever Origin is presented, which
            # would let any site read the API with the caller's cookies.
            allow_credentials=bool(cors_origins),
            # Read-only surface; POST only exists when the operator opted in to
            # archive slice fetches, and is never granted to "*": any site could
            # otherwise drive pool writes from a visitor's browser.
            allow_methods=["GET", "HEAD", "POST"] if config.allow_fetch and cors_origins else ["GET", "HEAD"],
            allow_headers=["*"],
        )

    logger.info("server_ready", quarry_home=str(config.home), db=str(config.db_path))
    _open_store = _make_opener(config.db_path)
    # Resolve the pool path once, at startup. The mount cannot change while the
    # process lives (the same invariant ``_make_opener`` relies on), so liveness
    # never repeats a blocking ``resolve()`` on the event loop — a slow or hung
    # ``QUARRY_HOME`` mount must not be able to stall the liveness probe.
    quarry_home = str(config.home.resolve())

    def _health_fields() -> dict[str, Any]:
        """Quarry's own ``/health`` fields, beside cortex's ``ServiceHealth`` ones. Reads state only."""
        return {
            "quarry_home": quarry_home,
            "fetch_allowed": config.allow_fetch,
            # Whether a write needs the token now, so a UI asks for it before a refused request (cortex ADR-0012).
            "api_token_required": api_token_required(API_TOKEN, open_without_token),
        }

    # Liveness: the process is up and answering HTTP. Independent of the pool.
    #
    # Deliberately no dependency checks and no readiness callback, so the route never
    # opens the DB (nor touches the pool at request time) and always answers
    # ``200 {"status": "ok", ...}``. A container mounted at an empty ``QUARRY_HOME``
    # that is seeded later (argus-halo restores the pool from tape after boot) is
    # *live* from the first request; whether it has data to serve yet is ``/ready``'s
    # job. Conflating the two here is what made an empty pool report unhealthy
    # forever and blocked the release smoke test (issue #10).
    #
    # The body is the suite's ``ServiceHealth`` (argus-cortex 0.16) with quarry's own
    # ``quarry_home``, ``fetch_allowed`` and ``api_token_required`` kept beside it.
    install_health(
        app,
        service=_SERVICE,
        version=__version__,
        read_only=not config.allow_fetch,
        extra=_health_fields,
    )

    @app.get("/ready")
    async def ready() -> Response:
        """Readiness: ``200`` only when the provenance DB can actually be served.

        Orchestrators and load balancers should route on this, so a container
        whose pool is missing, unmigrated, or carrying an unreadable WAL is taken
        out of rotation (``503``) instead of answering the data routes with
        errors. Opens the DB exactly as the data routes do, so it 503s for the
        same reasons they would fail. The ``database`` field is a single generic
        reason, not a per-cause code, so it never leaks a filesystem path.
        """

        def _probe() -> str | None:
            try:
                with _open_store():
                    return None
            except HTTPException as exc:
                return str(exc.detail)
            except Exception:  # any open failure means "not ready" — a 503, never a 500
                return _UNAVAILABLE

        detail = await asyncio.to_thread(_probe)
        if detail is not None:
            return JSONResponse(
                status_code=503,
                content={"status": "unavailable", "service": _SERVICE, "database": detail},
            )
        return JSONResponse(content={"status": "ready", "service": _SERVICE, "database": "ok"})

    @app.get("/stats")
    async def stats() -> dict[str, Any]:
        def _stats() -> dict[str, Any]:
            with _open_store() as store:
                return store.stats()

        return await asyncio.to_thread(_stats)

    @app.get("/subjects")
    async def subjects(
        category: str | None = Query(None, description="only this category (identity/wardrobe/setting/concept)"),
    ) -> dict[str, Any]:
        def _subjects() -> dict[str, Any]:
            with _open_store() as store:
                return {"subjects": store.subjects_with_counts(category=category)}

        return await asyncio.to_thread(_subjects)

    @app.get("/photos")
    async def photos(
        category: str | None = Query(None, description="filter by category"),
        subject: str | None = Query(None, description="filter by subject folder name, e.g. Albert_Einstein"),
        licence: str | None = Query(None, description="comma-separated licences, e.g. CC0,PD"),
        source: str | None = Query(None, description="filter by source, e.g. commons"),
        status: str = Query("complete", description="filter by status (empty = all statuses)"),
        limit: int = Query(PAGE_DEFAULT, ge=1, le=PAGE_MAX),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        licences = _split_csv(licence)

        def _page() -> dict[str, Any]:
            filters: dict[str, Any] = {
                "status": status or None,
                "source": source,
                "licences": licences,
                "subject": subject,
                "category": category,
            }
            with _open_store() as store:
                total = store.count_photographs(**filters)
                rows = store.iter_photographs(**filters, limit=limit, offset=offset)
            return {
                "total": total,
                "offset": offset,
                "limit": limit,
                "photos": [_photo_json(p) for p in rows],
            }

        return await asyncio.to_thread(_page)

    @app.get("/photos/{photo_id}")
    async def photo(photo_id: int) -> dict[str, Any]:
        def _get() -> Photograph | None:
            with _open_store() as store:
                return store.get_photograph(photo_id)

        ph = await asyncio.to_thread(_get)
        if ph is None:
            raise HTTPException(status_code=404, detail=f"unknown photo id: {photo_id}")
        return _photo_json(ph)

    @app.get("/thumb")
    async def thumb(
        id: int = Query(..., description="photo id"),
        size: int = Query(THUMB_DEFAULT, ge=1, description=f"longest-edge px (capped at {THUMB_MAX})"),
    ) -> Response:
        size = min(size, THUMB_MAX)

        def _get() -> Photograph | None:
            with _open_store() as store:
                return store.get_photograph(id)

        ph = await asyncio.to_thread(_get)
        if ph is None or not ph.filename:
            raise HTTPException(status_code=404, detail=f"unknown photo id: {id}")
        # Pooled-file path, computed the same way export/verify do.
        parts = (ph.category, ph.subject, ph.filename)
        if not all(_safe_part(p) for p in parts):  # a row whose path would climb out of images/
            raise HTTPException(status_code=404, detail=f"file missing for photo {id}: {ph.filename}")
        target = config.images_dir.joinpath(*parts)

        def _render() -> bytes:
            # Opened in the worker thread: a hung $QUARRY_HOME mount must not stall the event loop.
            with Image.open(target) as img:
                img = img.convert("RGB")
                img.thumbnail((size, size))
                buf = io.BytesIO()
                img.save(buf, format="WEBP", quality=80)
                return buf.getvalue()

        try:
            data = await asyncio.to_thread(_render)
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError) as exc:
            raise HTTPException(status_code=404, detail=f"file missing for photo {id}: {ph.filename}") from exc
        except UnidentifiedImageError as exc:
            # PIL's messages carry the pool path: log it, never send it.
            logger.warning("thumb_undecodable", photo_id=id, error=str(exc))
            raise HTTPException(status_code=422, detail=f"cannot decode photo {id}") from exc
        except Exception as exc:
            logger.error("thumb_failed", photo_id=id, error=str(exc))
            raise HTTPException(status_code=500, detail=f"cannot render thumb for photo {id}") from exc
        return Response(content=data, media_type="image/webp")

    _register_archive_routes(app, config, net_factory=net_factory, thumb_fetcher=thumb_fetcher)
    return app


# ── archives ────────────────────────────────────────────────────────────
_FETCH_REFUSAL = (
    "fetching archive slices is disabled on this host (set QUARRY_ALLOW_FETCH=1); "
    "save the slice from GET /archives/{name}/slice and run the CLI command instead"
)


def _archive_query(
    q: str | None = Query(None, description='caption terms, all must match; "phrases" and -excluded terms'),
    exclude: str | None = Query(None, description="caption terms none of which may appear"),
    collection: list[str] | None = Query(
        None, description="institutions / Flickr owners: repeat the param, or comma-join (no space after the comma)"
    ),
    licence: str | None = Query(None, description="comma-separated licence labels, e.g. CC0,PDM"),
    mime: str | None = Query(None, description="comma-separated MIME types"),
    min_width: int | None = Query(None, ge=1, le=INT_MAX),
    min_height: int | None = Query(None, ge=1, le=INT_MAX),
    min_short_side: int | None = Query(None, ge=1, le=INT_MAX),
    orientation: Literal["landscape", "portrait", "square"] | None = Query(None),
    sized_only: bool = Query(False, description="only items whose dimensions are known"),
    tone: Literal["bw", "color"] | None = Query(None, description="caption-derived: bw or color"),
    medium: str | None = Query(None, description="comma-separated caption-derived mediums, e.g. photo,painting"),
    year_min: int | None = Query(None, ge=-INT_MAX, le=INT_MAX, description="caption-mentioned year >="),
    year_max: int | None = Query(None, ge=-INT_MAX, le=INT_MAX, description="caption-mentioned year <="),
    clip_era: str | None = Query(
        None, description="comma-separated CLIP zero-shot eras, e.g. 2000-now (not caption-derived; see facets)"
    ),
    clip_era_min_conf: float | None = Query(None, ge=0, le=1, description="CLIP zero-shot era probability >="),
    clip_kind: str | None = Query(None, description="comma-separated CLIP zero-shot kinds: photo,artwork,document"),
    clip_kind_min_conf: float | None = Query(None, ge=0, le=1, description="CLIP zero-shot kind probability >="),
    upload_year_min: int | None = Query(
        None, ge=-INT_MAX, le=INT_MAX, description="year UPLOADED >= (Megalith, from the Flickr id; not when taken)"
    ),
    upload_year_max: int | None = Query(None, ge=-INT_MAX, le=INT_MAX, description="year uploaded <="),
    museum_year_min: int | None = Query(
        None, ge=-INT_MAX, le=INT_MAX, description="museum catalogue date begins >= (PD12M matched items; BCE < 0)"
    ),
    museum_year_max: int | None = Query(None, ge=-INT_MAX, le=INT_MAX, description="museum catalogue date ends <="),
    ids: str | None = Query(None, description="comma-separated explicit selection"),
    sort: Literal["shuffle", "largest"] = Query("shuffle", description="ignored when semantic/similar_to rank"),
    semantic: str | None = Query(
        None, max_length=1000, description="rank by meaning (CLIP text query); archives with embeddings only"
    ),
    similar_to: str | None = Query(None, description="rank by likeness to this item id (more like this)"),
):
    try:
        return ArchiveQuery(
            q=q,
            exclude=exclude,
            collections=split_collections(collection),
            licences=_split_csv(licence) or [],
            mimes=_split_csv(mime) or [],
            min_width=min_width,
            min_height=min_height,
            min_short_side=min_short_side,
            orientation=orientation,
            sized_only=sized_only,
            tone=tone,
            mediums=_split_csv(medium) or [],
            year_min=year_min,
            year_max=year_max,
            clip_eras=_split_csv(clip_era) or [],
            clip_era_min_conf=clip_era_min_conf,
            clip_kinds=_split_csv(clip_kind) or [],
            clip_kind_min_conf=clip_kind_min_conf,
            upload_year_min=upload_year_min,
            upload_year_max=upload_year_max,
            museum_year_min=museum_year_min,
            museum_year_max=museum_year_max,
            ids=_split_csv(ids) or [],
            sort=sort,
            semantic=semantic,
            similar_to=similar_to,
        )
    except ValidationError as exc:  # e.g. an unknown medium: the caller's mistake, not a 500
        raise HTTPException(status_code=422, detail=exc.errors(include_url=False, include_context=False)) from exc


#: Redirect hops an archive original may take before the thumb fetch gives up.
ARCHIVE_THUMB_MAX_REDIRECTS = 5


class UnsafeURL(ValueError):
    """An archive URL (or a redirect) that points somewhere the server must not fetch from."""


def _public_addresses(host: str, port: int) -> list[str]:
    """Resolve ``host`` and return its addresses, refusing if any is private, loopback, link-local or reserved."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise UnsafeURL(f"cannot resolve {host}") from exc
    addrs: list[str] = []
    for info in infos:
        addr = info[4][0].split("%")[0]
        ip = ipaddress.ip_address(addr)
        if not ip.is_global or ip.is_multicast:
            raise UnsafeURL(f"refusing to fetch from a non-public address ({host})")
        if addr not in addrs:
            addrs.append(addr)
    if not addrs:
        raise UnsafeURL(f"cannot resolve {host}")
    return addrs


def _check_public_url(url: str) -> None:
    """Refuse non-http(s) URLs and hosts resolving to private, loopback, link-local or reserved IPs.

    Archive URLs come from third-party metadata, and the server fetches them from inside
    the deployment: every hop is checked, so a redirect can't reach 169.254.169.254 or localhost.
    This is the early, cheap refusal; :func:`_public_only_transport` re-checks at connect time.
    """
    import httpx

    parsed = httpx.URL(url)
    if parsed.scheme not in ("http", "https") or not parsed.host:
        raise UnsafeURL(f"refusing to fetch a {parsed.scheme or 'relative'} URL")
    _public_addresses(parsed.host, parsed.port or (443 if parsed.scheme == "https" else 80))


def _public_only_transport():  # noqa: ANN202 - httpx.HTTPTransport, imported lazily
    """An httpx transport that connects only to addresses it has just vetted itself.

    Checking a URL and then letting httpx resolve it again leaves a DNS-rebinding window: a
    hostile resolver can answer the check with a public IP and the connect with 127.0.0.1.
    Here the resolve, the check and the connect use the same answer: the socket is opened to
    the vetted IP, while TLS still verifies (and sends SNI for) the hostname.
    """
    import httpcore
    import httpx

    class _PublicOnlyBackend(httpcore.SyncBackend):
        def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):  # noqa: ANN001, ANN202
            last: Exception | None = None
            for addr in _public_addresses(host, port):
                try:
                    return super().connect_tcp(addr, port, timeout, local_address, socket_options)
                except httpcore.ConnectError as exc:  # try the next vetted address, like create_connection
                    last = exc
            raise last  # type: ignore[misc]  # _public_addresses never returns an empty list

    transport = httpx.HTTPTransport()
    pool = getattr(transport, "_pool", None)
    if pool is None or not hasattr(pool, "_network_backend"):  # fail closed if httpx's internals move
        raise RuntimeError("httpx transport has no pluggable network backend; refusing an unguarded fetch")
    pool._network_backend = _PublicOnlyBackend()
    return transport


def _fetch_original(config: QuarryConfig, url: str, *, transport=None) -> bytes:  # noqa: ANN001
    """GET an archive original for thumbnailing, refusing pathological sizes mid-stream.

    Redirects are followed by hand so each hop is checked by :func:`_check_public_url`, and the
    default transport re-vets the address it actually connects to (no DNS-rebinding window).
    """
    import httpx

    headers = {"User-Agent": config.user_agent}
    if transport is None:
        transport = _public_only_transport()
    with httpx.Client(headers=headers, timeout=30, follow_redirects=False, transport=transport) as client:
        for _hop in range(ARCHIVE_THUMB_MAX_REDIRECTS + 1):
            _check_public_url(url)
            with client.stream("GET", url) as resp:
                if resp.is_redirect and resp.headers.get("location"):
                    url = str(resp.url.join(resp.headers["location"]))
                    continue
                resp.raise_for_status()
                buf = io.BytesIO()
                for chunk in resp.iter_bytes(65536):
                    buf.write(chunk)
                    if buf.tell() > ARCHIVE_THUMB_MAX_BYTES:
                        raise ValueError("original too large to thumbnail")
                return buf.getvalue()
    raise UnsafeURL(f"more than {ARCHIVE_THUMB_MAX_REDIRECTS} redirects")


def _register_archive_routes(  # noqa: ANN001 - net_factory / thumb_fetcher are callables (see create_app)
    app: FastAPI, config: QuarryConfig, *, net_factory=None, thumb_fetcher=None
) -> None:
    """Search/slice routes over the local metadata archives. duckdb (the ``[archives]``
    extra) is imported lazily, so without it these routes answer 503 rather than vanish."""
    thumbs: OrderedDict[tuple[str, str, int], bytes] = OrderedDict()
    thumbs_lock = threading.Lock()
    fetch_lock = threading.Lock()

    def _archive(name: str):
        if name not in available_archives():
            raise HTTPException(status_code=404, detail=f"unknown archive '{name}'")
        return get_archive(name, config)

    async def _run(fn, *args, **kwargs):
        try:
            return await asyncio.to_thread(fn, *args, **kwargs)
        except ArchiveUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ItemNotFound as exc:  # similar_to names an id the archive lacks
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/archives")
    async def archives() -> dict[str, Any]:
        def _list() -> list[dict[str, Any]]:
            return [get_archive(n, config).status() for n in available_archives()]

        return {"fetch_allowed": config.allow_fetch, "archives": await asyncio.to_thread(_list)}

    @app.get("/archives/{name}/facets")
    async def archive_facets(name: str, top: int = Query(200, ge=1, le=2000)) -> dict[str, Any]:
        return await _run(_archive(name).facets, top=top)

    @app.get("/archives/{name}/search")
    async def archive_search(
        name: str,
        query: ArchiveQuery = Depends(_archive_query),
        limit: int = Query(48, ge=1, le=200),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        return await _run(_archive(name).search, query, limit=limit, offset=offset)

    @app.get("/archives/{name}/items/{item_id}")
    async def archive_item(name: str, item_id: str) -> dict[str, Any]:
        item = await _run(_archive(name).get, item_id)
        if item is None:
            raise HTTPException(status_code=404, detail=f"no item {item_id!r} in {name}")
        return item

    @app.get("/archives/{name}/thumb")
    async def archive_thumb(
        name: str,
        id: str = Query(..., description="item id"),
        size: int = Query(THUMB_DEFAULT, ge=1, description=f"longest-edge px (capped at {THUMB_MAX})"),
    ) -> Response:
        size = min(size, THUMB_MAX)
        archive = _archive(name)
        key = (name, id, size)
        with thumbs_lock:  # only rendered thumbs are cached, so a hit needs no index lookup
            if key in thumbs:
                thumbs.move_to_end(key)
                return Response(content=thumbs[key], media_type="image/webp")
        item = await _run(archive.get, id)
        if item is None:
            raise HTTPException(status_code=404, detail=f"no item {id!r} in {name}")
        # The archive already publishes a small rendition (Flickr's 500px): send the browser there.
        if item.get("thumb_url"):
            return RedirectResponse(item["thumb_url"], status_code=307)

        def _render() -> bytes:
            raw = thumb_fetcher(item["url"]) if thumb_fetcher else _fetch_original(config, item["url"])
            with Image.open(io.BytesIO(raw)) as img:
                if img.format != "JPEG" and img.width * img.height > ARCHIVE_THUMB_MAX_PIXELS:
                    raise ValueError(f"original too large to thumbnail ({img.width}x{img.height})")
                img.draft("RGB", (size, size))  # JPEG: decode at reduced scale, not full size
                img = img.convert("RGB")
                img.thumbnail((size, size))
                out = io.BytesIO()
                img.save(out, format="WEBP", quality=80)
                return out.getvalue()

        try:
            data = await asyncio.to_thread(_render)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"cannot render thumb: {exc}") from exc
        with thumbs_lock:
            thumbs[key] = data
            while len(thumbs) > ARCHIVE_THUMB_CACHE:
                thumbs.popitem(last=False)
        return Response(content=data, media_type="image/webp")

    @app.get("/archives/{name}/slice")
    async def archive_slice(
        name: str,
        query: ArchiveQuery = Depends(_archive_query),
        category: str = Query(DEFAULT_CATEGORY),
        subject: str = Query(..., min_length=1),
        limit: int = Query(100, ge=1, le=SLICE_MAX),
    ) -> dict[str, Any]:
        """The slice as a saveable spec, its match count, and the CLI command that lands it."""
        try:
            spec = SliceSpec(archive=name, query=query, category=category, subject=subject, limit=limit)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors(include_url=False, include_context=False)) from exc
        matches = await _run(_archive(name).count, spec.query)
        return {
            "slice": spec.model_dump(mode="json"),
            "matches": matches,
            "will_fetch": min(matches, spec.limit),
            "command": slice_command(),
            "fetch_allowed": config.allow_fetch,
        }

    @app.post("/archives/{name}/fetch")
    async def archive_fetch(name: str, spec: SliceSpec) -> Response:
        """Land a slice in the raw pool, streaming one NDJSON frame per record.

        The app-wide :data:`API_TOKEN` check has already passed by the time this runs.
        """
        archive = _archive(name)
        if spec.archive != name:
            raise HTTPException(status_code=400, detail=f"slice is for {spec.archive!r}, not {name!r}")
        if not config.allow_fetch:
            return JSONResponse(
                status_code=403,
                content={
                    "detail": _FETCH_REFUSAL.format(name=name),
                    "slice": spec.model_dump(mode="json"),
                    "command": slice_command(),
                },
            )
        if not fetch_lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="another archive fetch is already running")
        try:
            total = min(await _run(archive.count, spec.query), spec.limit)
        except BaseException:
            fetch_lock.release()
            raise

        loop = asyncio.get_running_loop()
        frames: asyncio.Queue[dict | None] = asyncio.Queue()

        def emit(frame: dict | None) -> None:
            loop.call_soon_threadsafe(frames.put_nowait, frame)

        def work() -> None:
            # Everything, imports included, sits inside the try: this thread owns fetch_lock and
            # the stream's end-of-frames sentinel, so no failure may skip the finally.
            summary = None
            try:
                from argus_quarry.ingest import BudgetReached, FetchSummary, IngestEngine
                from argus_quarry.net import NetClient

                summary = FetchSummary()
                emit({"type": "start", "total": total, "category": spec.category, "subject": spec.subject})
                net = net_factory(config) if net_factory else NetClient(config)
                with closing(net), ProvenanceStore(config.db_path) as store:
                    engine = IngestEngine(config, store, net)
                    for done, record in enumerate(archive.records(spec), start=1):
                        try:
                            outcome = engine.ingest_record(record)
                        except BudgetReached:
                            summary.budget_reached = True
                            break
                        summary.record(outcome)
                        emit(
                            {
                                "type": "item",
                                "done": done,
                                "total": total,
                                "status": outcome.status,
                                "url": record.remote_url,
                                "fetched_from": outcome.fetched_from,
                                "reason": outcome.reason,
                            }
                        )
                emit({"type": "done", "summary": summary.__dict__})
            except Exception as exc:  # report, never 500 mid-stream
                logger.error("archive_fetch_failed", archive=name, error=str(exc))
                emit({"type": "error", "message": str(exc), "summary": summary.__dict__ if summary else None})
            finally:
                fetch_lock.release()
                emit(None)

        # Started now, not when the body is first iterated: the worker owns
        # fetch_lock, so it must run (and release it) even if the client goes
        # away before reading a byte. A disconnect mid-fetch lets it finish.
        worker = loop.run_in_executor(None, work)

        async def stream():
            try:
                while (frame := await frames.get()) is not None:
                    yield json.dumps(frame) + "\n"
            finally:
                await worker

        return StreamingResponse(stream(), media_type="application/x-ndjson")
