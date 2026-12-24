from __future__ import annotations

import pytest

from argus_quarry.models import (
    DEFAULT_CATEGORY,
    Person,
    Photograph,
    Subject,
    is_accepted_licence,
    normalise_category,
    normalise_licence,
    slugify_name,
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("CC0", "CC0"),
        ("CC0 1.0", "CC0"),
        ("Public domain", "PD"),
        ("PD-US", "PD"),
        ("PD-Art (PD-old-100)", "PD"),
        ("No known copyright restrictions", "PD"),
        ("CC BY-SA 4.0", None),
        ("https://creativecommons.org/publicdomain/mark/1.0/", "PD"),
        ("public domain or equivalent (Megalith-10m filter: Flickr PDM / CC-zero / Flickr Commons / US Gov)", "PD"),
        # negated / qualified labels name a free licence without granting it
        ("Not CC0", None),
        ("non-cc0", None),
        ("CC0 not applicable", None),
        ("formerly CC0, now CC BY-NC", None),
        ("not public domain in the US", None),
        ("public domain status unknown", None),
        # rightsstatements.org's restricted "No Copyright" statements grant nothing outright
        ("No Copyright", "PD"),
        ("No Copyright - Contractual Restrictions", None),
        ("No Copyright - Other Known Legal Restrictions", None),
        ("No Copyright - United States", None),
        ("No Copyright \u2013 Non-Commercial Use Only", None),
        ("no copyright (contractual restrictions apply)", None),
        ("Public domain, US only", None),
        # tokens match whole words only: "pd" is not in "updated"
        ("CC BY-SA, updated 2020", None),
        ("Proprietary (rpd licence)", None),
        # issue #40's three false accepts
        ("Copyrighted, updated 2019", None),
        ("CC BY-SA 4.0; GPDL", None),
        ("All rights reserved (see PDF)", None),
        ("All rights reserved", None),
        ("", None),
        (None, None),
    ],
)
def test_normalise_licence(raw, expected):
    assert normalise_licence(raw) == expected
    assert is_accepted_licence(raw) is (expected is not None)


def test_slugify_name():
    assert slugify_name("Albert Einstein") == "Albert_Einstein"
    assert slugify_name("  Marie   Curie ") == "Marie_Curie"
    assert slugify_name("Q.-name!!") == "Q_name"


def test_person_folder():
    # Person is kept as a backward-compatible alias of Subject.
    assert Person is Subject
    assert Person(name="Mark Twain").folder == "Mark_Twain"


def test_subject_category_and_query():
    # category defaults to identity and is normalised to lower-case.
    assert Subject(name="Mark Twain").category == DEFAULT_CATEGORY
    assert Subject(name="Red dress", category="Wardrobe").category == "wardrobe"

    # query falls back to the name, or uses an explicit search string.
    assert Subject(name="Kimono").query == "Kimono"
    assert Subject(name="Kimono", search="kimono garment").query == "kimono garment"

    # non-identity subjects still slugify to a folder name.
    assert Subject(name="Red dress", category="wardrobe").folder == "Red_dress"


@pytest.mark.parametrize(
    "raw,expected",
    [("Wardrobe", "wardrobe"), ("  Setting ", "setting"), ("", "identity"), (None, "identity")],
)
def test_normalise_category(raw, expected):
    assert normalise_category(raw) == expected


def test_subject_queries_put_the_primary_first_then_unique_aliases():
    from argus_quarry.models import Subject

    s = Subject(name="Mark Twain", aliases=["Samuel Clemens", "MARK TWAIN", "", "Samuel Clemens"])
    assert s.queries == ["Mark Twain", "Samuel Clemens"]
    assert Subject(name="Red dress", search="red dress fashion").queries == ["red dress fashion"]


def test_pre_0_2_aliases_stay_importable():
    import argus_quarry
    from argus_quarry.subjects import load_people

    assert argus_quarry.PortraitRecord is argus_quarry.SourceRecord and argus_quarry.Person is Subject
    assert callable(load_people)


@pytest.mark.parametrize(
    "url", ["file:///etc/passwd", "data:image/png;base64,AAAA", "ftp://host/a.jpg", "/srv/a.jpg", "https://", "img.jpg"]
)
def test_a_record_refuses_a_url_ingest_must_not_fetch(url):
    from pydantic import ValidationError

    from argus_quarry.models import Alternate, SourceRecord

    with pytest.raises(ValidationError, match="not an http"):
        SourceRecord(subject="x", remote_url=url, source="s", source_url="https://s", licence="PD")
    with pytest.raises(ValidationError, match="not an http"):
        Alternate(remote_url=url, rate_source="m")


def test_a_record_keeps_an_http_url_with_its_byte_range():
    from argus_quarry.models import Alternate

    url = "https://huggingface.co/x/resolve/abc/00000.tar#bytes=0-9"
    assert Alternate(remote_url=url, rate_source="m").remote_url == url


@pytest.mark.parametrize("field,value", [("captured_at_source", "exif_scan"), ("capture_medium", "Scan")])
def test_a_photograph_refuses_a_capture_label_outside_its_closed_set(field, value):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Photograph(
            subject_id=1, subject="A", source="commons", source_url="https://s/a", licence="CC0",
            remote_url="https://img/a.jpg", **{field: value},
        )  # fmt: skip


def test_the_exif_reader_and_the_model_share_one_set_of_media():
    from argus_quarry.exif import DIGITAL, SCAN
    from argus_quarry.models import CAPTURE_MEDIA

    assert {DIGITAL, SCAN} == CAPTURE_MEDIA


@pytest.mark.parametrize(
    "url",
    ["ht\ttp://host/a.jpg", "\x01http://host/a.jpg", "https://ho\nst/a.jpg", " https://host/a.jpg", "https://host/a b.jpg",
     "https://host/a.jpg\r", "https://host/\x7fa.jpg", "https://host/a b.jpg"],
)  # fmt: skip
def test_a_record_refuses_a_url_whose_parsed_form_differs_from_its_text(url):
    from argus_quarry.models import fetchable_url

    with pytest.raises(ValueError, match="control characters"):
        fetchable_url(url)


@pytest.mark.parametrize(
    "url",
    [
        r"http://evil.example\@good.example/",
        r"https://good.example\foo",
        r"https://good.example/a\b.jpg",
    ],
)
def test_a_record_refuses_a_url_with_a_backslash(url):
    from pydantic import ValidationError

    from argus_quarry.models import Alternate, SourceRecord, fetchable_url

    with pytest.raises(ValueError, match="backslash"):
        fetchable_url(url)
    with pytest.raises(ValidationError, match="backslash"):
        SourceRecord(subject="x", remote_url=url, source="s", source_url="https://s", licence="PD")
    with pytest.raises(ValidationError, match="backslash"):
        Alternate(remote_url=url, rate_source="m")


def test_a_blank_search_falls_back_to_the_name():
    for blank in ("", "   ", "\t\n"):
        s = Subject(name="Albert Einstein", search=blank)
        assert s.query == "Albert Einstein"
        assert s.queries == ["Albert Einstein"]
    assert Subject(name="Albert Einstein", search="  Einstein portrait ").query == "Einstein portrait"


def _record(**years):
    from argus_quarry.models import SourceRecord

    return SourceRecord(
        subject="Ada_Lovelace",
        remote_url="https://upload.wikimedia.org/a.jpg",
        source="commons",
        source_url="https://commons.wikimedia.org/wiki/File:a.jpg",
        licence="CC0",
        **years,
    )


def test_a_blank_subject_name_is_refused_and_a_padded_one_is_stripped():
    with pytest.raises(ValueError, match="must not be blank"):
        Subject(name="   ")
    subject = Subject(name=" Red ")
    assert subject.name == "Red"
    assert subject.query == "Red"


def test_identity_fields_are_refused_on_a_subject_that_is_not_a_person():
    with pytest.raises(ValueError, match="belong to an identity subject"):
        Subject(name="Kimono", category="wardrobe", birth_year=1900)
    with pytest.raises(ValueError, match="occupation"):
        _record(category="wardrobe", occupation="tailor")
    assert Subject(name="Ada Lovelace", category="identity", birth_year=1815).birth_year == 1815


def test_a_death_before_the_birth_is_refused():
    with pytest.raises(ValueError, match="death_year 1800 is before birth_year 1815"):
        Subject(name="Ada Lovelace", category="identity", birth_year=1815, death_year=1800)
    with pytest.raises(ValueError, match="before birth_year"):
        _record(birth_year=1815, death_year=1800)
    assert Subject(name="Ada Lovelace", category="identity", birth_year=1815, death_year=1852).death_year == 1852


def test_a_year_after_this_one_is_refused_and_an_ancient_one_kept():
    from datetime import UTC, datetime

    future = datetime.now(UTC).year + 1
    for field in ("birth_year", "death_year"):
        with pytest.raises(ValueError, match=f"{field} {future} is after the current year"):
            Subject(name="X", **{field: future})
    with pytest.raises(ValueError, match=f"year {future} is after the current year"):
        _record(year=future)
    # Archives carry ancient and BCE (negative) dates: no lower bound.
    assert _record(year=-450).year == -450
    assert Subject(name="Pericles", birth_year=-495, death_year=-429).birth_year == -495
