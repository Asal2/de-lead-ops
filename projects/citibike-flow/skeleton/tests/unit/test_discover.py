import json
from pathlib import Path

import pytest

from citibike_flow import discover, s3list
from citibike_flow.discover import Manifest, SourceRef

LM = "2025-10-06T15:00:00.000Z"


def _obj(key: str, size: int = 100, lm: str = LM) -> s3list.S3Object:
    return s3list.S3Object(key=key, size=size, last_modified=lm, etag="x")


def _ref(key: str, size: int = 100, lm: str = LM) -> SourceRef:
    return SourceRef(key, size, lm, yearly=not key[4].isdigit())


def _m(
    sources: dict[str, list[SourceRef]], held: dict[str, list[SourceRef]] | None = None
) -> Manifest:
    return Manifest(sources, held or {})


SEP = [_ref("202509-citibike-tripdata.zip")]
OCT = [_ref("202510-citibike-tripdata.zip")]


def test_parse_months_sorts_and_dedupes() -> None:
    assert discover.parse_months(" 2025-10,2019-10,2025-10 ") == ["2019-10", "2025-10"]


@pytest.mark.parametrize("text", ["", "2025-13", "2025-1", "202510", "2025-10,x"])
def test_parse_months_rejects(text: str) -> None:
    with pytest.raises(ValueError, match="YYYY-MM"):
        discover.parse_months(text)


@pytest.mark.parametrize(
    "value", ["2025-10-06T15:00:00.000Z", "2025-10-06T15:00:00Z", "2025-10-06T15:00:00+00:00",
              "2025-10-06T11:00:00.000-04:00"],
)  # fmt: skip
def test_canonical_time_normalizes_iso_forms(value: str) -> None:
    assert discover.canonical_time(value) == LM


@pytest.mark.parametrize("value", ["Mon, 06 Oct 2025 15:00:00 GMT", "2025-10-06T15:00:00", ""])
def test_canonical_time_rejects(value: str) -> None:
    with pytest.raises(ValueError):
        discover.canonical_time(value)


def test_window_sources_uses_monthly_then_yearly_bundle() -> None:
    files = s3list.classify(
        [
            _obj("2019-citibike-tripdata.zip", 9000),
            _obj("202509-citibike-tripdata_2.zip", 2),
            _obj("202509-citibike-tripdata_1.zip", 1, "2025-10-06T15:00:00Z"),
            _obj("JC-202509-citibike-tripdata.csv.zip"),
        ]
    )
    got, errors = discover.window_sources(files, ["2019-10", "2025-09", "2025-11"])
    assert errors == []
    assert [s.key for s in got["2019-10"]] == ["2019-citibike-tripdata.zip"]
    assert got["2019-10"][0].yearly is True
    assert [s.key for s in got["2025-09"]] == [
        "202509-citibike-tripdata_1.zip",
        "202509-citibike-tripdata_2.zip",
    ]
    assert got["2025-09"][0].last_modified == LM
    assert got["2025-11"] == []


@pytest.mark.parametrize(
    ("keys", "msg"),
    [
        (["202401-citibike-tripdata.zip", "202401-citibike-tripdata.csv.zip"], "2 naming families"),
        (["202401-citibike-tripdata.zip", "202401-citibike-tripdata_1.zip"], "unchunked key"),
        (["202401-citibike-tripdata_1.zip", "202401-citibike-tripdata_3.zip"], "not 1..2"),
        (["202401-citibike-tripdata_2.zip"], "not 1..1"),
    ],
)
def test_mixed_families_or_chunk_gaps_are_errors(keys: list[str], msg: str) -> None:
    files = s3list.classify([_obj(k) for k in keys])
    _, errors = discover.window_sources(files, ["2024-01"])
    assert len(errors) == 1 and msg in errors[0]


def test_latest_months_ignores_yearly_bundles() -> None:
    files = s3list.classify(
        [_obj(k) for k in ["2024-citibike-tripdata.zip", "202508-citibike-tripdata.zip",
                           "202509-citibike-tripdata_1.zip", "202510-citibike-tripdata.zip"]]
    )  # fmt: skip
    assert discover.latest_months(files, 2) == ["2025-09", "2025-10"]
    assert discover.latest_months(files, 3) == ["2025-08", "2025-09", "2025-10"]
    assert discover.latest_months(files, 4)[0] == "2025-07"  # a gap is kept, diff errors


def test_latest_months_counts_calendar_months_across_a_bundled_year() -> None:
    files = s3list.classify(
        [_obj("2025-citibike-tripdata.zip", 9000), _obj("202601-citibike-tripdata.zip")]
    )
    months = discover.latest_months(files, 3)
    assert months == ["2025-11", "2025-12", "2026-01"]
    got, errors = discover.window_sources(files, months)
    assert errors == []
    assert [s.key for s in got["2025-11"]] == ["2025-citibike-tripdata.zip"]
    plan = discover.diff(None, got)
    assert plan.downloads()["2025-citibike-tripdata.zip"] == ["2025-11", "2025-12"]


def test_first_run_is_all_new() -> None:
    plan = discover.diff(None, {"2025-09": SEP})
    assert [d.status for d in plan.months] == ["new"]
    assert plan.rebuild is True


def test_unchanged_listing_is_a_no_op() -> None:
    plan = discover.diff(_m({"2025-09": SEP}), {"2025-09": SEP})
    assert [d.status for d in plan.months] == ["unchanged"]
    assert plan.rebuild is False
    assert plan.to_json()["counts"]["unchanged"] == 1


@pytest.mark.parametrize(
    "new",
    [
        [_ref("202509-citibike-tripdata.zip", size=101)],
        [_ref("202509-citibike-tripdata.zip", lm="2026-01-01T00:00:00.000Z")],
        [_ref("2025-citibike-tripdata.zip", 9000)],  # moved into the yearly bundle
        [_ref("202509-citibike-tripdata_1.zip"), _ref("202509-citibike-tripdata_2.zip")],
    ],
)
def test_any_source_change_is_changed(new: list[SourceRef]) -> None:
    plan = discover.diff(_m({"2025-09": SEP}), {"2025-09": new})
    (d,) = plan.months
    assert d.status == "changed"
    assert d.previous == SEP
    assert plan.rebuild is True


def test_held_listing_does_not_rebuild_until_released() -> None:
    bad = [_ref("202509-citibike-tripdata.zip", size=10)]
    prev = _m({"2025-09": SEP}, held={"2025-09": bad})
    plan = discover.diff(prev, {"2025-09": bad})
    assert [d.status for d in plan.months] == ["held"]
    assert plan.rebuild is False
    assert discover.manifest_months(plan)["2025-09"]["sources"][0]["size"] == 100
    # A newer upload than the held one is a normal change again.
    newer = [_ref("202509-citibike-tripdata.zip", size=99)]
    assert discover.diff(prev, {"2025-09": newer}).months[0].status == "changed"
    # A manual dispatch releases the hold; publish applies it and clears `held`.
    released = discover.diff(prev, {"2025-09": bad}, release_holds=True)
    assert released.rebuild is True and released.released == ["2025-09"]
    assert discover.manifest_months(released)["2025-09"] == {
        "sources": [{"key": "202509-citibike-tripdata.zip", "size": 10,
                     "last_modified": LM, "yearly": False}]
    }  # fmt: skip


def test_held_month_blocks_a_rebuild_triggered_elsewhere() -> None:
    bad = [_ref("202509-citibike-tripdata.zip", size=10)]
    prev = _m({"2025-09": SEP, "2025-10": OCT}, held={"2025-09": bad})
    plan = discover.diff(
        prev, {"2025-09": bad, "2025-10": [_ref("202510-citibike-tripdata.zip", 7)]}
    )
    assert plan.blocked == ["2025-09"]
    assert plan.rebuild is False
    held = discover.manifest_months(plan)["2025-09"]
    assert held["sources"][0]["size"] == 100 and held["held"][0]["size"] == 10


def test_vanished_source_keeps_outputs_and_blocks_any_rebuild() -> None:
    changed_oct = [_ref("202510-citibike-tripdata.zip", size=5)]
    plan = discover.diff(
        _m({"2025-09": SEP, "2025-10": OCT}), {"2025-09": [], "2025-10": changed_oct}
    )
    assert [d.status for d in plan.months] == ["vanished", "changed"]
    assert plan.blocked == ["2025-09"]
    assert plan.rebuild is False
    assert discover.manifest_months(plan)["2025-09"] == {
        "sources": [{"key": "202509-citibike-tripdata.zip", "size": 100,
                     "last_modified": LM, "yearly": False}]
    }  # fmt: skip


def test_rolling_window_new_plus_dropped_rebuilds() -> None:
    plan = discover.diff(
        _m({"2025-09": SEP, "2025-10": OCT}),
        {"2025-10": OCT, "2025-11": [_ref("202511-citibike-tripdata.zip")]},
    )
    assert [(d.month, d.status) for d in plan.months] == [
        ("2025-09", "dropped"),
        ("2025-10", "unchanged"),
        ("2025-11", "new"),
    ]
    assert plan.rebuild is True
    assert list(discover.manifest_months(plan)) == ["2025-10", "2025-11"]


def test_empty_listing_against_a_manifest_is_an_error() -> None:
    plan = discover.diff(_m({"2025-09": SEP, "2025-10": OCT}), {"2025-09": [], "2025-10": []})
    assert any("refusing to go stale" in e for e in plan.errors)
    assert plan.rebuild is False


def test_window_month_with_no_source_ever_is_an_error_and_blocks_rebuild() -> None:
    plan = discover.diff(None, {"2025-09": SEP, "2025-12": []})
    assert plan.errors == ["no source file for 2025-12"]
    assert plan.rebuild is False
    with pytest.raises(ValueError, match="errors"):
        discover.manifest_months(plan)


def test_downloads_lists_a_yearly_bundle_once() -> None:
    y = [_ref("2025-citibike-tripdata.zip", 9000)]
    plan = discover.diff(None, {"2025-01": y, "2025-02": y, "2025-09": SEP})
    assert plan.downloads() == {
        "2025-citibike-tripdata.zip": ["2025-01", "2025-02"],
        "202509-citibike-tripdata.zip": ["2025-09"],
    }


def test_load_manifest_missing_is_none(tmp_path: Path) -> None:
    assert discover.load_manifest(tmp_path / "manifest.json") is None


_GOOD = {"key": "k.zip", "size": 1, "last_modified": LM, "yearly": False}


@pytest.mark.parametrize(
    "doc",
    [
        {"schema_version": 2, "months": {}},
        {"months": {}},
        {"schema_version": 1},
        [],
        {"schema_version": 1, "months": {"2025-9": {"sources": []}}},
        {"schema_version": 1, "months": {"2025-09": {}}},
        {"schema_version": 1, "months": {"2025-09": []}},
        {"schema_version": 1, "months": {"2025-09": {"sources": [{**_GOOD, "yearly": "false"}]}}},
        {"schema_version": 1, "months": {"2025-09": {"sources": [{**_GOOD, "size": "1"}]}}},
        {"schema_version": 1, "months": {"2025-09": {"sources": [{"key": "k.zip"}]}}},
        {"schema_version": 1, "months": {"2025-09": {"sources": [_GOOD], "held": {}}}},
        {
            "schema_version": 1,
            "months": {"2025-09": {"sources": [{**_GOOD, "last_modified": "x"}]}},
        },
    ],
)
def test_load_manifest_rejects_unreadable_content(tmp_path: Path, doc: object) -> None:
    p = tmp_path / "manifest.json"
    p.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        discover.load_manifest(p)


def test_load_manifest_rejects_non_json(tmp_path: Path) -> None:
    p = tmp_path / "manifest.json"
    p.write_text("{oops")
    with pytest.raises(ValueError, match="not JSON"):
        discover.load_manifest(p)


def test_manifest_round_trips_with_held_and_other_time_forms(tmp_path: Path) -> None:
    cur = {"2025-09": SEP, "2019-10": [_ref("2019-citibike-tripdata.zip")]}
    months = discover.manifest_months(discover.diff(None, cur))
    months["2025-09"]["sources"][0]["last_modified"] = "2025-10-06T15:00:00+00:00"
    months["2025-09"]["held"] = [{**_GOOD, "key": "202509-citibike-tripdata.zip"}]
    p = tmp_path / "manifest.json"
    p.write_text(json.dumps({"schema_version": 1, "months": months}))
    got = discover.load_manifest(p)
    assert got is not None
    assert got.sources == cur
    assert [s.size for s in got.held["2025-09"]] == [1]


def test_gbfs_staleness(tmp_path: Path) -> None:
    from datetime import date

    assert discover.gbfs_staleness(tmp_path, date(2026, 1, 10)) is None
    for dt in ("2026-01-05", "2026-01-07"):
        (tmp_path / f"dt={dt}.csv.gz").write_bytes(b"")
    assert discover.gbfs_staleness(tmp_path, date(2026, 1, 9)) == (date(2026, 1, 7), 2)
    assert discover.gbfs_staleness(tmp_path, date(2026, 1, 10)) == (date(2026, 1, 7), 3)
    (tmp_path / "dt=2026-02-30.csv.gz").write_bytes(b"")  # select_gbfs reports this one
    assert discover.gbfs_staleness(tmp_path, date(2026, 1, 10)) is None
