"""Probe on real zip bytes: multi-chunk month, macOS junk, corrupt zip, full CLI run."""

import json
import zipfile
import zlib
from pathlib import Path

import pytest

from citibike_flow import probe
from tests.conftest import CURRENT_HEADER, current_rows, write_trip_zip

FIX = Path(__file__).parent.parent / "fixtures"


def _csv(rows: list[list[str]]) -> str:
    return ",".join(CURRENT_HEADER) + "\n" + "\n".join(",".join(r) for r in rows) + "\n"


def _month_zip(path: Path) -> Path:
    rows = current_rows(1500)
    dup = rows[10]
    return write_trip_zip(
        path,
        {
            "202509-citibike-tripdata_1.csv": _csv(rows[:1000]),
            "202509-citibike-tripdata_2.csv": _csv(rows[1000:] + [dup]),
        },
        extra={"__MACOSX/._202509-citibike-tripdata_1.csv": b"\x00junk"},
    )


def test_inspect_multi_chunk_zip(tmp_path: Path) -> None:
    z = _month_zip(tmp_path / "202509-citibike-tripdata.zip")
    names = probe.gbfs_short_names((FIX / "station_information.json").read_bytes())
    out = probe.inspect_zip(z, tmp_path / "x", names)
    assert out["crc_ok"] is True
    assert out["skipped_members"] == ["__MACOSX/._202509-citibike-tripdata_1.csv"]
    assert [c["rows"] for c in out["chunks"]] == [1000, 501]
    assert {c["era"] for c in out["chunks"]} == {"current"}
    month = out["month"]
    assert month["rows"] == 1501
    assert month["ride_id_duplicates"] == 1  # the copy sits in the other chunk
    assert month["ride_id_null"] == 0
    assert sorted(month["started_at_samples"])[0].startswith("2025-09-")
    # start ids cycle i % 7 with suffix .0(i % 2): 5000.00 and 5001.01 match GBFS
    start = month["start_station"]
    assert 0 < start["matched_share"] < 1
    assert start["null_share"] == 0.0
    assert len(start["top_unmatched"]) == 12  # 14 (id, suffix) combos minus 2 matched
    assert "end_station" in month
    assert not list((tmp_path / "x").rglob("*.csv")), "extracted chunks are deleted"


def test_null_ride_ids_are_not_counted_as_duplicates(tmp_path: Path) -> None:
    rows = current_rows(5)
    rows[1][0] = ""
    rows[2][0] = ""
    z = write_trip_zip(tmp_path / "m.zip", {"a.csv": _csv(rows)})
    month = probe.inspect_zip(z, tmp_path / "x")["month"]
    assert (month["ride_id_null"], month["ride_id_duplicates"]) == (2, 0)


def test_legacy_only_zip_has_no_month_numbers(tmp_path: Path) -> None:
    legacy = "tripduration,starttime,stoptime,start station id,usertype\n1,a,b,72,Subscriber\n"
    z = write_trip_zip(tmp_path / "2019.zip", {"201910-citibike-tripdata.csv": legacy})
    out = probe.inspect_zip(z, tmp_path / "x")
    assert out["chunks"][0]["era"] == "legacy"
    assert "month" not in out
    assert probe.problems({"inspect": out}) == ["no current-era chunk to measure"]


def test_corrupt_zip_is_reported_not_read(tmp_path: Path) -> None:
    z = _month_zip(tmp_path / "m.zip")
    data = bytearray(z.read_bytes())
    data[len(data) // 3] ^= 0xFF  # inside the first member's compressed bytes
    z.write_bytes(bytes(data))
    try:
        out = probe.inspect_zip(z, tmp_path / "x")
    except (zipfile.BadZipFile, zlib.error):
        return  # refused outright: also never read
    assert out["crc_ok"] is False
    assert out["chunks"] == []


def _fake_network(monkeypatch: pytest.MonkeyPatch, month: bytes, size_in_listing: int) -> list[str]:
    page1 = (FIX / "list_page1.xml").read_text()
    page1 = page1.replace("<Size>2000</Size>", f"<Size>{size_in_listing}</Size>")
    served = {
        "?list-type=2": page1.encode(),
        "continuation-token": (FIX / "list_page2.xml").read_bytes(),
        "station_information.json": (FIX / "station_information.json").read_bytes(),
    }
    calls: list[str] = []

    def fake_get(url: str, **_: object) -> bytes:
        calls.append(url)
        return [v for k, v in served.items() if k in url][-1]

    def fake_get_to_file(url: str, dest: Path, **_: object) -> int:
        calls.append(url)
        assert url.endswith("/202509-citibike-tripdata.zip"), url
        dest.write_bytes(month)
        return len(month)

    monkeypatch.setattr(probe.http, "get", fake_get)
    monkeypatch.setattr(probe.http, "get_to_file", fake_get_to_file)
    return calls


def test_cli_end_to_end_with_fake_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    month = _month_zip(tmp_path / "src.zip").read_bytes()
    calls = _fake_network(monkeypatch, month, len(month))
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    # Baseline listed last, as in the documented input: the default target must still be
    # the latest monthly (current-era) file, not the 2019 yearly bundle.
    assert probe.main(["--months", "2025-09,2019-10"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["inspected_month"] == "2025-09"
    assert out["window"]["2019-10"][0] == {
        "key": "2019-citibike-tripdata.zip",
        "size": 1000,
        "last_modified": "2024-01-10T12:00:00.000Z",
        "yearly": True,
    }
    assert out["listing_size_matches"] is True
    assert out["gbfs_stations"] == 2
    assert 0 < out["inspect"]["month"]["start_station"]["matched_share"] < 1
    assert out["problems"] == []
    assert "citibike-flow probe" in summary.read_text()
    assert len(calls) == 4


def test_cli_exits_1_on_size_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    month = _month_zip(tmp_path / "src.zip").read_bytes()
    _fake_network(monkeypatch, month, len(month) + 1)
    assert probe.main(["--months", "2025-09"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["problems"] == ["downloaded size differs from the listing"]


def test_cli_fails_when_month_missing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pages = [(FIX / "list_page2.xml").read_bytes()]
    monkeypatch.setattr(probe.http, "get", lambda url, **_: pages[0])
    assert probe.main(["--months", "2024-01"]) == 1
    assert "no file for 2024-01" in capsys.readouterr().out


@pytest.mark.parametrize("months", ["2025-9", "202509", "2025-13", ""])
def test_cli_rejects_bad_month(months: str) -> None:
    with pytest.raises(SystemExit) as e:
        probe.main(["--months", months])
    assert e.value.code == 2
