"""Pure stage rules: download checks, member selection, the P16 hold decision."""

import zipfile
from pathlib import Path

import pytest

from citibike_flow import stage
from tests.conftest import write_trip_zip


def test_hold_decision() -> None:
    assert stage.hold_decision(None, (10, "a")) == "publish"
    assert stage.hold_decision((100, "a"), (100, "a")) == "unchanged"
    assert stage.hold_decision((100, "a"), (100, "b")) == "publish"
    assert stage.hold_decision((100, "a"), (95, "b")) == "publish"  # exactly 5 %: kept
    assert stage.hold_decision((100, "a"), (94, "b")) == "hold"
    assert stage.hold_decision((100, "a"), (94, "b"), released=True) == "publish"
    assert stage.hold_decision((100, "a"), (150, "b")) == "publish"  # growth is fine
    assert stage.hold_decision((0, "z"), (0, "y")) == "publish"


def test_verify_zip_size_crc_and_garbage(tmp_path: Path) -> None:
    z = write_trip_zip(tmp_path / "a.zip", {"a.csv": "x\n1\n"})
    stage.verify_zip(z, z.stat().st_size)
    with pytest.raises(stage.StageError, match="listing says"):
        stage.verify_zip(z, z.stat().st_size + 1)
    junk = tmp_path / "junk.zip"
    junk.write_bytes(b"not a zip")
    with pytest.raises(stage.StageError, match="not a readable zip"):
        stage.verify_zip(junk, 9)


def test_verify_zip_crc_failure(tmp_path: Path) -> None:
    z = tmp_path / "s.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("a.csv", "ride_id\n" + "R1\n" * 100)
    data = bytearray(z.read_bytes())
    i = data.index(b"R1\nR1")
    data[i] = ord("Q")  # same length, so only the CRC can catch it
    z.write_bytes(bytes(data))
    with pytest.raises(stage.StageError, match="CRC"):
        stage.verify_zip(z, len(data))


def _members(tmp_path: Path, names: list[str], month: str, yearly: bool) -> list[str]:
    z = write_trip_zip(tmp_path / "b.zip", {n: "h\n1\n" for n in names})
    with zipfile.ZipFile(z) as zf:
        return [i.filename for i in stage.month_members(zf, month, yearly)]


def test_monthly_zip_takes_every_csv(tmp_path: Path) -> None:
    names = ["202509-citibike-tripdata_2.csv", "202509-citibike-tripdata_1.csv", "README.txt"]
    assert _members(tmp_path, names, "2025-09", yearly=False) == names[1::-1]


def test_yearly_bundle_matches_month_tag(tmp_path: Path) -> None:
    names = [
        "2019-citibike-tripdata/10_October/201910-citibike-tripdata_1.csv",
        "2019-citibike-tripdata/10_October/201910-citibike-tripdata_2.csv",
        "2019-citibike-tripdata/1_January/201901-citibike-tripdata_1.csv",
        "2019-citibike-tripdata/x/2019101-odd.csv",  # 7 digits: not 2019-10
    ]
    assert _members(tmp_path, names, "2019-10", yearly=True) == names[:2]


def test_member_errors(tmp_path: Path) -> None:
    with pytest.raises(stage.StageError, match="no CSV member for 2019-11"):
        _members(tmp_path, ["201910-a.csv"], "2019-11", yearly=True)
    with pytest.raises(stage.StageError, match="nested zips"):
        _members(tmp_path, ["201910-a.csv", "inner/201910.zip"], "2019-10", yearly=True)
