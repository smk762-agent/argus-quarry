"""HTTP layer — polite, rate-limited, retrying, resumable.

A single :class:`NetClient` wraps ``httpx`` with the things every downloader
needs: a descriptive ``User-Agent``, a per-source token-bucket rate limit,
exponential backoff with jitter on transient errors, and resumable streaming
downloads (HTTP ``Range`` continuation of a ``.part`` file in the cache).
"""

from __future__ import annotations

import random
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
import structlog

from argus_quarry.config import QuarryConfig

logger = structlog.get_logger()

_TRANSIENT_STATUS = {408, 425, 429, 500, 502, 503, 504}
#: Byte offsets (``Range``, ``Content-Range``, a ``.part``'s size) count the *encoded* representation, but
#: httpx decodes gzip/deflate transparently. Every byte-counted request asks for the bytes as stored.
_IDENTITY = {"Accept-Encoding": "identity"}


class TokenBucket:
    """Simple monotonic token bucket for polite per-source pacing."""

    def __init__(self, rate_per_sec: float, burst: int) -> None:
        self.rate = max(rate_per_sec, 0.01)
        self.capacity = max(burst, 1)
        self._tokens = float(self.capacity)
        self._last = time.monotonic()
        self._lock = threading.Lock()  # shard scans share one bucket across worker threads

    def take(self) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                self._tokens = min(self.capacity, self._tokens + (now - self._last) * self.rate)
                self._last = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                wait = (1.0 - self._tokens) / self.rate
            time.sleep(wait)


@dataclass
class DownloadResult:
    path: Path
    size: int
    resumed: bool


class NetClient:
    """Thin, retrying wrapper over ``httpx.Client`` with per-source pacing."""

    def __init__(self, config: QuarryConfig, client: httpx.Client | None = None) -> None:
        self.config = config
        self._buckets: dict[str, TokenBucket] = {}
        self._buckets_lock = threading.Lock()  # mirror-index workers share one client
        self._client = client or httpx.Client(
            headers={"User-Agent": config.user_agent},
            timeout=httpx.Timeout(config.read_timeout, connect=config.connect_timeout),
            follow_redirects=True,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> NetClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _bucket(self, source: str) -> TokenBucket:
        with self._buckets_lock:
            if source not in self._buckets:
                rate = self.config.rate_for(source)
                self._buckets[source] = TokenBucket(rate.rate_per_sec, rate.burst)
            return self._buckets[source]

    def _sleep_backoff(self, attempt: int) -> None:
        delay = self.config.backoff_base * (2**attempt) + random.uniform(0, self.config.backoff_base)
        time.sleep(delay)

    def get_json(self, url: str, *, params: dict | None = None, source: str = "default") -> dict:
        """GET a JSON API response, retrying transient failures.

        A permanent error raises at once, never retried: :class:`RemoteGone` for ``403``/``404``/``410``,
        ``httpx.HTTPStatusError`` for any other non-transient status. Retrying those only spends the
        rate limit the source's other workers share.
        """
        return self._get(url, params=params, source=source).json()

    def _get(self, url: str, *, params: dict | None, source: str) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(self.config.max_retries):
            self._bucket(source).take()
            try:
                resp = self._client.get(url, params=params)
                if resp.status_code in _TRANSIENT_STATUS:
                    last_exc = httpx.HTTPStatusError(
                        f"transient HTTP {resp.status_code} for {url}", request=resp.request, response=resp
                    )
                    logger.warning("http_transient", url=url, status=resp.status_code, attempt=attempt)
                    if attempt + 1 < self.config.max_retries:
                        self._sleep_backoff(attempt)
                    continue
                if resp.status_code in GONE_STATUS:
                    raise RemoteGone(url, resp.status_code)
                resp.raise_for_status()  # any other error status is permanent: raised, not retried
                return resp
            except httpx.TransportError as exc:
                last_exc = exc
                logger.warning("http_error", url=url, error=str(exc), attempt=attempt)
                if attempt + 1 < self.config.max_retries:
                    self._sleep_backoff(attempt)
        raise RuntimeError(f"GET {url} failed after {self.config.max_retries} attempts") from last_exc

    def get_text(self, url: str, *, params: dict | None = None, source: str = "default") -> str:
        """GET a page as text, retrying transient failures; permanent errors raise as in :meth:`get_json`."""
        return self._get(url, params=params, source=source).text

    def download(
        self, url: str, dest: Path, *, source: str = "default", max_bytes: int | None = None
    ) -> DownloadResult:
        """Stream ``url`` to ``dest`` with resume + size cap.

        Downloads into ``dest.with_suffix(dest.suffix + '.part')`` so an
        interrupted transfer can resume via a ``Range`` request, then atomically
        renames on success. If ``max_bytes`` is exceeded mid-stream the transfer
        aborts (the caller decides whether to re-fetch at a lower rendition).

        A ``#bytes=START-END`` fragment (see :func:`byte_range_url`) fetches only
        that inclusive span, e.g. one member of a tar shard; the server must answer
        ``206`` for exactly that span, or the transfer is refused rather than
        streaming the whole file. ``403``/``404``/``410`` raise :class:`RemoteGone`
        at once: retrying a deleted or private photo only spends the rate limit.
        """
        url, span = split_byte_range(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_suffix(dest.suffix + ".part")
        validator_file = part_validator_path(dest)
        last_exc: Exception | None = None

        for attempt in range(self.config.max_retries):
            self._bucket(source).take()
            have = part.stat().st_size if part.exists() else 0
            if span is not None:
                first, last = span
                if have > last - first + 1:  # a stale .part longer than the span: start over
                    _discard_part(part, validator_file)
                    have = 0
                elif have == last - first + 1:  # finished before an interrupted rename: a Range would 416
                    part.replace(dest)
                    validator_file.unlink(missing_ok=True)
                    return DownloadResult(path=dest, size=have, resumed=True)
                # Resume only a partial whose identity was recorded: If-Range makes a changed
                # shard answer 200 (restart) instead of splicing old prefix bytes onto new ones.
                validator = _read_validator(validator_file) if have else None
                if have and validator is None:
                    _discard_part(part, validator_file)
                    have = 0
                headers = {"Range": f"bytes={first + have}-{last}", **_IDENTITY}
                if have and validator:
                    headers["If-Range"] = validator
            else:
                # Resume only a partial whose identity was recorded: If-Range makes a changed
                # resource answer 200 (start over) instead of splicing two byte streams together.
                validator = _read_validator(validator_file) if have else None
                if have and validator is None:
                    part.unlink(missing_ok=True)
                    have = 0
                headers = {"Range": f"bytes={have}-", "If-Range": validator} if have else {}
                headers.update(_IDENTITY)
            try:
                with self._client.stream("GET", url, headers=headers) as resp:
                    if resp.status_code in _TRANSIENT_STATUS:
                        last_exc = httpx.HTTPStatusError(
                            f"transient HTTP {resp.status_code} for {url}", request=resp.request, response=resp
                        )
                        logger.warning("download_transient", url=url, status=resp.status_code, attempt=attempt)
                        if attempt + 1 < self.config.max_retries:
                            self._sleep_backoff(attempt)
                        continue
                    if resp.status_code in GONE_STATUS:
                        raise RemoteGone(url, resp.status_code)
                    encoded = _is_encoded(resp)
                    if encoded and (span is not None or (have and resp.status_code == 206)):
                        # A compressed fragment's decoded length is not the span's byte count, and it
                        # cannot be appended to a .part: refuse rather than splice or mis-count.
                        _discard_part(part, validator_file)
                        raise httpx.TransportError(
                            f"server applied Content-Encoding {resp.headers['content-encoding']!r} to a byte range"
                        )
                    if span is not None:
                        if have and resp.status_code == 200:
                            # If-Range found a changed shard: discard the partial without streaming the 200 body.
                            _discard_part(part, validator_file)
                            raise httpx.TransportError(
                                f"If-Range mismatch (200) resuming {url} at {have} bytes: restarting from 0"
                            )
                        if have and resp.status_code == 416:
                            _discard_part(part, validator_file)
                        try:
                            _check_span(resp, span[0] + have, span[1])
                        except httpx.TransportError:
                            if have:
                                _discard_part(part, validator_file)
                            raise
                        if have and resp.status_code == 206 and validator:
                            resp_val = _response_validator(resp)
                            if resp_val is not None and resp_val != validator:
                                _discard_part(part, validator_file)
                                raise httpx.TransportError(
                                    f"validator changed ({validator!r} -> {resp_val!r}) resuming {url}: restarting from 0"
                                )
                    elif have and resp.status_code == 416:
                        # Nothing past `have`: the .part is whole if the server's total says so (an
                        # interrupted rename); otherwise it is not this resource's prefix.
                        total = re.match(r"bytes \*/(\d+)", resp.headers.get("content-range", ""))
                        if total and int(total.group(1)) == have:
                            part.replace(dest)
                            validator_file.unlink(missing_ok=True)
                            return DownloadResult(path=dest, size=have, resumed=True)
                        _discard_part(part, validator_file)
                        raise httpx.TransportError(f"416 resuming at {have} bytes: restarting from 0")
                    # Server ignored the Range (or If-Range found a changed resource) -> discard partial.
                    elif have and resp.status_code == 200:
                        _discard_part(part, validator_file)
                        have = 0
                    elif have and resp.status_code == 206:
                        try:
                            _check_span(resp, have, None)
                        except httpx.TransportError:
                            _discard_part(part, validator_file)  # not our offset: never append it
                            raise
                    resp.raise_for_status()
                    if not have:
                        if encoded:  # decoded bytes on disk: their count is no Range offset, so never resume
                            validator_file.unlink(missing_ok=True)
                        else:
                            _write_validator(validator_file, resp)

                    mode = "ab" if have else "wb"
                    written = have
                    with part.open(mode) as fh:
                        for chunk in resp.iter_bytes(chunk_size=65536):
                            fh.write(chunk)
                            written += len(chunk)
                            if max_bytes is not None and written > max_bytes:
                                raise _SizeCapExceeded(written)

                if span is not None and written != span[1] - span[0] + 1:
                    raise httpx.TransportError(f"short range read: {written} of {span[1] - span[0] + 1} bytes")
                part.replace(dest)
                validator_file.unlink(missing_ok=True)
                return DownloadResult(path=dest, size=written, resumed=bool(have))
            except (_SizeCapExceeded, RemoteGone):
                _discard_part(part, validator_file)  # over the cap, or gone: never worth resuming
                raise
            except httpx.HTTPStatusError:
                # A permanent status (400, 401, 451, …). Retrying it only spends the shared rate limit.
                _discard_part(part, validator_file)
                raise
            except httpx.TransportError as exc:
                last_exc = exc
                logger.warning("download_error", url=url, error=str(exc), attempt=attempt)
                if attempt + 1 < self.config.max_retries:
                    self._sleep_backoff(attempt)
        raise RuntimeError(f"download {url} failed after {self.config.max_retries} attempts") from last_exc

    def read_range(self, url: str, start: int, length: int, *, source: str = "default") -> bytes:
        """Read ``length`` bytes at ``start``; fewer (or ``b""``) past the end of the file.

        For index scans that read many small spans of one large file. Raises
        :class:`RemoteGone` on ``403``/``404``/``410`` (a signed URL that expired,
        say) so the caller can re-resolve it.
        """
        last_exc: Exception | None = None
        for attempt in range(self.config.max_retries):
            self._bucket(source).take()
            try:
                headers = {"Range": f"bytes={start}-{start + length - 1}", **_IDENTITY}
                with self._client.stream("GET", url, headers=headers) as resp:
                    if resp.status_code in _TRANSIENT_STATUS:
                        last_exc = httpx.HTTPStatusError(
                            f"transient HTTP {resp.status_code} for {url}", request=resp.request, response=resp
                        )
                        logger.warning("range_transient", url=url, status=resp.status_code, attempt=attempt)
                        if attempt + 1 < self.config.max_retries:
                            self._sleep_backoff(attempt)
                        continue
                    if resp.status_code == 416:  # starts past the end of the file
                        return b""
                    if resp.status_code in GONE_STATUS:
                        raise RemoteGone(url, resp.status_code)
                    _check_span(resp, start, None)
                    resp.raise_for_status()
                    if _is_encoded(resp):  # decoded bytes are not the file's bytes at these offsets
                        raise httpx.TransportError(
                            f"server applied Content-Encoding {resp.headers['content-encoding']!r} to a byte range"
                        )
                    chunks: list[bytes] = []
                    got = 0
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        chunks.append(chunk)
                        got += len(chunk)
                        if got >= length:  # a server sending more than asked is not buffered
                            break
                return b"".join(chunks)[:length]
            except httpx.HTTPStatusError:
                raise  # permanent: the transient statuses were handled above
            except httpx.TransportError as exc:
                last_exc = exc
                logger.warning("range_error", url=url, error=str(exc), attempt=attempt)
                if attempt + 1 < self.config.max_retries:
                    self._sleep_backoff(attempt)
        raise RuntimeError(f"range read {url} failed after {self.config.max_retries} attempts") from last_exc

    def resolve_redirect(self, url: str, *, source: str = "default") -> str:
        """The URL ``url`` redirects to (one hop), or ``url`` itself when it does not redirect.

        Hugging Face's ``resolve/`` URLs 302 to a signed CDN URL; resolving once per
        shard keeps thousands of range reads off the rate-limited resolver.
        """
        last_exc: Exception | None = None
        for attempt in range(self.config.max_retries):
            self._bucket(source).take()
            try:
                resp = self._client.head(url, follow_redirects=False)
                if resp.status_code in _TRANSIENT_STATUS:
                    last_exc = httpx.HTTPStatusError(
                        f"transient HTTP {resp.status_code} for {url}", request=resp.request, response=resp
                    )
                    logger.warning("resolve_transient", url=url, status=resp.status_code, attempt=attempt)
                    if attempt + 1 < self.config.max_retries:
                        self._sleep_backoff(attempt)
                    continue
                if resp.status_code in GONE_STATUS:
                    raise RemoteGone(url, resp.status_code)
                if resp.is_redirect and resp.headers.get("location"):
                    return str(resp.url.join(resp.headers["location"]))
                resp.raise_for_status()
                return url
            except httpx.HTTPStatusError:
                raise  # permanent: the transient statuses were handled above
            except httpx.TransportError as exc:
                last_exc = exc
                logger.warning("resolve_error", url=url, error=str(exc), attempt=attempt)
                if attempt + 1 < self.config.max_retries:
                    self._sleep_backoff(attempt)
        raise RuntimeError(f"resolve {url} failed after {self.config.max_retries} attempts") from last_exc


#: Statuses that mean "these bytes are not here": deleted, gone, or private.
GONE_STATUS = frozenset({403, 404, 410})


class RemoteGone(RuntimeError):
    """The server says the bytes are not available (``403``/``404``/``410``); retrying will not help."""

    def __init__(self, url: str, status: int) -> None:
        super().__init__(f"HTTP {status} for {url}")
        self.url = url
        self.status = status


_RANGE_FRAGMENT = re.compile(r"#bytes=(\d+)-(\d+)$")


def byte_range_url(url: str, start: int, length: int) -> str:
    """``url`` plus a ``#bytes=START-END`` fragment (inclusive, like HTTP ``Range``).

    The fragment is never sent to the server; :meth:`NetClient.download` reads it
    back so a recorded ``remote_url`` re-fetches exactly the same bytes. A span of no bytes or a negative
    offset has no such fragment and is refused: written out, it would not read back as a range at all, and
    a URL without one is fetched whole.
    """
    if start < 0 or length < 1:
        raise ValueError(f"no byte range for offset {start}, length {length}")
    return f"{url}#bytes={start}-{start + length - 1}"


def split_byte_range(url: str) -> tuple[str, tuple[int, int] | None]:
    """``(url without the fragment, (first, last))``, or ``(url, None)`` without one."""
    m = _RANGE_FRAGMENT.search(url)
    if m is None:
        return url, None
    first, last = int(m.group(1)), int(m.group(2))
    if last < first:
        raise ValueError(f"empty byte range in {url}")
    return url[: m.start()], (first, last)


def part_validator_path(dest: Path) -> Path:
    """Where :meth:`NetClient.download` keeps the ``If-Range`` validator of ``dest``'s ``.part``."""
    return dest.with_suffix(dest.suffix + ".part.validator")


def _response_validator(resp: httpx.Response) -> str | None:
    """Strong ETag (``If-Range`` refuses weak ones) or else Last-Modified, if any."""
    etag = resp.headers.get("etag")
    if etag and not etag.startswith("W/"):
        return etag
    return resp.headers.get("last-modified")


def _write_validator(path: Path, resp: httpx.Response) -> None:
    """Record a strong ETag (``If-Range`` refuses weak ones) or else Last-Modified, if any."""
    value = _response_validator(resp)
    if value:
        path.write_text(value)
    else:
        path.unlink(missing_ok=True)


def _read_validator(path: Path) -> str | None:
    try:
        return path.read_text().strip() or None
    except OSError:
        return None


def _is_encoded(resp: httpx.Response) -> bool:
    """True if the body is content-encoded (gzip, ...), so its decoded length is not its byte length."""
    return resp.headers.get("content-encoding", "identity").strip().lower() not in ("", "identity")


def _discard_part(part: Path, validator_file: Path) -> None:
    part.unlink(missing_ok=True)
    validator_file.unlink(missing_ok=True)


def _check_span(resp: httpx.Response, first: int, last: int | None) -> None:
    """Refuse a response that is not a ``206`` for exactly the requested span.

    A ``200`` means the server ignored ``Range`` and is about to send the whole
    file (a ~1.9 GB shard); that must never be streamed.
    """
    if resp.status_code != 206:
        if resp.status_code in GONE_STATUS or resp.is_error:
            return  # raise_for_status reports it
        raise httpx.TransportError(f"expected 206 for a byte range, got {resp.status_code}")
    m = re.match(r"bytes (\d+)-(\d+)/", resp.headers.get("content-range", ""))
    if m is None or int(m.group(1)) != first or (last is not None and int(m.group(2)) != last):
        raise httpx.TransportError(f"unexpected Content-Range {resp.headers.get('content-range')!r}")


class _SizeCapExceeded(Exception):
    """Internal: raised when a stream exceeds ``max_bytes``."""

    def __init__(self, size: int) -> None:
        super().__init__(f"exceeded size cap at {size} bytes")
        self.size = size


# Public alias so callers can catch the size-cap condition without importing a
# name-mangled private symbol.
SizeCapExceeded = _SizeCapExceeded
