"""Every variable quarry reads, declared once (cortex ADR-0010). ``.env.example`` is generated from
:data:`SETTINGS`, and CI fails when the two differ::

    python -m argus_cortex.settings --env-example argus_quarry.settings:SETTINGS

Quarry's own variables are ``ARGUS_QUARRY_<NAME>``; the names they had before are still read. Each value comes from
the environment, else the suite file. ``DATASET_DIR`` keeps its name: it is the published tree's path, which a
compose stack shares with the stages that read it.
"""

from __future__ import annotations

from argus_cortex.peers import peer_token_env
from argus_cortex.settings import Setting, service_env

_POOL = "Acquisition state"
_POLITE = "Per-source politeness"
_SERVER = "Server"
_ARCHIVES = "Public-domain archives"


def _own(name: str, help: str, *aliases: str, **kw) -> Setting:  # noqa: A002, ANN003 - Setting's own field names
    return Setting(service_env("quarry", name), help, aliases=aliases or (f"QUARRY_{name}",), **kw)


HOME = _own(
    "HOME",
    "Side-car directory for the raw pool, DB, cache and logs. Keep it outside the published tree.",
    default="./quarry",
    section=_POOL,
)
MAX_GB = _own("MAX_GB", "Total raw-pool ceiling in GB. 0 = unlimited.", default="40", section=_POOL)
MAX_FILE_MB = _own(
    "MAX_FILE_MB",
    "Per-download ceiling in MiB; a larger file is aborted and recorded `oversize`. 0 = unlimited.",
    default="100",
    section=_POOL,
)
MAX_MEGAPIXELS = _own(
    "MAX_MEGAPIXELS", "Larger images are downscaled on landing. 0 = no cap.", default="12", section=_POOL
)
DATASET_DIR = Setting(
    "DATASET_DIR",
    "Where `export` builds the curator-ready <category>/<subject>/ tree. Must not overlap the pool.",
    default="./data",
    section=_POOL,
)
USER_AGENT = _own(
    "USER_AGENT",
    "User-Agent sent to sources. Wikimedia Commons and LoC ask for a descriptive one with contact.",
    "COMMONS_USER_AGENT",
    "QUARRY_USER_AGENT",
    example="argus-quarry/0.1 (contact@example.com)",
    section=_POLITE,
)
API_TOKEN = Setting(
    peer_token_env("quarry"),  # ARGUS_QUARRY_API_TOKEN
    "Bearer token every route that is not a read needs (POST /archives/{name}/fetch). Callers read it too, so it\n"
    "can live in the suite file. Unset, writes answer 503 unless `serve` binds loopback and is told to.",
    secret=True,
    section=_SERVER,
)
ALLOW_FETCH = _own(
    "ALLOW_FETCH",
    "1 lets POST /archives/{name}/fetch land a slice from the server.",
    example="1",
    section=_SERVER,
)
CORS_ORIGINS = _own(
    "CORS_ORIGINS",
    "Comma-separated browser origins for `serve`, as --cors-origin.",
    example="http://localhost:3000",
    section=_SERVER,
)
PD12M_DIR = _own("PD12M_DIR", "Archived PD12M metadata (<root>/pd12m).", section=_ARCHIVES)
MEGALITH_DIR = _own("MEGALITH_DIR", "Archived Megalith metadata (<root>/megalith).", section=_ARCHIVES)
CLIP_MODEL = _own("CLIP_MODEL", "A local copy of the text encoder's weights, for semantic search.", section=_ARCHIVES)
FLICKR_API_KEY = _own(
    "FLICKR_API_KEY",
    "With it, Flickr upload dates come from the API; without it, from the public photo pages.",
    secret=True,
    section=_ARCHIVES,
)

ARCHIVE_DIRS = {"pd12m": PD12M_DIR, "megalith": MEGALITH_DIR}

SETTINGS = (
    HOME,
    MAX_GB,
    MAX_FILE_MB,
    MAX_MEGAPIXELS,
    DATASET_DIR,
    USER_AGENT,
    API_TOKEN,
    ALLOW_FETCH,
    CORS_ORIGINS,
    PD12M_DIR,
    MEGALITH_DIR,
    CLIP_MODEL,
    FLICKR_API_KEY,
)
