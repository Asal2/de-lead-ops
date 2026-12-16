"""M3b end to end on fixtures: discover → stage → dbt build → report → publish (prepare,
a fake release, finalize, check-base) → manifest.json, carried between runs the way the
workflow commits it to `data`.

Shows criterion 2/6 behaviour on the data flow: the first run uploads every output; a
replay on the same listing, GBFS day set and code is a no-op (also after a GBFS day past
the P78 cutoff arrives); a forced rebuild reproduces every content checksum and uploads
only the run files; a row-loss revision is held with the previous manifest kept; a
tampered checksum fails the forced rebuild; Python's GBFS digest equals dbt's.
"""

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from citibike_flow import discover, publish, report, s3list, stage
from tests.conftest import station, write_gbfs_day, write_trip_zip
from tests.integration import test_mart_flow as mart
from tests.integration.test_dbt_flow import _build, project_env
from tests.integration.test_stage_flow import Bucket

LM = "2025-12-02T10:00:00.000Z"
CODE = "code-v1"


class Pipeline:
    """One tmp workspace: a bucket, a `data` branch dir, a release dir."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp, self.mp = tmp, monkeypatch
        self.bucket = tmp / "bucket"
        self.data = tmp / "data"
        self.release = tmp / "release"
        for d in (self.bucket, self.data / "gbfs", self.release):
            d.mkdir(parents=True)
        self.last_modified = dict.fromkeys(mart.MONTHS.values(), LM)
        self.write_month("2025-11", mart.NOV_2025)
        self.write_month("2019-11", mart.NOV_2019)
        self.project = project_env(tmp, monkeypatch)
        stations = [station(s, lat=lat, lon=lon) for s, (lat, lon) in mart.CUR.items()]
        # One day before the window, then 3 observed days after it: the P78 set is settled.
        for dt in ("2025-01-01", "2025-12-01", "2025-12-02", "2025-12-03"):
            write_gbfs_day(self.data / "gbfs", dt, stations)
        self.stations = stations
        monkeypatch.setattr(discover.probe, "list_bucket", self.listing)

    def write_month(self, month: str, rows: list[list[str]], lm: str = LM) -> None:
        key = mart.MONTHS[month]
        write_trip_zip(self.bucket / key, {key.replace(".zip", ".csv"): mart._csv(rows)})
        self.last_modified[key] = lm

    def listing(self) -> list[s3list.S3Object]:
        return [
            s3list.S3Object(p.name, p.stat().st_size, self.last_modified[p.name], "e")
            for p in sorted(self.bucket.iterdir())
        ]

    def discover(self, *extra: str, code: str = CODE) -> tuple[int, dict[str, Any]]:
        self.mp.setenv("GITHUB_OUTPUT", str(self.tmp / "gh_output"))
        rc = discover.main(
            ["--months", "2025-11", "--baseline", "2019-11",
             "--manifest", str(self.data / "manifest.json"), "--gbfs-dir", str(self.data / "gbfs"),
             "--code-version", code, "--out", str(self.tmp / "plan.json"), *extra]
        )  # fmt: skip
        return rc, json.loads((self.tmp / "plan.json").read_text())

    def build(self, plan: dict[str, Any]) -> None:
        """stage → GBFS days ≤ cutoff → fresh warehouse → dbt build → report (the
        workflow's steps)."""
        rc = stage.main(
            ["--plan", str(self.tmp / "plan.json"), "--out", str(self.tmp / "staged"),
             "--report", str(self.tmp / "stage_report.json")],
            fetch=Bucket(self.bucket),
        )  # fmt: skip
        assert rc == 0
        # The 2019 fixture uses the current header; mark it the way M1c's stage will.
        path = self.tmp / "stage_report.json"
        doc = json.loads(path.read_text())
        doc["months"]["2019-11"]["era"] = "legacy"
        path.write_text(json.dumps(doc))
        shutil.rmtree(self.tmp / "gbfs", ignore_errors=True)
        (self.tmp / "gbfs").mkdir()
        for name in plan["gbfs"]["files"]:
            shutil.copy(self.data / "gbfs" / name, self.tmp / "gbfs" / name)
        (self.tmp / "wh.duckdb").unlink(missing_ok=True)
        ok, _ = _build(self.project)
        assert ok
        shutil.rmtree(self.tmp / "target_build", ignore_errors=True)
        shutil.copytree(self.tmp / "target", self.tmp / "target_build")
        months = ",".join(m["month"] for m in plan["months"] if m["sources"])
        rc = report.main(
            ["--warehouse", str(self.tmp / "wh.duckdb"), "--target-dir",
             str(self.tmp / "target_build"), "--out-dir", str(self.tmp / "report"),
             "--expected-months", months]
        )  # fmt: skip
        assert rc == 0

    def _release_json(self, name: str) -> Path:
        assets = [
            {"id": int(hashlib.sha256(p.name.encode()).hexdigest()[:8], 16), "name": p.name,
             "size": p.stat().st_size, "state": "uploaded",
             "digest": "sha256:" + publish.sha256_file(p)}
            for p in sorted(self.release.iterdir())
        ]  # fmt: skip
        out = self.tmp / name
        out.write_text(json.dumps({"assets": assets}))
        return out

    def publish(self, run_tag: str) -> tuple[int, dict[str, Any]]:
        """prepare → upload (never overwrite) → finalize → check-base → commit → prune."""
        pub = self.tmp / "publish"
        rc = publish.main(
            ["prepare", "--plan", str(self.tmp / "plan.json"),
             "--stage-report", str(self.tmp / "stage_report.json"),
             "--status-dir", str(self.tmp / "report"), "--target-dir",
             str(self.tmp / "target_build"), "--warehouse", str(self.tmp / "wh.duckdb"),
             "--manifest", str(self.data / "manifest.json"), "--out", str(pub),
             "--run-tag", run_tag]
        )  # fmt: skip
        if rc not in (0, publish.EXIT_HOLD):
            return rc, {}
        doc = json.loads((pub / "publish.json").read_text())
        before = self._release_json("before.json")
        for name in doc["upload"]:
            if not (self.release / name).exists():
                shutil.copy(pub / "assets" / name, self.release / name)
        after = self._release_json("after.json")
        new_manifest = self.tmp / "manifest.json"
        assert publish.main(
            ["finalize", "--out", str(pub), "--release-before", str(before),
             "--release-after", str(after), "--manifest-out", str(new_manifest)]
        ) == 0  # fmt: skip
        remote = self.data / "manifest.json"
        args = ["check-base", "--out", str(pub)]
        if remote.exists():
            args += ["--remote-manifest", str(remote)]
        assert publish.main(args) == 0
        shutil.copy(new_manifest, remote)
        # A retried commit step sees its own manifest and stops (exit 10).
        assert publish.main(args[:3] + ["--remote-manifest", str(remote)]) == 10
        # Prune (P89) against the re-read remote manifest and the release as it is now.
        now = self._release_json("now.json")
        assert publish.main(
            ["prune", "--out", str(pub), "--remote-manifest", str(remote), "--release",
             str(now), "--prune-out", str(self.tmp / "prune.json")]
        ) == 0  # fmt: skip
        self.pruned = json.loads((self.tmp / "prune.json").read_text())["delete"]
        for d in self.pruned:
            (self.release / d["name"]).unlink()
        return rc, doc

    def release_names(self) -> set[str]:
        return {p.name for p in self.release.iterdir()}


@pytest.fixture
def pipe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Pipeline:
    return Pipeline(tmp_path, monkeypatch)


def _manifest(pipe: Pipeline) -> dict[str, Any]:
    return json.loads((pipe.data / "manifest.json").read_text())


def test_publish_noop_force_and_code_change(pipe: Pipeline) -> None:
    rc, plan = pipe.discover("--first-run")
    assert rc == 0 and plan["rebuild"] and plan["reasons"] == ["listing"]
    assert plan["gbfs"]["cutoff"] == "2025-12-03" and plan["gbfs"]["days"] == 4
    assert plan["gbfs"]["files"][0] == "dt=2025-01-01.csv.gz" and len(plan["gbfs"]["files"]) == 4
    pipe.build(plan)
    status = json.loads((pipe.tmp / "report/status.json").read_text())
    # discover's Python digest is exactly the one dbt's rpt_build computed (P78).
    assert status["inputs"]["gbfs"] == {"days": 4, "digest": plan["gbfs"]["digest"]}
    rc, doc = pipe.publish("1.1")
    assert rc == 0 and doc["action"] == "upload" and doc["identical"] is None
    m1 = _manifest(pipe)
    kinds = sorted(a["kind"] for a in m1["outputs"]["assets"].values())
    assert kinds == ["fct", "fct", "mart", "mart", "run", "status"]
    assert sorted(doc["upload"]) == sorted(m1["outputs"]["assets"])
    assert m1["window"] == ["2019-11", "2025-11"] and m1["published_by"] == "1.1"
    assert m1["inputs"]["fingerprint"] == status["inputs"]["fingerprint"]
    assert m1["inputs"]["gbfs"]["cutoff"] == "2025-12-03"
    nov = m1["months"]["2025-11"]
    assert nov["staged_rows"] == 13 and nov["content"].startswith("13:")
    assert (pipe.release / nov["asset"]).exists()
    assert m1["code_version"] == CODE and m1["versions"]["duckdb"]

    # Replay: same listing, GBFS set, code → no-op. A day past the cutoff changes nothing.
    write_gbfs_day(pipe.data / "gbfs", "2026-01-10", pipe.stations)
    rc, plan = pipe.discover()
    assert (rc, plan["rebuild"], plan["reasons"]) == (0, False, [])
    assert plan["gbfs"]["cutoff"] == "2025-12-03"

    # Forced rebuild: identical content; only the run files are new assets.
    rc, plan = pipe.discover("--force")
    assert plan["reasons"] == ["force"]
    pipe.build(plan)
    rc, doc = pipe.publish("2.1")
    assert rc == 0 and doc["identical"] is True
    assert doc["upload"] == ["run-2.1.json"]
    m2 = _manifest(pipe)
    assert m2["outputs"]["checksums"] == m1["outputs"]["checksums"]
    assert m2["months"] == m1["months"]

    # A new code version rebuilds (P79); same content → data assets are reused.
    rc, plan = pipe.discover(code="code-v2")
    assert plan["reasons"] == ["code"]
    pipe.build(plan)
    rc, doc = pipe.publish("3.1")
    assert rc == 0 and doc["identical"] is None
    assert doc["upload"] == ["run-3.1.json"]
    assert pipe.discover(code="code-v2")[1]["rebuild"] is False
    # P89: the release keeps this manifest's assets and the previous one's; run 1's run
    # file is two generations old and goes, the reused data assets stay.
    m3 = _manifest(pipe)
    assert [d["name"] for d in pipe.pruned] == ["run-1.1.json"]
    assert pipe.release_names() == set(m3["outputs"]["assets"]) | set(m2["outputs"]["assets"])
    assert all((pipe.release / m["asset"]).exists() for m in m3["months"].values())


def test_row_loss_revision_is_held_then_released(pipe: Pipeline) -> None:
    _, plan = pipe.discover("--first-run")
    pipe.build(plan)
    pipe.publish("1.1")
    m1 = _manifest(pipe)

    # 2025-11 is re-uploaded without C13: 13 → 12 rows (7.7 % > 5 %).
    pipe.write_month("2025-11", mart.NOV_2025[:-1], lm="2025-12-05T10:00:00.000Z")
    rc, plan = pipe.discover()
    assert plan["reasons"] == ["listing"]
    pipe.build(plan)
    rc, doc = pipe.publish("2.1")
    assert rc == publish.EXIT_HOLD and doc["action"] == "hold" and doc["upload"] == []
    assert doc["held_rows"] == {"2025-11": {"published": 13, "refused": 12}}
    m2 = _manifest(pipe)
    held = m2["months"]["2025-11"].pop("held")
    assert held[0]["last_modified"] == "2025-12-05T10:00:00.000Z"
    assert m2 == m1  # P80: everything else is the published state
    assert pipe.pruned == [] and pipe.release_names() == set(m1["outputs"]["assets"])

    # The next scheduled run is blocked on the hold (exit 3, no rebuild).
    rc, plan = pipe.discover()
    assert (rc, plan["rebuild"], plan["blocked"]) == (3, False, ["2025-11"])

    # A dispatch with release_holds publishes the revision.
    rc, plan = pipe.discover("--release-holds")
    assert rc == 0 and plan["rebuild"]
    pipe.build(plan)
    rc, doc = pipe.publish("3.1")
    assert rc == 0 and doc["action"] == "upload"
    m3 = _manifest(pipe)
    assert m3["months"]["2025-11"]["staged_rows"] == 12 and "held" not in m3["months"]["2025-11"]
    assert any(n.startswith("fct_trips-2025-11-") for n in doc["upload"])
    assert not any(n.startswith("fct_trips-2019-11-") for n in doc["upload"])  # unchanged month
    # The superseded 2025-11 parquet stays one generation (m2 == m1 listed it), then goes.
    old_nov = m1["months"]["2025-11"]["asset"]
    assert (pipe.release / old_nov).exists()
    pipe.write_month("2025-11", mart.NOV_2025[:-1], lm="2025-12-06T10:00:00.000Z")  # same rows
    _, plan = pipe.discover()
    pipe.build(plan)
    rc, doc = pipe.publish("4.1")
    assert rc == 0 and doc["action"] == "upload"
    assert not (pipe.release / old_nov).exists()
    assert old_nov in [d["name"] for d in pipe.pruned]


def test_forced_rebuild_with_other_checksums_fails(pipe: Pipeline) -> None:
    _, plan = pipe.discover("--first-run")
    pipe.build(plan)
    pipe.publish("1.1")
    m = _manifest(pipe)
    m["outputs"]["checksums"]["fct_trips"]["checksum"] = "0" * 32
    (pipe.data / "manifest.json").write_text(json.dumps(m))
    _, plan = pipe.discover("--force")
    pipe.build(plan)
    rc, _ = pipe.publish("2.1")
    assert rc == 1
    assert json.loads((pipe.data / "manifest.json").read_text()) == m  # nothing committed


def test_unverified_build_is_not_published(pipe: Pipeline) -> None:
    _, plan = pipe.discover("--first-run")
    pipe.build(plan)
    path = pipe.tmp / "report/status.json"
    status = json.loads(path.read_text())
    status["ok"] = False
    path.write_text(json.dumps(status))
    rc, _ = pipe.publish("1.1")
    assert rc == 1 and not (pipe.data / "manifest.json").exists()


def test_hold_after_a_code_change_blocks_instead_of_rebuilding_daily(pipe: Pipeline) -> None:
    _, plan = pipe.discover("--first-run")
    pipe.build(plan)
    pipe.publish("1.1")
    # Same listing, new code, and the staged month comes out 7.7 % smaller (simulated by
    # rewriting the zip in place under the same size-independent listing entry).
    pipe.write_month("2025-11", mart.NOV_2025[:-1], lm=LM)
    pipe.last_modified[mart.MONTHS["2025-11"]] = LM
    key = mart.MONTHS["2025-11"]
    size = (pipe.bucket / key).stat().st_size
    pipe.mp.setattr(
        discover.probe,
        "list_bucket",
        lambda: [o if o.key != key else s3list.S3Object(key, size, LM, "e")
                 for o in pipe.listing()],
    )  # fmt: skip
    m1 = _manifest(pipe)
    m1["months"]["2025-11"]["sources"][0]["size"] = size  # as if the listing never changed
    (pipe.data / "manifest.json").write_text(json.dumps(m1))
    rc, plan = pipe.discover(code="code-v2")
    assert plan["reasons"] == ["code"]
    pipe.build(plan)
    rc, doc = pipe.publish("2.1")
    assert rc == publish.EXIT_HOLD
    # The next run is blocked by the hold (not another full rebuild every day).
    rc, plan = pipe.discover(code="code-v2")
    assert (rc, plan["rebuild"], plan["blocked"]) == (3, False, ["2025-11"])
