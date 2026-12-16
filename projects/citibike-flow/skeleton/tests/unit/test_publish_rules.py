"""M3b rules without a build: the P78 GBFS cutoff and digest, rebuild reasons (P79), the
hold manifest (P80), asset verification against the release (P81) and the commit
compare-and-swap."""

import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from citibike_flow import discover, fingerprint, publish

D = date.fromisoformat
END = D("2025-11-30")


@pytest.mark.parametrize(
    ("days", "cutoff"),
    [
        ([], None),
        # capture covers the window: all days up to the end + the next 3 observed days
        (
            ["2025-11-01", "2025-11-30", "2025-12-01", "2025-12-02", "2025-12-09", "2025-12-10"],
            "2025-12-09",
        ),  # fmt: skip
        # fewer than 3 days past the end yet: read them all (the set grows until it settles)
        (["2025-11-20", "2025-12-01"], "2025-12-01"),
        # capture started after the window (P6 floor): the first 3 captured days
        (["2026-01-05", "2026-01-06", "2026-01-08", "2026-01-09"], "2026-01-08"),
        # an outage right after the window: 3 *observed* days, however far apart
        (["2025-11-29", "2025-12-20", "2026-01-15", "2026-02-01", "2026-02-02"], "2026-02-01"),
    ],
)
def test_gbfs_cutoff(days: list[str], cutoff: str | None) -> None:
    got = fingerprint.gbfs_cutoff([D(d) for d in days], END)
    assert (got.isoformat() if got else None) == cutoff


def test_month_end() -> None:
    assert fingerprint.month_end("2025-12") == D("2025-12-31")
    assert fingerprint.month_end("2024-02") == D("2024-02-29")


def test_gbfs_digest_matches_the_rpt_build_formula(tmp_path: Path) -> None:
    a, b = tmp_path / "dt=2025-12-02.csv.gz", tmp_path / "dt=2025-12-01.csv.gz"
    a.write_bytes(b"two")
    b.write_bytes(b"one")
    got = fingerprint.gbfs_digest([(D("2025-12-02"), a), (D("2025-12-01"), b)])
    lines = (
        f"2025-12-01:{hashlib.sha256(b'one').hexdigest()}\n"
        f"2025-12-02:{hashlib.sha256(b'two').hexdigest()}"
    )
    assert got == {"days": 2, "digest": hashlib.sha256(lines.encode()).hexdigest()}


def test_gbfs_day_files_ignores_other_names_and_rejects_bad_dates(tmp_path: Path) -> None:
    (tmp_path / "dt=2025-12-01.csv.gz").write_bytes(b"x")
    (tmp_path / "README.md").write_text("x")
    assert list(fingerprint.gbfs_day_files(tmp_path)) == [D("2025-12-01")]
    assert fingerprint.gbfs_day_files(tmp_path / "missing") == {}
    (tmp_path / "dt=2025-02-30.csv.gz").write_bytes(b"x")
    with pytest.raises(ValueError, match="bad date"):
        fingerprint.gbfs_day_files(tmp_path)


def test_select_gbfs_uses_the_window_not_the_baseline(tmp_path: Path) -> None:
    for d in ("2019-11-30", "2025-11-30", "2025-12-01"):
        (tmp_path / f"dt={d}.csv.gz").write_bytes(d.encode())
    got = discover.select_gbfs(tmp_path, ["2019-11", "2025-11"], ["2019-11"])
    assert (got["cutoff"], got["days"]) == ("2025-12-01", 3)
    with pytest.raises(ValueError, match="gbfs.yml must run first"):
        discover.select_gbfs(tmp_path / "none", ["2025-11"], [])


def _ref(month: str = "2025-11") -> discover.SourceRef:
    return discover.SourceRef(f"{month.replace('-', '')}-citibike-tripdata.zip", 10, "x", False)


def _plan(status: discover.Status = "unchanged") -> discover.Plan:
    return discover.Plan([discover.MonthDiff("2025-11", status, [_ref()], [_ref()])], [])


GBFS = {"cutoff": "2025-12-03", "days": 4, "digest": "d" * 64}


@pytest.mark.parametrize(
    ("prev", "code", "force", "status", "reasons"),
    [
        (discover.Manifest({}, {}, "d" * 64, "c1"), "c1", False, "unchanged", []),
        (discover.Manifest({}, {}, "e" * 64, "c1"), "c1", False, "unchanged", ["gbfs"]),
        (discover.Manifest({}, {}, "d" * 64, "c0"), "c1", False, "unchanged", ["code"]),
        (discover.Manifest({}, {}, "d" * 64, "c1"), "c1", True, "unchanged", ["force"]),
        (discover.Manifest({}, {}, "d" * 64, "c1"), "c1", False, "changed", ["listing"]),
        (None, "c1", False, "new", ["listing"]),
    ],
)
def test_rebuild_reasons(
    prev: discover.Manifest | None, code: str, force: bool, status: Any, reasons: list[str]
) -> None:
    plan = discover.with_triggers(_plan(status), prev, GBFS, code, force)
    assert plan.reasons == reasons and plan.rebuild == bool(reasons)
    assert plan.to_json()["gbfs"] == GBFS and plan.to_json()["code_version"] == code


def test_blocked_plan_never_rebuilds_even_when_forced() -> None:
    plan = discover.Plan([discover.MonthDiff("2025-11", "held", [_ref()], [_ref()])], [])
    plan = discover.with_triggers(plan, discover.Manifest({}, {}), GBFS, "c", force=True)
    assert plan.reasons == ["gbfs", "code", "force"] and plan.rebuild is False


def test_load_manifest_reads_inputs(tmp_path: Path) -> None:
    p = tmp_path / "m.json"
    doc: dict[str, Any] = {"schema_version": 1, "months": {}, "inputs": {"gbfs": GBFS},
                           "code_version": "c1"}  # fmt: skip
    p.write_text(json.dumps(doc))
    m = discover.load_manifest(p)
    assert m is not None and (m.gbfs_digest, m.code_version) == ("d" * 64, "c1")
    doc["code_version"] = 3
    p.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="code_version"):
        discover.load_manifest(p)


def test_holds_and_hold_manifest_keep_the_published_state() -> None:
    prev = {
        "schema_version": 1,
        "months": {"2025-11": {"sources": [], "staged_rows": 100, "checksum": "a"}},
        "inputs": {"fingerprint": "f"},
        "outputs": {"assets": {"x": {}}},
    }
    plan_json = {"released_holds": [], "months": []}
    report = {"months": {"2025-11": {"staged_rows": 94, "checksum": "b"},
                         "2025-12": {"staged_rows": 5, "checksum": "c"}}}  # fmt: skip
    assert publish.holds(plan_json, report, prev) == ["2025-11"]
    assert publish.holds({"released_holds": ["2025-11"]}, report, prev) == []
    report["months"]["2025-11"]["staged_rows"] = 96  # 4 %: publish
    assert publish.holds(plan_json, report, prev) == []

    plan = discover.Plan(
        [discover.MonthDiff("2025-11", "changed", [_ref("2025-12")], [_ref()]),
         discover.MonthDiff("2025-12", "new", [_ref("2025-12")], [])], []
    )  # fmt: skip
    doc = publish.hold_manifest(prev, plan, ["2025-11"])
    assert doc["months"]["2025-11"]["held"][0]["key"] == "202512-citibike-tripdata.zip"
    assert "2025-12" not in doc["months"]  # the new month is not marked published
    doc["months"]["2025-11"].pop("held")
    assert doc == prev


def _publish_doc(tmp_path: Path, uploaded: list[str]) -> dict[str, Any]:
    assets = {}
    for name in ("old.parquet", *uploaded):
        p = tmp_path / name
        p.write_bytes(name.encode())
        assets[name] = {"sha256": publish.sha256_file(p), "size": p.stat().st_size}
    return {"upload": uploaded, "manifest": {"outputs": {"assets": assets}},
            "base_manifest_sha256": None}  # fmt: skip


def _rel(tmp_path: Path, names: list[str], digest: bool = True) -> dict[str, Any]:
    out = []
    for n in names:
        p = tmp_path / n
        a: dict[str, Any] = {"name": n, "size": p.stat().st_size, "state": "uploaded"}
        if digest:
            a["digest"] = "sha256:" + publish.sha256_file(p)
        out.append(a)
    return {"assets": out}


def test_finalize_checks_state_sizes_and_digests(tmp_path: Path) -> None:
    doc = _publish_doc(tmp_path, ["new.csv"])
    before = _rel(tmp_path, ["old.parquet"])
    after = _rel(tmp_path, ["old.parquet", "new.csv"])
    publish.finalize(doc, before, after)

    with pytest.raises(publish.PublishError, match="not in the release"):
        publish.finalize(doc, before, _rel(tmp_path, ["new.csv"]))
    bad = json.loads(json.dumps(after))
    bad["assets"][1]["digest"] = "sha256:" + "0" * 64
    with pytest.raises(publish.PublishError, match="sha256"):
        publish.finalize(doc, before, bad)
    bad["assets"][1]["size"] = 1
    with pytest.raises(publish.PublishError, match="size"):
        publish.finalize(doc, before, bad)
    bad = json.loads(json.dumps(after))
    bad["assets"][1]["state"] = "starter"
    with pytest.raises(publish.PublishError, match="state starter"):
        publish.finalize(doc, before, bad)
    with pytest.raises(publish.PublishError, match="no sha256 digest"):
        publish.finalize(doc, before, _rel(tmp_path, ["old.parquet", "new.csv"], digest=False))


def test_finalize_records_an_asset_left_by_an_earlier_attempt(tmp_path: Path) -> None:
    doc = _publish_doc(tmp_path, ["fct.parquet"])
    left = tmp_path / "left"
    left.mkdir()
    (left / "fct.parquet").write_bytes(b"other bytes, same content")
    rel = {"assets": _rel(tmp_path, ["old.parquet"])["assets"] + _rel(left, ["fct.parquet"])[
        "assets"
    ]}  # fmt: skip
    publish.finalize(doc, rel, rel)
    meta = doc["manifest"]["outputs"]["assets"]["fct.parquet"]
    assert meta["sha256"] == publish.sha256_file(left / "fct.parquet")
    assert meta["size"] == (left / "fct.parquet").stat().st_size


def test_held_listing_blocks_even_when_it_equals_the_published_one() -> None:
    prev = discover.Manifest({"2025-11": [_ref()]}, {"2025-11": [_ref()]})
    plan = discover.diff(prev, {"2025-11": [_ref()]})
    assert [d.status for d in plan.months] == ["held"] and plan.blocked == ["2025-11"]
    plan = discover.diff(prev, {"2025-11": [_ref()]}, release_holds=True)
    assert [d.status for d in plan.months] == ["unchanged"]


def test_check_base(tmp_path: Path) -> None:
    remote = tmp_path / "remote.json"
    remote.write_text('{"a": 1}')
    doc = {"base_manifest_sha256": publish.sha256_file(remote), "manifest": {"a": 2}}
    assert publish.check_base(doc, remote) == 0
    remote.write_text('{"a": 2}')
    assert publish.check_base(doc, remote) == publish.EXIT_ALREADY_DONE
    remote.write_text('{"a": 3}')
    with pytest.raises(publish.PublishError, match="changed since prepare"):
        publish.check_base(doc, remote)
    with pytest.raises(publish.PublishError, match="disappeared"):
        publish.check_base(doc, None)
    assert publish.check_base({"base_manifest_sha256": None, "manifest": {}}, None) == 0


def test_content_tag_names_content_not_bytes() -> None:
    assert publish.content_tag(3, "ab") == publish.content_tag(3, "ab")
    assert publish.content_tag(3, "ab") != publish.content_tag(4, "ab")
    assert len(publish.content_tag(3, "ab")) == 16


def _asset(i: int, name: str, state: str = "uploaded") -> dict[str, Any]:
    return {"id": i, "name": name, "state": state, "size": 1, "digest": "sha256:" + "0" * 64}


def _prune_inputs() -> tuple[dict[str, Any], dict[str, Any]]:
    manifest = {"outputs": {"assets": {"fct-b.parquet": {}, "run-2.json": {}}}}
    doc = {"manifest": manifest, "base_assets": ["fct-a.parquet", "run-1.json"]}
    return doc, json.loads(json.dumps(manifest))


def test_prune_keeps_two_generations_and_deletes_the_rest() -> None:
    doc, remote = _prune_inputs()
    release = {"assets": [
        _asset(1, "fct-a.parquet"), _asset(2, "run-1.json"),  # previous generation: grace
        _asset(3, "fct-b.parquet"), _asset(4, "run-2.json"),  # current
        _asset(5, "run-0.json"),  # two generations old
        _asset(6, "fct-x.parquet"),  # left by a failed attempt, never in a manifest
        _asset(7, "fct-y.parquet", state="starter"),  # unfinished upload
    ]}  # fmt: skip
    plan = publish.prune_plan(doc, remote, release)
    assert plan["keep"] == ["fct-a.parquet", "fct-b.parquet", "run-1.json", "run-2.json"]
    assert [(d["id"], d["name"]) for d in plan["delete"]] == [
        (6, "fct-x.parquet"), (7, "fct-y.parquet"), (5, "run-0.json"),
    ]  # fmt: skip
    assert plan["remaining"] == 4


def test_prune_first_publish_has_no_grace_generation() -> None:
    doc, remote = _prune_inputs()
    doc["base_assets"] = []
    release = {"assets": [_asset(3, "fct-b.parquet"), _asset(4, "run-2.json"),
                          _asset(8, "run-1.json")]}  # fmt: skip
    assert [d["name"] for d in publish.prune_plan(doc, remote, release)["delete"]] == ["run-1.json"]


@pytest.mark.parametrize(
    "breakage",
    ["other_manifest", "no_base", "missing_asset", "unfinished_asset", "empty_manifest"],
)
def test_prune_deletes_nothing_when_anything_looks_wrong(breakage: str) -> None:
    doc, remote = _prune_inputs()
    release = {"assets": [_asset(3, "fct-b.parquet"), _asset(4, "run-2.json"),
                          _asset(5, "run-0.json")]}  # fmt: skip
    if breakage == "other_manifest":  # someone else's manifest: base_assets is not its base
        remote["outputs"]["assets"]["fct-c.parquet"] = {}
    elif breakage == "no_base":  # publish.json from before P89
        del doc["base_assets"]
    elif breakage == "missing_asset":
        release["assets"] = release["assets"][1:]
    elif breakage == "unfinished_asset":
        release["assets"][0]["state"] = "new"
    else:
        doc["manifest"]["outputs"]["assets"] = {}
        remote["outputs"]["assets"] = {}
    with pytest.raises(publish.PublishError):
        publish.prune_plan(doc, remote, release)


def test_prune_cli_writes_the_plan_and_warns_when_assets_pile_up(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    doc, remote = _prune_inputs()
    doc["base_assets"] = [f"old-{i}" for i in range(publish.ASSET_WARN)]
    (tmp_path / "publish.json").write_text(json.dumps(doc))
    (tmp_path / "remote.json").write_text(json.dumps(remote))
    assets = [_asset(i, f"old-{i}") for i in range(publish.ASSET_WARN)]
    assets += [_asset(900, "fct-b.parquet"), _asset(901, "run-2.json"), _asset(902, "orphan")]
    (tmp_path / "release.json").write_text(json.dumps({"assets": assets}))
    args = [
        "prune", "--out", str(tmp_path), "--remote-manifest", str(tmp_path / "remote.json"),
        "--release", str(tmp_path / "release.json"), "--prune-out", str(tmp_path / "p.json"),
    ]  # fmt: skip
    assert publish.main(args) == 0
    plan = json.loads((tmp_path / "p.json").read_text())
    assert [d["id"] for d in plan["delete"]] == [902]
    assert "prune is not keeping up" in capsys.readouterr().out
    remote["outputs"]["assets"]["other"] = {}
    (tmp_path / "remote.json").write_text(json.dumps(remote))
    assert publish.main(args) == 1  # refused: nothing to delete is written
