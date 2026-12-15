"""`.github/scripts/gbfs-capture.sh` end to end against a local bare repo (M3a, P85–P88).

The remote is a real git repository reached over file://, the work tree is a shallow
clone like the Actions checkout, and the feed is a file:// URL. Covers: branch creation
only when asked, the exact bytes `citibike_flow.gbfs` writes, a re-run that neither
fetches nor commits, a push race on another day (rebuilt on the new tip, no force) and on
the same day (first capture kept), partial feeds refused, a lost day turning the run red,
and errors that push nothing.
"""

from __future__ import annotations

import gzip
import os
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest

from citibike_flow import gbfs
from tests.conftest import gbfs_payload, station

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("jq") is None, reason="needs bash and jq"
)

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "gbfs-capture.sh"
STATIONS = [station(f"{5000 + i}.0{i % 10}", capacity=10 + i) for i in range(10)]


def git(cwd: Path, *args: str, check: bool = True) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    proc = subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=False
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"git {args}: {proc.stderr}")
    return proc.stdout.strip()


class Repo:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.remote = tmp / "remote.git"
        git(tmp, "init", "-q", "--bare", "-b", "main", str(self.remote))
        seed = tmp / "seed"
        git(tmp, "init", "-q", "-b", "main", str(seed))
        (seed / "README.md").write_text("x\n")
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", "seed")
        git(seed, "push", "-q", self.remote.as_uri(), "main")
        self.work = tmp / "work"
        git(tmp, "clone", "-q", "--depth", "1", self.remote.as_uri(), str(self.work))
        self.feed = tmp / "feed.json"
        self.summary = tmp / "summary.md"
        self.write_feed(STATIONS)

    def write_feed(self, stations: list[dict[str, object]]) -> None:
        self.feed.write_bytes(gbfs_payload(stations))

    def run(self, dt: str, **env: str) -> subprocess.CompletedProcess[str]:
        e = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        e |= {
            "PYTHONPATH": str(ROOT / "src"),
            "PY": shutil.which("python3") or "python3",
            "GBFS_URL": self.feed.as_uri(),
            "CURL_PROTO": "=https,file",
            "DT": dt,
            "MIN_STATIONS": "1",
            "PUSH_BACKOFF_S": "0",
            "GITHUB_STEP_SUMMARY": str(self.summary),
            **env,
        }
        return subprocess.run(
            ["bash", str(SCRIPT)],
            cwd=self.work,
            env=e,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def tip(self) -> str:
        return git(self.remote, "rev-parse", "-q", "--verify", "refs/heads/data", check=False)

    def files(self) -> list[str]:
        return git(self.remote, "ls-tree", "--name-only", "data", "gbfs/").splitlines()

    def blob(self, dt: str) -> bytes:
        return subprocess.run(
            ["git", "show", f"data:gbfs/dt={dt}.csv.gz"],
            cwd=self.remote,
            capture_output=True,
            check=True,
        ).stdout

    def hook(self, body: str) -> None:
        h = self.remote / "hooks" / "pre-receive"
        h.write_text("#!/bin/bash\n" + body)
        h.chmod(0o755)

    def other_run_commit(self, dt: str, stations: list[dict[str, object]]) -> Path:
        """A second clone holding another run's unpushed commit on `data`."""
        other = self.tmp / f"other-{dt}"
        git(self.tmp, "clone", "-q", "-b", "data", self.remote.as_uri(), str(other))
        out = gbfs.write_day(
            gbfs.encode(gbfs.normalize(gbfs_payload(stations)).rows),
            other / "gbfs",
            date.fromisoformat(dt),
        )
        assert out == "written"
        git(other, "add", "gbfs")
        git(other, "commit", "-q", "-m", f"other run {dt}")
        return other


def expected(stations: list[dict[str, object]]) -> bytes:
    return gbfs.encode(gbfs.normalize(gbfs_payload(stations)).rows)


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path)


def test_missing_branch_needs_create_branch(repo: Repo) -> None:
    proc = repo.run("2025-12-01")
    assert proc.returncode == 1
    assert "create_branch=true" in proc.stdout
    assert repo.tip() == ""


def test_first_capture_then_rerun_is_a_noop(repo: Repo) -> None:
    proc = repo.run("2025-12-01", CREATE_BRANCH="true")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    tip = repo.tip()
    assert git(repo.remote, "rev-list", "--count", "data") == "1"  # a root commit
    assert repo.files() == ["gbfs/dt=2025-12-01.csv.gz"]
    assert repo.blob("2025-12-01") == expected(STATIONS)
    assert gzip.decompress(repo.blob("2025-12-01")).decode().count("\n") == 11
    assert "captured dt=2025-12-01, 10 stations" in repo.summary.read_text()
    assert git(repo.work, "rev-parse", "--is-shallow-repository") == "true"
    assert git(repo.work, "status", "--porcelain") == ""  # main checkout untouched

    # Same day again: no fetch (the feed URL is gone), no commit.
    repo.feed.unlink()
    proc = repo.run("2025-12-01")
    assert proc.returncode == 0, proc.stderr
    assert "already captured" in proc.stdout
    assert repo.tip() == tip


def test_next_day_appends_one_commit(repo: Repo) -> None:
    assert repo.run("2025-12-01", CREATE_BRANCH="true").returncode == 0
    first = repo.tip()
    changed = [*STATIONS[:9], station("5009.09", capacity=99)]
    repo.write_feed(changed)
    proc = repo.run("2025-12-02")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert git(repo.remote, "rev-parse", "data^") == first
    assert repo.files() == ["gbfs/dt=2025-12-01.csv.gz", "gbfs/dt=2025-12-02.csv.gz"]
    assert repo.blob("2025-12-01") == expected(STATIONS)
    assert repo.blob("2025-12-02") == expected(changed)


def test_push_race_on_another_day_rebuilds_on_the_new_tip(repo: Repo) -> None:
    assert repo.run("2025-12-01", CREATE_BRANCH="true").returncode == 0
    other = repo.other_run_commit("2025-12-02", STATIONS)
    other_sha = git(other, "rev-parse", "HEAD")
    # While our first push is received, the other run's push lands first.
    repo.hook(
        f'[ -e "{repo.tmp}/raced" ] && exit 0\n'
        f'touch "{repo.tmp}/raced"\n'
        f'env -i PATH="$PATH" HOME="$HOME" git -C "{other}" push -q origin HEAD:data\n'
    )
    proc = repo.run("2025-12-03")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "push rejected (attempt 1/3)" in proc.stderr
    assert git(repo.remote, "rev-parse", "data^") == other_sha  # fast-forward, no force
    assert repo.files() == [f"gbfs/dt=2025-12-0{d}.csv.gz" for d in (1, 2, 3)]


def test_push_race_on_the_same_day_keeps_the_first_capture(repo: Repo) -> None:
    assert repo.run("2025-12-01", CREATE_BRANCH="true").returncode == 0
    theirs = STATIONS[:9]
    other = repo.other_run_commit("2025-12-02", theirs)
    repo.hook(
        f'[ -e "{repo.tmp}/raced" ] && exit 0\n'
        f'touch "{repo.tmp}/raced"\n'
        f'env -i PATH="$PATH" HOME="$HOME" git -C "{other}" push -q origin HEAD:data\n'
    )
    proc = repo.run("2025-12-02")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "captured by another run" in proc.stdout
    assert repo.tip() == git(other, "rev-parse", "HEAD")
    assert repo.blob("2025-12-02") == expected(theirs)


def test_push_rejected_every_time_fails(repo: Repo) -> None:
    assert repo.run("2025-12-01", CREATE_BRANCH="true").returncode == 0
    tip = repo.tip()
    repo.hook("exit 1\n")
    proc = repo.run("2025-12-02")
    assert proc.returncode == 1
    assert "rejected 3 times" in proc.stdout
    assert repo.tip() == tip


def test_partial_feed_is_refused(repo: Repo) -> None:
    assert repo.run("2025-12-01", CREATE_BRANCH="true").returncode == 0
    tip = repo.tip()
    repo.write_feed(STATIONS[:7])  # 7 of 10 < 80 %
    proc = repo.run("2025-12-02")
    assert proc.returncode == 1
    assert "under 80% of 10" in proc.stdout
    repo.write_feed(STATIONS[:8])  # exactly 80 % passes
    proc = repo.run("2025-12-02", MIN_STATIONS="9")
    assert proc.returncode == 1
    assert "MIN_STATIONS=9" in proc.stdout
    assert repo.tip() == tip
    assert repo.run("2025-12-02").returncode == 0


def test_ratio_can_be_lowered_for_a_real_drop(repo: Repo) -> None:
    assert repo.run("2025-12-01", CREATE_BRANCH="true").returncode == 0
    repo.write_feed(STATIONS[:5])
    assert repo.run("2025-12-02").returncode == 1
    proc = repo.run("2025-12-02", MIN_RATIO_PCT="50")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert repo.blob("2025-12-02") == expected(STATIONS[:5])
    proc = repo.run("2025-12-03", MIN_RATIO_PCT="50.5")
    assert proc.returncode == 1
    assert "MIN_RATIO_PCT must be a non-negative integer" in proc.stdout


def test_push_race_with_identical_bytes_continues_to_the_gap_check(repo: Repo) -> None:
    # Same as "our push landed but the client saw an error": the day is not lost and
    # the run still checks yesterday (missing here → red).
    assert repo.run("2025-12-01", CREATE_BRANCH="true").returncode == 0
    other = repo.other_run_commit("2025-12-03", STATIONS)
    repo.hook(
        f'[ -e "{repo.tmp}/raced" ] && exit 0\n'
        f'touch "{repo.tmp}/raced"\n'
        f'env -i PATH="$PATH" HOME="$HOME" git -C "{other}" push -q origin HEAD:data\n'
    )
    proc = repo.run("2025-12-03")
    assert "identical bytes" in proc.stdout
    assert proc.returncode == 4
    assert "dt=2025-12-02 is missing" in proc.stdout


def test_branch_deleted_during_retry_is_not_recreated(repo: Repo) -> None:
    assert repo.run("2025-12-01", CREATE_BRANCH="true").returncode == 0
    repo.hook(
        f'env -i PATH="$PATH" git --git-dir="{repo.remote}" update-ref -d refs/heads/data\nexit 1\n'
    )
    proc = repo.run("2025-12-02")
    assert proc.returncode == 1
    assert "create_branch=true" in proc.stdout
    assert repo.tip() == ""


def test_long_history_does_not_break_the_listing(repo: Repo) -> None:
    """400 days on the branch: the sorted day list is far past a pipe buffer (SIGPIPE)."""
    assert repo.run("2024-11-01", CREATE_BRANCH="true").returncode == 0
    seed = repo.tmp / "seed-days"
    git(repo.tmp, "clone", "-q", "-b", "data", repo.remote.as_uri(), str(seed))
    first = date(2024, 11, 1).toordinal()
    data = expected(STATIONS)
    for i in range(1, 400):
        (seed / "gbfs" / f"dt={date.fromordinal(first + i).isoformat()}.csv.gz").write_bytes(data)
    git(seed, "add", "gbfs")
    git(seed, "commit", "-q", "-m", "400 days")
    git(seed, "push", "-q", "origin", "HEAD:data")
    day = date.fromordinal(first + 400).isoformat()
    for _ in range(5):  # the SIGPIPE was intermittent (~15-30 % of runs)
        proc = repo.run(day)
        assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(repo.files()) == 401


def test_lost_day_turns_the_run_red_after_capturing(repo: Repo) -> None:
    assert repo.run("2025-12-01", CREATE_BRANCH="true").returncode == 0
    proc = repo.run("2025-12-03")
    assert proc.returncode == 4
    assert "dt=2025-12-02 is missing" in proc.stdout
    assert "gbfs/dt=2025-12-03.csv.gz" in repo.files()  # the day itself is kept
    assert repo.run("2025-12-04").returncode == 0  # one red run per gap


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        ("bad_feed", "not a GBFS station_information document"),
        ("no_remote", "could not read"),
        ("bad_dt", "DT must be YYYY-MM-DD"),
    ],
)
def test_errors_push_nothing(repo: Repo, setup: str, message: str) -> None:
    assert repo.run("2025-12-01", CREATE_BRANCH="true").returncode == 0
    tip = repo.tip()
    env: dict[str, str] = {}
    dt = "2025-12-02"
    if setup == "bad_feed":
        repo.feed.write_text("<html>maintenance</html>")
    elif setup == "no_remote":
        git(repo.work, "remote", "add", "gone", (repo.tmp / "missing.git").as_uri())
        env["REMOTE"] = "gone"
    else:
        dt = "12/02/2025"
    proc = repo.run(dt, **env)
    assert proc.returncode == 1
    assert message in proc.stdout + proc.stderr
    assert repo.tip() == tip
