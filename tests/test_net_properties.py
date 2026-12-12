"""Property tests (hypothesis) for the byte-range helpers in ``argus_quarry.net`` (#129).

A mirror URL carries the span of one tar member as a ``#bytes=START-END`` fragment, and the download must get
exactly that span or nothing: these state it for every URL, span and server answer, with no request made.
"""

from __future__ import annotations

import httpx
import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from argus_quarry.net import _check_span, byte_range_url, split_byte_range

OFFSETS = st.integers(0, 2**63)
LENGTHS = st.integers(1, 2**40)
#: URL-like text, including text that already ends in something shaped like a range.
url_text = st.one_of(
    st.just("https://mirror.example/shards/0001.tar"),
    st.text(max_size=30),
    st.lists(st.sampled_from(["https://m.example/a.tar", "#bytes=", "#", "bytes=", "0", "7", "12", "-", "=", "\n"]), max_size=8).map("".join),
)  # fmt: skip


@given(url_text, OFFSETS, LENGTHS)
@example("https://mirror.example/a.tar", 0, 1)
@example("https://mirror.example/a.tar#bytes=0-9", 512, 2048)  # a range on a URL that already names one
@example("", 0, 1)
def test_a_byte_range_url_reads_back_as_the_same_url_and_span(url, start, length):
    ranged = byte_range_url(url, start, length)
    assert ranged.startswith(url)
    got_url, span = split_byte_range(ranged)
    assert got_url == url
    assert span == (start, start + length - 1)
    assert span[1] - span[0] + 1 == length


@given(url_text, st.integers(-(2**40), 2**40), st.integers(-(2**40), 0))
@example("https://mirror.example/a.tar", 0, 0)
@example("https://mirror.example/a.tar", 5, 0)
@example("https://mirror.example/a.tar", 0, -1)
def test_an_empty_span_never_reads_back_as_the_whole_file(url, start, length):
    """A span of no bytes has no ``START-END``. It must not come back as "no range", which downloads everything."""
    _refused_or_ranged(url, start, length)


@given(url_text, st.integers(-(2**40), -1), LENGTHS)
@example("https://mirror.example/a.tar", -5, 3)
def test_a_negative_offset_never_reads_back_as_the_whole_file(url, start, length):
    _refused_or_ranged(url, start, length)


def _refused_or_ranged(url: str, start: int, length: int) -> None:
    try:
        ranged = byte_range_url(url, start, length)
    except ValueError:
        return
    try:
        _, span = split_byte_range(ranged)
    except ValueError:
        return
    assert span is not None


@given(url_text)
@example("https://mirror.example/a.tar#bytes=0-0")
@example("https://mirror.example/a.tar#bytes=9-3")
@example("https://mirror.example/a.tar#bytes=-3")
@example("https://mirror.example/a.tar#bytes=3-")
@example("https://mirror.example/a.tar#bytes=1-2#bytes=3-4")
@example("https://mirror.example/a.tar#frag")
def test_a_split_never_returns_an_end_before_its_start(url):
    try:
        base, span = split_byte_range(url)
    except ValueError:
        return  # an empty range is refused, never returned
    if span is None:
        assert base == url
        return
    first, last = span
    assert 0 <= first <= last
    # The span is the URL's own tail, and everything before it is returned untouched.
    assert url.startswith(base) and url[len(base) :].startswith("#bytes=")
    start, _, end = url[len(base) + len("#bytes=") :].partition("-")
    assert (int(start), int(end)) == span


# ── _check_span ─────────────────────────────────────────────────────────
STATUSES = st.one_of(st.sampled_from([200, 206, 301, 304, 403, 404, 410, 416, 429, 500, 503]), st.integers(100, 599))
SMALL = st.integers(0, 12)
content_ranges = st.one_of(
    st.none(),
    st.builds("bytes {}-{}/{}".format, SMALL, SMALL, st.one_of(SMALL, st.just("*"))),
    st.builds("bytes {}-{}".format, SMALL, SMALL),
    st.builds("{} {}-{}/{}".format, st.sampled_from(["bytes", "Bytes", "items", ""]), SMALL, SMALL, SMALL),
    st.text(st.sampled_from("bytes 0123456789-/*"), max_size=16),
)


def _names(header: str | None) -> tuple[int, int] | None:
    """The span a ``Content-Range`` names, read by hand: ``bytes <first>-<last>/<anything>``."""
    if header is None or not header.startswith("bytes "):
        return None
    span, slash, _total = header[len("bytes ") :].partition("/")
    first, dash, last = span.partition("-")
    if not slash or not dash or not first.isdecimal() or not last.isdecimal():
        return None
    return int(first), int(last)


def _response(status: int, content_range: str | None) -> httpx.Response:
    headers = {} if content_range is None else {"content-range": content_range}
    return httpx.Response(status, headers=headers, request=httpx.Request("GET", "https://mirror.example/a.tar"))


@given(STATUSES, content_ranges, SMALL, st.none() | SMALL)
@example(206, "bytes 3-7/100", 3, 7)
@example(206, "bytes 3-7/*", 3, 7)
@example(200, "bytes 3-7/100", 3, 7)  # the server ignored Range: a whole file is coming
@example(200, None, 0, None)
@example(206, None, 3, 7)
@example(206, "bytes 0-7/100", 3, 7)
@example(206, "bytes 3-8/100", 3, 7)
@example(206, "bytes 3-99/100", 3, None)  # an open-ended resume: any end, the same start
@example(206, "bytes 4-99/100", 3, None)
@example(304, None, 3, 7)
def test_only_a_206_naming_the_requested_span_is_read(status, content_range, first, last):
    """What ``download`` does with an answer to a ranged request: ``_check_span``, then ``raise_for_status``. A body
    is read only when both pass, and that must mean a ``206`` whose ``Content-Range`` is the span asked for."""
    resp = _response(status, content_range)
    try:
        _check_span(resp, first, last)
        resp.raise_for_status()
    except (httpx.TransportError, httpx.HTTPStatusError):
        read = False
    else:
        read = True
    named = _names(content_range)
    wanted = status == 206 and named is not None and named[0] == first and (last is None or named[1] == last)
    assert read is wanted


@given(STATUSES, content_ranges, SMALL, st.none() | SMALL)
@example(404, None, 0, 5)
@example(403, "bytes 0-5/9", 0, 5)
@example(500, None, 0, 5)
def test_an_error_status_is_left_for_raise_for_status_to_report(status, content_range, first, last):
    """A deleted or failing URL keeps its own status (``RemoteGone``, a retry) rather than a range complaint."""
    resp = _response(status, content_range)
    if resp.is_error:
        _check_span(resp, first, last)
        with pytest.raises(httpx.HTTPStatusError):
            resp.raise_for_status()
    elif status != 206:
        with pytest.raises(httpx.TransportError):
            _check_span(resp, first, last)
