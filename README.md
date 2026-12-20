<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/smk762/argus-cortex/dev/brand/packages/quarry/argus-quarry-lockup-dark.svg">
    <img alt="Argus Quarry" src="https://raw.githubusercontent.com/smk762/argus-cortex/dev/brand/packages/quarry/argus-quarry-lockup-light.svg" height="52">
  </picture>
</h1>

[![PyPI](https://img.shields.io/pypi/v/argus-quarry)](https://pypi.org/project/argus-quarry/)
[![Python](https://img.shields.io/pypi/pyversions/argus-quarry)](https://pypi.org/project/argus-quarry/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![CI](https://github.com/smk762/argus-quarry/actions/workflows/ci.yml/badge.svg)](https://github.com/smk762/argus-quarry/actions/workflows/ci.yml)
[![dragonhound.dev](https://img.shields.io/badge/dragonhound.dev-argus--quarry-1d5f74)](https://dragonhound.dev/packages/quarry/)
[![Docs](https://img.shields.io/badge/docs-docs.dragonhound.dev-2a4a7a)](https://docs.dragonhound.dev/packages/quarry/)
[![Live demo](https://img.shields.io/badge/live_demo-quarry.dragonhound.dev-8f6210)](https://quarry.dragonhound.dev/)

**Provenance-first acquisition of public-domain / CC0 images** — the *input
stage* of the Argus suite. The quarry digs up raw material: it downloads images
from upstream archives and lands them, **with full provenance and licensing**,
into a folder the rest of the suite already consumes (`DATASET_DIR` →
`/data/images`).

Subjects are grouped into LoRA-training **categories** — `identity` (people),
`wardrobe` (garments), `setting` (scenes/environments) and `concept`
(styles/themes) — and everything lands sorted into `<category>/<subject>/`
subfolders. A category is independent of identity: a subject can be *Mark Twain*,
a *red dress*, a *modern kitchen*, or *cyberpunk*.

It is deliberately lean — *acquisition + provenance, nothing more*. Quality
scoring, near-duplicate detection, faces, embeddings and captioning are owned
downstream by [argus-curator](https://github.com/smk762/argus-curator) and
[argus-lens](https://github.com/smk762/argus-lens); quarry never re-implements
them.

**Demo:** [quarry.dragonhound.dev](https://quarry.dragonhound.dev) replays a real recorded run:
the licence Commons gave each candidate, whether quarry landed or quarantined it, and the
provenance it recorded. It is a static replay, not a UI for quarry.

> **Want a UI?** Quarry has no UI of its own (see [DESIGN.md](DESIGN.md) §9), but
> `argus-quarry serve` exposes an [HTTP API](#http-server) that the suite's web
> frontend — [**argus-studio**](https://github.com/smk762/argus-studio) — uses for
> its `/gallery` view. Studio also surfaces the curation and captioning stages that
> consume quarry's output (e.g. its `/curate` view scans the `<category>/<subject>/`
> tree quarry publishes).

```
argus-quarry (NEW)          argus-curator (:8101)        argus-lens (:8100)        argus-studio
─ download  ─┐              ─ scan + score  ─┐           ─ caption ─┐              ─ web UI (:3000)
─ verify    ─┤   images +   ─ near-dup      ─┤  manifest ─ buckets ─┤   dataset    ─ /curate
─ provenance┤   provenance  ─ face-cluster  ─┤           ─ (ident/ ─┤   → LoRA     ─ caption
─ SHA256    ─┴───────────►  ─ select+export ─┴──────────►  wardrobe)─┘
   /data/images (DATASET_DIR) ─────────────────────────────────────────────────►
```

See [DESIGN.md](DESIGN.md) for the full rationale and phased plan.

## Why it exists

- **Provenance-first.** Every image carries its source URL, landing page,
  licence and attribution. A record with no *accepted* licence (PD / CC0) is
  **quarantined, never landed**.
- **Idempotent.** Exact-dedup by SHA256 (`UNIQUE` in the DB) and a `status`
  lifecycle mean reruns resume partials and never duplicate bytes.
- **Bounded.** A per-file megapixel cap (larger images are downscaled on landing)
  and a total-archive GB budget keep the pool predictable; the full-resolution URL
  is always retained for later re-fetch. There is no per-file *byte* cap on
  downloads.
- **Source-independent.** Every downloader yields the same `SourceRecord`, so
  the pipeline never learns which archive a file came from.
- **Category-sorted.** Subjects carry a category (identity / wardrobe / setting /
  concept) and land under `<category>/<subject>/`, so one pool serves every LoRA
  workflow.

## Install

```bash
pip install argus-quarry            # library + downloaders
pip install "argus-quarry[cli]"     # + the argus-quarry command
pip install "argus-quarry[phash]"   # + opportunistic perceptual-hash metadata
pip install "argus-quarry[server]"  # + the read-only provenance HTTP API (serve)
pip install "argus-quarry[archives]"     # + PD12M / Megalith metadata search (DuckDB)
pip install "argus-quarry[embeddings]"   # + PD12M vector index and "more like this" (faiss, numpy)
pip install "argus-quarry[search]"       # + text queries by meaning (CLIP text tower: transformers, torch)
```

For development the suite uses [uv](https://docs.astral.sh/uv/) (works on PEP 668
"externally managed" system Pythons):

```bash
make dev                            # uv venv + editable install (dev + cli extras)
# or, manually:
uv venv && uv pip install -e ".[dev,cli]"
```

## Quickstart

```bash
# Inspect the curated subject seeds (all categories, or one)
argus-quarry subjects
argus-quarry subjects --category wardrobe

# Fetch from Wikimedia Commons into the raw pool, then publish a curator-ready,
# CC0/PD-only tree into $DATASET_DIR (symlinks by default). Omit --category to
# harvest every category (identity + wardrobe + setting + concept).
argus-quarry run --source commons --limit 20 --export --licence CC0,PD
argus-quarry run --category concept --limit 20 --export   # just one category

# Or split the two stages
argus-quarry fetch --source commons --limit 20
argus-quarry export --dest ./data --licence CC0,PD   # add --copy to avoid symlinks

# Inspect what you have
argus-quarry stats
argus-quarry list --category setting --licence CC0
argus-quarry verify              # re-check files decode + match recorded SHA256
```

> Installed into a `uv` venv? Prefix commands with `uv run` (e.g.
> `uv run argus-quarry stats`) or `source .venv/bin/activate` first.

## CLI

| Command | What it does |
|---|---|
| `run`    | Fetch into the raw pool, then (optionally) publish — the compose entrypoint |
| `fetch`  | Download candidates into the raw pool (no publish) |
| `export` | Publish a filtered `<category>/<subject>/` tree into `DATASET_DIR` (symlink / `--copy`) |
| `list`   | List landed photographs with provenance (filter by source / licence / category / subject) |
| `stats`  | Counts by status / category / source / licence + raw-pool size |
| `verify` | Re-check landed files exist, decode, and match their recorded SHA256 |
| `subjects` | Show the subject seed(s) downloaders harvest around (filter by `--category`) |
| `serve`  | Start the read-only provenance HTTP API on `:8102` (needs the `server` extra) |
| `archives status` | Show each [archive](#public-domain-archives)'s configured dir, presence, index state and item count |
| `archives index [NAMES…]` | Build (or rebuild) the DuckDB search index under `$ARGUS_QUARRY_HOME/cache/archives/`; `--threads` (default: all cores), `--memory-limit` (DuckDB ceiling; past it, joins spill to disk); `--embeddings` also builds PD12M's [vector index](#semantic-search-pd12m), `--embeddings-only` builds just that |
| `archives search NAME` | Search an indexed archive: `--q`, `--exclude`, `--collection` (repeatable), `--min-short-side`, `--semantic TEXT` or `--similar-to ID` (rank by meaning / likeness), `--limit` |
| `archives fetch SPEC` | Land a slice JSON through normal ingest; `--dry-run` lists what would be fetched |
| `archives mirror-index` | Index tar-member offsets in Megalith's [Drawthings mirror](#megalith-mirror) so slices can fall back to it (resumable); `--shards 0-99`, `--workers`, `--rps` |

`run`, `fetch`, `export` and `list` all accept `--category`
(`identity` / `wardrobe` / `setting` / `concept`); with none given they span every category.
A hidden `people` command remains as a backward-compatible alias from the pre-0.2,
identity-only releases (use `subjects --category identity`).

## Layout produced

Quarry fetches into a **raw pool** it fully owns (`$ARGUS_QUARRY_HOME`, a sibling
side-car dir), then `export` publishes a clean tree into `DATASET_DIR`:

```
$ARGUS_QUARRY_HOME/                          # side-car state — NEVER scanned by curator
├── images/
│   ├── identity/Albert_Einstein/…      # the raw pool, sorted by <category>/<subject>/
│   ├── wardrobe/Red_dress/…
│   ├── setting/Modern_kitchen/…
│   └── concept/Cyberpunk/…
├── metadata/portraits.sqlite          # provenance DB (subjects + photographs)
├── cache/  logs/

$DATASET_DIR/                          # published, curator-ready view (via export)
├── identity/Albert_Einstein/…          # symlinks (default) or copies into the pool
│   ├── <stem>.jpg
│   └── <stem>.json                    # provenance sidecar (see below)
└── wardrobe/Red_dress/…
```

`DATASET_DIR` must not overlap `$ARGUS_QUARRY_HOME`; `export` refuses a destination inside the pool or around it.

Each published file gets a `<stem>.json` sidecar, the name argus-curator's `--carry-sidecars` carries on
to its own export. It holds `"producer": "argus-quarry"` and a `schema` id (darkroom writes `<stem>.json`
too), the row's provenance (licence, source and landing URLs, attribution, SHA256, …), and a
`provenance` block in argus-cortex's shared `Provenance` shape (`kind: "stock"`). A photo in a person
category (`identity`) also carries `"likeness_consent": false`: the licence covers the photo, not the
person in it, so curator and argus-mask refuse it as a face source. The `/photos` API carries the same
mark on the same photos. A consumer treats a person photo whose sidecar is missing, or which has no
`likeness_consent: true`, as refused: consent is never read into an absent field.

## Provenance model

A single SQLite database (`portraits.sqlite`, WAL mode) with two tables:

- **`subjects`** — `name · category · wikidata_id · birth_year · death_year · occupation`
  (the identity-only columns stay `NULL` for wardrobe / setting / concept subjects)
- **`photographs`** — `category · title · photographer · year · source · source_url ·
  licence · attribution · width · height · file_size · filename ·
  **sha256 (UNIQUE)** · phash · remote_url · fetched_from · status · downloaded_at ·
  captured_at · captured_at_source · camera_make · camera_model · capture_medium`

`captured_at` is the capture date the landed file itself states: EXIF
`DateTimeOriginal`, as an ISO 8601 datetime with its UTC offset when the file
gives one, and `captured_at_source` is `exif`. It is read before a downscale or
re-encode drops the metadata. Both stay `NULL` when the file states no
trustworthy date (an unset `0000:00:00` clock, a date before 1826 or in the future).
IFD0 `DateTime` (last modified) is never used. On a scan (`capture_medium` is
`scan`), EXIF dates the scan, not the shot, so `captured_at_source` is `exif-scan`.
`exif` means the file names no scanner, not that it names a camera: a file with no `Make` / `Model` (or one from
before devices were read) may still be a scan. For a date you can treat as the shot's, read `exif` where
`capture_medium` is `digital`. It exists only for landed files, so it doesn't filter the archives
(those use the caption `year` and `clip_era`). The export sidecar carries both fields.

`camera_make` / `camera_model` are the device the landed file's EXIF names
(`Make` / `Model`), read before a downscale like `captured_at`. `capture_medium`
is what that device says: `scan` for a film or flatbed scanner (Coolscan,
Perfection, Scanjet, Noritsu, …), `digital` for a camera or phone, and `NULL`
when the file names no device. `NULL` means unknown, never digital: many scans
carry no EXIF at all. It names the device, not the subject, so a digital camera
photographing a print or slide reads as `digital`. The export sidecar and
`/photos` carry all three.

`remote_url` is the source's own full-resolution URL, always kept so a file can
be re-fetched at original size; it is also the resume key. `fetched_from` is set
only when a mirror served the bytes because the source no longer had them, and
names that mirror; a `#bytes=START-END` fragment marks a range within a larger
file (see [Megalith mirror](#megalith-mirror)). `sha256` is the exact-dedup key (idempotent reruns); `status`
(`pending → downloading → complete`, plus `duplicate` / `quarantined` / `failed`)
tracks resumability. `phash` is recorded opportunistically and is *informational
only* — it never drives dedup here (that's [argus-curator](https://github.com/smk762/argus-curator)'s job).

## Configuration

`.env.example` lists every variable, generated from `argus_quarry.settings`. Each is read from the environment, else the Argus suite file. The old `QUARRY_*` names and `COMMONS_USER_AGENT` are still read, with a deprecation warning. Key knobs:

| Env | Default | Meaning |
|---|---|---|
| `ARGUS_QUARRY_HOME` | `./quarry` | Raw pool + DB + cache + logs (side-car dir) |
| `ARGUS_QUARRY_MAX_GB` | `40` | Total raw-pool ceiling; `0` = unlimited |
| `ARGUS_QUARRY_MAX_FILE_MB` | `100` | Per-download ceiling; a larger file is aborted and recorded `oversize` (skipped on reruns until raised); `0` = unlimited |
| `ARGUS_QUARRY_MAX_MEGAPIXELS` | `12` | Per-file resolution cap; larger images are downscaled on landing; `0` = no cap |
| `COMMONS_USER_AGENT` | descriptive default | Polite UA (Commons/LoC expect one) |
| `QUARRY_USER_AGENT` | _(unset)_ | Fallback UA, used when `COMMONS_USER_AGENT` is unset |
| `DATASET_DIR` | `./data` | Published view `export` writes into |
| `ARGUS_QUARRY_PD12M_DIR` / `ARGUS_QUARRY_MEGALITH_DIR` | _(unset)_ | Archived metadata for the [archives](#public-domain-archives) (`<root>/pd12m`, `<root>/megalith`) |
| `ARGUS_QUARRY_ALLOW_FETCH` | _(unset = off)_ | Let `POST /archives/{name}/fetch` land a slice from the server |
| `ARGUS_QUARRY_API_TOKEN` | _(unset)_ | The bearer token every write route requires (cortex ADR-0012), e.g. `openssl rand -hex 32`. Read through argus-cortex's settings, so it can live in the suite file, where quarry's callers read it too. Unset, writes answer `503` on every host, including loopback |
| `ARGUS_QUARRY_CORS_ORIGINS` | _(unset)_ | Comma-separated browser origins for `serve` (same as `--cors-origin`). Required for a studio to POST slice fetches; replaces `--cors`'s read-only `*` |

## HTTP server

A tiny provenance API (FastAPI) over the raw pool. It is read-only apart from
one opt-in route, the archive slice fetch, which is refused unless
`ARGUS_QUARRY_ALLOW_FETCH=1` is set (see [Public-domain archives](#public-domain-archives)).

> **Writes take the suite's service token** (argus-cortex's `server.api_token`, cortex ADR-0012). Every route that
> is not a read, the fetch route and any added later, answers `401` without `Authorization: Bearer
> $ARGUS_QUARRY_API_TOKEN`, checked before the route runs. With the token unset a write is `503` naming the
> variable, on loopback too. `serve` binds `127.0.0.1` by default. `--open-without-token` is the explicit
> exception, and only on a loopback `--host`; a request that sends `Origin` is still refused. Once set, the token is required on loopback too, which is how a server behind a same-host proxy
> closes. `/health` reports which holds as `api_token_required`. The token is a shared secret, not per-user auth and
> not encryption: over plain HTTP anyone who can watch the traffic can read and replay it, so keep a server that
> writes on a trusted private network (or behind TLS). It is read on every request, so rotating it needs no restart.
> `ARGUS_QUARRY_CORS_ORIGINS` still limits which *browser* pages may call the route. A client can't choose what lands: it
> sends a query, and the server builds every record (URL, licence) from its own index, through the licence gate.
It powers the
[argus-studio](https://github.com/smk762/argus-studio) `/gallery` view, the same
way `/curate` talks to argus-curator on `:8101`.

```bash
pip install "argus-quarry[server]"          # fastapi + uvicorn
argus-quarry serve --port 8102 --cors                    # binds 127.0.0.1
argus-quarry serve --host 0.0.0.0 --port 8102 --cors    # the network can reach it: set ARGUS_QUARRY_API_TOKEN
```

`--cors` allows any origin, read-only. The fetch route needs an explicit list,
because `POST` is never granted to `*`: pass `--cors-origin http://localhost:3000`
(repeatable) or set `ARGUS_QUARRY_CORS_ORIGINS`. A list replaces the wildcard, so name
every origin the studio is opened from.

The published image ships the `server` extra and serves by default on `:8102`:

```bash
docker run --rm -p 8102:8102 -v "$PWD/quarry:/data/quarry" \
  -e ARGUS_QUARRY_HOME=/data/quarry ghcr.io/smk762/argus-quarry:latest
```

The entrypoint is still `argus-quarry`, so any acquisition subcommand works by
overriding the command (`docker run ... ghcr.io/smk762/argus-quarry fetch …`).

The pool root comes from `$ARGUS_QUARRY_HOME` (default `./quarry`), exactly like every
other command — the compose service just sets `ARGUS_QUARRY_HOME=/data/quarry`.

Serving never mutates the provenance data — on any mount. The DB is opened
through a `mode=ro` SQLite URI, which still tracks a concurrently running `fetch`
through the WAL; the server never migrates, relocates, or writes a row, so
pointing it at an empty or unmigrated pool reports `503` rather than quietly
building one.

It is not wholly side-effect-free on a *writable* mount, though: `mode=ro` lets
SQLite create the `-wal`/`-shm` sidecars it uses to follow the WAL, and a
read-only connection can never checkpoint or unlink them, so those two files
persist beside the DB (reused across opens, not accumulated — two files, not
unbounded growth; issue #9). Mounting the pool `:ro` avoids them entirely:

```bash
docker run --rm -p 8102:8102 -v "$PWD/quarry:/data/quarry:ro" \
  -e ARGUS_QUARRY_HOME=/data/quarry ghcr.io/smk762/argus-quarry:latest
```

A read-only *directory* also stops SQLite creating the `-shm` sidecar `mode=ro`
needs, so on that mount quarry falls back to `immutable=1`, which needs no
sidecars. `immutable=1` cannot see a `-wal`, so it is used only when there is
none: a pool snapshotted mid-write, or left behind by a killed `fetch`, answers
`503` instead of silently serving stale counts. Checkpoint it
(`sqlite3 portraits.sqlite 'PRAGMA wal_checkpoint(TRUNCATE)'`), or mount the pool
writable, and it serves normally.

The image runs as a non-root user (uid `10001`), so a bind-mounted `$ARGUS_QUARRY_HOME`
must be readable by that uid to serve, and writable by it for the acquisition
subcommands (`fetch`, `run`) — e.g. `chown -R 10001:10001 quarry/` on the host.
This keeps the read-only sidecars above, and anything the acquisition commands
land, owned by an unprivileged uid rather than root (issues #8/#9).

The read-only CLI commands (`stats`, `list`, `export`, `verify` without
`--repair`) open the pool the same way, so they work against a `:ro` mount too.

Liveness and readiness are separate. `GET /health` answers `200` whenever the
process is up — it never touches the DB — so a container mounted at an empty
`ARGUS_QUARRY_HOME` that is seeded later still comes up live. `GET /ready` opens the
pool and answers `503` with `{"status": "unavailable", "service": "argus-quarry",
"database": "..."}` when it cannot be served (missing, unmigrated, or an
unreadable WAL); the `database` value is a single generic reason
(`"provenance database unavailable"`), deliberately not a per-cause code, so it
never leaks a filesystem path. Point an orchestrator's *readiness* probe at
`/ready` to shed a container that is up but has no data to serve, and its
*liveness* probe at `/health`.

`/health` is served by argus-cortex's `install_health`, so its body is the
suite's `ServiceHealth` with quarry's own `quarry_home`, `fetch_allowed` and
`api_token_required` beside it. `status` is always `ok`: quarry gives it no dependency checks, which
is what keeps it independent of the pool (`GET /health?checks=0` answers the
same). `read_only` is `true` unless the archive fetch is armed
(`ARGUS_QUARRY_ALLOW_FETCH=1`). `api_token_required` says whether a write needs the token now. `peer` and `build` repeat the container's `ARGUS_PEER`
and `ARGUS_BUILD` variables when they are set.

| Endpoint | Returns |
|---|---|
| `GET /health` | Liveness: `200 {status, service, version, quarry_home, fetch_allowed, …}` while the process is up. The body is the suite's `ServiceHealth` (argus-cortex 0.16: also `service_version`, `started_at`, `wire`, `capabilities`, `checks`, `read_only`, `build`, `peer`) |
| `GET /ready` | Readiness: `200 {status: ready, service, database: ok}`, or `503 {status: unavailable, service, database}` when the pool cannot be served |
| `GET /stats` | Counts by status / category / source / licence + `total_bytes` (mirrors `stats`) |
| `GET /subjects?category=` | Distinct subjects with landed photo counts: `{subjects: [{folder, category, photo_count}]}` |
| `GET /photos?category=&subject=&licence=&source=&status=&limit=&offset=` | Paginated provenance rows: `{total, offset, limit, photos: […]}`; `status` defaults to `complete` (pass empty for all), `licence` accepts CSV (`CC0,PD`), `limit` ≤ 500 |
| `GET /photos/{id}` | One photograph with full provenance (404 if unknown) |
| `GET /thumb?id=&size=384` | WEBP thumbnail rendered from the pooled file (`size` = longest edge, capped at 1024) |

## Public-domain archives

Two large public-domain datasets can be searched and sliced without downloading
their images. Quarry keeps their **metadata** locally (links, captions, sizes,
licences) and lands only the slices you choose, through the same ingest
pipeline as every other source (licence gate, SHA256 dedup, provenance).

| Archive | Items | Filter on | Images come from |
|---|---|---|---|
| [PD12M](https://huggingface.co/datasets/Spawning/PD12M) | 12.4M | caption, institution (640), licence (CC0 / PDM), size, MIME type | the public `s3://pd12m` bucket |
| [Megalith-10m](https://huggingface.co/datasets/madebyollin/megalith-10m) | 9.58M | Florence-2 caption (8.94M), Flickr account, size (~9.4M) | Flickr (1024px), falling back to the [Drawthings mirror](#megalith-mirror) |

Megalith's links are a shuffled sample, so the Flickr account is its only built-in
grouping. It also has no per-photo licence column, so each record states the
dataset's licence filter as its licence label.

```bash
# 1. archive the metadata (~45 GB incl. PD12M's CLIP embeddings; resumable; no photos)
HF_TOKEN=hf_... uv run scripts/fetch_public_domain_metadata.py --root <ARCHIVE_ROOT>
# 2. point quarry at it and build the search index (DuckDB, under $ARGUS_QUARRY_HOME/cache/archives/)
export ARGUS_QUARRY_PD12M_DIR=<ARCHIVE_ROOT>/pd12m ARGUS_QUARRY_MEGALITH_DIR=<ARCHIVE_ROOT>/megalith
pip install "argus-quarry[cli,archives]"
argus-quarry archives index
argus-quarry archives search pd12m --q "harbour boats" --min-short-side 1024
# 3. land a slice saved from argus-studio's /gallery -> Sources (or written by hand)
argus-quarry archives fetch slice.json            # --dry-run lists the URLs first
```

**Tone, medium and year** are read from each caption when the index is built, because neither dataset records them per image. They're cues, not ground truth: an item whose caption doesn't say is left out when you filter on them.

| Filter | Derived from | PD12M | Megalith |
|---|---|---|---|
| `tone` = `bw` / `color` | "black and white", "monochrome", "sepia" … versus colour words | 3.56M bw, 4.31M colour | 0.66M bw, 7.02M colour |
| `medium` = `photo`, `painting`, `drawing`, `print`, `map`, `text`, `object` | the caption's opening words ("The image shows a black and white photo of …") | ~5.1M labelled | photo unless the caption says otherwise (Megalith filtered out non-photos) |
| `year_min` / `year_max` | the first year or decade a caption mentions | 61k | 128k |

Neither archive carries capture dates (Megalith's archived EXIF has none), so the year filter only finds images whose caption states a year. Rebuild old indexes after upgrading: an index from an older quarry reports `stale` and asks for `archives index`.

### CLIP era and kind (PD12M)

For dates beyond the 0.5% of captions that name a year, `archives era` estimates each PD12M image's **era** and **kind** zero-shot from its published CLIP ViT-L/14 embedding. It scores the embedding against fixed prompts ("a photograph from the 1950s", "a smartphone photo", "a 17th-century painting", …) in the space PD12M published its embeddings in. The prompt vectors were encoded once with the matching text tower and are committed as `archives/data/era_prompts.json`, pinned by sha256. Scoring is one matrix product per chunk, so it needs no text model and no torch, only `[embeddings]`.

```bash
argus-quarry archives era pd12m                       # scores all 12.4M rows, then rebuilds the metadata index
argus-quarry archives era pd12m --limit-rows 1000000  # a sample: the first 1M rows; the rest stay unscored
argus-quarry archives search pd12m --clip-kind photo --clip-era 2000-now --clip-era-min-conf 0.7 --q woman
```

| Filter | Values | Stored as |
|---|---|---|
| `clip_eras` / `?clip_era=` | `pre1800`, `1800s`, `1900-1945`, `1946-1979`, `1980-1999`, `2000-now` | `clip_era`, `clip_era_conf` (the era's probability) |
| `clip_kinds` / `?clip_kind=` | `photo`, `artwork`, `document` | `clip_kind`, `clip_kind_conf` |
| `clip_era_min_conf`, `clip_kind_min_conf` | 0–1 | |

- **The names say where the value came from.** `year` is caption-mentioned and `clip_*` is the zero-shot estimate. Facets carry `date_sources` so a UI can label each one. Unscored items (Megalith, or rows past a sample run) are left out by a `clip_*` filter, never guessed.
- **"Photo, digital era"** is `clip_kind=photo&clip_era=2000-now`, and "pre-digital" is the other five eras. `2000-now` approximates the digital-camera era: consumer digital overtook film around 2003–2005.
- **Precision** is measured on a held-out half of the 61k caption-dated items, plus collection-level references, in [docs/era-calibration.md](docs/era-calibration.md). Read it before you trust a bucket. In short, photo versus digital holds up: 99.2% of iNaturalist photos read as photo and 2000-now, against 0.3% of historic-archive photos. The finer periods are coarse, with about 62% balanced accuracy.
- **The run** streams the embeddings a chunk at a time (65,536 rows, about 200 MB), writes each chunk as it goes, and resumes after an interruption. It reads the local float16 copy from `archives index --embeddings` when there is one, else the archived `.npy` files. From the NAS share it scored 1M rows in 40 s, so a full pass takes about 9 minutes plus a 1-minute reindex. Its peak RSS was 3.3 GB, all of it the reindex. Scores live in `$ARGUS_QUARRY_HOME/cache/archives/pd12m.era.parquet`, and every `archives index` joins them back on the embedding row.

### Upload year (Megalith)

Megalith publishes no embeddings, so CLIP era can't date it. Every item does have a Flickr photo id, though, and Flickr gives ids in increasing order as photos are uploaded. A committed table of id/upload-time breakpoints gives every Megalith item an approximate **`upload_year`** at index time, with no request.

```bash
argus-quarry archives search megalith --upload-year-min 2019 --q "street"
```

- **It is the upload year, never the year the photo was taken.** Flickr Commons institutions upload 19th-century photographs today, and scanned film is uploaded years after it was shot. The field, the filters (`upload_year_min` / `upload_year_max`) and facets' `date_sources` (`flickr-upload`) all say so.
- **Accuracy.** Measured against the posted dates of 351 held-out Megalith photos: 87.8% exact year, 94.3% within one year, median error 14 days. It is coarser before 2011 (61% exact). See [docs/flickr-upload-calibration.md](docs/flickr-upload-calibration.md).
- **The table** is rebuilt by `scripts/calibrate_flickr_upload.py`. It reads upload dates from public Flickr photo pages, keyless, or from `flickr.photos.getInfo` when `ARGUS_QUARRY_FLICKR_API_KEY` is set (Flickr issues keys only to Pro accounts). Rebuild the Megalith index afterwards.

### Museum catalogue dates (PD12M, the Met)

PD12M names each image copy `uuid5(URL, <the museum's image URL>)`, so a museum object whose image URL hashes to a PD12M filename is exactly the object that image came from. `archives museum` harvests the Met's open API (no key) and records each matched item's **catalogue date** and object:

```bash
argus-quarry archives museum pd12m --limit 3000    # a sample; re-run to continue (resumable)
argus-quarry archives search pd12m --museum-year-min 1850 --museum-year-max 1899 --q portrait
```

- **Columns.** `museum` (`met`), `museum_object_id`, `museum_object_url`, `museum_date` (the catalogue's text) and `museum_year_begin` / `museum_year_end` (BCE is negative). The filters `museum_year_min` / `museum_year_max` match an object only when its whole catalogue range lies inside them. Facets name the source as `museum-catalogue`.
- **Measured** on 3,000 random Met objects: 58.7% of the Met's public-domain objects with images are in PD12M. From the PD12M side, essentially all 149,458 Met items are matchable, 99.9% of matches have a catalogue date, and 60 of 60 matches compared as the same picture. See [docs/museum-dates.md](docs/museum-dates.md).
- **It is slow on purpose.** The Met's firewall refuses an IP for a while after a few hundred quick requests, so the harvest runs at 1 request/second and waits out blocks (`--block-wait`). The full collection is about 503k requests, nearly 6 days. Until it has run, the columns stay empty for unharvested items.

Caption terms (`q`, `exclude`, `--q`, `--exclude`) are case-insensitive substrings. Every term in `q` must appear and none in `exclude` may; `"quoted phrases"` stay whole, and a leading `-` in `q` excludes a term (`harbor boats -painting`). An uncaptioned item doesn't mention anything, so an exclusion keeps it.

A slice is a query plus where it lands:

```json
{"archive": "pd12m", "category": "setting", "subject": "Harbour_views", "limit": 200,
 "query": {"q": "harbour boats", "collections": ["Rijksmuseum"], "min_short_side": 1024, "sort": "largest"}}
```

### Semantic search (PD12M)

PD12M publishes a CLIP ViT-L/14 embedding for every image, row-aligned with its
metadata. With a vector index built from them, an archive search can rank **by
meaning** (`semantic="a woman in a wool coat, outdoors"`) or **by example**
(`similar_to=<item id>`, "more like this"), combined with any of the filters
above. `similar_to` also finds near-duplicates before anything is downloaded:
re-uploads of the same image score about 0.95 or higher.

```bash
pip install "argus-quarry[cli,search]"       # [embeddings] is enough for the build and similar_to
argus-quarry archives index pd12m --embeddings-only   # reuses the metadata index; or --embeddings for both
argus-quarry archives search pd12m --semantic "a woman in a wool coat, outdoors" --min-short-side 1024
argus-quarry archives search pd12m --similar-to <id>
```

- **The build** streams the 13 `.npy` files once, in chunks, so its memory stays
  bounded (3.4 GB peak on the real archive). It writes an IVF-PQ index (FAISS, 1.3 GB) and a float16
  copy of the embeddings (19 GB) under `$ARGUS_QUARRY_HOME/cache/archives/`. The copy
  is local because a random row read from a NAS share costs about 40 ms, and
  every query rescores its candidates exactly from it. On the real archive the
  build took 13 minutes with 8 threads. A rebuild swaps in atomically, like the metadata index.
- **A query** finds candidates in the IVF-PQ index and rescores them exactly.
  Filters are applied inside the vector search, so a narrow filter still fills
  its page. When 20,000 items or fewer match, all of them are scored exactly.
  Results come best first. `total` counts the matching items, capped at 5,000
  (a ranked query or slice goes no deeper), and `sort` is ignored. Measured on
  the real 12.4M set: about 0.5 s cold and 0.15 s warm, with or without
  collection / tone / size / medium filters, plus about 40 ms to encode the text.
  Caption terms (`q`) add their usual substring scan (about 1.5 s), and ranking
  a full 5,000-item slice takes about 5 s.
- **Text queries** need the OpenAI `clip-vit-large-patch14` text tower, the model
  PD12M's embeddings came from. It loads on the first query (about 10 s and
  0.5 GB, CPU unless CUDA is available) from the Hugging Face cache, or from the path in
  `ARGUS_QUARRY_CLIP_MODEL`. `similar_to` needs no model.
- A saved slice keeps its `semantic` / `similar_to`, so `archives fetch` lands
  the top `limit` items in ranked order.
- Megalith publishes no embeddings, so it has no semantic search; computing them
  would mean downloading every image.

The server exposes the same thing over HTTP. Every route is `GET` except the fetch:

| Route | Returns |
|---|---|
| `GET /archives` | each archive's status (`configured`, `present`, `indexed`, `items`, and `semantic`: `{indexed, vectors, model, built_at}` or `null` when the archive has no embeddings, and `era`: `{scored, of, prompts_sha256, current, built_at, source}` or `null`) and `fetch_allowed` |
| `GET /archives/{name}/facets` | collections, licences and MIME types with counts; `clip_eras` / `clip_kinds` with counts, `clip_scored`, `upload_dated` / `upload_year_range`, `museum_matched` / `museum_dated` / `museum_year_range`, and `date_sources` (which fields are caption-derived, CLIP zero-shot, Flickr upload or museum catalogue) |
| `GET /archives/{name}/search?q=&exclude=&collection=&licence=&mime=&min_width=&min_height=&min_short_side=&orientation=&sized_only=&tone=&medium=&year_min=&year_max=&clip_era=&clip_era_min_conf=&clip_kind=&clip_kind_min_conf=&upload_year_min=&upload_year_max=&museum_year_min=&museum_year_max=&ids=&sort=&limit=&offset=` | `{total, offset, limit, items}`; `sort` is `shuffle` (fixed per index) or `largest`. Repeat `collection` or comma-join it with no space after the comma (institution names like `Natural History Museum, Berlin` keep theirs); `medium` must be one of `photo`, `painting`, `drawing`, `print`, `map`, `text`, `object` (422 otherwise). Add `semantic=<text>` or `similar_to=<id>` to [rank by similarity](#semantic-search-pd12m): then `ranked` is true and each item has a `score` |
| `GET /archives/{name}/items/{id}` | one item |
| `GET /archives/{name}/thumb?id=&size=` | WEBP rendered in memory (PD12M), or a 307 to Flickr's own 500px rendition (Megalith) |
| `GET /archives/{name}/slice?<search filters>&category=&subject=&limit=` | `{slice, matches, will_fetch, command, fetch_allowed}` |
| `POST /archives/{name}/fetch` (slice JSON body) | NDJSON `start` / `item` / `done` or `error` frames (an `item` frame's `fetched_from` is the URL the bytes came from); **401 without `Authorization: Bearer $ARGUS_QUARRY_API_TOKEN`** (503 with none set, including loopback), checked first; **403 unless `ARGUS_QUARRY_ALLOW_FETCH=1`**, with the slice and CLI command in the body; 409 while another fetch runs |

### Megalith mirror

Flickr photos whose owners have since deleted them return 404 / 410.
[drawthingsai/megalith-10m](https://huggingface.co/datasets/drawthingsai/megalith-10m)
holds ~9.4M of the 9.58M images as 1024px JPEGs in 959 tar shards (~1.9 TB), and
Hugging Face serves byte ranges, so quarry can fetch a single image from its shard
once it knows where the image sits in it:

```bash
argus-quarry archives mirror-index                 # all 959 shards; resumable
argus-quarry archives mirror-index --shards 0-99   # or a few at a time
```

This walks each shard's tar headers with range reads, about one 8 KB read per
image, roughly 9.4M requests in all. `--rps` (default 20) caps the request rate
across `--workers` (default 4). Each shard's offsets are saved once that shard is
done, so an interrupted run picks up at the next unscanned shard, and a shard that
fails is retried by the next run. The offsets are pinned to the dataset revision
in the archived `SOURCE.json`. They live under `$ARGUS_QUARRY_HOME/cache/archives/`
(`megalith-mirror/` plus the `megalith-mirror.duckdb` lookup table), and
`archives status` shows progress.

Once indexed, a Megalith slice tries Flickr first and, if Flickr reports the photo
deleted (404 / 410), fetches the mirror copy instead. Other failures (timeouts,
5xx) don't fall back. **A Flickr 403 means the owner made the photo private or
restricted it: that photo never lands, from Flickr or the mirror.** The CC0 or
public-domain dedication may be irrevocable, but quarry honours the owner's
withdrawal; it is retried on the next run, so a photo made public again lands then.
Set `"prefer_mirror": true` on a slice to fetch the bytes from the mirror first,
which is kinder to Flickr for bulk pulls. Flickr still gets one `HEAD` per photo
for its access signal: a 403 lands nothing, a 404 / 410 lands the mirror copy, and
no answer at all (timeouts, 5xx) lands nothing, since the owner's wish is unknown. The licence gate and SHA256 dedup apply as usual. A
photograph that came from the mirror keeps the Flickr image as its `remote_url` and
records the pinned shard URL plus the byte range as its `fetched_from`
(`https://huggingface.co/datasets/drawthingsai/megalith-10m/resolve/<rev>/00042.tar#bytes=START-END`),
and keeps the Flickr page as its `source_url`. The fragment is never sent to the
server; quarry turns it back into a `Range` request, so the recorded URL alone
re-fetches the same bytes.

## Suite integration

Quarry ships a `gallery` profile in the suite's
[argus-studio](https://github.com/smk762/argus-studio) `compose.yaml`.
It's a run-to-completion job: fetch into the pool, publish into `DATASET_DIR`,
then let curator/lens (and the web UI's `/curate` view) consume the result.

```bash
docker compose --profile gallery up --build   # fetch → pool → publish DATASET_DIR
docker compose --profile curator up --build    # then curate the published images
```

> The published tree symlinks back into `ARGUS_QUARRY_HOME/images`. For those links to
> resolve inside the curator/lens containers, mount `ARGUS_QUARRY_HOME` read-only there
> too, or run `export --copy`.

This repo has no compose file of its own. A compose file that runs the server
gives its container the suite's discovery labels, so argus-iris can list it and
other services can ask for it by name:

```yaml
services:
  quarry:
    image: ghcr.io/smk762/argus-quarry
    environment:
      ARGUS_PEER: quarry          # repeats the label, so /health can report it
    labels:
      argus.peer: quarry
      argus.service: argus-quarry
      argus.health: /health
      argus.port: "8102"
```

Quarry calls no other Argus service and reads none of the suite's shared
settings (`~/.config/argus/suite.env`), so its container needs no suite-file
mount. Its own `QUARRY_*` variables stay in its environment.

## Sources

| Source | Status |
|---|---|
| Wikimedia Commons | **Phase 1 (implemented)** |
| Library of Congress, Smithsonian, Rijksmuseum, LAC (Karsh allow-list) | Phase 2 |
| Europeana, Flickr Commons (strict per-record rights) | Phase 3 |
| PD12M, Megalith-10m | **Archives (implemented)**: searched locally, landed by slice |

New sources register in `downloaders/` behind a common `Downloader` contract, so
adding one never touches ingest, storage, or export.

## Development

```bash
make lint     # ruff
make test     # pytest
make check    # lint + test + build
```

The hosted demo lives in `web/` (Next.js static export). `make pages` builds it into `web/out/`
from the committed tape in `web/public/tape/`. To re-record the tape (talks to Wikimedia Commons):

```bash
uv run --no-sync python scripts/record_tape.py record --subjects docs/demo/subjects.yaml --limit 10 --fresh
uv run --no-sync python scripts/record_tape.py build
```

`.github/workflows/pages.yml` deploys it to Cloudflare Pages from every `dev` commit that passes CI.

## Related projects

- [**argus-studio**](https://github.com/smk762/argus-studio) — the suite's Next.js web UI (captioning + `/curate`).
- [**argus-curator**](https://github.com/smk762/argus-curator) — training-suitability scoring, near-dup dedup, face clustering.
- [**argus-lens**](https://github.com/smk762/argus-lens) — intent-aware, multi-model captioning.

## Licence

MIT — see [LICENSE](LICENSE). Note: the MIT licence covers *this software*, not
the images it downloads. Image licences are recorded per-record and enforced at
ingest.
