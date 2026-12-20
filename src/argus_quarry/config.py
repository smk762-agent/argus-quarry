"""Runtime configuration — caps, paths, and per-source politeness.

``QuarryConfig`` centralises everything a run needs: where the raw pool lives
(``ARGUS_QUARRY_HOME``), the per-file resolution/size ceilings, the total-archive
budget, and the polite ``User-Agent`` sources ask for. Construct it from the
environment with :meth:`QuarryConfig.from_env` (what the CLI/compose use) or
directly for tests.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field, SecretStr

from argus_quarry import settings

DEFAULT_USER_AGENT = "argus-quarry/0.1 (https://github.com/smk762/argus-quarry)"


class SourceRate(BaseModel):
    """Per-source token-bucket rate limit (requests per second + burst)."""

    rate_per_sec: float = 2.0
    burst: int = 4


class QuarryConfig(BaseModel):
    """All knobs for an acquisition run.

    Paths are derived from :attr:`home` (``ARGUS_QUARRY_HOME``) so the DB, cache and
    logs stay in a side-car dir the curator never scans.
    """

    home: Path = Field(default_factory=lambda: Path("./quarry"))

    # Per-file resolution ceiling (Q3). The full-res remote_url is always
    # kept in the DB, so a capped image can be re-fetched at original size later. 0 = no cap; NaN, infinity
    # or a negative value is refused (NaN compares false, so it would silently turn the cap off).
    max_megapixels: float = Field(default=12.0, ge=0, allow_inf_nan=False)
    # Per-download ceiling in bytes (0 = unlimited): a stream past it is aborted and the row
    # marked ``oversize``. A guard against runaway downloads, not a landing size: it is set
    # well above ordinary originals, which the megapixel cap downscales instead. An oversize
    # row is skipped until the cap is raised past the bytes it saw (``$ARGUS_QUARRY_MAX_FILE_MB``).
    max_file_bytes: int = Field(default=100 * 1024 * 1024, ge=0)

    # Total raw-pool ceiling in bytes. 0 = unlimited; a negative ceiling is refused, as for max_file_bytes.
    max_total_bytes: int = Field(default=40 * 1024 * 1024 * 1024, ge=0)

    # Network politeness / resilience.
    user_agent: str = DEFAULT_USER_AGENT
    connect_timeout: float = 15.0
    read_timeout: float = 60.0
    max_retries: int = 4
    backoff_base: float = 0.5
    rates: dict[str, SourceRate] = Field(default_factory=dict)

    # Local metadata archives of large public-domain datasets (links, captions,
    # sizes; no photos) that the archive browser searches and slices from. See
    # :mod:`argus_quarry.archives` and scripts/fetch_public_domain_metadata.py.
    archive_dirs: dict[str, Path] = Field(default_factory=dict)

    # Opt-in: let the server's POST /archives/{name}/fetch land a slice in the
    # pool. Off by default, the demo-safe posture forge/proof/atlas share; when
    # off the server only hands back the slice JSON + CLI command.
    allow_fetch: bool = False

    # Optional Flickr API key (``ARGUS_QUARRY_FLICKR_API_KEY``). With it, Flickr upload dates come from
    # ``flickr.photos.getInfo``; without it, from the public photo pages. A SecretStr, so it never
    # shows in a repr, a log line or an error.
    flickr_api_key: SecretStr | None = None

    def rate_for(self, source: str) -> SourceRate:
        return self.rates.get(source, SourceRate())

    # ── Derived side-car paths (never inside the published image tree) ──
    @property
    def images_dir(self) -> Path:
        return self.home / "images"

    @property
    def metadata_dir(self) -> Path:
        return self.home / "metadata"

    @property
    def db_path(self) -> Path:
        return self.metadata_dir / "portraits.sqlite"

    @property
    def cache_dir(self) -> Path:
        return self.home / "cache"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def archive_index_dir(self) -> Path:
        """Where ``archives index`` writes the per-archive DuckDB search indexes."""
        return self.cache_dir / "archives"

    def ensure_dirs(self) -> None:
        for d in (self.images_dir, self.metadata_dir, self.cache_dir, self.logs_dir):
            d.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls, **overrides: object) -> QuarryConfig:
        """Build config from environment, with explicit ``overrides`` winning."""
        data: dict[str, object] = {}

        if home := settings.HOME.get():
            data["home"] = Path(home)

        if max_gb := settings.MAX_GB.get():
            # 0 means unlimited.
            data["max_total_bytes"] = int(float(max_gb) * 1024 * 1024 * 1024)

        if ua := settings.USER_AGENT.get():
            data["user_agent"] = ua

        if max_mb := settings.MAX_FILE_MB.get():
            # 0 means unlimited.
            data["max_file_bytes"] = int(float(max_mb) * 1024 * 1024)

        if mp := settings.MAX_MEGAPIXELS.get():
            data["max_megapixels"] = float(mp)

        archives = {name: Path(path) for name, setting in settings.ARCHIVE_DIRS.items() if (path := setting.get())}
        if archives:
            data["archive_dirs"] = archives

        if (settings.ALLOW_FETCH.get() or "").lower() in {"1", "true", "yes", "on"}:
            data["allow_fetch"] = True

        if key := settings.FLICKR_API_KEY.get():
            data["flickr_api_key"] = SecretStr(key)

        data.update(overrides)
        return cls(**data)
