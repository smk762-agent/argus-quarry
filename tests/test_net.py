"""NetClient.download resume: only a recorded, matching resource is resumed, never spliced."""

from __future__ import annotations

import re

import httpx
import pytest

from argus_quarry.config import QuarryConfig
from argus_quarry.net import NetClient

URL = "https://img.test/a.jpg"
BODY = bytes(range(256)) * 4  # 1 KiB
ETAG = '"v2"'


class Server:
    """Serves BODY with an ETag; honours Range + If-Range like a real origin (or misbehaves on request)."""

    def __init__(self, *, wrong_offset: bool = False) -> None:
        self.wrong_offset = wrong_offset
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        rng = request.headers.get("range")
        if_range = request.headers.get("if-range")
        if rng is None or (if_range is not None and if_range != ETAG):
            return httpx.Response(200, content=BODY, headers={"etag": ETAG})
        first = int(re.match(r"bytes=(\d+)-", rng).group(1))
        if first >= len(BODY):
            return httpx.Response(416, headers={"content-range": f"bytes */{len(BODY)}"})
        if self.wrong_offset:
            first = 0
        return httpx.Response(
            206,
            content=BODY[first:],
            headers={"etag": ETAG, "content-range": f"bytes {first}-{len(BODY) - 1}/{len(BODY)}"},
        )


def _net(tmp_path, server: Server) -> NetClient:
    cfg = QuarryConfig(home=tmp_path / "q", backoff_base=0.0, max_retries=3)
    return NetClient(cfg, client=httpx.Client(transport=httpx.MockTransport(server)))


def _partial(tmp_path, data: bytes, validator: str | None):
    dest = tmp_path / "a.jpg"
    dest.with_suffix(".jpg.part").write_bytes(data)
    if validator is not None:
        dest.with_suffix(".jpg.part.validator").write_text(validator)
    return dest


def test_resume_sends_if_range_and_appends_only_the_matching_tail(tmp_path):
    server = Server()
    dest = _partial(tmp_path, BODY[:100], ETAG)
    with _net(tmp_path, server) as net:
        result = net.download(URL, dest)
    assert dest.read_bytes() == BODY and result.resumed
    assert server.requests[0].headers["range"] == "bytes=100-"
    assert server.requests[0].headers["if-range"] == ETAG
    assert not dest.with_suffix(".jpg.part.validator").exists()


def test_a_changed_resource_restarts_instead_of_splicing(tmp_path):
    server = Server()
    dest = _partial(tmp_path, b"OLD-RENDITION-BYTES", '"v1"')
    with _net(tmp_path, server) as net:
        net.download(URL, dest)
    assert dest.read_bytes() == BODY


def test_a_206_at_the_wrong_offset_is_never_appended(tmp_path):
    server = Server(wrong_offset=True)
    dest = _partial(tmp_path, BODY[:100], ETAG)
    with _net(tmp_path, server) as net:
        net.download(URL, dest)
    assert dest.read_bytes() == BODY


def test_a_partial_with_no_recorded_identity_is_not_resumed(tmp_path):
    server = Server()
    dest = _partial(tmp_path, b"who-knows", None)
    with _net(tmp_path, server) as net:
        net.download(URL, dest)
    assert "range" not in server.requests[0].headers
    assert dest.read_bytes() == BODY


def test_a_complete_part_whose_rename_was_interrupted_is_finalised(tmp_path):
    server = Server()
    dest = _partial(tmp_path, BODY, ETAG)
    with _net(tmp_path, server) as net:
        result = net.download(URL, dest)
    assert dest.read_bytes() == BODY and result.size == len(BODY)
    assert len(server.requests) == 1  # the 416 finished it: no retries, no re-download


def test_every_request_is_paced_and_carries_the_user_agent(tmp_path, monkeypatch):
    """Politeness can't be bypassed: each request, retries included, takes a token and sends the UA."""
    cfg = QuarryConfig(home=tmp_path / "q", backoff_base=0.0, max_retries=3)
    assert NetClient(cfg)._client.headers["User-Agent"] == cfg.user_agent

    taken: list[str] = []
    seen: list[str] = []
    flaky = iter([httpx.Response(503), httpx.Response(200, json={"ok": True})])

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("user-agent", ""))
        return next(flaky) if "api" in request.url.host else Server()(request)

    net = NetClient(cfg, client=httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": "ua"}))
    monkeypatch.setattr(net, "_bucket", lambda source: type("B", (), {"take": lambda _s: taken.append(source)})())
    assert net.get_json("https://api.test/x", source="commons") == {"ok": True}
    net.download(URL, tmp_path / "a.jpg", source="commons")
    assert taken == ["commons"] * len(seen) and len(seen) == 3 and set(seen) == {"ua"}


def _gzip_server(requests: list[httpx.Request], *, etag: str | None = ETAG):
    """An origin that gzips every body regardless of Accept-Encoding, ranges included."""
    import gzip

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        headers = {"content-encoding": "gzip", **({"etag": etag} if etag else {})}
        rng = request.headers.get("range")
        if rng is None:
            return httpx.Response(200, content=gzip.compress(BODY), headers=headers)
        first, last = (int(g) if g else None for g in re.match(r"bytes=(\d+)-(\d*)", rng).groups())
        last = len(BODY) - 1 if last is None else last
        headers["content-range"] = f"bytes {first}-{last}/{len(BODY)}"
        return httpx.Response(206, content=gzip.compress(BODY[first : last + 1]), headers=headers)

    return handler


def _mock_net(tmp_path, handler) -> NetClient:
    cfg = QuarryConfig(home=tmp_path / "q", backoff_base=0.0, max_retries=3)
    return NetClient(cfg, client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_byte_counted_requests_ask_for_the_identity_encoding(tmp_path):
    """Range offsets count stored bytes; a transparently-decoded body would count different ones."""
    server = Server()
    with _net(tmp_path, server) as net:
        net.download(URL, tmp_path / "a.jpg")
        net.read_range(URL, 0, 10)
    assert server.requests and all(r.headers["accept-encoding"] == "identity" for r in server.requests)


def test_an_interrupted_encoded_download_is_never_resumed_from_decoded_bytes(tmp_path):
    """A .part of decoded bytes is no offset into the encoded resource: restart, never Range from it."""
    import gzip
    import os

    body = os.urandom(200_000)  # incompressible, so a cut stream still decodes to a sizeable prefix
    packed = gzip.compress(body)
    requests: list[httpx.Request] = []

    class CutStream(httpx.SyncByteStream):
        def __iter__(self):
            yield packed[: len(packed) // 2]
            raise httpx.ReadError("connection reset")

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        headers = {"content-encoding": "gzip", "etag": ETAG}
        if len(requests) == 1:
            return httpx.Response(200, stream=CutStream(), headers=headers)
        if "range" in request.headers:  # what a resume would get: a gzip fragment of the tail
            first = int(re.match(r"bytes=(\d+)-", request.headers["range"]).group(1))
            headers["content-range"] = f"bytes {first}-{len(body) - 1}/{len(body)}"
            return httpx.Response(206, content=gzip.compress(body[first:]), headers=headers)
        return httpx.Response(200, content=packed, headers=headers)

    dest = tmp_path / "a.jpg"
    with _mock_net(tmp_path, handler) as net:
        net.download(URL, dest)
    assert len(requests) == 2 and "range" not in requests[1].headers
    assert dest.read_bytes() == body


def test_an_encoded_byte_range_is_refused_not_miscounted(tmp_path):
    import pytest

    requests: list[httpx.Request] = []
    with _mock_net(tmp_path, _gzip_server(requests)) as net:
        with pytest.raises(RuntimeError, match="failed after"):
            net.read_range(URL, 100, 10)
        with pytest.raises(RuntimeError, match="failed after"):
            net.download(f"{URL}#bytes=100-109", tmp_path / "b.jpg")
    assert not (tmp_path / "b.jpg").exists() and not (tmp_path / "b.jpg.part").exists()
    assert all(r.headers["accept-encoding"] == "identity" for r in requests)  # asked; the server ignored it


def test_an_encoded_resume_is_never_appended(tmp_path):
    requests: list[httpx.Request] = []
    dest = _partial(tmp_path, BODY[:100], ETAG)
    with _mock_net(tmp_path, _gzip_server(requests)) as net:
        net.download(URL, dest)
    assert dest.read_bytes() == BODY  # restarted from 0, not a gzip fragment spliced onto the .part
    assert requests[0].headers["range"] == "bytes=100-" and "range" not in requests[1].headers


def test_download_range_and_redirect_never_retry_a_permanent_client_error(tmp_path):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        return httpx.Response(400)

    with _mock_net(tmp_path, handler) as net:
        for call in (
            lambda: net.download(URL, tmp_path / "out.jpg"),
            lambda: net.read_range(URL, 0, 10),
            lambda: net.resolve_redirect(URL),
        ):
            calls.clear()
            with pytest.raises(httpx.HTTPStatusError) as exc_info:
                call()
            assert exc_info.value.response.status_code == 400
            assert len(calls) == 1  # one request: no backoff, no extra rate-limit tokens


def test_get_json_never_retries_a_permanent_client_error(tmp_path):
    import pytest

    from argus_quarry.net import RemoteGone

    calls: list[int] = []

    def handler(status: int):
        def h(request: httpx.Request) -> httpx.Response:
            calls.append(status)
            return httpx.Response(status, json={})

        return h

    for status, exc in ((404, RemoteGone), (403, RemoteGone), (410, RemoteGone), (400, httpx.HTTPStatusError)):
        calls.clear()
        with _mock_net(tmp_path, handler(status)) as net, pytest.raises(exc):
            net.get_json("https://api.test/x", source="commons")
        assert calls == [status]  # one request: no backoff, no extra rate-limit tokens


def test_get_json_still_retries_a_transient_status(tmp_path):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(503, json={"error": "unavailable"})
        return httpx.Response(200, json={"ok": True})

    with _mock_net(tmp_path, handler) as net:
        assert net.get_json("https://api.test/x") == {"ok": True}
    assert len(calls) == 2  # the 503 body is not a successful answer


def test_exhausted_transient_statuses_preserve_http_cause_without_trailing_sleep(tmp_path, monkeypatch):
    import pytest

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            return httpx.Response(429)
        return httpx.Response(503)

    sleeps: list[int] = []
    with _mock_net(tmp_path, handler) as net:
        monkeypatch.setattr(net, "_sleep_backoff", lambda attempt: sleeps.append(attempt))
        for call, expected_status in (
            (lambda: net.get_json("https://api.test/x"), 503),
            (lambda: net.download(URL, tmp_path / "out.jpg"), 503),
            (lambda: net.read_range(URL, 0, 10), 503),
            (lambda: net.resolve_redirect(URL), 429),
        ):
            sleeps.clear()
            with pytest.raises(RuntimeError) as exc_info:
                call()
            cause = exc_info.value.__cause__
            assert isinstance(cause, httpx.HTTPStatusError)
            assert cause.response.status_code == expected_status
            assert sleeps == [0, 1]  # max_retries=3 sleeps only between attempts, never after the last


def test_byte_range_resume_sends_if_range_and_restarts_if_shard_changed(tmp_path):
    shard_v2 = b"X" * 100 + BODY[:100] + b"Y" * 50
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        rng = request.headers.get("range")
        if_range = request.headers.get("if-range")
        if if_range is not None and if_range != '"v2"':
            return httpx.Response(200, content=shard_v2, headers={"etag": '"v2"'})
        m = re.match(r"bytes=(\d+)-(\d+)", rng or "")
        assert m is not None
        first, last = int(m.group(1)), int(m.group(2))
        return httpx.Response(
            206,
            content=shard_v2[first : last + 1],
            headers={"etag": '"v2"', "content-range": f"bytes {first}-{last}/{len(shard_v2)}"},
        )

    # 1. Partial from an older revision ("v1"): If-Range triggers 200, discards stale prefix, restarts cleanly.
    dest = _partial(tmp_path, b"OLD-" * 10, '"v1"')
    with _mock_net(tmp_path, handler) as net:
        res = net.download(f"{URL}#bytes=100-199", dest)
    assert dest.read_bytes() == BODY[:100]
    assert not res.resumed
    assert requests[0].headers["range"] == "bytes=140-199"
    assert requests[0].headers["if-range"] == '"v1"'
    assert requests[1].headers["range"] == "bytes=100-199"
    assert "if-range" not in requests[1].headers

    # 2. Partial with no validator is discarded instead of resumed blindly.
    requests.clear()
    dest2 = tmp_path / "b.jpg"
    dest2.with_suffix(".jpg.part").write_bytes(b"unknown-prefix")
    with _mock_net(tmp_path, handler) as net:
        net.download(f"{URL}#bytes=100-199", dest2)
    assert dest2.read_bytes() == BODY[:100]
    assert requests[0].headers["range"] == "bytes=100-199"

    # 3. Matching validator resumes with If-Range and appends only the tail.
    requests.clear()
    dest3 = tmp_path / "c.jpg"
    dest3.with_suffix(".jpg.part").write_bytes(BODY[:40])
    dest3.with_suffix(".jpg.part.validator").write_text('"v2"')
    with _mock_net(tmp_path, handler) as net:
        res3 = net.download(f"{URL}#bytes=100-199", dest3)
    assert dest3.read_bytes() == BODY[:100]
    assert res3.resumed
    assert requests[0].headers["range"] == "bytes=140-199"
    assert requests[0].headers["if-range"] == '"v2"'
