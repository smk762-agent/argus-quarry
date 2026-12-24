# Changelog

All notable changes to argus-quarry are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Versions come from git tags (`hatch-vcs`). A `v*` tag publishes the PyPI package and `ghcr.io/smk762/argus-quarry`.

## [Unreleased]

### Changed

- **Variables are now `ARGUS_QUARRY_<NAME>`** (smk762/argus-cortex#409): `QUARRY_*` and `COMMONS_USER_AGENT` are still read, with a deprecation warning, so nothing has to change today. `DATASET_DIR` keeps its name. Every variable can now also come from the Argus suite file, and `.env.example` is generated from the declared list.
- **argus-cortex 0.23** is required.
- CI uses argus-ci v1.4.0 and its new suite rules; the SHA-256 of a landed file now comes from `argus_cortex.hashing.sha256_file`.
- **Python 3.12 is the floor, and 3.13 the version to run** (`requires-python = ">=3.12"`, was `>=3.11`). The image is built on `python:3.13-slim` (was 3.12), CI tests 3.12 and 3.13, and the release install check covers both. **Migration:** a virtualenv on 3.11 has to be made again (`rm -rf .venv && make dev`).

### Added

- Bombadil now explores the hosted demo's static replay (#129). CI runs `web/bombadil/spec.ts` for one minute on every PR and 45 minutes a night; a violation is reported without failing the job while the spec beds in.

### Fixed

- A URL with a backslash is refused: browsers read `\` as `/`, so the host quarry checked could differ from the one
  fetched.
- The static export check reads UTF-16 image metadata (EXIF `XP*` tags) too, so a private path or denylisted term there
  is found.
- A read-only mount no longer opens the provenance DB as immutable when its `-wal` cannot be checked (a `stat` error, or a path the safety check refuses). Only a missing or empty `-wal` counts as none, so committed rows are never silently left out.

## [0.6.0] - 2026-12-18

### Added

- `argus-quarry verify --recheck-mirror` asks each mirror-landed photo's primary again (one `HEAD`). A `403` means its owner has made it private or restricted it: 0.4.0 and 0.5.0 landed such photos from the mirror. It reports them and, with `--repair`, marks them `failed` so export and `/photos` stop serving them; their files stay in the pool, and a rerun lands one again if its owner makes it public.
- The hosted demo carries Open Graph and Twitter card tags on every page (its own title and URL, a shared 1200x630 `og.png`), so a link to it shows a preview card.
- The hosted demo deploys itself: `.github/workflows/pages.yml` publishes every `dev` commit that passes CI and checks the live site serves that build.
- **EXIF capture date for landed files** (#54). Ingest reads EXIF `DateTimeOriginal` (plus `OffsetTimeOriginal` when present) from the downloaded bytes before any downscale or re-encode. It records the value as `captured_at` (ISO 8601). The source is the closed set below: `exif-scan` when the file names a scanner (that date is the scan, not the shot), otherwise `exif`. Treat `exif` as the shot's date only where `capture_medium` is `digital`. An `exif` row with `capture_medium` NULL names no device and may still be a scan, so it is not a shot date. Blank, zeroed, pre-1826 or future dates are left `NULL`, and IFD0 `DateTime` (last modified) is never used. Existing pools gain the two nullable columns on their next read-write open. A pool served read-only before then reads them as `NULL`.

- **EXIF camera make and model for landed files** (#64). Ingest reads EXIF `Make` / `Model` from the downloaded bytes, before any downscale or re-encode, and records them as `camera_make` / `camera_model` with a derived `capture_medium`: `scan` for a film or flatbed scanner, `digital` for a camera or phone, `NULL` when the file names no device (unknown, never digital). It names the device, not the subject, so a digital camera photographing a print reads as `digital`. The fields are in the provenance DB, the `/photos` API and the export sidecar. The scanner rule now lives in `argus_quarry.exif`, shared with `scripts/film_digital_set.py`. Existing pools gain the three nullable columns on their next read-write open, and a pool served read-only before then reads them as `NULL`.

- **CLIP era and kind for PD12M** (#19). `argus-quarry archives era pd12m` scores every image's published CLIP ViT-L/14 embedding against committed, sha256-pinned prompt vectors encoded with the matching text tower. It needs no text model at index or query time. The run is chunked and resumable, and `--limit-rows` scores a sample. New filters `clip_eras`, `clip_kinds`, `clip_era_min_conf` and `clip_kind_min_conf` (HTTP `clip_era=`, `clip_kind=`, …; CLI `--clip-era`, `--clip-kind`), new item fields `clip_era`, `clip_era_conf`, `clip_kind` and `clip_kind_conf`, `clip_eras` / `clip_kinds` / `date_sources` in facets, and `era` in status. "Photo, digital era" is `clip_kind=photo&clip_era=2000-now`. Calibration against the caption-dated items and collection references is in `docs/era-calibration.md`, and `scripts/calibrate_era.py` reproduces it.

- **Megalith upload year from Flickr photo ids** (#53). Every Megalith item gets an approximate `upload_year`, read at index time from a committed table of Flickr id/upload-time breakpoints. It is the year the photo was uploaded, never when it was taken. New filters `upload_year_min` / `upload_year_max` (HTTP and CLI `--upload-year-min` / `--upload-year-max`), `upload_year` on items, and `upload_dated`, `upload_year_range` and `date_sources.upload_year: "flickr-upload"` in facets. Measured against 351 held-out photos' posted dates: 87.8% exact year and 94.3% within one year (`docs/flickr-upload-calibration.md`). `scripts/calibrate_flickr_upload.py` rebuilds the table. It reads public photo pages without a key, or uses `flickr.photos.getInfo` when `QUARRY_FLICKR_API_KEY` is set.
- `NetClient.get_text`, for pages that need the same pacing and retries as `get_json`.
- **Museum catalogue dates for PD12M, the Met first** (#52). `argus-quarry archives museum pd12m` harvests the Met's open API and matches objects to PD12M items exactly, because PD12M names each image copy `uuid5(URL, museum image URL)`. Matched items carry `museum`, `museum_object_id`, `museum_object_url`, `museum_date` and `museum_year_begin` / `museum_year_end`. New filters `museum_year_min` / `museum_year_max` (HTTP and CLI) match an object only when its whole catalogue range lies inside them. Facets gain `museum_matched`, `museum_dated` and `museum_year_range`, plus `date_sources.museum_year: "museum-catalogue"`, and archive status gains `museum`. Measured on 3,000 random Met objects: 58.7% of public-domain objects with images match, essentially all of PD12M's Met items are reachable, and 60 of 60 matches compared as the same picture (`docs/museum-dates.md`, `scripts/measure_museum_match.py`). The harvest is resumable and runs at 1 request/second. It waits out the Met's firewall blocks and never records a refusal as a deleted object.

- **A hand-labelled film/digital set at the clip_era boundary** (#55). `scripts/film_digital_set.py` draws 298 colour PD12M photos that CLIP reads as 1980-1999 or 2000-now, stratified by confidence band, with iNaturalist left out (`docs/film-digital/sample.json`). It builds a blind labelling page, reads each file's EXIF device as an objective reference, and reports precision reweighted to the archive (`docs/film-digital/README.md`). Against EXIF, `clip_kind=photo&clip_era=2000-now` was 55 of 55 digital at conf ≥ 0.7 (at least 92% if every file without EXIF were film), so no new prompts are needed. `clip_era=1980-1999` is mostly digital, and `docs/era-calibration.md` now says it is not a film filter. Hand labels made by eye at 1280 px proved unreliable (two raters, kappa 0.15), and both sets are kept for the record.
- **Property tests** (#129). Hypothesis now checks the licence gate, the fetchable-URL check, the byte-range helpers, the upload-year table and its SQL ladder, and the path-component checks for every generated input, and a model-based test runs random sequences of ingests, re-ingests, cap raises and restarts against the provenance DB with a fake network client. CI runs a fixed set of examples; `HYPOTHESIS_PROFILE=deep` runs thousands locally. `hypothesis` joins the `dev` extra.

### Changed

- **A write needs `ARGUS_QUARRY_API_TOKEN` on loopback too.** `serve` no longer leaves `POST /archives/{name}/fetch` open because `--host` is `127.0.0.1`. With the token unset the route is `503` on every host. `--open-without-token` is the explicit exception, and only for a loopback `--host`; a request that sends an `Origin` header is still `403`, so a page cannot POST to localhost. **Upgrading:** a laptop `serve` that fetched without a token now needs the token, or that flag.
- CI checks that `main` follows `dev`: a pull request into `main` must be this repo's release PR from `dev`, and a push to `main` must already be on `dev` or a release merge of `dev`'s tree (`.github/workflows/branch-rules.yml`).
- **argus-cortex 0.22** (`>=0.22.0,<0.23`; was 0.20).
- **argus-cortex 0.20** (was 0.16). `/health` and the export sidecar's `provenance` block are unchanged: cortex added no field to `ServiceHealth` or `Provenance` between 0.16.1 and 0.20.0. Quarry reads no suite file and holds no GPU lock or broker token, so cortex 0.20's upgrade steps for those don't apply to it.
- **Write routes need the suite's service token, and `serve` binds loopback** (argus-cortex's `server.api_token`, cortex ADR-0012). Every route that is not a read, today only `POST /archives/{name}/fetch`, needs `Authorization: Bearer $ARGUS_QUARRY_API_TOKEN`, checked app-wide before the route runs: `401` without it. With the token unset a write is `503` naming the variable on every host, loopback included; the one exception is `--open-without-token` on a loopback `--host` (see "A write needs `ARGUS_QUARRY_API_TOKEN` on loopback too" above). The token is read through argus-cortex's settings, so one suite-file line configures quarry and its callers, and rotating it needs no restart. `/health` gains `api_token_required`. `serve --host` now defaults to `127.0.0.1` (was `0.0.0.0`); the Docker image passes `--host 0.0.0.0` itself. **Upgrading:** a server armed with `QUARRY_ALLOW_FETCH=1` and reached over the network (any Docker deployment included) answers `503` to fetches until `ARGUS_QUARRY_API_TOKEN` is set, and its callers (argus-studio) must send it. A bare `serve` that others reached on `0.0.0.0` now needs `--host 0.0.0.0`. The CLI's `archives fetch` is local and unchanged.
- `uv.lock` is committed and CI's `lock` job runs `uv lock --check`, so the pinned set can't drift from `pyproject.toml`. Nothing installs from it yet: CI and the image still take the `pyproject.toml` ranges.
- CI calls argus-ci at its `v1.0.0` release, pinned by commit SHA, instead of the moving `@v1` tag; Dependabot proposes each later argus-ci release as a PR.
- Dependabot opens a monthly PR into `dev` bumping every SHA-pinned action and reusable workflow in `.github/workflows` (`.github/dependabot.yml`), the suite's own `smk762/argus-ci` refs included (see the entry above): no ref tracks a moving tag.
- **argus-cortex 0.16** (was 0.14; smk762/argus-cortex#212). `GET /health` is now served by cortex's `install_health`, so its body is the suite's `ServiceHealth`. `status`, `service`, `version`, `quarry_home` and `fetch_allowed` keep their names and meaning, and the route still answers `200` whenever the process is up, without touching the pool. New fields: `service_version`, `started_at`, `wire`, `capabilities`, `checks` (empty: no dependency checks), `read_only` (true unless `QUARRY_ALLOW_FETCH=1`), `build` and `peer` (from `ARGUS_BUILD` and `ARGUS_PEER`). The response carries `Cache-Control: no-store`, and the route is no longer listed in `/openapi.json`. The `server` extra now installs `argus-cortex[server]`. The README shows the `argus.peer: quarry` compose labels.
- Export sidecars: the `provenance` block gains cortex 0.16's `lookalike` (`null`) and derived `demo_ready` (`false`). Nothing else in the sidecar changes.
- The archive index schema is now 7 (the `clip_*` columns, then `upload_year`, then `museum_*`). Older indexes report `stale` until `archives index` rebuilds them.
- `NetClient.get_json` no longer retries a permanent error: `403`/`404`/`410` raise `RemoteGone` and any other non-transient status raises `httpx.HTTPStatusError` on the first response, instead of `RuntimeError` after every retry and backoff.
- The archive thumb fetch no longer reads the `HTTP(S)_PROXY` environment: it now always connects to the address it has checked.
- `scripts/record_tape.py` stamps a recording's `started_at` / `finished_at` with argus-cortex's `utc_now_iso` instead of its own copy (#85). The tape keeps its `Z` suffix, so recordings and the demo site read the same as before.

### Fixed

- `NetClient.download`, `read_range` and `resolve_redirect` raise a permanent HTTP error on the first response, as `get_json` already did, instead of retrying it and spending the source's shared rate limit.
- Hosted demo `check-static`: the site origin is the pinned `SITE_URL` in `siteMetadata.ts`, not the home page's canonical. A build whose pages, including home, name some other origin fails, and so does an `og:image` or `twitter:image` on that origin.
- Legacy pool relocation and `verify` join a photograph's category, subject and filename with `safe_join`, so a stored `..` cannot move or open a file outside the images directory. Era scores and the semantic pointer do the same for an archive name.
- A mirror rebuild whose new revision has not scanned every shard keeps the published index. An empty or partial rescan no longer replaces it.
- Tar member names in ustar and GNU long-name fields decode with `surrogateescape`, so one non-UTF-8 name does not stop the shard scan.
- A crash after a file is renamed into the pool and before its row is marked complete no longer lands a second copy under the full hash. The short-name file is reused when it already holds those bytes.
- The static-export check reports a malformed canonical URL as a problem and continues, so the rest of the findings are still printed.
- The upload-year SQL ladder gives the same year as the Python lookup for every photo id. Where a year turned between two neighbouring ids, the ladder could date the id before the boundary one year earlier than `upload_year` did. Each year's first id is now found with the lookup itself. The ladder built from the committed table is unchanged.
- `byte_range_url` refuses a span of no bytes or a negative offset with `ValueError`. It used to write a fragment that did not read back as a range, so the URL meant the whole file. The mirror lookup skips an index row with no span, like a URL the mirror lacks; the index builder never writes one.
- A subject or record whose `death_year` comes before its `birth_year`, or with any year after the current one, is refused where it enters (a seed file, a downloader), so a wrong value never reaches facets or lightbox filters. Ancient and BCE (negative) years are still accepted. Commons no longer reads a number after the current year in a file name (`IMG_2099.jpg`) as the photo's year: it takes the next plausible year in the value, or none.
- A subject whose `search` is blank or only whitespace searches by its name, instead of having no query at all.
- The hosted demo's build check holds every page's CSP to the hash-based policy `scripts/csp.mjs` gives it: one real `<meta>` in `<head>` (CSP text in a comment, a script or the body doesn't count), every directive as `policy()` sets it, and a `script-src` hashing exactly the inline scripts the page ships. Before, any `http-equiv="Content-Security-Policy"` text passed, including a permissive policy.
- DESIGN §5 and §7 say what the budget counts: only `complete` rows. A `duplicate` row keeps no `file_size`, and an `oversize` row's is the bytes seen before the cut.
- A retried row stores the licence and credit line this run's licence gate vetted, not the ones it was first inserted with; one the gate now refuses is quarantined with the raw string it was refused for.
- The semantic index records which item sat at 64 sample rows when it was built, and search refuses (rebuild with `--embeddings-only`) when the metadata index no longer puts those items there: a renamed or swapped shard keeps the row count but would map hits to other items.
- The Megalith mirror's `consolidate` no longer replaces a working index with an empty one when its offsets were scanned at another revision: it refuses, and the current index keeps serving until a build rescans. A PAX key or value that isn't UTF-8 fails the shard instead of being rewritten with U+FFFD.
- `export` never publishes a row whose stored licence isn't an accepted one. The likeness mark fails closed: every category but `wardrobe`, `setting` and `concept` (compared case- and space-insensitively) carries `likeness_consent: false`, in the sidecar and `/photos`.
- A record URL holding a control character or whitespace is refused: `urlsplit` drops those before it parses, so the string it vetted would not be the one fetched.
- Demo check (`check-static.mjs`): images are parsed end to end (PNG, WebP, JPEG, ICO) and every metadata chunk (EXIF, XMP, PNG text, ICC, JPEG comments) is scanned for paths, addresses and emails; an image that doesn't parse to its last byte, and any other binary format, is scanned whole. SVG and XML documents are checked for loads from another origin, and every page's canonical must be on the home page's origin.
- CI: the `build` job fetches the full history, so `hatch-vcs` versions the `dist` artifact correctly, and a newer push cancels an older run only on a PR, never on `dev` or `main`. Release: only the two PyPI publish jobs hold `id-token: write`.
- A mirror that fails in transit (a timeout, a reset, a 5xx) no longer fails the photo: the next mirror, or the primary, is tried. A transient failure at the primary still lands nothing from a mirror, since its answer could have been the owner's 403.
- `captured_at_source` and `capture_medium` are closed sets (`exif` / `exif-scan`, `scan` / `digital`): `mark_complete` refuses any other value and the `Photograph` model rejects one, so a typo is never stored where a consumer would misread it.
- The `/photos` API carries the export sidecar's `likeness_consent: false` (and its note) on every person photo, so reading the API instead of the sidecar can't skip the mark. README: a person photo with no sidecar or no `likeness_consent: true` is refused.
- The film/digital set (`scripts/film_digital_set.py`) leaves out rows with no era confidence instead of counting them as `ge0.7`, keeps rows with no collection (`NOT IN` dropped them), and closes its DuckDB connection.
- Demo check (`check-static.mjs`): an inline script loading from a template literal whose fixed head names another origin (`` fetch(`https://x/${id}`) ``) is refused; so are a form `action` / `formaction` and an `og:` / `twitter:` preview URL on another origin than the site's own. A tape record id that isn't a plain name is a problem of its own instead of a path. The check says in its log when `OPSEC_DENYLIST` is empty, and refuses to run without it where `OPSEC_DENYLIST_REQUIRED=1` (CI on this repo's own branches and the demo deploy set it), so the gate fails closed in the script, not only in a workflow step.
- A release re-run checks every `dist/` file against the sha256 PyPI serves before it uploads it to the GitHub Release, and fails on a difference instead of publishing assets PyPI does not hold.
- DESIGN §9: the `immutable=1` read-only fallback is safe only while no `fetch` writes the pool; it sees none of a live writer's commits.
- Ingest refuses an image whose header declares more pixels than the decode ceiling (Pillow's decompression-bomb point, now checked by quarry before any decode), and decodes an over-cap JPEG at reduced scale instead of in full before shrinking it.
- Ingest never overwrites a pool file it didn't write: when the full-hash name is taken by other bytes, the record fails (`holds other bytes`); an orphan of the same bytes is reused as before.
- A `SourceRecord` or mirror `Alternate` refuses a `remote_url` that isn't `http(s)` with a host (`file:`, `data:`, `ftp:`, a bare path) when it is built.
- `FetchSummary.record` refuses an unknown outcome status instead of crashing on it or overwriting `budget_reached`.
- Megalith mirror: the dataset revision must be a full commit SHA and a shard a shard number before either goes into a URL, and a malformed PAX record (a length that overruns, misaligns or lacks its newline) fails the shard instead of yielding a truncated `path` or `size`.
- Hosted demo `check-static`: an image, font, media or archive file skips the path-and-address scan only if its bytes start with that format's signature (a NUL byte no longer exempts text), PDFs are always scanned, and the private denylist is checked in every file. The opsec gate numbers lines from one index instead of re-splitting the text per hit.
- Demo deploy: staging deploys from CI and from a manual run share one concurrency group and are never cancelled mid-upload; a CI run for a commit that is no longer `dev`'s tip skips its deploy; a `v*` tag deploys to production only if its commit is on `dev` and passed CI.
- Release workflow: a re-run sets the GitHub Release's prerelease flag from the tag, as the first run does.
- Docs: `POST /archives/{name}/fetch` needs `Authorization: Bearer $ARGUS_QUARRY_API_TOKEN` on every host, including loopback; with it unset a write is `503`. `--open-without-token` is the loopback-only exception (README, DESIGN §9). `oversize` is in DESIGN §5's status list; DESIGN §8 shows the consumers' read-only `QUARRY_HOME` mount; `exif` means no scanner named, and a date is the shot's only where `capture_medium` is `digital`.
- A Megalith item whose photo page URL names no Flickr owner gets no photographer and an attribution that names only the dataset, instead of an empty photographer and `Flickr user  via Megalith-10m`.
- `scripts/film_digital_set.py`: the drawn candidates come back grouped by stratum in their seeded order, so walking them to replace rejects picks the same images on every run with the same seed.
- `ProvenanceStore.counts_by` runs one literal query per groupable column (`source`, `licence`, `status`, `category`); no column name is spliced into SQL.
- Demo opsec gate: finds a home path behind a host (`rsync box:/home/alice`, `scp gpu:/root/keys`, `file:/Users/bob`), and a link-local or unique-local IPv6 address glued to a word (`ip_fe80::1`, `nodefd00::2`) or ending in a colon (`fd00::`).
- Hosted demo `check-static`: scans an `<iframe srcdoc>` for loads from another origin, and reports a tape record whose `image` has no string `src` instead of crashing.
- **A Flickr photo its owner made private or restricted (HTTP 403) never lands from the Megalith mirror.** Only a deleted photo (404 / 410) falls back to the mirror. `prefer_mirror` still fetches the bytes from the mirror, but first sends Flickr one `HEAD` per photo: a 403 there, or no answer, lands nothing. Such rows are `failed`, so a rerun lands a photo its owner has made public again. 0.4.0 and 0.5.0 did land a 403 photo from the mirror, and those rows are not re-checked: a row they landed with `fetched_from` set may be one.
- CI's web build and the demo deploy fail when the `OPSEC_DENYLIST` secret is empty, so the opsec scan can't pass without its private denylist. Fork and Dependabot PRs, which GitHub gives no repo secrets, build without it; they never deploy, and the deploy re-checks with it.
- Pools that landed scans before `exif-scan` existed are relabelled on their next read-write open: an `exif` row whose `capture_medium` is `scan` becomes `exif-scan`. Rows with no recorded device (landed before camera make and model were read, or a file that names none) keep `exif` and cannot be told apart, so `exif` means "no scanner named", not "a camera's date": for a date you can treat as the shot's, read `exif` where `capture_medium` is `digital`.
- The ingest licence gate decides on the normalised licence it stores, so the licence a landed row records is exactly the one that was vetted.
- Opening a pool binds the index name it reads from the DB file into `pragma_index_info(?)`, instead of quoting it into SQL.
- Hosted demo `check-static`: a file with an image, font or archive extension is skipped by the path-and-address scan only if its bytes look binary, and an inline `<script>` is scanned unless it has a real `src` attribute (`data-src=`, or "src=" inside another value, no longer hides its body).
- Demo opsec gate: finds a private IPv4 address after a dot that ends a name (`gpu.192.168.1.5`, `box.10.0.0.7`).
- `QUARRY_MAX_MEGAPIXELS` refuses NaN, infinity and negative values (NaN silently turned the resolution cap off). `0` still means no cap, now documented.
- Hosted demo `check-static`: checks `.HTML` and `.htm` pages like `.html`, scans every published file except binary formats for paths and addresses (not only a list of text extensions), refuses a `<meta http-equiv="refresh">` to another origin, and reports a malformed tape record as a problem instead of crashing on it.
- Demo opsec gate: finds a private IPv4 address glued to a word (`host192.168.1.5`, `ip_10.0.0.7`), and its email pattern runs in linear time on long runs without an `@` (it was quadratic).
- CI's token is read-only (`permissions: contents: read`) for every job. A manual "Deploy demo" dispatch deploys only `dev` or a release tag, never a feature branch.
- A scanner's EXIF `DateTimeOriginal` is recorded with `captured_at_source: "exif-scan"` instead of `"exif"`, in the provenance DB, the `/photos` API and the export sidecar. On a scan it dates the scan, not the shot. For a date you can treat as the shot's, read `exif` where `capture_medium` is `digital` (an `exif` row with no device may still be a scan). Rows landed before this are relabelled on the pool's next read-write open when their `capture_medium` is `scan` (see below).
- `scripts/record_tape.py`: 16-bit and float greyscale sources (`I;16`, `I`, `F`) are scaled to 8-bit for the demo thumbnail instead of clipped, which turned them almost all white.
- Hosted demo `check-static`: also finds remote strings in CSS `image-set()`, `-webkit-image-set()`, `cross-fade()` and `src()`, and inline-script loads through `.href =` (not `location.href`) and `new Audio()`.
- Release: re-running a tag's workflow skips wheel and sdist files already on PyPI and TestPyPI, so `github-release` still runs. A prerelease tag no longer moves the `ghcr.io` `latest` image.
- Dependabot waits 7 days after a release before proposing it.
- `.env.example` tells curator and lens to mount only `QUARRY_HOME/images` read-only, never the whole side-car with its DB, cache and logs.
- `scripts/film_digital_set.py` drops `band_of`, which nothing called and which raised `StopIteration` on NaN.
- Hosted demo SEO (#78). The home page, `/records/` and every record page name their own absolute URL as `<link rel="canonical">`. `/records/` is one static file, so its canonical also covers every `?subject=` / `?status=` / `?category=` filter view. Record pages are `noindex, follow`. The export gains `sitemap.xml` (home and `/records/` only) and a `robots.txt` that points at it. `check-static` fails a page whose canonical is missing, duplicated or not its own URL, and no longer reads a naming `<link>` (canonical, alternate, ...) as a load from another origin.
- A negative `QUARRY_MAX_GB` is refused, as a negative `QUARRY_MAX_FILE_MB` already was. The config and `.env.example` comments no longer say an unset `QUARRY_MAX_GB` means unlimited: unset keeps the 40 GB default the README documents.
- A prompt set with no labels, or whose matrix or bias doesn't have one row (one value) per label, raises `EraUnavailable` when it is built. A mismatched bias used to broadcast silently and shift every score.
- `scripts/calibrate_era.py`: rates over an empty set are `null` instead of `NaN`, so the report stays strict JSON.
- `scripts/film_digital_set.py sample`: a thumbnail appears only once it is fully written, and a cached thumb that fails to read is dropped and rebuilt on the next run, not rejected forever. An index id that isn't a plain file name is skipped. `short` lists every (era, band) stratum below quota, including one that drew no candidates.
- `scripts/record_tape.py`: demo thumbnails put transparent pixels on white instead of the black often stored under them.
- Hosted demo `check-static`: decodes character references, tab/newline in URLs, leading control characters and CSS escapes before it decides a URL is page-relative. It also scans inline `<script>` bodies for loads from another origin (`fetch`, `import`, `Image().src`, XHR, `sendBeacon`, `setAttribute`, `document.write`).
- `scripts/film_digital_set.py` escapes the index path it ATTACHes (a quote in it broke the statement) and binds the excluded collections as parameters.
- The hosted demo's post-build check scans every published text file (stylesheets, JS chunks, RSC payloads, `_headers`), not only pages and the tape, for paths, private addresses and emails, and refuses a stylesheet's remote `url()` or `@import`. A denylist hit reports its real line even when earlier text changes length on lowercasing.
- CI, release and pages workflows pin every third-party action to a commit SHA.
- The two non-security SHA-1 uses (a download's temp-file name, the demo tape's record ids) are marked `usedforsecurity=False`; their output is unchanged.
- `scripts/record_tape.py record --fresh` loads the subjects file and checks the config before it deletes the old pool, so a bad `--subjects` no longer costs the earlier recording.
- The demo's opsec gate refuses Windows and WSL home-directory paths (`C:\Users\alice`, `c:/users/alice`, `\\wsl$\Ubuntu\home\alice`), not just POSIX ones.
- `scripts/film_digital_set.py` passes the `--scores` path to DuckDB as a bound parameter, so a path with a quote in it no longer breaks the query.
- Ingest reads an EXIF `DateTimeOriginal` later than a day past now as no capture date, instead of accepting anything up to the end of next year.
- A prompt set whose label has no `kind:era` separator raises `EraUnavailable`, not `IndexError`.
- `scripts/calibrate_era.py`: an era with samples and zero recall counts as 0 in balanced accuracy instead of being dropped as if it had no samples.
- Hosted demo opsec gate: refuses 100.64.0.0/10 (CGNAT / Tailscale) addresses and every fe80::/10 link-local IPv6 prefix, and skips an empty denylist term instead of looping forever.
- Hosted demo `check-static`: refuses any symlink in the export, and finds remote loads in later `srcset` candidates, single-quoted or unquoted attributes, `poster`, `data` and CSS `url()`.
- A semantic-index build that fails after flipping the pointer (an fsync of the pointer or its directory raising) no longer deletes the build the pointer now names, and a build that fails before the flip removes its temporary pointer file.
- Export: a re-export that meets a same-stem clash before the file an earlier export published no longer skips both; the earlier owner is re-published with its own sidecar.
- `build_scores(limit_rows=0)` is a no-op (nothing scored, written or replaced) instead of scoring the whole archive, and a negative `limit_rows` is refused.
- `scripts/calibrate_flickr_upload.py` names every fetch path that dated the sample in the table's `source` (and counts them in `source_counts`), instead of labelling any mixed or empty run as page-sourced.
- `scripts/film_digital_set.py report`: two `--compare` files with the same basename are keyed by path, so neither overwrites the other's agreement.
- Film/digital sampling deletes the downloaded original of a rejected or unreadable candidate, so the next run fetches a replacement. Thumbnails apply EXIF orientation. Inter-rater agreement is scored against the real reference labels.
- Era scoring resumes only when the prompt set and the embedding files match, so a regenerated matrix cannot publish stale part scores. An empty embedding matrix publishes an empty scores file.
- Museum compile keeps every field of the lowest-id object together, so a null date is not filled from a later object that shares the image. The output path is escaped before it is placed in SQL.
- Flickr upload-year breakpoints keep one time per photo id and pin a backdated first sample to the neighbouring bin, so one early posted date cannot bend the low end of the curve.
- `open_readable` refuses a writable pool after `mode=ro` fails, instead of falling back to `immutable=1` and skipping the WAL. `iter_photographs` applies `offset` when no limit is given.
- A semantic index fsyncs the new build and the pointer before older builds are deleted.
- A semantic index build that fails after its pointer flip (an fsync error) keeps the build the pointer names instead of deleting it, and a failed pointer write no longer leaves its temp file behind.
- `archives museum --rate` overrides a Met rate already set in config.
- EXIF text keeps non-ASCII bytes (UTF-8, otherwise Latin-1) and drops NUL padding mixed with spaces.
- Era calibration leaves a zero embedding at zero. Flickr upload calibration names its source from this run's sample only.
- `export`: a re-export that fails part-way no longer deletes the provenance sidecar of a file an earlier run published. The file is staged under a temporary name and swapped in atomically, so the earlier file and its sidecar are left as they were. A second file with the same stem in one subject (`a.jpg` next to `a.tif`) is skipped instead of overwriting the first file's `<stem>.json` licence record.
- Downloads and range reads now ask for `Accept-Encoding: identity`. If a server compresses a byte range anyway, the response is refused. An encoded full download is never resumed. Before this, decompressed byte counts were used as `Range` offsets, so the result could be spliced or miscounted.
- The archive thumb fetch checks the address again when it connects, and connects to that same IP. A DNS-rebinding host can no longer pass the public-address check and then resolve to `127.0.0.1` or `169.254.169.254`.
- Legacy-pool migration: the `UNIQUE(name, category)` rebuild of `subjects` now runs in a single transaction. A failure part-way can no longer leave the pool with no `subjects` table and every photograph's subject orphaned. A pool that an older version left half-swapped is repaired on the next open.
- `fetch_public_domain_metadata.py` keeps `SOURCE.json`'s permissions when it rewrites the file atomically. Before this, every rewrite left the file owner-only (`0600`). The directory is now fsynced after the rename.
- Semantic index training samples no longer use overlapping blocks. An explicit `train_rows` larger than the matrix is clamped to it. Before this, it re-read the whole matrix once per block.
- A semantic pointer whose `dir` contains a NUL byte now reads as "not indexed" instead of raising `ValueError`.
- The licence-gate guard test now also catches module-qualified calls, such as `models.is_accepted_licence(...)`.

## [0.5.0] - 2026-11-19

### Added

- `export` writes a `<stem>.json` sidecar beside each published file (licence, source and landing URLs, attribution, photographer, year, SHA256), so the published tree carries its provenance and argus-curator's `--carry-sidecars` carries it on. It names its `producer` (`argus-quarry`) and `schema`, holds a `provenance` block in argus-cortex's shared `Provenance` shape, and marks every `identity` photo `"likeness_consent": false`, so no quarry photo becomes a face source (#22). The sidecar is written first: a photo whose provenance can't be written is not published. argus-cortex is now a dependency.
- CLAUDE.md has a "Must never happen" table naming the check behind each rule (#41), with new tests for the gaps: a concurrent fetch gets 409, archives write nothing outside `$QUARRY_HOME`, `phash` never dedups, every request is rate-limited and sends the User-Agent, downloaders never apply licence policy, Megalith's label never reads as CC0, and CORS sends no credentials with `*`.
- **Hosted demo** at [quarry.dragonhound.dev](https://quarry.dragonhound.dev): a static replay of one real Commons run (four subjects, 100 candidates: 89 landed, 11 quarantined) with each candidate's licence, verdict, reason and provenance, filterable by verdict, category and subject. `scripts/record_tape.py` records it, `web/` shows it, and `make pages` builds `web/out/`. Only landed PD/CC0 files are shown as images. Quarry itself stays CLI-only (DESIGN.md §9).

### Fixed

- README: the example host paths are placeholders now (`<ARCHIVE_ROOT>`)
- Ingest refuses a record whose category, subject or source isn't a single path component (a `/`, `\`, `..` or NUL), before it downloads or writes a DB row. Those name the landing folder, pool filename and cache file, so `subject="../../x"` could land a file outside `images/`. Slice specs and seed subjects were already slugified; this guards every other `SourceRecord`. A rerun that reuses an existing row checks the record's own subject too, since it names the pool filename.

- Licence labels match whole tokens only (#40), and a negated or qualified label ("Not CC0", "formerly CC0, now CC BY-NC", "public domain status unknown") is quarantined rather than accepted. Before, `pd` matched inside words, so "CC BY-SA, updated 2020" was accepted as PD.
- Resumed downloads can no longer splice two different files together. A partial resumes only with its recorded ETag / Last-Modified sent as `If-Range`, and only when the `206` starts at the partial's length. A `.part` that was complete when the process died is finished on the server's `416` instead of failing forever. A gone or over-cap download leaves no partial in the cache.
- `verify --repair` marks SHA256-mismatched rows failed (it only counted them), and `verify` exits 1 when it finds a problem it didn't repair.
- `export` skips a row whose category, subject or filename would resolve outside `images/` or the destination. A re-export over an earlier symlink tree republishes its files rather than skipping every link into the pool. `/thumb` refuses such a row with a 404 instead of reading the file it names.
- `export` refuses a destination that overlaps `$QUARRY_HOME` (inside it, around it, or the same dir); the raw pool and the published tree stay apart.
- `fetch_public_domain_metadata.py` refuses photo and tar files in every part, whatever the part's own patterns say, so it can only ever archive metadata.
- A legacy pool whose flat-layout file relocation failed part-way finishes it on the next read-write open (`PRAGMA user_version` marks it pending); before, the remaining files were stranded.
- Seed entries with `category: null` inherit the file's category instead of failing validation.
- Server: the archive thumb fetch follows redirects by hand and refuses any hop to a non-http(s) URL or a private, loopback, link-local or reserved address (SSRF). A fetch worker that fails before ingesting releases the fetch lock and ends its stream (before, every later fetch returned 409). `/thumb` touches the pool only in a worker thread, and answers an undecodable file with a 422 that doesn't include its path.
- Megalith mirror index: PAX / GNU long-name headers over 1 MiB and negative sizes are refused (GNU base-256 negatives decode as negative). Member keys a TSV row can't hold are skipped instead of breaking the whole lookup build. `consolidate` never stamps offsets scanned at another (or an unrecorded) revision with the current one, and `build` rescans them.
- Semantic index: concurrent builds of one archive serialise their publish and cleanup, so a build no longer deletes the directory the pointer now names. A pointer's `dir` must be one directory directly under the index root. `search` no longer writes into the caller's `allowed` mask, and an empty row range reads as an empty matrix.
- `get_archive` reports a `KeyError` raised inside an archive's constructor as itself, not as "unknown archive".
- `scripts/fetch_public_domain_metadata.py` writes `SOURCE.json` atomically under a lock, and refuses a `--root` on the root filesystem (an unmounted NAS) unless given `--allow-root-fs`.
- `scripts/record_tape.py`: the budget stops the whole recording, and the rerun survives it. Search skips are filed under their own subject. Thumbnails honour EXIF orientation. `build` refuses an `--out` that is or holds the cache, cwd, home or repo. `scripts/demo_tape.py` refuses image files with no record.
- Demo site: `Ext` links only `http(s)` URLs and renders anything else as text.

### Changed

- `max_file_bytes` is enforced (#46). It was reserved and capped nothing. Every download now aborts past it. Its default rises from 15 MiB to 100 MiB, so it rejects only runaway files and ordinary large originals are still downscaled by the megapixel cap. Set it with `QUARRY_MAX_FILE_MB` (`0` = unlimited); a negative value is refused. An over-cap row gets the new `oversize` status with the bytes seen, counts in the fetch summary, and is skipped on reruns until the cap is raised past that size.
- Release PRs into `main` now fail CI unless `CHANGELOG.md` has a dated, non-empty section newer than the latest tag, with `[Unreleased]` emptied and the compare link added (`scripts/check_changelog.py --release-pr`). A `v*` tag also checks for its section before anything publishes, so a missing section can no longer ship PyPI and the image without a GitHub Release, as v0.4.0 did.

## [0.4.0] - 2026-11-14

### Added

- **Megalith mirror fallback** ([#16](https://github.com/smk762/argus-quarry/issues/16)). A Megalith photo that Flickr reports gone (404 / 410 / 403) now lands from the [Drawthings mirror](https://huggingface.co/datasets/drawthingsai/megalith-10m) with a single byte-range read of its tar shard. *Superseded after 0.5.0: a 403 (made private or restricted by its owner) no longer falls back to the mirror; see [Unreleased] → Fixed.*
  - `argus-quarry archives mirror-index` builds the member-offset index (`--shards`, `--workers`, `--rps`). It reads about one 8 KB range per image, saves each shard's offsets when that shard is done (so it resumes), and pins them to the archived dataset revision. `archives status` shows progress.
  - Provenance names the host: a mirrored photograph records the pinned shard URL plus `#bytes=START-END` in a new nullable `photographs.fetched_from` column (added in place on existing pools). Its `remote_url` stays the full-resolution Flickr image and its `source_url` the Flickr page.
  - A slice's `prefer_mirror: true` fetches from the mirror first and from Flickr only for photos the mirror lacks.
  - The fallback is source-independent: `SourceRecord.alternates` and `prefer_alternates`, decided in ingest. The fetch route's `item` frames carry `fetched_from`.
- Semantic search over PD12M's CLIP ViT-L/14 embeddings ([#15](https://github.com/smk762/argus-quarry/issues/15)). `GET /archives/pd12m/search` (and `archives search`) takes `semantic=<text>` to rank by meaning or `similar_to=<id>` for "more like this" (and near-duplicates), combined with the existing filters. Each item gets a `score`, and slices keep the ranking. `archives index pd12m --embeddings` (or `--embeddings-only`) builds the vector index: memory-bounded, 1.3 GB of FAISS IVF-PQ plus a 19 GB float16 copy under `$QUARRY_HOME/cache/archives/`. New extras: `[embeddings]` (faiss, numpy) for the build and `similar_to`, `[search]` (adds transformers and torch) for text queries. `GET /archives` reports each archive's `semantic` status. The published image adds `[embeddings]`. Text queries in a container need `--build-arg EXTRAS=cli,phash,server,archives,search`.
- A `v*` tag now also creates the GitHub Release, after the PyPI publish succeeds. Its notes are that version's section of this file (a missing section fails the job), it carries the built wheel and sdist, a re-run updates it in place, and `-` / `rc` / `a<n>` / `b<n>` tags are marked pre-release ([#21](https://github.com/smk762/argus-quarry/issues/21)).

### Changed

- A download that gets 403 / 404 / 410 now fails at once with `RemoteGone` instead of being retried with backoff.
- The archive index schema is now 4, which adds `pos`, an item's row in the published embeddings. Existing indexes report `stale` until `archives index` rebuilds them (about 30 s for PD12M).

### Fixed

- Commons honours `--limit` past 50 candidates per subject ([#14](https://github.com/smk762/argus-quarry/issues/14)). The search used to make one request capped at 50 hits; it now follows the API's `continue` token, 50 hits per request, until it has `--limit` images or the results run out. A subject's seed `aliases` (e.g. `Samuel Clemens` for Mark Twain) are now searched too, after the primary name, while the subject is still short of `--limit`. A file found by more than one search counts once.

## [0.3.1] - 2026-10-24

### Fixed

- The archive slice fetch can be driven from a browser. `serve --cors` only ever allowed `*`, which never gets `POST`, so argus-studio's "Fetch into the pool" failed its CORS preflight even with `QUARRY_ALLOW_FETCH=1`. `serve` now takes `--cors-origin` (repeatable) or `QUARRY_CORS_ORIGINS` (comma-separated), and either one implies CORS. A listed `*` still means the read-only wildcard.

## [0.3.0] - 2026-10-24

### Added

- **Public-domain archives** ([#18](https://github.com/smk762/argus-quarry/pull/18)): search and slice the local metadata of **PD12M** (12.4M CC0 / Public Domain Mark images from 640 institutions) and **Megalith-10m** (9.58M Flickr photos marked public domain, CC0, Flickr Commons or US Gov) without downloading their images. A chosen slice lands in the pool through the normal ingest pipeline: licence gate, SHA256 dedup, provenance.
  - `scripts/fetch_public_domain_metadata.py` archives links, captions, sizes and PD12M's CLIP embeddings from Hugging Face, with a `SOURCE.json` of pinned revisions. About 45 GB, no photos.
  - `QUARRY_PD12M_DIR` / `QUARRY_MEGALITH_DIR` point at the archive. `argus-quarry archives index` builds a DuckDB index under `$QUARRY_HOME/cache/archives/`, memory-bounded (`--memory-limit`, default 4 GB) and rebuilt atomically.
  - Filters:
    - caption terms, with `"phrases"` and `-term` exclusions, plus a separate `exclude`;
    - institution or Flickr account;
    - licence and MIME type;
    - minimum width, height or short side;
    - orientation, and known-size-only;
    - caption-derived **tone** (bw / color), **medium** (photo, painting, drawing, print, map, text, object) and **year range**.

    Results come in a fixed shuffle or largest-first.
  - CLI: `archives status | index | search | fetch slice.json [--dry-run]`.
  - Server: `GET /archives`, `/archives/{name}/facets`, `/search`, `/items/{id}`, `/thumb` (PD12M thumbnails are rendered in memory; Megalith thumbnails redirect to Flickr's 500 px rendition) and `/slice`, which returns the saveable spec plus the CLI command.
  - **`POST /archives/{name}/fetch`** lands a slice and streams NDJSON progress. It is the server's one write route and is **off unless `QUARRY_ALLOW_FETCH=1`**. When off, it answers 403 with the slice and the CLI command. CORS allows `POST` only while fetch is enabled, and only to an explicit origin list, never `*`.
  - New `archives` extra (duckdb), included in `all`, `dev` and the image.

### Changed

- The server is no longer strictly read-only. The archive slice fetch above is a deliberate, opt-in exception, recorded in DESIGN.md §9 and pinned by `tests/test_server.py::OPT_IN_WRITE_ROUTES`. The provenance routes are unchanged.
- `GET /health` reports `fetch_allowed`.

### Fixed

- Ingest lands TIFF, GIF and WebP originals re-encoded as PNG. Before, they kept their bytes under a `.jpg` name.
- A failed row that a later record retries now lands under the row's own category and subject, which is where the DB and `export` look for it.
- Two different files whose SHA256 shares its first 8 characters no longer overwrite each other in the pool. The second gets the full hash in its name.

### Security

- The image distrusts the compromised eMudhra/emSign roots (`emSign ECC Root CA - G3` and the `Comodo AAA` cross-sign) and installs a hash-pinned `pip 26.2.2`. The package requires `certifi>=2026.10.19`, the bundle httpx verifies against ([#17](https://github.com/smk762/argus-quarry/pull/17)).

### Upgrading

- Nothing changes until you set the archive env vars. To use the archives, archive the metadata, point `QUARRY_PD12M_DIR` / `QUARRY_MEGALITH_DIR` at it (mounted read-only in containers), and run `argus-quarry archives index` once. The build takes about 30 s for PD12M and 4 min for Megalith, and needs about 5 GB of disk under `QUARRY_HOME`.

## [0.2.3] - 2026-07-23

### Fixed

- `GET /health` is pure liveness again. Readiness moved to a new `GET /ready`, which returns 503 until the pool can be served. Conflating them made an empty pool permanently unhealthy ([#12](https://github.com/smk762/argus-quarry/pull/12)).
- The image runs as a non-root user, so the server no longer writes root-owned WAL sidecars into a bind mount ([#13](https://github.com/smk762/argus-quarry/pull/13)).

## [0.2.2] - 2026-07-22

### Fixed

- The read path is genuinely read-only: the server and the read commands open a `:ro` `QUARRY_HOME` without creating, migrating or relocating anything ([#7](https://github.com/smk762/argus-quarry/pull/7)).
- Release workflow: a TestPyPI failure no longer gates the real release ([#6](https://github.com/smk762/argus-quarry/pull/6)).

## [0.2.1] - 2026-07-22

### Added

- Read-only provenance HTTP API (`argus-quarry serve`, `:8102`), which powers argus-studio's `/gallery`.

### Fixed

- The Docker image ships the `[server]` extra and serves by default ([#4](https://github.com/smk762/argus-quarry/pull/4)).

## [0.2.0] - 2026-07-03

### Changed

- Subjects generalised from portraits to the LoRA-training categories identity / wardrobe / setting / concept ([#1](https://github.com/smk762/argus-quarry/pull/1)). Pre-0.2 pools migrate in place.

## [0.1.0] - 2026-07-02

First release: provenance-first acquisition of public-domain / CC0 portraits from Wikimedia Commons into a SQLite-tracked raw pool, with export to a curator-ready tree.

[Unreleased]: https://github.com/smk762/argus-quarry/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/smk762/argus-quarry/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/smk762/argus-quarry/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/smk762/argus-quarry/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/smk762/argus-quarry/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/smk762/argus-quarry/compare/v0.2.3...v0.3.0
[0.2.3]: https://github.com/smk762/argus-quarry/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/smk762/argus-quarry/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/smk762/argus-quarry/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/smk762/argus-quarry/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/smk762/argus-quarry/releases/tag/v0.1.0
