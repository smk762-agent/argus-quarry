"""Property tests (hypothesis) for the checks that read text quarry does not control (#129): the licence gate,
the fetchable-URL check and the path-component checks.

The example tests in ``test_models.py`` pin known labels one by one; these state what must hold for every input.
Each oracle below is the test's own copy of the rule, written without the code's regexes, so a change to one that
the other does not share shows up as a disagreement.
"""

from __future__ import annotations

import os
import string
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from hypothesis import assume, example, given
from hypothesis import strategies as st

from argus_quarry.export import _safe_part, _within
from argus_quarry.ingest import IngestEngine, _unsafe_path_part
from argus_quarry.models import (
    Photograph,
    SourceRecord,
    fetchable_url,
    is_accepted_licence,
    normalise_category,
    normalise_licence,
    slugify_name,
)

# ── licences ────────────────────────────────────────────────────────────
ALNUM = set(string.ascii_lowercase + string.digits)
CC0_PHRASES = ("cc0", "creative commons zero")
PD_PHRASES = (
    "pd", "public domain", "publicdomain", "pdm", "pd-us", "pd-art", "no known copyright", "no copyright",
)  # fmt: skip
#: Words that name a free licence without granting it. The issue's five, plus the rest of the gate's list.
QUALIFIERS = (
    "not", "non", "unknown", "formerly", "previously", "no longer", "unclear", "uncertain", "disputed", "nc",
    "noncommercial", "non-commercial", "cc by", "cc-by", "ccby", "contractual", "legal restriction",
    "legal restrictions", "us only", "united states only",
)  # fmt: skip
#: Words that are neither an accepted token nor a qualifier, alone or side by side.
NEUTRAL = ("image", "licence", "photo", "1923", "mark", "the", "work", "dedication", "universal", "1.0", "status")
WHITESPACE = " \t\n\r\x0b\x0c\x1c\x1d\x1e\x1f\x85\xa0       　"

#: Label-like text: the characters real labels and the gate's separators are made of, plus anything else.
label_text = st.one_of(
    st.text(st.sampled_from("cpdnoxyb0 -_/:(),;.–—"), max_size=40),
    st.lists(st.sampled_from(CC0_PHRASES + PD_PHRASES + QUALIFIERS + NEUTRAL + ("-", ":", "(", "/")), max_size=8).map(
        " ".join
    ),
    st.text(max_size=40),
)
gaps = st.text(st.sampled_from(WHITESPACE), min_size=1, max_size=3)


def _flip_ascii_case(text: str, flips: list[bool]) -> str:
    """``text`` with some ASCII letters' case swapped (only ASCII: other scripts have no one-to-one case)."""
    out = []
    for i, ch in enumerate(text):
        flip = flips[i % len(flips)] if flips else False
        out.append(ch.swapcase() if flip and ch in string.ascii_letters else ch)
    return "".join(out)


def _holds(text: str, phrases: tuple[str, ...]) -> bool:
    """Whether any phrase stands in ``text`` as a whole token: no ASCII letter or digit touching either end."""
    norm = " ".join(text.strip().lower().split())
    for phrase in phrases:
        at = norm.find(phrase)
        while at != -1:
            end = at + len(phrase)
            if (at == 0 or norm[at - 1] not in ALNUM) and (end == len(norm) or norm[end] not in ALNUM):
                return True
            at = norm.find(phrase, at + 1)
    return False


@given(label_text)
@example("CC0")
@example("Public domain")
@example("updated")  # ``pd`` inside a word
@example("cc01")
def test_a_licence_is_none_cc0_or_pd_and_only_with_its_token(raw):
    got = normalise_licence(raw)
    assert got in (None, "CC0", "PD")
    assert is_accepted_licence(raw) is (got is not None)
    if got == "CC0":
        assert _holds(raw, CC0_PHRASES)
    if got == "PD":
        assert _holds(raw, PD_PHRASES)
    if not _holds(raw, CC0_PHRASES + PD_PHRASES):
        assert got is None
    # The canonical token is itself accepted as that token, so a stored licence re-reads as what was vetted.
    if got is not None:
        assert normalise_licence(got) == got


@pytest.mark.parametrize("raw", [None, "", " ", "\t\n"])
def test_a_blank_licence_is_never_accepted(raw):
    assert normalise_licence(raw) is None and not is_accepted_licence(raw)


@given(label_text, st.lists(st.booleans(), max_size=12), gaps, gaps, st.data())
@example("public domain", [True], " ", "\n", None)
def test_a_licence_ignores_case_and_repeated_whitespace(raw, flips, lead, trail, data):
    words = raw.split()
    seps = [" "] * len(words) if data is None else [data.draw(gaps) for _ in words]
    respaced = lead + "".join(w + s for w, s in zip(words, seps, strict=True)) + trail
    assert normalise_licence(_flip_ascii_case(respaced, flips)) == normalise_licence(raw)


@given(
    st.lists(st.sampled_from(CC0_PHRASES + PD_PHRASES + NEUTRAL), max_size=6),
    st.sampled_from(QUALIFIERS),
    st.lists(st.sampled_from(CC0_PHRASES + PD_PHRASES + NEUTRAL), max_size=6),
    st.lists(st.booleans(), max_size=12),
    label_text,
)
@example(["cc0"], "not", [], [], "")
@example([], "formerly", ["cc0"], [True], "now CC BY-NC")
@example(["public domain", "status"], "unknown", [], [], "")
def test_a_qualifier_as_a_whole_word_anywhere_gives_no_licence(before, qualifier, after, flips, tail):
    label = " ".join([*before, _flip_ascii_case(qualifier, flips), *after])
    assert normalise_licence(label) is None
    # Whatever else the label says, before or after.
    assert normalise_licence(f"{tail} {label}") is None
    assert normalise_licence(f"{label} {tail}") is None


@given(
    st.lists(st.sampled_from(NEUTRAL), max_size=4),
    st.sampled_from(CC0_PHRASES + PD_PHRASES),
    st.lists(st.sampled_from(NEUTRAL), max_size=4),
    st.text(st.sampled_from(sorted(ALNUM)), min_size=1, max_size=3),
    st.booleans(),
)
@example([], "pd", [], "u", True)
@example([], "cc0", [], "1", False)
def test_a_token_is_accepted_alone_and_never_inside_a_longer_word(before, token, after, glue, glue_first):
    plain = " ".join([*before, token, *after])
    assert normalise_licence(plain) == ("CC0" if token in CC0_PHRASES else "PD")
    glued = glue + token if glue_first else token + glue
    grown = " ".join([*before, glued, *after])
    # Gluing can spell another accepted token ("pd" + "m"); the property is about a word that holds none.
    assume(not _holds(grown, CC0_PHRASES + PD_PHRASES))
    assert normalise_licence(grown) is None


# ── fetchable URLs ──────────────────────────────────────────────────────
#: What the check documents as never part of a fetchable URL: C0 controls, space, DEL, backslash, and Unicode whitespace.
URL_UNSAFE = {chr(c) for c in range(0x21)} | {"\x7f", "\\"} | set(WHITESPACE)

_url_piece = st.one_of(
    st.sampled_from(
        ["http", "https", "HTTP", "hTTpS", "ftp", "file", "data", "javascript", "", "://", ":/", ":", "//", "/", "@",
         "\\", "?", "#", "[", "]", "[::1]", "%2f", "%40", "%00", ".", "..", "example.org", "EXAMPLE.org", "127.0.0.1",
         "localhost", "bücher.example", "xn--bcher-kva.example", ":80", ":x", "user:pw@", "\t", "\n", "\r", " ",
         "\x00", "\x1f", "\x7f", "\x85", "\xa0", " ", "　"]
    ),
    st.text(max_size=5),
    st.text(st.sampled_from("abc.-0123456789"), max_size=8),
)  # fmt: skip
urls = st.one_of(st.lists(_url_piece, max_size=8).map("".join), st.text(max_size=30))


@given(urls)
@example("https://example.org/a.jpg")
@example("HTTPS://EXAMPLE.org")
@example("http://[::1]/a")
@example("file:///etc/hostname")
@example("data:image/png;base64,AA==")
@example("ftp://example.org/a.jpg")
@example("/a/b.jpg")
@example("http:///a.jpg")
@example("http://:80/a.jpg")
@example("http://user@/a.jpg")
@example("http://exa\tmple.org/")
@example(" http://example.org/")
@example("\x00http://example.org/")
@example("http://example.org/ ")
@example("http://[::1")
def test_a_fetchable_url_is_http_with_a_host_and_anything_else_is_a_value_error(url):
    try:
        got = fetchable_url(url)
    except ValueError:
        accepted = False
    else:
        accepted = True
        assert got == url  # never rewritten: the record keeps the string it was given
    if accepted:
        assert not (set(url) & URL_UNSAFE)
        scheme, sep, rest = url.partition(":")
        assert sep and scheme.lower() in {"http", "https"}
        assert rest.startswith("//") and rest[2:].split("/")[0].split("?")[0].split("#")[0]
        assert urlsplit(url).hostname
    elif not (set(url) & URL_UNSAFE):
        # Refused for its shape, then: not http(s), or no host.
        parts = _split_or_none(url)
        assert parts is None or parts.scheme.lower() not in {"http", "https"} or not parts.hostname


def _split_or_none(url: str):
    try:
        return urlsplit(url)
    except ValueError:
        return None


@given(urls)
@example("http://example.org\\@other.example/")
@example("http://user@example.org:80@other.example/")
@example("http://example.org#@other.example/")
@example("http://example.org?@other.example/")
@example("http://EXAMPLE.org./")
@example("http://[::1]:8080/a")
def test_the_host_the_check_sees_is_the_host_the_http_client_sees(url):
    try:
        fetchable_url(url)
    except ValueError:
        return
    try:
        client = httpx.URL(url)
    except httpx.InvalidURL:
        return  # the client refuses it too: nothing is fetched
    # Compared as the client compares hosts: lower case, and an internationalised name in its ASCII form.
    seen = urlsplit(url).hostname
    assert seen is not None
    try:
        seen_ascii = httpx.URL(f"http://{'[' + seen + ']' if ':' in seen else seen}/").raw_host
    except httpx.InvalidURL:
        seen_ascii = seen.encode("utf-8", "surrogatepass")
    assert client.raw_host == seen_ascii


# ── path parts ──────────────────────────────────────────────────────────
#: Names as they arrive from seed files, slice specs, archives and old DB rows.
part_text = st.one_of(
    st.sampled_from(["", ".", "..", "...", "a", "identity", "Red_dress", "a/b", "../a", "a/..", "/a", "a\\b",
                     "..\\a", "a\0b", "~", " ", "a b", "C:", ".hidden", "a.jpg", "con"]),
    st.text(st.sampled_from("ab./\\\0 _-"), max_size=8),
    st.text(max_size=12),
)  # fmt: skip


def _one_component(value: str | None) -> bool:
    """The test's own reading of "one path component": it names exactly one step below its folder."""
    if not value or "\0" in value or "\\" in value:
        return False
    return os.path.normpath(os.path.join("root", value)) == os.path.join("root", value) and "/" not in value


def _record(category: str, subject: str, source: str) -> SourceRecord:
    return SourceRecord(
        subject=subject,
        category=category,
        remote_url="https://img.example/a.jpg",
        source=source,
        source_url="https://example.org/page",
        licence="CC0",
    )


@given(part_text)
@example("..")
@example("a/../b")
@example("a\\b")
@example("a\0")
def test_a_safe_part_is_exactly_one_path_component(value):
    assert _safe_part(value) is _one_component(value)
    assert _safe_part(None) is False


@given(part_text, part_text, part_text, st.none() | st.tuples(part_text, part_text))
@example("identity", "..", "commons", None)
@example("identity", "Red_dress", "a/b", None)
@example("identity", "Red_dress", "commons", ("..", "x"))
@example("identity", "Red_dress", "commons", ("identity", "a/b"))
def test_ingest_refuses_exactly_the_records_export_would_not_publish(category, subject, source, reused):
    """Ingest's and export's checks are two functions: a part one accepts and the other refuses would land a file
    that never publishes, or refuse one that could."""
    record = _record(category, subject, source)
    existing = None
    checked = [record.category, record.subject, record.source]
    if reused is not None:
        existing = Photograph(
            subject_id=1,
            subject=reused[1],
            category=reused[0],
            source="commons",
            source_url="https://example.org/page",
            licence="CC0",
            remote_url=record.remote_url,
        )
        checked += [existing.category, existing.subject]
    refusal = _unsafe_path_part(record, existing)
    assert (refusal is None) is all(_safe_part(p) for p in checked)
    if refusal is not None:
        assert refusal.startswith(("unsafe_category=", "unsafe_subject=", "unsafe_source="))


@pytest.fixture(scope="module")
def images_dir(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("pool") / "images"
    root.mkdir()
    return root


#: Parts the code accepts, drawn from the same text: what is left must still be one step each.
accepted_part = part_text.filter(_safe_part)


#: A record's category is normalised when it is built (trimmed, lower case), so it is accepted as stored.
accepted_category = part_text.map(normalise_category).filter(_safe_part)


@given(accepted_category, accepted_part, part_text, accepted_part, st.integers(1, 2000) | st.none(), st.booleans())
@example(".x ", "...", "..", "commons", None, False)
@example("identity", "Red_dress", "a.jpg", "commons", 1921, False)
@example("identity", "...", "..", "commons", None, False)
@example("~", ".hidden", "a/../..", "C:", None, True)
def test_accepted_parts_join_to_a_path_inside_the_images_directory(
    images_dir, category, subject, filename, source, year, full_hash
):
    record = _record(category, subject, source)
    assert _unsafe_path_part(record, None) is None
    # The name ingest gives the landed file is one export accepts, whatever the accepted subject and source.
    sha256 = "0123456789abcdef" * 4
    landed = IngestEngine._pool_filename(None, record.model_copy(update={"year": year}), record.subject, sha256, ".jpg", full_hash=full_hash)  # fmt: skip
    assert _safe_part(landed)
    for name in (landed, filename):
        if not _safe_part(name):
            continue
        parts = (record.category, record.subject, name)
        path = images_dir.joinpath(*parts)
        # Exactly three steps below images/, by its spelling and once resolved: nothing collapses.
        assert path.relative_to(images_dir).parts == parts
        assert os.path.normpath(path) == str(path)
        assert path.resolve().relative_to(images_dir.resolve()).parts == parts
        assert _within(path, images_dir)


@given(st.text(max_size=40))
@example("")
@example("  Marie   Curie ")
@example("../../etc")
@example("a/b\\c\0d")
@example("___")
@example("..")
def test_a_slug_is_non_empty_accepted_and_stable(name):
    slug = slugify_name(name)
    assert slug
    assert set(slug) <= set(string.ascii_letters + string.digits + "_")
    assert _safe_part(slug)
    assert _unsafe_path_part(_record("identity", slug, "commons"), None) is None
    assert slugify_name(slug) == slug
