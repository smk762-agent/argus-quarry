"""Pydantic models — the acquisition stage's data contract.

The :class:`SourceRecord` is the source-independent object every downloader
yields. Because each archive maps its own API onto the *same* record, the rest
of the pipeline (ingest, store, export) never learns which source a file came
from. Provenance and licence travel with every record — that is the whole point
of the tool (``provenance-first``): a record with no accepted licence never
lands (see :func:`is_accepted_licence`).

Subjects are grouped into **categories** that mirror the suite's LoRA-training
taxonomy (identity / wardrobe / setting / concept). A category is independent of
identity: a subject can be a person, a garment, a scene, or a visual concept.
On disk everything is sorted into ``<category>/<subject>/`` subfolders.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Literal, get_args
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator

# Ingest lifecycle for a photograph row. ``pending``/``downloading`` support
# resumability; ``duplicate``/``quarantined`` record *why* a candidate did not
# land so reruns skip it cheaply instead of re-fetching.
PhotoStatus = ("pending", "downloading", "complete", "failed", "duplicate", "quarantined", "oversize")

# Subject categories, aligned with the suite's LoRA-training taxonomy
# (argus-curator ``TargetCategory``). ``identity`` is people/portraits; the rest
# are identity-independent training workflows. The tuple is the canonical set,
# but categories are not hard-validated so downstream can extend them.
SUBJECT_CATEGORIES = ("identity", "wardrobe", "setting", "concept")
DEFAULT_CATEGORY = "identity"
#: Where a ``captured_at`` was read: ``exif`` (EXIF ``DateTimeOriginal``, no scanner named) or ``exif-scan``
#: (a scanner's, so the date of the scan). A closed set: anything else is refused, never stored.
CapturedAtSource = Literal["exif", "exif-scan"]
#: What the EXIF device says about the capture (``argus_quarry.exif``): a scanner or a camera.
CaptureMedium = Literal["scan", "digital"]
CAPTURED_AT_SOURCES: frozenset[str] = frozenset(get_args(CapturedAtSource))
CAPTURE_MEDIA: frozenset[str] = frozenset(get_args(CaptureMedium))

# Licence strings we accept as free-to-use for this archive. We normalise the
# messy per-source labels (Commons ``extmetadata``, museum rights URIs, …) and
# match against these tokens. Anything else is quarantined, never landed.
_ACCEPTED_TOKENS = (
    "cc0",
    "pd",
    "public domain",
    "publicdomain",
    "pdm",
    "pd-us",
    "pd-art",
    "no known copyright",
    "no copyright",
)


def _word(*alternatives: str) -> re.Pattern[str]:
    """Match any alternative as a whole token, so ``pd`` never matches inside ``updated``."""
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(map(re.escape, alternatives)) + r")(?![a-z0-9])")


_CC0_RE = _word("cc0", "creative commons zero")
_PD_RE = _word(*_ACCEPTED_TOKENS)
_QUALIFIER_RE = re.compile(
    r"(?<![a-z0-9])(?:not|non|unknown|formerly|previously|no longer|unclear|uncertain|disputed"
    r"|nc|noncommercial|non-commercial|cc[- ]?by"
    r"|contractual|legal restrictions?|us only|united states only)(?![a-z0-9])"
)
# rightsstatements.org's "No Copyright" family names its limit after the phrase ("No Copyright - Contractual
# Restrictions", "No Copyright - Other Known Legal Restrictions", "No Copyright - United States"): only the bare
# phrase grants anything, so any suffix after a separator quarantines it. Flickr's "No known copyright
# restrictions" has no separator and stays accepted.
_NOC_SUFFIX_RE = re.compile(r"(?<![a-z0-9])no copyright\s*[-\u2013\u2014:(/,;]\s*[a-z]")


def normalise_licence(raw: str | None) -> str | None:
    """Collapse a raw source licence label to a canonical token, or ``None``.

    Returns ``"CC0"`` or ``"PD"`` for anything we recognise as free-to-use, else
    ``None``. Kept deliberately conservative: unknown labels are *not* coerced to
    PD — they simply fail acceptance and get quarantined.
    """
    if not raw:
        return None
    text = " ".join(raw.strip().lower().split())
    if not text:
        return None
    # A negated or qualified label ("Not CC0", "formerly CC0, now CC BY-NC", "public domain
    # status unknown") names the free licence without granting it: never guess, quarantine.
    if _QUALIFIER_RE.search(text) or _NOC_SUFFIX_RE.search(text):
        return None
    if _CC0_RE.search(text):
        return "CC0"
    if _PD_RE.search(text):
        return "PD"
    return None


def is_accepted_licence(raw: str | None) -> bool:
    """True if ``raw`` normalises to an accepted free-to-use licence."""
    return normalise_licence(raw) is not None


def normalise_category(raw: str | None) -> str:
    """Canonical category token (lower-cased); empty/None falls back to identity.

    Normalised but not validated against the four suite categories, so downstream can extend them.
    """
    if not raw or not raw.strip():
        return DEFAULT_CATEGORY
    return raw.strip().lower()


_SLUG_RE = re.compile(r"[^A-Za-z0-9]+")


def check_years(*, birth_year: int | None, death_year: int | None, year: int | None = None) -> None:
    """Refuse years that can't be true: one after the current year, or a death before the birth.

    There is no lower bound: archives carry ancient and BCE (negative) dates. Facets and lightbox filters read
    these fields, so a bad value is refused where it enters rather than filtered wrong later.
    """
    now = datetime.now(UTC).year
    for name, value in (("birth_year", birth_year), ("death_year", death_year), ("year", year)):
        if value is not None and value > now:
            raise ValueError(f"{name} {value} is after the current year ({now})")
    if birth_year is not None and death_year is not None and death_year < birth_year:
        raise ValueError(f"death_year {death_year} is before birth_year {birth_year}")


def _refuse_identity_fields(subject: Subject | SourceRecord) -> None:
    """``wikidata_id``, years and occupation describe a person. Other categories must not carry them."""
    if subject.category == "identity":
        return
    set_fields = [
        name for name in ("wikidata_id", "birth_year", "death_year", "occupation") if getattr(subject, name) is not None
    ]
    if set_fields:
        raise ValueError(f"{', '.join(set_fields)} belong to an identity subject, not {subject.category!r}")


def slugify_name(name: str) -> str:
    """Canonical folder-safe subject name, e.g. ``"Red dress"`` -> ``"Red_dress"``."""
    cleaned = _SLUG_RE.sub("_", name.strip()).strip("_")
    return cleaned or "unknown"


class Subject(BaseModel):
    """A thing to harvest images of, within a :data:`category <SUBJECT_CATEGORIES>`.

    Decoupled from the downloaders: the same shape is produced by every curated
    ``seeds/<category>.yaml`` loader (and, for identity, the Phase 2 Wikidata
    harvester), so downloaders never care which source supplied the list. The
    identity-only fields (``wikidata_id`` / ``birth_year`` / ``death_year`` /
    ``occupation``) stay ``None`` for wardrobe / setting / concept subjects.
    """

    name: str
    category: str = DEFAULT_CATEGORY
    # Explicit archive search string; defaults to ``name`` when unset.
    search: str | None = None
    aliases: list[str] = Field(default_factory=list)

    # identity-only metadata
    wikidata_id: str | None = None
    birth_year: int | None = None
    death_year: int | None = None
    occupation: str | None = None

    @field_validator("name")
    @classmethod
    def _nonempty_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("a subject name must not be blank")
        return v

    @field_validator("category")
    @classmethod
    def _normalise_category(cls, v: str) -> str:
        return normalise_category(v)

    @model_validator(mode="after")
    def _plausible_years(self) -> Subject:
        check_years(birth_year=self.birth_year, death_year=self.death_year)
        _refuse_identity_fields(self)
        return self

    @property
    def folder(self) -> str:
        """Canonical folder / DB name for this subject (e.g. ``Red_dress``)."""
        return slugify_name(self.name)

    @property
    def query(self) -> str:
        """The primary string a downloader searches the archive with."""
        # A blank search falls back to the name, so a subject always has a query to search with.
        return (self.search or "").strip() or self.name

    @property
    def queries(self) -> list[str]:
        """Every search string for this subject: :attr:`query` first, then each alias.

        Blank and case-insensitively repeated strings are dropped, so a subject
        whose alias matches its name is not searched twice.
        """
        out: list[str] = []
        seen: set[str] = set()
        for q in (self.query, *self.aliases):
            q = (q or "").strip()
            if q and q.casefold() not in seen:
                seen.add(q.casefold())
                out.append(q)
        return out


#: C0 controls, space, DEL, backslash, and Unicode whitespace: never part of a fetchable URL.
#: Backslashes are treated as authority/path delimiters by WHATWG/browser parsers while ``urlsplit`` keeps them in
#: netloc, creating host-confusion parser differentials.
_URL_UNSAFE = re.compile(r"[\x00-\x20\x7f\s\\]")


def fetchable_url(url: str) -> str:
    """``url`` if ingest may fetch it: ``http``/``https`` with a host. Anything else (``file:``, ``data:``, ``ftp:``,
    a bare path) is refused when the record is built, before ingest could try it. Which hosts are public is checked
    where a server-side fetch connects, not here.

    A control character, whitespace, or backslash anywhere is refused too: ``urlsplit`` drops tabs and newlines,
    strips a leading control, and keeps ``\\`` in netloc, so the string it vetted could differ from a fetcher's."""
    if _URL_UNSAFE.search(url):
        raise ValueError(f"a URL must not hold control characters, whitespace, or backslashes: {url[:120]!r}")
    parts = urlsplit(url)
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise ValueError(f"not an http(s) URL with a host: {url[:120]!r}")
    return url


class Alternate(BaseModel):
    """Another place the same image's bytes can be fetched from (a mirror).

    Ingest falls back to an alternate when the primary ``remote_url`` reports the
    bytes deleted (``404``/``410``); a primary's ``403`` (owner-restricted) blocks
    every alternate. The photograph keeps the primary as its
    ``remote_url`` (full-res, the resume key) and records the mirror that served
    the bytes as ``fetched_from``, so provenance names the host.
    ``remote_url`` may carry a ``#bytes=START-END`` fragment (one member of a tar).
    """

    remote_url: str
    #: Rate-limit bucket for this host (``NetClient`` paces each source separately).
    rate_source: str
    #: Expected SHA-256 hex digest of the bytes this mirror serves, verified before decoding/landing.
    expected_sha256: str | None = None

    @field_validator("remote_url")
    @classmethod
    def _fetchable(cls, v: str) -> str:
        return fetchable_url(v)

    @field_validator("expected_sha256")
    @classmethod
    def _sha256_hex(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip().lower()
        if not s:
            return None
        if not re.fullmatch(r"[0-9a-f]{64}", s):
            raise ValueError(f"expected_sha256 must be a 64-character hex SHA-256 digest, got {v[:32]!r}")
        return s


class SourceRecord(BaseModel):
    """The common contract every downloader yields (DESIGN.md section 4).

    ``ingest`` turns each record into bytes on disk plus a DB row, idempotently.
    The full-resolution ``remote_url`` is always retained so a capped/downscaled
    image can be re-fetched at original size later without losing provenance.
    """

    # subject / category
    subject: str  # canonical folder name, e.g. "Red_dress" or "Albert_Einstein"
    category: str = DEFAULT_CATEGORY

    # identity-only metadata (None for non-person subjects)
    wikidata_id: str | None = None
    birth_year: int | None = None
    death_year: int | None = None
    occupation: str | None = None

    # the asset
    title: str | None = None
    photographer: str | None = None
    year: int | None = None
    remote_url: str

    # provenance / licence (never optional in spirit — this is the point)
    source: str
    source_url: str
    licence: str
    attribution: str | None = None

    # mirrors of the same bytes, tried in order when remote_url is deleted (or first, when preferred); never on a 403
    alternates: list[Alternate] = Field(default_factory=list)
    prefer_alternates: bool = False

    @field_validator("category")
    @classmethod
    def _normalise_category(cls, v: str) -> str:
        return normalise_category(v)

    @field_validator("remote_url")
    @classmethod
    def _fetchable(cls, v: str) -> str:
        return fetchable_url(v)

    @model_validator(mode="after")
    def _plausible_years(self) -> SourceRecord:
        check_years(birth_year=self.birth_year, death_year=self.death_year, year=self.year)
        _refuse_identity_fields(self)
        return self


class Photograph(BaseModel):
    """A ``photographs`` row — the persisted result of ingesting a record.

    Mirrors the SQLite schema in :mod:`argus_quarry.store`. ``sha256`` is the
    exact-dedup key (``UNIQUE`` in the DB); ``phash`` is informational only and
    never drives dedup here (that is argus-curator's job).
    """

    id: int | None = None
    subject_id: int
    subject: str
    category: str = DEFAULT_CATEGORY

    title: str | None = None
    photographer: str | None = None
    year: int | None = None

    source: str
    source_url: str
    licence: str
    attribution: str | None = None

    width: int | None = None
    height: int | None = None
    file_size: int | None = None
    filename: str | None = None
    sha256: str | None = None
    phash: str | None = None

    remote_url: str
    #: The mirror URL that served the bytes when the primary ``remote_url`` didn't (else ``None``).
    fetched_from: str | None = None
    status: str = "pending"
    downloaded_at: str | None = None
    #: When the photo was taken, as an ISO 8601 local datetime (with its UTC offset when known), read
    #: from the landed bytes. ``None`` when the file states no date. On a scan it is the scan's date.
    captured_at: str | None = None
    #: Where ``captured_at`` came from: ``"exif"`` (EXIF ``DateTimeOriginal`` from a file that names no scanner;
    #: the shot's date only where ``capture_medium`` is ``"digital"``), ``"exif-scan"`` (the same tag from a
    #: scanner, so the date of the scan, not the shot), or ``None`` with no date.
    captured_at_source: CapturedAtSource | None = None
    #: The device the file's EXIF names (``Make`` / ``Model``), each ``None`` when the file names none.
    camera_make: str | None = None
    camera_model: str | None = None
    #: What that device says about the capture: ``"scan"`` (a film or flatbed scanner), ``"digital"`` (a
    #: camera or phone), or ``None`` when no device is named, which means unknown, never digital. A
    #: digital camera photographing a print reads as ``"digital"``: this names the device, not the subject.
    capture_medium: CaptureMedium | None = None


# ── Backward-compatible aliases (the pre-0.2 portrait-only API) ─────────
# quarry began life person/portrait-only; keep the old names importable, along with
# ``subjects.load_people`` and the hidden ``people`` CLI command.
Person = Subject
PortraitRecord = SourceRecord
