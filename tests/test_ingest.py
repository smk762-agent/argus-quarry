from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from conftest import FakeNet, make_exif_jpeg, make_image_bytes, make_record

from argus_quarry.ingest import BudgetReached, IngestEngine, fetch
from argus_quarry.store import ProvenanceStore


def test_ingest_lands_and_is_idempotent(config):
    url = "https://img/einstein.jpg"
    net = FakeNet(assets={url: make_image_bytes(seed=1)})
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, net)
        out = engine.ingest_record(make_record(url))
        assert out.status == "complete"
        landed = config.images_dir / "identity" / "Albert_Einstein" / out.filename
        assert landed.exists()
        assert store.total_bytes() == out.file_size

        # Rerun: same remote_url already complete -> skipped, no second download.
        out2 = engine.ingest_record(make_record(url))
        assert out2.status == "skipped"
        assert net.downloads == [url]


def test_non_jpeg_formats_land_under_their_real_suffix(config):
    """A TIFF/GIF/WebP is re-encoded to PNG, never landed with TIFF bytes under a .jpg name."""
    from PIL import Image

    urls = {
        "https://img/a.tiff": make_image_bytes(seed=11, fmt="TIFF"),
        "https://img/b.gif": make_image_bytes(seed=12, fmt="GIF"),
        "https://img/c.webp": make_image_bytes(seed=13, fmt="WEBP"),
        "https://img/d.jpeg": make_image_bytes(seed=14),
        "https://img/e": make_image_bytes(seed=15, fmt="PNG"),  # no suffix in the URL
    }
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, FakeNet(assets=urls))
        landed = {}
        for url in urls:
            out = engine.ingest_record(make_record(url))
            assert out.status == "complete", out
            landed[url] = config.images_dir / "identity" / "Albert_Einstein" / out.filename
    for url, path in landed.items():
        with Image.open(path) as im:
            assert {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}[path.suffix] == im.format, (url, path)
    assert landed["https://img/a.tiff"].suffix == ".png" and landed["https://img/d.jpeg"].suffix == ".jpeg"
    assert landed["https://img/e"].suffix == ".png"


def test_retried_row_lands_where_its_db_row_says(config):
    """A failed row reused by a later record keeps its category/subject, so the file is findable,
    and the file's name carries the same subject as the folder it lands in."""
    url = "https://img/retry.jpg"
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, FakeNet(assets={}))  # first attempt fails: no asset
        assert engine.ingest_record(make_record(url, subject="First", category="identity")).status == "failed"
        engine.net = FakeNet(assets={url: make_image_bytes(seed=21)})
        out = engine.ingest_record(make_record(url, subject="Second", category="setting"))
        assert out.status == "complete"
        row = store.get_photograph(out.photo_id)
        assert (config.images_dir / row.category / row.subject / row.filename).is_file()
        assert row.subject == "First" and row.filename.startswith("first_"), row.filename


def test_short_hash_filename_collision_does_not_overwrite(config, monkeypatch):
    import argus_quarry.ingest as ingest

    real = ingest._sha256_file
    monkeypatch.setattr(ingest, "_sha256_file", lambda p: "deadbeef" + real(p)[8:])  # same 8-char prefix
    urls = {"https://img/x1.jpg": make_image_bytes(seed=31), "https://img/x2.jpg": make_image_bytes(seed=32)}
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, FakeNet(assets=urls))
        outs = [engine.ingest_record(make_record(u)) for u in urls]
    assert [o.status for o in outs] == ["complete", "complete"]
    assert outs[0].filename != outs[1].filename
    assert all((config.images_dir / "identity" / "Albert_Einstein" / o.filename).is_file() for o in outs)


def test_exact_duplicate_bytes_are_deduped(config):
    data = make_image_bytes(seed=7)
    a, b = "https://img/a.jpg", "https://img/b.jpg"
    net = FakeNet(assets={a: data, b: data})
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, net)
        assert engine.ingest_record(make_record(a)).status == "complete"
        dup = engine.ingest_record(make_record(b))
        assert dup.status == "duplicate"
        # Only one file physically landed.
        files = list((config.images_dir / "identity" / "Albert_Einstein").glob("*"))
        assert len(files) == 1
        # The duplicate's own provenance is kept on its row (DESIGN §5): only its file is dropped.
        row = store.get_by_remote_url(b)
        assert row.status == "duplicate" and row.sha256 is None
        assert (row.source_url, row.licence) == (make_record(b).source_url, "PD")
        # It landed no bytes, so it has no file_size and counts nothing against the budget (DESIGN §5, §7).
        assert row.file_size is None
        assert store.total_bytes() == store.get_by_remote_url(a).file_size
        assert engine.pool_bytes == store.total_bytes()


def test_a_matching_phash_never_dedups(config, monkeypatch):
    """phash is informational only: different bytes with the same phash both land (near-dup is curator's)."""
    import argus_quarry.ingest as ingest

    monkeypatch.setattr(ingest, "_compute_phash", lambda _im: "ffffffffffffffff")
    a, b = "https://img/a.jpg", "https://img/b.jpg"
    net = FakeNet(assets={a: make_image_bytes(seed=1), b: make_image_bytes(seed=2)})
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, net)
        assert engine.ingest_record(make_record(a)).status == "complete"
        assert engine.ingest_record(make_record(b)).status == "complete"
        rows = list(store.iter_photographs(status="complete"))
    assert len(rows) == 2 and {r.phash for r in rows} == {"ffffffffffffffff"}


def test_non_identity_lands_under_category_subfolder(config):
    url = "https://img/red_dress.jpg"
    net = FakeNet(assets={url: make_image_bytes(seed=11)})
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, net)
        out = engine.ingest_record(make_record(url, subject="Red_dress", category="wardrobe"))
        assert out.status == "complete"
        landed = config.images_dir / "wardrobe" / "Red_dress" / out.filename
        assert landed.exists()
        row = store.get_by_remote_url(url)
        assert row.category == "wardrobe"
        assert row.subject == "Red_dress"


def test_non_free_licence_is_quarantined(config):
    url = "https://img/copyrighted.jpg"
    net = FakeNet(assets={url: make_image_bytes(seed=2)})
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, net)
        out = engine.ingest_record(make_record(url, licence="CC BY-SA 4.0"))
        assert out.status == "quarantined"
        assert net.downloads == []  # never fetched
        row = store.get_by_remote_url(url)
        assert row.status == "quarantined"


@pytest.mark.parametrize(
    ("raw", "stored", "status"),
    [
        ("Public domain", "PD", "complete"),
        ("CC0 1.0", "CC0", "complete"),
        ("All rights reserved", "All rights reserved", "quarantined"),  # the raw label, not a normalised one
        ("", "", "quarantined"),  # a blank label stays blank: nothing is invented for it
    ],
)
def test_stored_licence_is_the_value_the_gate_vetted(config, raw, stored, status):
    """A landed row records the canonical licence the gate accepted; a quarantined one keeps the raw label."""
    url = "https://img/vetted.jpg"
    net = FakeNet(assets={url: make_image_bytes(seed=5)})
    with ProvenanceStore(config.db_path) as store:
        out = IngestEngine(config, store, net).ingest_record(make_record(url, licence=raw))
        assert out.status == status
        assert store.get_by_remote_url(url).licence == stored


def test_megapixel_cap_downscales(config):
    config.max_megapixels = 0.05  # force a downscale of a 256x256 (0.065 MP) image
    url = "https://img/big.jpg"
    net = FakeNet(assets={url: make_image_bytes(size=256, seed=3)})
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, net)
        out = engine.ingest_record(make_record(url))
        assert out.status == "complete"
        row = store.get_by_sha256(store.get_by_remote_url(url).sha256)
        assert (row.width * row.height) / 1_000_000 <= config.max_megapixels + 1e-6


def test_budget_stops_run_cleanly(config):
    data = make_image_bytes(seed=4)
    config.max_total_bytes = len(data)  # room for ~one file
    a, b = "https://img/a.jpg", "https://img/b.jpg"
    net = FakeNet(assets={a: data, b: make_image_bytes(seed=5)})
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, net)
        summary = fetch(engine, [make_record(a), make_record(b, year=1930)])
        assert summary.budget_reached is True
        assert summary.complete == 1
        # The second candidate is left resumable.
        assert store.get_by_remote_url(b).status == "pending"


def test_budget_reached_raises_when_pool_full(config):
    config.max_total_bytes = 10
    url = "https://img/a.jpg"
    net = FakeNet(assets={url: make_image_bytes(seed=6)})
    with ProvenanceStore(config.db_path) as store:
        # Seed the pool over the cap.
        engine = IngestEngine(config, store, net)
        engine._pool_bytes = 100
        try:
            engine.ingest_record(make_record(url))
            raise AssertionError("expected BudgetReached")
        except BudgetReached:
            pass


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("subject", "../../escaped"),
        ("subject", "AC/DC"),
        ("subject", ".."),
        ("category", "../outside"),
        ("category", "a\\b"),
        ("source", "../../evil"),
    ],
)
def test_unsafe_path_component_is_refused_before_anything_lands(config, field, value):
    """A category/subject/source that isn't one path component never writes outside the pool (or anywhere)."""
    url = "https://img/unsafe.jpg"
    net = FakeNet(assets={url: make_image_bytes(seed=41)})
    with ProvenanceStore(config.db_path) as store:
        out = IngestEngine(config, store, net).ingest_record(make_record(url, **{field: value}))
        assert out.status == "failed" and out.reason.startswith(f"unsafe_{field}=")
        assert store.get_by_remote_url(url) is None  # no DB row either
    assert net.downloads == []
    home = config.images_dir.parent
    landed = [p for p in home.parent.rglob("*") if p.is_file() and p.suffix in {".jpg", ".png"}]
    assert landed == []


@pytest.mark.parametrize("error", ["gone", "size_cap"])
def test_a_dead_download_leaves_no_partial_in_the_cache(config, error):
    from argus_quarry.net import RemoteGone, SizeCapExceeded

    class PartialThenFail(FakeNet):
        def download(self, url, dest, *, source="default", max_bytes=None):
            dest.with_suffix(dest.suffix + ".part").write_bytes(b"partial")
            dest.write_bytes(b"stale temp")
            raise RemoteGone(url, 404) if error == "gone" else SizeCapExceeded(10)

    with ProvenanceStore(config.db_path) as store:
        out = IngestEngine(config, store, PartialThenFail()).ingest_record(make_record("https://img/x.jpg"))
    assert out.status == ("failed" if error == "gone" else "oversize")
    assert list(config.cache_dir.iterdir()) == []


def _real_net(config, assets: dict[str, bytes], hits: list[str]):
    """A real NetClient over a mock transport, so max_bytes is enforced by the actual stream."""
    import httpx

    from argus_quarry.net import NetClient

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(str(request.url))
        return httpx.Response(200, content=assets[str(request.url)])

    return NetClient(config, client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_a_download_over_max_file_bytes_is_aborted_and_marked_oversize(config):
    url = "https://img/huge.jpg"
    data = make_image_bytes(256, seed=5)
    config.max_file_bytes = len(data) // 2
    hits: list[str] = []
    with ProvenanceStore(config.db_path) as store:
        out = IngestEngine(config, store, _real_net(config, {url: data}, hits)).ingest_record(make_record(url))
        row = store.get_by_remote_url(url)
        assert store.total_bytes() == 0  # nothing landed, nothing counted against the budget
    assert out.status == "oversize" and "max_file_bytes" in out.reason
    assert row.status == "oversize" and row.file_size > config.max_file_bytes  # bytes seen, a lower bound
    assert not list(config.images_dir.rglob("*.jpg")) and list(config.cache_dir.iterdir()) == []


def test_an_oversize_row_is_skipped_until_the_cap_is_raised(config):
    url = "https://img/huge.jpg"
    data = make_image_bytes(256, seed=5)
    config.max_file_bytes = len(data) // 2
    hits: list[str] = []
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, _real_net(config, {url: data}, hits))
        assert engine.ingest_record(make_record(url)).status == "oversize"
        again = engine.ingest_record(make_record(url))
        assert again.status == "skipped" and again.reason == "oversize" and len(hits) == 1  # not re-downloaded
        config.max_file_bytes = len(data) * 2
        assert engine.ingest_record(make_record(url)).status == "complete"


@pytest.mark.parametrize("cap", [0, 10**9])
def test_a_file_under_the_cap_or_with_no_cap_lands(config, cap):
    url = "https://img/a.jpg"
    config.max_file_bytes = cap
    with ProvenanceStore(config.db_path) as store:
        out = IngestEngine(config, store, _real_net(config, {url: make_image_bytes(seed=3)}, [])).ingest_record(
            make_record(url)
        )
    assert out.status == "complete"


def test_max_file_mb_from_env(monkeypatch, tmp_path):
    from argus_quarry.config import QuarryConfig

    monkeypatch.setenv("QUARRY_HOME", str(tmp_path))
    monkeypatch.setenv("QUARRY_MAX_FILE_MB", "2.5")
    assert QuarryConfig.from_env().max_file_bytes == int(2.5 * 1024 * 1024)
    monkeypatch.setenv("QUARRY_MAX_FILE_MB", "0")
    assert QuarryConfig.from_env().max_file_bytes == 0
    monkeypatch.delenv("QUARRY_MAX_FILE_MB")
    assert QuarryConfig.from_env().max_file_bytes == 100 * 1024 * 1024
    # Negative would abort every download while ingest read it as unlimited and retried forever.
    monkeypatch.setenv("QUARRY_MAX_FILE_MB", "-1")
    with pytest.raises(ValueError):
        QuarryConfig.from_env()


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "-1"])
def test_max_megapixels_refuses_nan_infinity_and_negatives(monkeypatch, tmp_path, value):
    """NaN compares false against every size, so it would silently disable the resolution cap."""
    from argus_quarry.config import QuarryConfig

    monkeypatch.setenv("QUARRY_HOME", str(tmp_path))
    monkeypatch.setenv("QUARRY_MAX_MEGAPIXELS", value)
    with pytest.raises(ValueError):
        QuarryConfig.from_env()


def test_max_megapixels_zero_means_no_cap(monkeypatch, tmp_path):
    from argus_quarry.config import QuarryConfig

    monkeypatch.setenv("QUARRY_HOME", str(tmp_path))
    monkeypatch.setenv("QUARRY_MAX_MEGAPIXELS", "0")
    assert QuarryConfig.from_env().max_megapixels == 0


def test_max_gb_from_env(monkeypatch, tmp_path):
    from argus_quarry.config import QuarryConfig

    monkeypatch.setenv("QUARRY_HOME", str(tmp_path))
    assert QuarryConfig.from_env().max_total_bytes == 40 * 1024**3  # unset is the default ceiling, not unlimited
    # 0 means unlimited, not a ceiling of nothing: ingest's budget check skips a cap of 0.
    monkeypatch.setenv("QUARRY_MAX_GB", "0")
    assert QuarryConfig.from_env().max_total_bytes == 0
    # A negative ceiling would stop every run before its first file.
    monkeypatch.setenv("QUARRY_MAX_GB", "-1")
    with pytest.raises(ValueError):
        QuarryConfig.from_env()


def test_an_unsafe_subject_on_a_record_reusing_a_row_is_still_refused(config):
    """A rerun record whose subject climbs out must not reach the pool filename, even when its row exists."""
    url = "https://img/reused.jpg"
    net = FakeNet(assets={url: make_image_bytes(seed=43)})
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, net)
        pid = engine._insert_pending(make_record(url), engine._upsert_subject(make_record(url)), "PD")
        store.set_status(pid, "failed")  # a retryable row with a safe subject
        out = engine.ingest_record(make_record(url, subject="../../escaped"))
        assert out.status == "failed" and out.reason.startswith("unsafe_subject=")
    home = config.images_dir.parent
    outside = [p for p in home.parent.rglob("*.jpg") if not p.resolve().is_relative_to(config.images_dir.resolve())]
    assert outside == []


def _land(config, data: bytes, url: str = "https://img/exif.jpg"):
    net = FakeNet(assets={url: data})
    with ProvenanceStore(config.db_path) as store:
        outcome = IngestEngine(config, store, net).ingest_record(make_record(url))
        assert outcome.status == "complete"
        return store.get_by_remote_url(url)


def test_exif_date_time_original_is_recorded_as_the_capture_date(config):
    row = _land(config, make_exif_jpeg(original="1998:07:14 09:30:05", offset="+02:00"))
    assert row.captured_at == "1998-07-14T09:30:05+02:00"
    assert row.captured_at_source == "exif"


def test_the_capture_date_survives_a_downscale(config):
    config.max_megapixels = 0.05  # the re-encode drops EXIF, so it must be read before
    row = _land(config, make_exif_jpeg(original="2004:01:02 03:04:05"))
    assert row.captured_at == "2004-01-02T03:04:05" and row.captured_at_source == "exif"


@pytest.mark.parametrize(
    "exif",
    [
        {},  # no EXIF date at all
        {"modified": "2020:01:01 00:00:00"},  # only the file-modified time: not a capture
        {"original": "0000:00:00 00:00:00"},  # an unset camera clock
        {"original": "    :  :     :  :  "},
        {"original": "2001:13:40 25:00:00"},  # not a date
        {"original": "1700:01:01 00:00:00"},  # before photography
        {"original": "2999:01:01 00:00:00"},  # the future
        {"original": f"{datetime.now(UTC) + timedelta(days=30):%Y:%m:%d %H:%M:%S}"},  # later this year or next
    ],
)
def test_no_trustworthy_exif_date_records_no_capture_date(config, exif):
    row = _land(config, make_exif_jpeg(**exif))
    assert row.captured_at is None and row.captured_at_source is None


def test_a_malformed_offset_keeps_the_date_without_it(config):
    row = _land(config, make_exif_jpeg(original="1985:06:01 12:00:00", offset="Z"))
    assert row.captured_at == "1985-06-01T12:00:00"


@pytest.mark.parametrize(
    ("make", "model", "medium"),
    [
        ("Canon", "Canon EOS 5D Mark II", "digital"),
        ("Apple", "iPhone 8", "digital"),
        ("Nikon", "Nikon SUPER COOLSCAN 9000 ED", "scan"),
        ("EPSON", "Perfection V800/V850", "scan"),
        ("NORITSU KOKI", "EZ Controller", "scan"),
    ],
)
def test_the_exif_device_is_recorded_with_its_capture_medium(config, make, model, medium):
    row = _land(config, make_exif_jpeg(make=make, model=model))
    assert (row.camera_make, row.camera_model, row.capture_medium) == (make, model, medium)


@pytest.mark.parametrize(
    ("exif", "make"),
    [
        ({}, None),  # no EXIF at all: many scans carry none
        ({"original": "1999:01:01 00:00:00"}, None),  # a date but no device
        ({"make": "Canon"}, "Canon"),  # a maker alone names no device
        ({"make": "  ", "model": "\x00\x00 "}, None),  # padding only
    ],
)
def test_a_file_naming_no_device_records_an_unknown_medium_never_digital(config, exif, make):
    row = _land(config, make_exif_jpeg(**exif))
    assert (row.camera_make, row.camera_model, row.capture_medium) == (make, None, None)


@pytest.mark.parametrize(
    ("make", "model", "source"),
    [
        ("Nikon", "Nikon SUPER COOLSCAN 9000 ED", "exif-scan"),  # a scanner's date is the scan's
        ("Canon", "Canon EOS 5D Mark II", "exif"),
        ("", "", "exif"),  # no device named: the date is not known to be a scan's
    ],
)
def test_a_scanners_exif_date_is_kept_but_labelled_exif_scan(config, make, model, source):
    exif = {"original": "2011:05:06 07:08:09", **({"make": make, "model": model} if make else {})}
    row = _land(config, make_exif_jpeg(**exif))
    assert row.captured_at == "2011-05-06T07:08:09" and row.captured_at_source == source


def test_the_capture_device_survives_a_downscale(config):
    config.max_megapixels = 0.05  # the re-encode drops EXIF, so it must be read before
    row = _land(config, make_exif_jpeg(make="HP", model="HP Scanjet G4050"))
    assert row.camera_model == "HP Scanjet G4050" and row.capture_medium == "scan"


def test_an_image_over_the_decode_ceiling_is_refused_before_it_is_decoded(config, monkeypatch):
    from PIL import ImageFile

    import argus_quarry.ingest as ingest

    def no_decode(self):
        raise AssertionError("decoded an image over the ceiling")

    monkeypatch.setattr(ingest, "MAX_DECODE_PIXELS", 100)  # the 256x256 test image declares 65,536
    monkeypatch.setattr(ImageFile.ImageFile, "load", no_decode)
    url = "https://img/bomb.jpg"
    with ProvenanceStore(config.db_path) as store:
        out = IngestEngine(config, store, FakeNet(assets={url: make_image_bytes(seed=41)})).ingest_record(
            make_record(url)
        )
    assert out.status == "failed" and "decode ceiling" in out.reason


def test_a_jpeg_over_the_megapixel_cap_is_never_decoded_at_full_size(config, monkeypatch):
    """The byte cap bounds the compressed file, not its decode: a JPEG to be shrunk is decoded at reduced scale."""
    from PIL import JpegImagePlugin

    decoded: list[tuple[int, int]] = []
    real_load = JpegImagePlugin.JpegImageFile.load

    def load(self):
        decoded.append(self.size)
        return real_load(self)

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "load", load)
    config.max_megapixels = 0.005  # a 256x256 (65,536 px) JPEG is capped to ~70x70
    url = "https://img/big.jpg"
    with ProvenanceStore(config.db_path) as store:
        out = IngestEngine(config, store, FakeNet(assets={url: make_image_bytes(seed=43)})).ingest_record(
            make_record(url)
        )
    assert out.status == "complete"
    assert decoded and max(w * h for w, h in decoded) < 256 * 256


@pytest.mark.parametrize("same_bytes", [True, False])
def test_a_file_already_at_the_full_hash_name_is_reused_only_if_it_holds_the_same_bytes(
    config, monkeypatch, same_bytes
):
    import argus_quarry.ingest as ingest

    real = ingest._sha256_file
    monkeypatch.setattr(ingest, "_sha256_file", lambda p: "deadbeef" + real(p)[8:])  # every file shares a short name
    first, second = make_image_bytes(seed=51), make_image_bytes(seed=52)
    urls = {"https://img/a.jpg": first, "https://img/b.jpg": second}
    folder = config.images_dir / "identity" / "Albert_Einstein"
    folder.mkdir(parents=True)
    probe = folder / "probe"
    probe.write_bytes(second)
    full = f"albert_einstein_1921_commons_{ingest._sha256_file(probe)}.jpg"
    probe.unlink()
    (folder / full).write_bytes(second if same_bytes else b"someone else's file")
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, FakeNet(assets=urls))
        outs = [engine.ingest_record(make_record(u)) for u in urls]
    if same_bytes:  # an orphan of these very bytes: reused
        assert [o.status for o in outs] == ["complete", "complete"] and outs[1].filename == full
    else:  # something else under that name: never overwritten
        assert [o.status for o in outs] == ["complete", "failed"] and "holds other bytes" in outs[1].reason
        assert (folder / full).read_bytes() == b"someone else's file"


def test_a_short_name_orphan_of_the_same_bytes_is_reused(config):
    url = "https://img/orphan.jpg"
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, FakeNet(assets={url: make_image_bytes(seed=61)}))
        first = engine.ingest_record(make_record(url))
        assert first.status == "complete"
        folder = config.images_dir / "identity" / "Albert_Einstein"
        short = folder / first.filename
        assert short.is_file()
        store._conn.execute(
            "UPDATE photographs SET status = 'downloading', filename = NULL, sha256 = NULL, file_size = NULL WHERE id = ?",
            (first.photo_id,),
        )
        store._conn.commit()
        again = engine.ingest_record(make_record(url))
    names = sorted(p.name for p in folder.iterdir())
    assert again.status == "complete" and again.filename == first.filename
    assert names == [first.filename]


def test_fetch_summary_counts_only_outcome_statuses():
    from argus_quarry.ingest import FetchSummary, IngestOutcome

    summary = FetchSummary()
    summary.record(IngestOutcome(status="complete"))
    assert summary.complete == 1
    for status in ("budget_reached", "typo"):
        with pytest.raises(ValueError, match="unknown ingest outcome status"):
            summary.record(IngestOutcome(status=status))
    assert summary.budget_reached is False


class _GoneNet(FakeNet):
    """FakeNet whose ``gone`` URLs answer 404 and whose ``broken`` URLs fail like a dropped connection."""

    def __init__(self, assets, gone=(), broken=()):
        super().__init__(assets=assets)
        self.gone, self.broken = set(gone), set(broken)

    def resolve_redirect(self, url, *, source="default"):
        return url

    def download(self, url, dest, *, source="default", max_bytes=None):
        from argus_quarry.net import RemoteGone

        if url in self.gone:
            self.downloads.append(url)
            raise RemoteGone(url, 404)
        if url in self.broken:
            self.downloads.append(url)
            raise ConnectionError(f"reset by peer: {url}")
        return super().download(url, dest, source=source, max_bytes=max_bytes)


@pytest.mark.parametrize("prefer_alternates", [False, True])
def test_a_mirror_that_fails_in_transit_moves_on_to_the_next_candidate(config, prefer_alternates):
    from argus_quarry.models import Alternate

    primary, m1, m2 = "https://img/p.jpg", "https://mirror1/p.jpg", "https://mirror2/p.jpg"
    record = make_record(primary).model_copy(
        update={
            "alternates": [Alternate(remote_url=m1, rate_source="m1"), Alternate(remote_url=m2, rate_source="m2")],
            "prefer_alternates": prefer_alternates,
        }
    )
    net = _GoneNet({m2: make_image_bytes(seed=41)}, gone={primary}, broken={m1})
    with ProvenanceStore(config.db_path) as store:
        out = IngestEngine(config, store, net).ingest_record(record)
    assert out.status == "complete", out
    assert out.fetched_from == m2


def test_a_primary_that_fails_in_transit_never_falls_back_to_a_mirror(config):
    """The primary's answer could have been the owner's 403: with no answer, no mirror lands in its place."""
    from argus_quarry.models import Alternate

    primary, m1 = "https://img/q.jpg", "https://mirror1/q.jpg"
    record = make_record(primary).model_copy(update={"alternates": [Alternate(remote_url=m1, rate_source="m1")]})
    net = _GoneNet({m1: make_image_bytes(seed=42)}, broken={primary})
    with ProvenanceStore(config.db_path) as store:
        out = IngestEngine(config, store, net).ingest_record(record)
    assert out.status == "failed"
    assert net.downloads == [primary]


def test_a_retried_row_stores_the_licence_this_run_vetted(config):
    url = "https://img/relicensed.jpg"
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, FakeNet(assets={}))  # first attempt fails: no asset
        assert engine.ingest_record(make_record(url, licence="CC0 1.0")).status == "failed"
        engine.net = FakeNet(assets={url: make_image_bytes(seed=51)})
        out = engine.ingest_record(make_record(url, licence="Public domain"))
        assert out.status == "complete"
        assert store.get_photograph(out.photo_id).licence == "PD"


def test_a_retried_row_the_gate_now_refuses_keeps_the_raw_licence(config):
    url = "https://img/withdrawn.jpg"
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, FakeNet(assets={}))
        first = engine.ingest_record(make_record(url, licence="Public domain"))
        assert first.status == "failed"
        assert engine.ingest_record(make_record(url, licence="All rights reserved")).status == "quarantined"
        row = store.get_photograph(first.photo_id)
        assert (row.status, row.licence) == ("quarantined", "All rights reserved")


def test_a_recheck_finds_mirror_landed_rows_whose_owner_now_restricts_them(config):
    """0.4.0 / 0.5.0 landed a 403 photo from the mirror: the recheck asks each primary again and repairs those."""
    from argus_quarry.ingest import recheck_mirror_landed
    from argus_quarry.models import Alternate
    from argus_quarry.net import RemoteGone

    urls = {name: (f"https://img/{name}.jpg", f"https://mirror/{name}.jpg") for name in ("private", "deleted", "own")}
    net = _GoneNet({m: make_image_bytes(seed=60 + i) for i, (_p, m) in enumerate(urls.values())}, gone=set())
    net.assets[urls["own"][0]] = make_image_bytes(seed=70)
    with ProvenanceStore(config.db_path) as store:
        engine = IngestEngine(config, store, net)
        ids = {}
        for name, (primary, mirror) in urls.items():
            record = make_record(primary).model_copy(
                update={
                    "alternates": [Alternate(remote_url=mirror, rate_source="m")],
                    "prefer_alternates": name != "own",
                }
            )
            out = engine.ingest_record(record)
            assert out.status == "complete", out
            ids[name] = out.photo_id

        class _Owner(_GoneNet):
            def resolve_redirect(self, url, *, source="default"):
                if url == urls["private"][0]:
                    raise RemoteGone(url, 403)
                if url == urls["deleted"][0]:
                    raise RemoteGone(url, 404)
                return url

        found = recheck_mirror_landed(store, _Owner({}), repair=False)
        assert (found.checked, found.restricted, found.unknown) == (2, [ids["private"]], [])  # "own" came direct
        assert store.get_photograph(ids["private"]).status == "complete"  # a report changes nothing
        recheck_mirror_landed(store, _Owner({}), repair=True)
        assert [store.get_photograph(ids[n]).status for n in ("private", "deleted", "own")] == [
            "failed", "complete", "complete"
        ]  # fmt: skip
