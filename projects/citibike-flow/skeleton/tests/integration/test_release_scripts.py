"""`.github/scripts/release-assets.sh` and `release-delete.sh` against a stub `gh` (P89).

release-assets pages the REST asset list (100 per page) and retries transient errors;
release-delete deletes what prune.json lists, treating 404 as done and other 4xx as
permanent. Neither may report success after a failed call.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("jq") is None, reason="needs bash and jq"
)

SCRIPTS = Path(__file__).resolve().parents[2] / ".github" / "scripts"

# Call n (1-based) uses status n of STUB_STATUSES (the last one repeats). Status 0 prints
# $STUB_DIR/out_<n> if present; errors print a JSON body on stdout and
# `gh: <msg> (HTTP <code>)` on stderr, like real gh.
STUB = """#!/bin/bash
echo "$@" >>"$STUB_DIR/calls"
n=$(wc -l <"$STUB_DIR/calls")
read -ra s <<<"$STUB_STATUSES"
idx=$(( n - 1 < ${#s[@]} ? n - 1 : ${#s[@]} - 1 ))
st=${s[$idx]}
if [ "$st" = 0 ]; then
  [ -f "$STUB_DIR/out_$n" ] && cat "$STUB_DIR/out_$n"
  exit 0
fi
echo '{"message":"stub"}'
if [ "$st" = net ]; then echo "error connecting to api.github.com" >&2; exit 1; fi
echo "gh: stub error (HTTP $st)" >&2
exit 1
"""


Result = tuple[subprocess.CompletedProcess[str], list[str]]


def _run(
    tmp: Path, script: str, args: list[str], statuses: str, outputs: dict[int, str] | None = None
) -> Result:
    stub = tmp / "stub"
    (stub / "bin").mkdir(parents=True)
    gh = stub / "bin" / "gh"
    gh.write_text(STUB)
    gh.chmod(0o755)
    (stub / "calls").touch()
    for n, text in (outputs or {}).items():
        (stub / f"out_{n}").write_text(text)
    env = {
        "PATH": f"{stub / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "REPO": "o/r",
        "GH_ATTEMPTS": "3",
        "GH_BACKOFF_S": "0",
        "STUB_STATUSES": statuses,
        "STUB_DIR": str(stub),
    }
    proc = subprocess.run(
        ["bash", str(SCRIPTS / script), *args],
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )  # fmt: skip
    return proc, (stub / "calls").read_text().splitlines()


def _page(start: int, n: int) -> str:
    return json.dumps([{"id": i, "name": f"a{i}"} for i in range(start, start + n)])


def test_assets_pages_until_a_short_page(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path, "release-assets.sh", ["7"], "0",
                       {1: _page(0, 100), 2: _page(100, 100), 3: _page(200, 3)})  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    assert len(json.loads(proc.stdout)["assets"]) == 203
    assert [c.split("&page=")[1] for c in calls] == ["1", "2", "3"]


def test_assets_exactly_100_reads_one_empty_page(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path, "release-assets.sh", ["7"], "0", {1: _page(0, 100), 2: "[]"})
    assert proc.returncode == 0, proc.stderr
    assert len(json.loads(proc.stdout)["assets"]) == 100 and len(calls) == 2


@pytest.mark.parametrize("first", ["502", "429", "net"])
def test_assets_retry_transient_errors(tmp_path: Path, first: str) -> None:
    proc, calls = _run(tmp_path, "release-assets.sh", ["7"], f"{first} 0", {2: _page(0, 2)})
    assert proc.returncode == 0, proc.stderr
    assert len(json.loads(proc.stdout)["assets"]) == 2 and len(calls) == 2


@pytest.mark.parametrize(("statuses", "n_calls"), [("404", 1), ("500", 3)])
def test_assets_fail_without_a_partial_list(tmp_path: Path, statuses: str, n_calls: int) -> None:
    proc, calls = _run(tmp_path, "release-assets.sh", ["7"], f"0 {statuses}", {1: _page(0, 100)})
    assert proc.returncode != 0
    assert proc.stdout == "" and "::error::" in proc.stderr
    assert len(calls) == 1 + n_calls


def _plan(tmp: Path, ids: list[int]) -> str:
    path = tmp / "prune.json"
    path.write_text(json.dumps({"delete": [{"id": i, "name": f"a{i}"} for i in ids]}))
    return str(path)


def test_delete_each_listed_asset(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path, "release-delete.sh", [_plan(tmp_path, [5, 6])], "0")
    assert proc.returncode == 0, proc.stderr
    assert calls == [
        "api -X DELETE repos/o/r/releases/assets/5 --silent",
        "api -X DELETE repos/o/r/releases/assets/6 --silent",
    ]


def test_delete_nothing_to_do(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path, "release-delete.sh", [_plan(tmp_path, [])], "0")
    assert (proc.returncode, calls) == (0, [])


def test_delete_404_is_done_and_5xx_is_retried(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path, "release-delete.sh", [_plan(tmp_path, [5, 6])], "404 503 0")
    assert proc.returncode == 0, proc.stdout
    assert "already gone: a5" in proc.stdout and "deleted a6" in proc.stdout
    assert len(calls) == 3


def test_delete_permanent_error_fails_but_tries_the_rest(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path, "release-delete.sh", [_plan(tmp_path, [5, 6])], "403 0")
    assert proc.returncode == 1
    assert "::error::could not delete release asset a5" in proc.stdout
    assert len(calls) == 2  # 403 is not retried; a6 is still deleted


def test_delete_retries_run_out(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path, "release-delete.sh", [_plan(tmp_path, [5])], "500")
    assert proc.returncode == 1 and len(calls) == 3


def test_delete_unreadable_plan_fails(tmp_path: Path) -> None:
    bad = tmp_path / "prune.json"
    bad.write_text("{not json")
    proc, calls = _run(tmp_path, "release-delete.sh", [str(bad)], "0")
    assert proc.returncode == 1 and calls == [] and "unreadable prune plan" in proc.stdout
