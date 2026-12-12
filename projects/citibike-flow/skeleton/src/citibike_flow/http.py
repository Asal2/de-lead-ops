"""Stdlib HTTP GET with the project 1 retry policy (P19): 429/5xx/timeouts retry, 4xx fail.

`get` returns small bodies (listings, GBFS). `get_to_file` streams large zips to disk, so a
1 GB+ month is never held in memory; a dropped connection mid-body is retried too.
"""

from __future__ import annotations

import http.client
import shutil
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from citibike_flow import log

_log = log.get(__name__)
RETRYABLE = {429, 500, 502, 503, 504}
USER_AGENT = "citibike-flow (+https://github.com/Asal2/citibike-flow)"
# Errors that can happen after the status line, while the body streams.
_TRANSIENT = (urllib.error.URLError, TimeoutError, http.client.IncompleteRead, ConnectionError)


class FetchError(RuntimeError):
    pass


def get(
    url: str,
    *,
    attempts: int = 5,
    timeout: float = 60.0,
    sleep: Callable[[float], None] = time.sleep,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> bytes:
    def read(resp: Any) -> bytes:
        body: bytes = resp.read()
        return body

    return _with_retry(url, read, attempts=attempts, timeout=timeout, sleep=sleep, opener=opener)


def get_to_file(
    url: str,
    dest: Path,
    *,
    attempts: int = 5,
    timeout: float = 120.0,
    sleep: Callable[[float], None] = time.sleep,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> int:
    """Stream `url` into `dest` (rewritten from scratch on each attempt); return bytes."""

    def copy(resp: Any) -> int:
        with dest.open("wb") as fh:
            shutil.copyfileobj(resp, fh, length=1 << 20)
        return dest.stat().st_size

    return _with_retry(url, copy, attempts=attempts, timeout=timeout, sleep=sleep, opener=opener)


def _with_retry[T](
    url: str,
    consume: Callable[[Any], T],
    *,
    attempts: int,
    timeout: float,
    sleep: Callable[[float], None],
    opener: Callable[..., Any],
) -> T:
    if not url.startswith("https://"):
        raise ValueError(f"only https URLs are fetched: {url!r}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
    for attempt in range(1, attempts + 1):
        try:
            with opener(req, timeout=timeout) as resp:
                return consume(resp)
        except urllib.error.HTTPError as e:
            if e.code not in RETRYABLE or attempt == attempts:
                raise FetchError(f"GET {url}: HTTP {e.code}") from e
            wait = _retry_after(e.headers.get("Retry-After")) or min(2**attempt, 60)
        except _TRANSIENT as e:
            if attempt == attempts:
                raise FetchError(f"GET {url}: {e!r}") from e
            wait = min(2**attempt, 60)
        log.event(_log, "http_retry", url=url, attempt=attempt, wait_s=wait)
        sleep(wait)
    raise AssertionError("unreachable")


def _retry_after(value: str | None) -> float | None:
    try:
        return min(float(value), 300.0) if value else None
    except ValueError:
        return None
