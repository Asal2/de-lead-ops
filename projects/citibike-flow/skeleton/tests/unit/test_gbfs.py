import gzip
import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from citibike_flow import gbfs
from tests.conftest import gbfs_payload, station

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "station_information.json"


def test_normalize_rounds_trims_and_drops_stations_without_short_name() -> None:
    n = gbfs.normalize(FIXTURE.read_bytes())
    assert n.dropped_no_short_name == 1
    assert n.duplicate_short_names == []
    assert [(r[0], r[2], r[3], r[4], r[5]) for r in n.rows] == [
        ("5000.00", "Station 0", "40.70000", "-73.90000", "31"),
        ("5001.01", "Station 1", "40.71000", "-73.91000", "19"),
    ]
    assert n.rows[0][1] == "66db237e-0aca-11e7-82f6-3863bb44ef7c"


def test_normalize_p8_float_noise_and_whitespace_do_not_change_attributes() -> None:
    a = gbfs.normalize(gbfs_payload([station("1.00", name="W 4 St  &\tAve A ", lat=40.123456)]))
    b = gbfs.normalize(
        gbfs_payload([station("1.00", name="W 4 St & Ave A", lat=40.1234649, capacity=20.0)])
    )
    assert a.rows == b.rows
    assert a.rows[0][2:4] == ("W 4 St & Ave A", "40.12346")


def test_normalize_short_name_is_text_and_trimmed() -> None:
    n = gbfs.normalize(gbfs_payload([station(" 6140.05 ")]))
    assert n.rows[0][0] == "6140.05"


def test_duplicate_short_name_keeps_lowest_station_id_and_is_counted() -> None:
    n = gbfs.normalize(
        gbfs_payload(
            [
                station("7.00", station_id="b", capacity=5),
                station("7.00", station_id="a", capacity=9),
                station("7.00", station_id="c", capacity=1),
            ]
        )
    )
    assert n.duplicate_short_names == ["7.00"]
    assert [(r[1], r[5]) for r in n.rows] == [("a", "9")]


def test_missing_capacity_and_coordinates_are_blank_not_errors() -> None:
    n = gbfs.normalize(gbfs_payload([station("8.00", capacity=None, lat=None)]))
    assert n.rows[0][3] == ""
    assert n.rows[0][5] == ""


@pytest.mark.parametrize(
    "payload",
    [b"not json", b'{"data": {}}', json.dumps({"data": {"stations": {}}}).encode()],
)
def test_bad_documents_are_errors(payload: bytes) -> None:
    with pytest.raises(gbfs.GbfsError):
        gbfs.normalize(payload)


def test_one_bad_station_never_loses_the_day() -> None:
    n = gbfs.normalize(
        b'{"data": {"stations": [null, 7, '
        b'{"short_name": "1.00", "lat": NaN, "lon": "west", "capacity": 2.5}, '
        b'{"short_name": "2.00", "lat": 40.7, "lon": -73.9, "capacity": Infinity}, '
        b'{"short_name": "3.00", "lat": 40.7, "lon": -73.9, "capacity": -1}]}}'
    )
    assert n.bad_fields == 2 + 3 + 1 + 1
    assert [(r[0], r[3], r[4], r[5]) for r in n.rows] == [
        ("1.00", "", "", ""),
        ("2.00", "40.70000", "-73.90000", ""),
        ("3.00", "40.70000", "-73.90000", ""),
    ]


def test_gbfs3_localized_name_reads_as_english_text() -> None:
    v3 = [{"text": "Ouest 52", "language": "fr"}, {"text": " W 52  St ", "language": "en"}]
    n = gbfs.normalize(gbfs_payload([station("1.00", name=None) | {"name": v3}]))
    assert n.rows[0][2] == "W 52 St"
    assert gbfs.normalize(gbfs_payload([station("1.00") | {"name": []}])).rows[0][2] == ""


def test_duplicates_with_same_station_id_do_not_depend_on_feed_order() -> None:
    a = station("7.00", station_id="a", capacity=5)
    b = station("7.00", station_id="a", capacity=9)
    assert gbfs.normalize(gbfs_payload([a, b])).rows == gbfs.normalize(gbfs_payload([b, a])).rows


def test_encode_is_byte_identical_and_readable() -> None:
    rows = gbfs.normalize(FIXTURE.read_bytes()).rows
    data = gbfs.encode(rows)
    assert data == gbfs.encode(rows)
    text = gzip.decompress(data).decode()
    assert text.splitlines()[0] == ",".join(gbfs.HEADER)
    assert len(text.splitlines()) == 3


def test_write_day_first_capture_wins(tmp_path: Path) -> None:
    d = date(2025, 12, 1)
    one = gbfs.encode(gbfs.normalize(gbfs_payload([station("1.00")])).rows)
    two = gbfs.encode(gbfs.normalize(gbfs_payload([station("1.00", capacity=99)])).rows)
    assert gbfs.write_day(one, tmp_path, d) == "written"
    assert gbfs.write_day(one, tmp_path, d) == "unchanged"
    assert gbfs.write_day(two, tmp_path, d) == "kept_existing"
    assert (tmp_path / "dt=2025-12-01.csv.gz").read_bytes() == one
    assert [p.name for p in tmp_path.iterdir()] == ["dt=2025-12-01.csv.gz"]


def test_ny_date_of_fetch() -> None:
    # 03:30 UTC on 12-02 is still 12-01 in New York (EST, UTC-5).
    assert gbfs.ny_date(datetime(2025, 12, 2, 3, 30, tzinfo=UTC)) == date(2025, 12, 1)
    assert gbfs.ny_date(datetime(2025, 12, 2, 5, 30, tzinfo=UTC)) == date(2025, 12, 2)


def test_main_uses_fetch_date_not_last_updated(tmp_path: Path) -> None:
    src = tmp_path / "si.json"
    # A stale feed: last_updated is days earlier than the fetch.
    src.write_bytes(gbfs_payload([station("1.00")], last_updated=1764000000))
    now = datetime(2025, 12, 5, 15, 0, tzinfo=UTC)
    assert gbfs.main(["--input", str(src), "--out-dir", str(tmp_path / "g")], now=now) == 0
    assert [p.name for p in (tmp_path / "g").iterdir()] == ["dt=2025-12-05.csv.gz"]


def test_main_errors(tmp_path: Path) -> None:
    src = tmp_path / "si.json"
    src.write_bytes(gbfs_payload([{"station_id": "x", "name": "Depot"}]))
    out = str(tmp_path / "g")
    assert gbfs.main(["--input", str(src), "--out-dir", out, "--dt", "2025-12-01"]) == 1
    assert gbfs.main(["--input", str(src), "--out-dir", out, "--dt", "12/01/2025"]) == 1
    assert gbfs.main(["--input", str(tmp_path / "missing.json"), "--out-dir", out]) == 1
    assert not (tmp_path / "g").exists()
