"""discover CLI end to end on the paged fixture listing, with the manifest carried between
runs the way publish will commit it: first run, replay, revision, vanish, hold, failures."""

import json
from pathlib import Path

import pytest

from citibike_flow import discover, http, probe
from tests.conftest import station, write_gbfs_day

FIX = Path(__file__).parent.parent / "fixtures"
MONTHS = "2025-09,2025-10,2019-10"


def _gbfs_args(tmp_path: Path) -> list[str]:
    """One captured GBFS day and a fixed code version: the inputs besides the listing
    (P78, P79), held constant here so only the listing decides."""
    if not (tmp_path / "gbfs").exists():
        write_gbfs_day(tmp_path / "gbfs", "2025-12-01", [station("5000.01")])
    return ["--gbfs-dir", str(tmp_path / "gbfs"), "--code-version", "c0", "--today", "2025-12-02"]


def _pages(page1: str | None = None, page2: str | None = None) -> list[str]:
    return [
        page1 or (FIX / "list_page1.xml").read_text(),
        page2 or (FIX / "list_page2.xml").read_text(),
    ]


def _serve(
    monkeypatch: pytest.MonkeyPatch, pages: list[str], fail_page2: bool = False
) -> list[str]:
    calls: list[str] = []

    def fake_get(url: str, **_: object) -> bytes:
        calls.append(url)
        if not url.startswith(probe.BUCKET_URL + "?list-type=2"):
            raise AssertionError(f"unexpected fetch {url}")
        if "continuation-token=" in url:
            if fail_page2:
                raise http.FetchError("GET listing: HTTP 503")
            return pages[1].encode()
        return pages[0].encode()

    monkeypatch.setattr(probe.http, "get", fake_get)
    return calls


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *extra: str) -> tuple[int, dict, str]:
    gh_out = tmp_path / "gh_output"
    gh_out.unlink(missing_ok=True)
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_out))
    plan_path = tmp_path / "plan.json"
    rc = discover.main(
        ["--months", MONTHS, "--manifest", str(tmp_path / "manifest.json"),
         "--out", str(plan_path), *_gbfs_args(tmp_path), *extra]
    )  # fmt: skip
    return rc, json.loads(plan_path.read_text()), gh_out.read_text()


def _publish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, release: bool = False) -> None:
    """Stand-in for publish: recompute the plan and commit the next manifest from it."""
    previous = discover.load_manifest(tmp_path / "manifest.json")
    files = discover.s3list.classify(probe.list_bucket())
    current, _ = discover.window_sources(files, discover.parse_months(MONTHS))
    plan = discover.diff(previous, current, release_holds=release)
    last = json.loads((tmp_path / "plan.json").read_text())  # the inputs the build read
    doc = {
        "schema_version": 1,
        "months": discover.manifest_months(plan),
        "inputs": {"gbfs": last["gbfs"]},
        "code_version": last["code_version"],
    }
    (tmp_path / "manifest.json").write_text(json.dumps(doc))


def test_first_run_replay_revision_vanish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _serve(monkeypatch, _pages())
    rc, plan, out = _run(tmp_path, monkeypatch, "--first-run")
    assert (rc, out) == (0, "rebuild=true\ngbfs_stale=false\n")
    assert plan["counts"]["new"] == 3
    assert len(calls) == 2 and "continuation-token=1ab%2FC%2Bd%3D%3D" in calls[1]
    assert plan["downloads"] == {
        "2019-citibike-tripdata.zip": ["2019-10"],
        "202509-citibike-tripdata.zip": ["2025-09"],
        "202510-citibike-tripdata.csv.zip": ["2025-10"],
    }
    _publish(tmp_path, monkeypatch)

    # Replay on the unchanged listing: nothing to do, and no --first-run needed.
    rc, plan, out = _run(tmp_path, monkeypatch)
    assert (rc, out) == (0, "rebuild=false\ngbfs_stale=false\n")
    assert plan["counts"]["unchanged"] == 3

    # October re-uploaded with a new size: only that month changes.
    page2 = (FIX / "list_page2.xml").read_text().replace("<Size>2100</Size>", "<Size>2050</Size>")
    _serve(monkeypatch, _pages(page2=page2))
    rc, plan, out = _run(tmp_path, monkeypatch)
    assert (rc, out) == (0, "rebuild=true\ngbfs_stale=false\n")
    assert {m["month"]: m["status"] for m in plan["months"]} == {
        "2019-10": "unchanged",
        "2025-09": "unchanged",
        "2025-10": "changed",
    }
    _publish(tmp_path, monkeypatch)

    # September disappears mid-relocation: outputs kept, run blocked, warning annotated.
    page1 = (FIX / "list_page1.xml").read_text().replace("202509-citibike-tripdata.zip", "x.txt")
    _serve(monkeypatch, _pages(page1=page1, page2=page2))
    rc, plan, out = _run(tmp_path, monkeypatch)
    assert (rc, out) == (3, "rebuild=false\ngbfs_stale=false\n")
    assert plan["blocked"] == ["2025-09"]
    _publish(tmp_path, monkeypatch)
    kept = json.loads((tmp_path / "manifest.json").read_text())["months"]["2025-09"]
    assert kept["sources"][0]["key"] == "202509-citibike-tripdata.zip"


def test_hold_survives_replay_until_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, _pages())
    _run(tmp_path, monkeypatch, "--first-run")
    _publish(tmp_path, monkeypatch)
    # A truncated re-upload of October; publish (P16) keeps old sources and records the hold.
    page2 = (FIX / "list_page2.xml").read_text().replace("<Size>2100</Size>", "<Size>200</Size>")
    _serve(monkeypatch, _pages(page2=page2))
    assert _run(tmp_path, monkeypatch)[2] == "rebuild=true\ngbfs_stale=false\n"
    previous = discover.load_manifest(tmp_path / "manifest.json")
    current, _ = discover.window_sources(
        discover.s3list.classify(probe.list_bucket()), discover.parse_months(MONTHS)
    )
    months = discover.manifest_months(discover.diff(previous, current), frozenset({"2025-10"}))
    assert months["2025-10"]["sources"][0]["size"] == 2100  # old outputs' sources kept
    assert months["2025-10"]["held"][0]["size"] == 200
    (tmp_path / "manifest.json").write_text(json.dumps({"schema_version": 1, "months": months}))

    for _ in range(2):  # the next daily runs do not rebuild the held month again
        rc, plan, out = _run(tmp_path, monkeypatch)
        assert (rc, out) == (3, "rebuild=false\ngbfs_stale=false\n")
        assert plan["counts"]["held"] == 1
    rc, plan, out = _run(tmp_path, monkeypatch, "--release-holds")
    assert (rc, out) == (0, "rebuild=true\ngbfs_stale=false\n")
    assert plan["released_holds"] == ["2025-10"]
    # Publish applies the released month (no P16 re-hold) and the hold is cleared.
    _publish(tmp_path, monkeypatch, release=True)
    month = json.loads((tmp_path / "manifest.json").read_text())["months"]["2025-10"]
    assert "held" not in month and month["sources"][0]["size"] == 200
    assert _run(tmp_path, monkeypatch)[:1] == (0,)


def test_latest_window_with_baseline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, _pages())
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "o"))
    rc = discover.main(
        ["--latest", "2", "--baseline", "2019-10", "--manifest", str(tmp_path / "m.json"),
         "--first-run", "--out", str(tmp_path / "p.json"), *_gbfs_args(tmp_path)]
    )  # fmt: skip
    assert rc == 0
    plan = json.loads((tmp_path / "p.json").read_text())
    assert [m["month"] for m in plan["months"]] == ["2019-10", "2025-09", "2025-10"]


def test_missing_month_exits_1_and_never_says_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _serve(monkeypatch, _pages())
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "o"))
    rc = discover.main(
        ["--months", "2025-09,2025-11", "--manifest", str(tmp_path / "m.json"), "--first-run",
         "--out", str(tmp_path / "p.json"), *_gbfs_args(tmp_path)]
    )  # fmt: skip
    assert rc == 1
    plan = json.loads((tmp_path / "p.json").read_text())
    assert plan["errors"] == ["no source file for 2025-11"]
    assert (tmp_path / "o").read_text() == "rebuild=false\ngbfs_stale=false\n"
    assert "::error::no source file for 2025-11" in capsys.readouterr().out


def test_missing_manifest_without_first_run_fails_before_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _serve(monkeypatch, _pages())
    with pytest.raises(SystemExit, match="--first-run"):
        _run(tmp_path, monkeypatch)
    assert calls == []


def test_unreadable_manifest_fails_before_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _serve(monkeypatch, _pages())
    (tmp_path / "manifest.json").write_text('{"schema_version": 99, "months": {}}')
    with pytest.raises(ValueError, match="schema_version"):
        _run(tmp_path, monkeypatch)
    assert calls == []


def test_listing_failure_partway_writes_no_rebuild_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, _pages(), fail_page2=True)
    gh_out = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_out))
    with pytest.raises(http.FetchError):
        discover.main(["--months", MONTHS, "--manifest", str(tmp_path / "m.json"), "--first-run",
                       "--out", str(tmp_path / "p.json"), *_gbfs_args(tmp_path)])  # fmt: skip
    assert not gh_out.exists() and not (tmp_path / "p.json").exists()


def test_stale_gbfs_warns_but_never_blocks_the_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """P90: newest day 2025-12-01; on 12-03 it is 2 days old (fine), on 12-04 it is 3."""
    _serve(monkeypatch, _pages())
    rc, plan, out = _run(tmp_path, monkeypatch, "--first-run", "--today", "2025-12-03")
    assert (rc, out) == (0, "rebuild=true\ngbfs_stale=false\n")
    assert "GBFS stale" not in capsys.readouterr().out
    rc, plan, out = _run(tmp_path, monkeypatch, "--first-run", "--today", "2025-12-04")
    assert (rc, plan["rebuild"], out) == (0, True, "rebuild=true\ngbfs_stale=true\n")
    assert "::warning::GBFS stale: newest captured day 2025-12-01 is 3 days old" in (
        capsys.readouterr().out
    )
    assert "stale" not in json.dumps(plan["gbfs"])  # clock-dependent: never in the inputs
