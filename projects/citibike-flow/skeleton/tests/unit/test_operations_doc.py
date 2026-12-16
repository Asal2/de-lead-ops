"""docs/OPERATIONS.md stays in step with the workflows (P91): every workflow and every
workflow_dispatch input is documented, with the default the workflow really uses."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
DOC = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")


def _dispatch_inputs(path: Path) -> dict[str, dict[str, Any]]:
    wf = yaml.safe_load(path.read_text(encoding="utf-8"))
    on = wf.get("on", wf.get(True))  # YAML 1.1 reads a bare `on` key as True
    dispatch = on.get("workflow_dispatch") if isinstance(on, dict) else None
    return (dispatch or {}).get("inputs") or {}


def _input_rows() -> dict[tuple[str, str], list[str]]:
    rows: dict[tuple[str, str], list[str]] = {}
    for line in DOC.splitlines():
        cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
        if len(cells) == 4 and cells[0].endswith(".yml"):  # the dispatch-inputs table
            rows[(cells[0], cells[1])] = cells
    return rows


def test_there_are_workflows_to_check() -> None:
    assert {p.name for p in WORKFLOWS} >= {"ci.yml", "gbfs.yml", "trips.yml", "probe.yml"}


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_workflow_is_in_the_workflow_table(path: Path) -> None:
    assert f"| `{path.name}` |" in DOC


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_dispatch_input_is_documented_with_its_default(path: Path) -> None:
    rows = _input_rows()
    for name, spec in _dispatch_inputs(path).items():
        row = rows.get((path.name, name))
        assert row is not None, f"{path.name} input {name} missing from OPERATIONS.md"
        if "default" in spec and spec["default"] != "":
            want = str(spec["default"]).lower()
            assert row[2].lower() == want, f"{path.name} {name}: doc {row[2]!r}, yml {want!r}"
        elif spec.get("required"):
            assert row[2] == "required"


def test_no_documented_input_is_stale() -> None:
    real = {(p.name, n) for p in WORKFLOWS for n in _dispatch_inputs(p)}
    assert set(_input_rows()) <= real
