from __future__ import annotations

import pytest
from conftest import FakeNet

from argus_quarry.downloaders.commons import API_URL, CommonsDownloader
from argus_quarry.models import Subject


def _canned_response() -> dict:
    return {
        "query": {
            "pages": {
                "1": {
                    "title": "File:Einstein_1921.jpg",
                    "imageinfo": [
                        {
                            "url": "https://upload.wikimedia.org/einstein_1921.jpg",
                            "descriptionurl": "https://commons.wikimedia.org/wiki/File:Einstein_1921.jpg",
                            "mime": "image/jpeg",
                            "width": 800,
                            "height": 600,
                            "size": 54321,
                            "extmetadata": {
                                "LicenseShortName": {"value": "Public domain"},
                                "Artist": {"value": '<a href="x">Ferdinand Schmutzer</a>'},
                                "DateTimeOriginal": {"value": "1921"},
                            },
                        }
                    ],
                },
                "2": {  # non-image (e.g. an SVG/PDF) -> skipped
                    "title": "File:Notes.pdf",
                    "imageinfo": [{"url": "https://x/notes.pdf", "mime": "application/pdf"}],
                },
            }
        }
    }


def test_commons_parses_imageinfo(config):
    net = FakeNet(json_by_url={API_URL: _canned_response()})
    dl = CommonsDownloader(config, net)
    records = list(dl.harvest(Subject(name="Albert Einstein", wikidata_id="Q937"), limit=10))

    assert len(records) == 1
    r = records[0]
    assert r.remote_url == "https://upload.wikimedia.org/einstein_1921.jpg"
    assert r.source == "commons"
    assert r.source_url.endswith("File:Einstein_1921.jpg")
    assert r.licence == "Public domain"
    assert r.photographer == "Ferdinand Schmutzer"  # HTML stripped
    assert r.year == 1921
    assert r.subject == "Albert_Einstein"
    assert r.category == "identity"
    assert r.wikidata_id == "Q937"


def test_commons_non_identity_subject_sets_category(config):
    net = FakeNet(json_by_url={API_URL: _canned_response()})
    dl = CommonsDownloader(config, net)
    records = list(dl.harvest(Subject(name="Red dress", category="wardrobe"), limit=10))
    assert len(records) == 1
    assert records[0].subject == "Red_dress"
    assert records[0].category == "wardrobe"


def test_commons_empty_response_yields_nothing(config):
    net = FakeNet(json_by_url={API_URL: {}})
    dl = CommonsDownloader(config, net)
    assert list(dl.harvest(Subject(name="Nobody"), limit=5)) == []


class PagedCommons(FakeNet):
    """Serves ``generator=search`` results per query, paged by ``gsroffset`` like the real API."""

    def __init__(self, hits_by_query: dict[str, list[str]]) -> None:
        super().__init__()
        self.hits_by_query = hits_by_query
        self.calls: list[dict] = []

    def get_json(self, url: str, *, params: dict | None = None, source: str = "default") -> dict:
        assert url == API_URL
        params = dict(params or {})
        self.calls.append(params)
        hits = self.hits_by_query.get(params["gsrsearch"], [])
        offset, size = int(params.get("gsroffset", 0)), int(params["gsrlimit"])
        assert size <= 50  # the API's per-request cap
        chunk = hits[offset : offset + size]
        # Page ids are not in rank order; ``index`` is the search rank.
        pages = {
            str(1000 - offset - i): {
                "index": offset + i + 1,
                "title": f"File:{name}.jpg",
                "imageinfo": [{"url": f"https://upload/{name}.jpg", "mime": "image/jpeg", "extmetadata": {}}],
            }
            for i, name in enumerate(chunk)
        }
        out: dict = {"query": {"pages": pages}} if pages else {}
        if offset + size < len(hits):
            out["continue"] = {"gsroffset": offset + size, "continue": "gsroffset||"}
        return out


def _names(records) -> list[str]:
    return [r.remote_url.removeprefix("https://upload/").removesuffix(".jpg") for r in records]


def test_commons_follows_continue_past_one_page(config):
    net = PagedCommons({"Albert Einstein": [f"e{i:03d}" for i in range(130)]})
    records = list(CommonsDownloader(config, net).harvest(Subject(name="Albert Einstein"), limit=120))
    assert _names(records) == [f"e{i:03d}" for i in range(120)]  # in search-rank order
    assert [c.get("gsroffset", 0) for c in net.calls] == [0, 50, 100]


def test_commons_stops_requesting_once_limit_is_met(config):
    net = PagedCommons({"Albert Einstein": [f"e{i:03d}" for i in range(500)]})
    records = list(CommonsDownloader(config, net).harvest(Subject(name="Albert Einstein"), limit=60))
    assert len(records) == 60 and len(net.calls) == 2


def test_commons_small_limit_requests_a_small_page(config):
    net = PagedCommons({"Albert Einstein": [f"e{i:03d}" for i in range(500)]})
    assert len(list(CommonsDownloader(config, net).harvest(Subject(name="Albert Einstein"), limit=5))) == 5
    assert [c["gsrlimit"] for c in net.calls] == [5]


def test_commons_searches_aliases_and_dedups_across_queries(config):
    net = PagedCommons({"Mark Twain": ["t1", "t2", "shared"], "Samuel Clemens": ["shared", "c1", "c2"]})
    subject = Subject(name="Mark Twain", aliases=["Samuel Clemens", "mark twain", " "])
    records = list(CommonsDownloader(config, net).harvest(subject, limit=10))
    assert _names(records) == ["t1", "t2", "shared", "c1", "c2"]
    assert [c["gsrsearch"] for c in net.calls] == ["Mark Twain", "Samuel Clemens"]  # repeat/blank alias dropped
    assert {r.subject for r in records} == {"Mark_Twain"}


def test_commons_aliases_are_not_searched_once_the_limit_is_met(config):
    net = PagedCommons({"Mark Twain": ["t1", "t2", "t3"], "Samuel Clemens": ["c1"]})
    subject = Subject(name="Mark Twain", aliases=["Samuel Clemens"])
    assert _names(CommonsDownloader(config, net).harvest(subject, limit=3)) == ["t1", "t2", "t3"]
    assert [c["gsrsearch"] for c in net.calls] == ["Mark Twain"]


def test_commons_stuck_continue_token_does_not_loop(config):
    class Stuck(FakeNet):
        calls = 0

        def get_json(self, url, *, params=None, source="default"):
            Stuck.calls += 1
            return {**_canned_response(), "continue": {"gsroffset": 50, "continue": "gsroffset||"}}

    records = list(CommonsDownloader(config, Stuck()).harvest(Subject(name="Albert Einstein"), limit=100))
    assert len(records) == 1 and Stuck.calls == 2


def test_commons_zero_limit_yields_nothing(config):
    net = PagedCommons({"Albert Einstein": ["e1", "e2"]})
    assert list(CommonsDownloader(config, net).harvest(Subject(name="Albert Einstein"), limit=0)) == []
    assert net.calls == []


def test_commons_reports_a_non_free_licence_instead_of_filtering_it(config):
    """Licence policy is ingest's alone: the downloader yields the candidate with its raw label."""
    resp = _canned_response()
    resp["query"]["pages"]["1"]["imageinfo"][0]["extmetadata"]["LicenseShortName"]["value"] = "CC BY-NC 4.0"
    records = list(CommonsDownloader(config, FakeNet(json_by_url={API_URL: resp})).harvest(Subject(name="X"), limit=10))
    assert [r.licence for r in records] == ["CC BY-NC 4.0"]


#: The ingest licence gate: only ingest may call (or import) these.
LICENCE_GATE = frozenset({"is_accepted_licence", "normalise_licence"})


def _licence_gate_names(source: str) -> set[str]:
    """Gate functions ``source`` reaches: imported by name, called bare, or via a module (``models.normalise_licence``)."""
    import ast

    tree = ast.parse(source)
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):  # licence.is_accepted_licence(...), lic.normalise_licence(...)
            names.add(node.attr)
    return names & LICENCE_GATE


@pytest.mark.parametrize(
    "source",
    [
        "from argus_quarry.models import is_accepted_licence",
        "from argus_quarry.models import normalise_licence as norm",
        "from argus_quarry import models\nmodels.is_accepted_licence(x)",
        "import argus_quarry.models as lic\nlic.normalise_licence(x)",
        "import argus_quarry.models\nargus_quarry.models.is_accepted_licence(x)",
    ],
)
def test_the_licence_gate_guard_sees_every_way_to_reach_the_gate(source):
    assert _licence_gate_names(source), source


def test_only_ingest_applies_licence_policy():
    """No downloader or archive reaches the licence gate's functions: they report, ingest decides."""
    from pathlib import Path

    import argus_quarry

    pkg = Path(argus_quarry.__file__).parent
    roots = [pkg / "downloaders", pkg / "archives"]
    for root in roots:
        assert root.is_dir(), root
    files = [*(roots[0]).rglob("*.py"), *(roots[1]).rglob("*.py")]
    assert files, "the licence-gate scan found no downloader or archive modules"
    for path in files:
        assert not _licence_gate_names(path.read_text()), f"{path.relative_to(pkg)} applies licence policy"


def test_a_year_after_this_one_in_a_title_is_a_number_not_a_date():
    from datetime import UTC, datetime

    from argus_quarry.downloaders.commons import _extract_year

    future = datetime.now(UTC).year + 1
    assert _extract_year(None, f"IMG_{future}.jpg") is None
    assert _extract_year(None, f"IMG_{future} harbour 1931.jpg") == 1931  # the next plausible year in the value
    assert _extract_year("1924:05:01 12:00:00", "1931.jpg") == 1924  # DateTimeOriginal first
