"""Unit tests for citibike_flow.report: the dbt verdict, month checks, serialization."""

import json
from pathlib import Path
from typing import Any

import pytest

from citibike_flow import report

P = "citibike_flow"


def _node(kind: str, name: str) -> tuple[str, dict[str, Any]]:
    return f"{kind}.{P}.{name}", {"resource_type": kind, "package_name": P}


def _run(
    statuses: dict[str, str], which: str = "build", inv: str = "i1", **args: Any
) -> dict[str, Any]:
    return {
        "metadata": {"invocation_id": inv, "dbt_version": "1.12.8", "generated_at": "x"},
        "args": {"which": which, **args},
        "results": [
            {"unique_id": u, "status": s, "failures": 1 if s in ("fail", "warn") else None,
             "message": "Got 1 result" if s != "success" else None}
            for u, s in statuses.items()
        ],
    }  # fmt: skip


def _manifest(ids: list[str], inv: str = "i1") -> dict[str, Any]:
    nodes = dict(_node(*u.split(".")[0:3:2]) for u in ids)  # kind, name
    nodes["model.other_pkg.x"] = {"resource_type": "model", "package_name": "other_pkg"}
    nodes[f"analysis.{P}.a"] = {"resource_type": "analysis", "package_name": P}
    return {"metadata": {"invocation_id": inv}, "nodes": nodes}


GOOD = {f"model.{P}.fct_trips": "success", f"test.{P}.t1": "pass", f"test.{P}.t2": "warn"}


def test_green_build_with_a_warning_is_ok() -> None:
    sec, run = report.summarize_dbt(_run(GOOD), _manifest(list(GOOD)))
    assert sec["ok"] and sec["problems"] == [] and sec["failures"] == []
    assert sec["status_counts"] == {"pass": 1, "success": 1, "warn": 1}
    assert [w["unique_id"] for w in sec["warnings"]] == [f"test.{P}.t2"]
    assert sec["warnings"][0]["failures"] == 1
    assert run == {"dbt_invocation_id": "i1", "dbt_version": "1.12.8", "dbt_generated_at": "x"}


@pytest.mark.parametrize("status", ["fail", "error"])
def test_fail_or_error_is_not_ok(status: str) -> None:
    res = {**GOOD, f"test.{P}.t1": status}
    sec, _ = report.summarize_dbt(_run(res), _manifest(list(res)))
    assert not sec["ok"]
    assert sec["failures"][0]["unique_id"] == f"test.{P}.t1"
    assert sec["problems"] == [f"dbt {status}: test.{P}.t1"]


@pytest.mark.parametrize(
    ("run", "expect"),
    [
        (_run(GOOD, which="test"), "from `dbt test`, not `dbt build`"),
        (_run(GOOD, which="generate"), "from `dbt generate`, not `dbt build`"),
        (_run(GOOD, select=["fct_trips"]), "overridden build (select="),
        (_run(GOOD, exclude=["x"]), "overridden build (exclude="),
        (_run(GOOD, empty=True), "overridden build (empty=true)"),
        (
            _run(GOOD, vars={"min_station_match_share": 0.0}),
            '(vars={"min_station_match_share": 0.0})',
        ),
        (_run(GOOD, inv="other"), "different dbt invocations"),
    ],
)
def test_run_files_not_from_one_full_build_are_rejected(run: dict[str, Any], expect: str) -> None:
    sec, _ = report.summarize_dbt(run, _manifest(list(GOOD)))
    assert not sec["ok"]
    assert any(expect in p for p in sec["problems"]), sec["problems"]


def test_real_dbt_args_shape_is_accepted() -> None:
    # dbt 1.12.8 writes select/exclude as [] and vars as {} for a plain build
    sec, _ = report.summarize_dbt(_run(GOOD, select=[], exclude=[], vars={}), _manifest(list(GOOD)))
    assert sec["ok"], sec["problems"]


@pytest.mark.parametrize("status", ["skipped", "runtime error", "partial success", "no-op"])
def test_any_status_outside_the_allowlist_fails(status: str) -> None:
    res = {**GOOD, f"model.{P}.fct_trips": status}
    sec, _ = report.summarize_dbt(_run(res), _manifest(list(res)))
    assert sec["problems"] == [f"dbt {status}: model.{P}.fct_trips"]


def test_ephemeral_models_need_no_result() -> None:
    m = _manifest(list(GOOD))
    m["nodes"][f"model.{P}.eph"] = {
        "resource_type": "model", "package_name": P, "config": {"materialized": "ephemeral"},
    }  # fmt: skip
    sec, _ = report.summarize_dbt(_run(GOOD), m)
    assert sec["ok"], sec["problems"]


def test_message_keeps_the_first_line_only() -> None:
    run = _run({f"test.{P}.t1": "error"})
    run["results"][0]["message"] = "Runtime Error\n  in /tmp/abc/models/x.sql"
    sec, _ = report.summarize_dbt(run, _manifest([f"test.{P}.t1"]))
    assert sec["failures"][0]["message"] == "Runtime Error"


def test_node_without_a_result_is_not_ok() -> None:
    ids = [*GOOD, f"test.{P}.never_ran"]
    sec, _ = report.summarize_dbt(_run(GOOD), _manifest(ids))
    assert sec["problems"] == [f"1 nodes have no result: test.{P}.never_ran"]


def test_empty_manifest_is_not_ok() -> None:
    sec, _ = report.summarize_dbt(_run({}), {"metadata": {"invocation_id": "i1"}, "nodes": {}})
    assert "manifest lists no models or tests" in sec["problems"]


def test_long_messages_are_cut() -> None:
    run = _run({f"test.{P}.t1": "error"})
    run["results"][0]["message"] = "x" * 2000
    sec, _ = report.summarize_dbt(run, _manifest([f"test.{P}.t1"]))
    assert len(sec["failures"][0]["message"]) == 500


def test_unverified_models_lists_every_source_model_not_built() -> None:
    built = {m: "success" for m in report.SOURCE_MODELS}
    assert report.unverified_models(_run(built)) == []
    built[f"model.{P}.fct_trips"] = "skipped"
    del built[f"model.{P}.rpt_reconciliation"]
    assert report.unverified_models(_run(built)) == [
        f"model.{P}.fct_trips",
        f"model.{P}.rpt_reconciliation",
    ]


BOOLS = {"rows_accounted", "dbt_reads_stage", "out_of_month_carried", "has_mart_rows", "month_ok"}


def _recon(month: str, **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "month": month, "era": "current", "file_rows": 10, "staged_rows": 10,
        "rows_accounted": True, "dbt_reads_stage": True, "out_of_month_carried": True,
        "has_mart_rows": True, "month_ok": True, "min_station_match_share": 0.95,
        "baseline_max_distance_m": 150.0, "latest_gbfs_dt": "2025-01-01",
    }  # fmt: skip
    return row | over


def test_month_checks_copy_the_sql_booleans() -> None:
    recon = [_recon("2025-11", dbt_reads_stage=False, month_ok=False), _recon("2025-10")]
    months, problems = report.month_checks(recon, BOOLS, ["2025-10", "2025-11"])
    assert [m["month"] for m in months] == ["2025-10", "2025-11"]
    assert months[0]["ok"] is True
    assert months[1]["ok"] is False
    assert months[1]["checks"] == {
        "dbt_reads_stage": False,
        "has_mart_rows": True,
        "out_of_month_carried": True,
        "rows_accounted": True,
    }
    assert problems == ["month 2025-11: dbt_reads_stage is false"]
    # thresholds, ids and checks live elsewhere, not among the counts
    assert set(months[0]) == {"month", "era", "ok", "checks", "file_rows", "staged_rows"}


def test_a_new_sql_check_is_picked_up_not_counted() -> None:
    months, problems = report.month_checks(
        [_recon("2025-11", new_eq=False, month_ok=False)], BOOLS | {"new_eq"}, ["2025-11"]
    )
    assert months[0]["checks"]["new_eq"] is False and "new_eq" not in months[0]
    assert problems == ["month 2025-11: new_eq is false"]


def test_null_check_is_false() -> None:
    months, problems = report.month_checks(
        [_recon("2025-11", rows_accounted=None, month_ok=None)], BOOLS, ["2025-11"]
    )
    assert months[0]["ok"] is False
    assert problems == ["month 2025-11: rows_accounted is false"]


def test_month_ok_false_alone_is_still_a_problem() -> None:
    _, problems = report.month_checks([_recon("2025-11", month_ok=False)], BOOLS, ["2025-11"])
    assert problems == ["month 2025-11: month_ok is false"]


def test_window_must_match_the_built_months() -> None:
    _, problems = report.month_checks(
        [_recon("2025-11"), _recon("2025-09")], BOOLS, ["2025-10", "2025-11"]
    )
    assert problems == [
        "month 2025-10 is in the window but was not built",
        "month 2025-09 was built but is not in the window",
    ]


def test_non_finite_floats_become_null() -> None:
    assert report._clean(float("nan")) is None
    assert report._clean(float("-inf")) is None


def test_empty_window_writes_nothing(tmp_path: Path) -> None:
    rc = report.main(
        ["--warehouse", "x", "--target-dir", str(tmp_path), "--out-dir", str(tmp_path / "o"),
         "--expected-months", " , "]
    )  # fmt: skip
    assert rc == 2 and not (tmp_path / "o").exists()


def test_dumps_is_deterministic_and_strict() -> None:
    a = report.dumps({"b": report._clean(-0.0), "a": [1, None]})
    assert a == report.dumps({"a": [1, None], "b": 0.0})
    assert a.endswith("}\n") and '"b": 0.0' in a
    with pytest.raises(ValueError):
        report.dumps({"x": float("nan")})


def test_write_atomic_leaves_no_temp_file(tmp_path: Path) -> None:
    out = tmp_path / "o" / "status.json"
    report.write_atomic(out, report.dumps({"ok": True}))
    report.write_atomic(out, report.dumps({"ok": False}))
    assert json.loads(out.read_text()) == {"ok": False}
    assert [p.name for p in out.parent.iterdir()] == ["status.json"]


@pytest.mark.parametrize("missing", ["run_results.json", "manifest.json"])
def test_missing_run_file_is_an_input_error(tmp_path: Path, missing: str) -> None:
    for name in {"run_results.json", "manifest.json"} - {missing}:
        (tmp_path / name).write_text("{}")
    with pytest.raises(report.InputError, match=missing):
        report.load_dbt_run(tmp_path)


def test_non_object_run_file_is_an_input_error(tmp_path: Path) -> None:
    (tmp_path / "run_results.json").write_text("[]")
    (tmp_path / "manifest.json").write_text("{}")
    with pytest.raises(report.InputError, match="not a JSON object"):
        report.load_dbt_run(tmp_path)


def test_inputs_section_from_the_build_row() -> None:
    ref = {"key": "k.zip", "size": 1, "last_modified": "2025-12-01T08:00:00Z", "yearly": False}
    row = {
        "stage_report": json.dumps({"schema_version": 3, "months": {"2025-11": {"inputs": [ref]}}}),
        "gbfs_days": 3,
        "gbfs_digest": "a" * 64,
    }
    section, problems = report.inputs_section(row)
    assert problems == [] and isinstance(section, dict)
    assert section["gbfs"] == {"days": 3, "digest": "a" * 64}
    assert section["months"]["2025-11"][0]["last_modified"] == "2025-12-01T08:00:00.000Z"


@pytest.mark.parametrize(
    ("over", "expect"),
    [
        ({"stage_report": "{not json"}, "inputs not verified: Expecting"),
        ({"stage_report": json.dumps({"schema_version": 2, "months": {}})}, "schema_version 2"),
        ({"gbfs_days": 0}, "no GBFS day"),
        ({"gbfs_digest": None}, "gbfs_digest None"),
    ],
)
def test_bad_build_inputs_are_unverified(over: dict[str, Any], expect: str) -> None:
    ref = {"key": "k.zip", "size": 1, "last_modified": "2025-12-01T08:00:00Z", "yearly": False}
    row = {
        "stage_report": json.dumps({"schema_version": 3, "months": {"2025-11": {"inputs": [ref]}}}),
        "gbfs_days": 3,
        "gbfs_digest": "a" * 64,
    } | over
    section, problems = report.inputs_section(row)
    assert section == "unverified"
    assert len(problems) == 1 and expect in problems[0], problems
