import json
import logging
from pathlib import Path

from citibike_flow import log, probe
from tests.conftest import CURRENT_HEADER

FIX = Path(__file__).parent.parent / "fixtures"


def test_schema_era() -> None:
    assert probe.schema_era(CURRENT_HEADER) == "current"
    legacy = ["tripduration", "starttime", "stoptime", "start station id", "usertype"]
    assert probe.schema_era(legacy) == "legacy"
    # 2016-era headers are title case with spaces; they are the legacy era too
    assert probe.schema_era(['"Trip Duration"', "Start Time", "User Type"]) == "legacy"
    assert probe.schema_era(["a", "b"]) == "unknown"


def test_gbfs_short_names_are_strings_and_skip_missing() -> None:
    names = probe.gbfs_short_names((FIX / "station_information.json").read_bytes())
    assert names == {"5000.00", "5001.01"}


def test_list_bucket_follows_pages_and_escapes_token() -> None:
    urls: list[str] = []
    pages = [(FIX / "list_page1.xml").read_bytes(), (FIX / "list_page2.xml").read_bytes()]

    def fetch(url: str) -> bytes:
        urls.append(url)
        return pages.pop(0)

    objs = probe.list_bucket(fetch)
    assert len(objs) == 5
    assert urls[1].endswith("&continuation-token=1ab%2FC%2Bd%3D%3D")


def test_log_redacts_secrets(capsys: object) -> None:
    rec = logging.LogRecord("x", logging.INFO, "f", 1, "m", None, None)
    rec.fields = {"github_token": "s3cr3t", "rows": 3}
    out = json.loads(log.JsonFormatter().format(rec))
    assert out["github_token"] == "***"
    assert out["rows"] == 3
