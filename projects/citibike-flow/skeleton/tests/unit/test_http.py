import io
import urllib.error
from email.message import Message
from http.client import IncompleteRead
from pathlib import Path
from typing import Any

import pytest

from citibike_flow import http

U = "https://example.test/x"


class _Resp(io.BytesIO):
    def __enter__(self) -> "_Resp":
        return self

    def __exit__(self, *a: object) -> None:
        self.close()


def _err(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    h = Message()
    if retry_after:
        h["Retry-After"] = retry_after
    return urllib.error.HTTPError("u", code, "x", h, None)


def _opener(*outcomes: Any) -> Any:
    seq = list(outcomes)

    def op(req: Any, timeout: float) -> Any:
        o = seq.pop(0)
        if isinstance(o, BaseException):
            raise o
        return _Resp(o)

    return op


def test_429_honours_retry_after_then_succeeds() -> None:
    sleeps: list[float] = []
    body = http.get(U, sleep=sleeps.append, opener=_opener(_err(429, "7"), b"ok"))
    assert body == b"ok"
    assert sleeps == [7.0]


def test_5xx_and_timeout_retry_with_backoff() -> None:
    sleeps: list[float] = []
    op = _opener(_err(503), TimeoutError("slow"), urllib.error.URLError("reset"), b"ok")
    assert http.get(U, sleep=sleeps.append, opener=op) == b"ok"
    assert sleeps == [2, 4, 8]


def test_4xx_fails_without_retry() -> None:
    sleeps: list[float] = []
    with pytest.raises(http.FetchError, match="HTTP 403"):
        http.get(U, sleep=sleeps.append, opener=_opener(_err(403)))
    assert sleeps == []


def test_gives_up_after_attempts() -> None:
    with pytest.raises(http.FetchError, match="HTTP 503"):
        http.get(U, attempts=2, sleep=lambda s: None, opener=_opener(_err(503), _err(503)))


def test_refuses_non_https() -> None:
    with pytest.raises(ValueError, match="https"):
        http.get("file:///etc/passwd", opener=_opener(b"x"))


def test_get_to_file_retries_a_dropped_body_and_rewrites(tmp_path: Path) -> None:
    class _Dropping(_Resp):
        def read(self, n: int | None = -1) -> bytes:
            raise IncompleteRead(b"par", 10)

    seq: list[Any] = [_Dropping(b""), _Resp(b"whole body")]
    dest = tmp_path / "f.zip"
    sleeps: list[float] = []
    n = http.get_to_file(U, dest, sleep=sleeps.append, opener=lambda req, timeout: seq.pop(0))
    assert n == 10
    assert dest.read_bytes() == b"whole body"
    assert sleeps == [2]


def test_connection_reset_is_retried() -> None:
    op = _opener(ConnectionResetError("reset"), b"ok")
    assert http.get(U, sleep=lambda s: None, opener=op) == b"ok"
