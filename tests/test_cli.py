from __future__ import annotations

from typer.testing import CliRunner

from argus_quarry.cli import app

runner = CliRunner()


def test_subjects_command_lists_all_categories():
    result = runner.invoke(app, ["subjects"])
    assert result.exit_code == 0
    assert "Albert_Einstein" in result.stdout
    # a subject from each non-identity category shows up too
    assert "wardrobe" in result.stdout
    assert "setting" in result.stdout
    assert "concept" in result.stdout


def test_subjects_command_category_filter():
    result = runner.invoke(app, ["subjects", "--category", "identity"])
    assert result.exit_code == 0
    assert "Albert_Einstein" in result.stdout
    assert "wardrobe" not in result.stdout


def test_people_alias_still_works():
    result = runner.invoke(app, ["people"])
    assert result.exit_code == 0
    assert "Albert_Einstein" in result.stdout


def test_stats_on_empty_db(tmp_path, monkeypatch):
    monkeypatch.setenv("QUARRY_HOME", str(tmp_path / "quarry"))
    result = runner.invoke(app, ["stats"])
    assert result.exit_code == 0
    assert "Photographs:" in result.stdout


def test_a_pool_that_cant_be_read_safely_is_an_error_not_a_read_write_open(tmp_path, monkeypatch):
    """Issue #87: `ProvenanceUnavailable` (locked, or a hot WAL on a :ro mount) must not fall back to read-write."""
    from argus_quarry.store import ProvenanceStore, ProvenanceUnavailable

    _landed_pool(tmp_path / "quarry")
    monkeypatch.setenv("QUARRY_HOME", str(tmp_path / "quarry"))
    opened: list[str] = []
    real_init = ProvenanceStore.__init__

    def _spy(self, db_path, **kw):
        real_init(self, db_path, **kw)
        opened.append(self.open_mode)

    def _unavailable(cls, db_path):
        raise ProvenanceUnavailable("has an un-checkpointed WAL")

    monkeypatch.setattr(ProvenanceStore, "__init__", _spy)
    monkeypatch.setattr(ProvenanceStore, "open_readable", classmethod(_unavailable))
    for cmd in (["stats"], ["list"], ["verify"]):
        result = runner.invoke(app, cmd)
        assert result.exit_code == 1, (cmd, result.output)
        assert "un-checkpointed WAL" in result.output
    assert "read_write" not in opened, f"read path opened read-write: {opened}"


def _landed_pool(home):
    """A pool with one landed photo, its file then overwritten with other (valid) image bytes."""
    from conftest import FakeNet, make_image_bytes, make_record

    from argus_quarry.config import QuarryConfig
    from argus_quarry.ingest import IngestEngine
    from argus_quarry.store import ProvenanceStore

    cfg = QuarryConfig(home=home)
    cfg.ensure_dirs()
    url = "https://img/a.jpg"
    with ProvenanceStore(cfg.db_path) as store:
        out = IngestEngine(cfg, store, FakeNet(assets={url: make_image_bytes(seed=1)})).ingest_record(make_record(url))
    path = cfg.images_dir / "identity" / "Albert_Einstein" / out.filename
    return cfg, url, path


def test_verify_passes_a_clean_pool(tmp_path, monkeypatch):
    _landed_pool(tmp_path / "quarry")
    monkeypatch.setenv("QUARRY_HOME", str(tmp_path / "quarry"))
    result = runner.invoke(app, ["verify"])
    assert result.exit_code == 0 and "ok=1" in result.stdout


def test_verify_fails_and_repair_marks_a_sha_mismatch(tmp_path, monkeypatch):
    from conftest import make_image_bytes

    from argus_quarry.store import ProvenanceStore

    cfg, url, path = _landed_pool(tmp_path / "quarry")
    path.write_bytes(make_image_bytes(seed=2))  # decodes fine, but not the recorded bytes
    monkeypatch.setenv("QUARRY_HOME", str(cfg.home))
    result = runner.invoke(app, ["verify"])
    assert result.exit_code == 1 and "sha_mismatch=1" in result.stdout
    assert runner.invoke(app, ["verify", "--repair"]).exit_code == 0
    with ProvenanceStore(cfg.db_path) as store:
        assert store.get_by_remote_url(url).status == "failed"


def test_verify_does_not_open_a_filename_outside_the_pool(tmp_path, monkeypatch):
    import sqlite3

    from conftest import make_image_bytes

    cfg, _url, path = _landed_pool(tmp_path / "quarry")
    outside = cfg.home / "outside.jpg"
    outside.write_bytes(make_image_bytes(seed=9))
    con = sqlite3.connect(cfg.db_path)
    con.execute("UPDATE photographs SET filename = ?", ("../../../outside.jpg",))
    con.commit()
    con.close()
    path.unlink()
    monkeypatch.setenv("QUARRY_HOME", str(cfg.home))
    result = runner.invoke(app, ["verify"])
    assert result.exit_code == 1 and "missing=1" in result.stdout
    assert outside.is_file()


def test_museum_rate_flag_overrides_a_configured_rate(tmp_path, monkeypatch):
    from argus_quarry.archives import museum as mu
    from argus_quarry.config import QuarryConfig, SourceRate

    cfg = QuarryConfig(home=tmp_path / "q")
    cfg.rates[mu.MET_RATE_SOURCE] = SourceRate(rate_per_sec=8, burst=8)
    monkeypatch.setattr(QuarryConfig, "from_env", staticmethod(lambda: cfg))

    def stop(*_a, **_k):
        raise LookupError("stopped before harvest")

    monkeypatch.setattr("argus_quarry.archives.get_archive", stop)
    kept = runner.invoke(app, ["archives", "museum", "pd12m"])
    assert kept.exit_code == 2 and cfg.rates[mu.MET_RATE_SOURCE].rate_per_sec == 8
    overridden = runner.invoke(app, ["archives", "museum", "pd12m", "--rate", "0.5"])
    assert overridden.exit_code == 2 and cfg.rates[mu.MET_RATE_SOURCE].rate_per_sec == 0.5


def _serve(monkeypatch, *args: str):
    """Run ``serve`` with uvicorn stubbed out: the host it binds and what ``create_app`` was told."""
    import sys
    import types

    import argus_quarry.server as server

    seen: dict = {}
    uvicorn = types.ModuleType("uvicorn")  # not a dev dependency: serve only needs its run()
    monkeypatch.setitem(sys.modules, "uvicorn", uvicorn)
    real = server.create_app

    def create_app(**kw):
        seen["create_app"] = kw
        return real(**kw)

    monkeypatch.setattr(server, "create_app", create_app)
    uvicorn.run = lambda _app, host, port: seen.update(host=host, port=port)
    result = runner.invoke(app, ["serve", *args])
    return result, seen


def test_serve_binds_loopback_by_default_and_writes_stay_closed_without_a_token(monkeypatch, tmp_path):
    """Loopback is the default bind. Writes still need the token there, unless --open-without-token."""
    from argus_cortex import settings

    empty = tmp_path / "empty.env"
    empty.write_text("")
    empty.chmod(0o600)
    monkeypatch.setenv(settings.ENV_FILE_VAR, str(empty))
    monkeypatch.delenv("ARGUS_QUARRY_API_TOKEN", raising=False)
    monkeypatch.setenv("QUARRY_HOME", str(tmp_path / "q"))

    def shown(result) -> str:
        return result.output + (result.stderr or "")

    result, seen = _serve(monkeypatch)
    assert result.exit_code == 0, shown(result)
    assert seen["host"] == "127.0.0.1" and seen["create_app"]["open_without_token"] is False
    assert "ARGUS_QUARRY_API_TOKEN is not set" in shown(result)

    result, seen = _serve(monkeypatch, "--open-without-token")
    assert result.exit_code == 0, shown(result)
    assert seen["create_app"]["open_without_token"] is True
    assert "is not set" not in shown(result)

    result, seen = _serve(monkeypatch, "--host", "0.0.0.0", "--open-without-token")
    assert result.exit_code == 2
    assert "--open-without-token applies only to a loopback --host" in shown(result)

    result, seen = _serve(monkeypatch, "--host", "0.0.0.0")
    assert seen["host"] == "0.0.0.0" and seen["create_app"]["open_without_token"] is False
    assert "ARGUS_QUARRY_API_TOKEN is not set" in shown(result)

    monkeypatch.setenv("ARGUS_QUARRY_API_TOKEN", "t" * 40)
    result, _ = _serve(monkeypatch, "--host", "0.0.0.0")
    assert "is not set" not in shown(result)
