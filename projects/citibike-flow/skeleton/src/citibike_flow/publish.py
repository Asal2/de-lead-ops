"""M3b publish: verified build → release assets → manifest.json committed last (P3, P80–P84).

Runs after `report` in the same job as the build (P83). Four subcommands, each a small
step the workflow calls in order:

- `prepare`: refuses anything but a verified build of this plan (status.ok, same window,
  same GBFS days as discover chose). Applies the P16 row-loss hold per month: any hold
  commits the **previous manifest unchanged** plus the refused listing as `held`, uploads
  nothing and exits 3 (P80). Otherwise exports the outputs (one fct_trips Parquet per
  month, both marts as CSV, status.json, and run.json + run_results.json as one asset) under
  content-addressed asset names, so an unchanged month or mart reuses the asset the
  manifest already lists and is never uploaded again (P81). A forced rebuild on the same
  inputs and code must reproduce every content checksum, or it fails (criterion 6, P82).
  Writes `publish.json` (the action, the files to upload, the draft manifest) and the
  assets to upload under `<out>/assets/<name>`.
- `finalize`: given the release's asset list before and after the upload (the REST
  release's paged asset list), checks every asset the manifest lists: present, fully
  uploaded, and for the ones this run uploaded, the same size and SHA-256 (the release's
  `digest`) as the local file. Writes manifest.json.
- `check-base`: compare-and-swap before the commit to `data`: the remote manifest must
  still be the one `prepare` read (exit 0), or already be this run's (exit 10: done).
- `prune` (P89): after the commit, lists the release assets neither the committed manifest
  nor the one it replaced references, for the workflow to delete (GitHub caps a release at
  1000 assets). One generation of grace: a reader that fetched the previous manifest a
  moment ago still finds its assets. A hold commits a manifest too, so it counts as a
  generation (its assets equal the previous manifest's).

Asset names never repeat with different content (P81): Parquet bytes are not
deterministic (P11), so data assets are named by their *content* checksum, and a
same-named asset left by an earlier failed attempt is accepted as is. Nothing is ever
overwritten (`--clobber` is never used); only `prune` deletes, and only assets two
manifests no longer reference. The `outputs` release belongs to trips.yml alone.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from citibike_flow import discover, log, stage
from citibike_flow.checksum import content_checksum
from citibike_flow.report import CHECKSUM_RELATIONS, dumps, write_atomic

logger = log.get("citibike_flow.publish")

MARTS = tuple(r for r in CHECKSUM_RELATIONS if r != "fct_trips")
EXIT_HOLD = 3
EXIT_ALREADY_DONE = 10
# Steady state is two generations of (window months + 2 marts + status + run) assets, so
# a release past this many means prune is not keeping up (P89).
ASSET_WARN = 100


class PublishError(Exception):
    """The build must not be published; nothing is written."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def content_tag(rows: int, checksum: str) -> str:
    """16 hex chars naming a relation's *content* (P11 rows + checksum), not its bytes."""
    return hashlib.sha256(f"{rows}:{checksum}".encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Output:
    name: str  # asset name
    path: Path  # local file
    kind: str  # fct | mart | status | run
    month: str | None = None
    content: str | None = None  # P11 "rows:checksum" for data assets


# --- export ------------------------------------------------------------------------------


def export(warehouse: Path, target_dir: Path, status_dir: Path, out: Path, run_tag: str,
           months: list[str]) -> list[Output]:  # fmt: skip
    """Write the outputs to `out` under their asset names. The warehouse is the one
    `report` verified for this invocation (the caller checked status.ok first)."""
    out.mkdir(parents=True, exist_ok=True)
    outputs: list[Output] = []
    con = duckdb.connect(str(warehouse), read_only=True)
    try:
        for m in months:
            view = "_fct_" + m.replace("-", "_")
            # m is a validated YYYY-MM (check_build); file names are built here.
            sql = f"CREATE TEMP VIEW {view} AS SELECT * FROM fct_trips WHERE month = '{m}'"  # noqa: S608
            con.execute(sql)
            rows, checksum = content_checksum(con, view)
            name = f"fct_trips-{m}-{content_tag(rows, checksum)}.parquet"
            sql = f"COPY (SELECT * FROM {view} ORDER BY ride_id) TO '{out / name}' (FORMAT parquet, COMPRESSION zstd)"  # noqa: S608, E501
            con.execute(sql)
            outputs.append(Output(name, out / name, "fct", m, f"{rows}:{checksum}"))
        for mart in MARTS:
            rows, checksum = content_checksum(con, mart)
            name = f"{mart}-{content_tag(rows, checksum)}.csv"
            sql = f"COPY (SELECT * FROM {mart} ORDER BY ALL) TO '{out / name}' (HEADER)"  # noqa: S608
            con.execute(sql)
            outputs.append(Output(name, out / name, "mart", None, f"{rows}:{checksum}"))
    finally:
        con.close()
    status_bytes = (status_dir / "status.json").read_bytes()
    name = f"status-{hashlib.sha256(status_bytes).hexdigest()[:16]}.json"
    (out / name).write_bytes(status_bytes)
    outputs.append(Output(name, out / name, "status"))
    # One asset per run (P81): run.json + dbt's run_results.json, so a rebuild adds as
    # few assets as possible to the release (GitHub caps a release at 1000).
    run_doc = {"run": _load(status_dir / "run.json"),
               "run_results": _load(target_dir / "run_results.json")}  # fmt: skip
    name = f"run-{run_tag}.json"
    (out / name).write_text(dumps(run_doc), encoding="utf-8")
    outputs.append(Output(name, out / name, "run"))
    return outputs


# --- prepare -----------------------------------------------------------------------------


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def versions(run: dict[str, Any]) -> dict[str, str | None]:
    """What besides inputs and code decides the output bytes (P82)."""
    return {
        "dbt": run.get("dbt_version"),
        "duckdb": duckdb.__version__,
        "python": platform.python_version(),
    }


def check_build(plan: dict[str, Any], status: dict[str, Any]) -> list[str]:
    """The months this build must cover; PublishError unless status.json is a verified
    build of exactly this plan (P74, P75, P78)."""
    if not plan.get("rebuild"):
        raise PublishError("plan.json does not ask for a rebuild")
    if status.get("ok") is not True:
        raise PublishError(f"status.json is not ok: {status.get('problems')}")
    months = sorted(m["month"] for m in plan["months"] if m["sources"])
    bad = [m for m in months if not discover._MONTH.match(m)]  # months become SQL and names
    if bad:
        raise PublishError(f"bad months in plan.json: {bad}")
    if status.get("window") != months:
        raise PublishError(f"status window {status.get('window')} != plan months {months}")
    inputs = status.get("inputs")
    if not isinstance(inputs, dict) or not isinstance(plan.get("gbfs"), dict):
        raise PublishError("status.json or plan.json has no GBFS inputs")
    if inputs["gbfs"].get("digest") != plan["gbfs"].get("digest"):
        raise PublishError("the build read other GBFS days than discover chose (P78)")
    return months


def holds(plan: dict[str, Any], stage_report: dict[str, Any],
          previous: dict[str, Any] | None) -> list[str]:  # fmt: skip
    """Months P16 holds: staged rows down > 5 % vs the published month (P80)."""
    released = set(plan.get("released_holds") or [])
    prev_months = (previous or {}).get("months") or {}
    out = []
    for m, st in sorted(stage_report["months"].items()):
        before = prev_months.get(m) or {}
        prev = (
            (int(before["staged_rows"]), str(before["checksum"]))
            if "staged_rows" in before and "checksum" in before
            else None
        )
        cur = (int(st["staged_rows"]), str(st["checksum"]))
        if stage.hold_decision(prev, cur, released=m in released) == "hold":
            out.append(m)
    return out


def held_rows(held: list[str], stage_report: dict[str, Any],
              previous: dict[str, Any]) -> dict[str, dict[str, int]]:  # fmt: skip
    """Published vs refused staged rows per held month: the only record of the refused
    count, since the stage report dies with the runner."""
    return {
        m: {
            "published": int(previous["months"][m]["staged_rows"]),
            "refused": int(stage_report["months"][m]["staged_rows"]),
        }
        for m in held
    }


def hold_manifest(previous: dict[str, Any], plan_obj: discover.Plan,
                  held: list[str]) -> dict[str, Any]:  # fmt: skip
    """The previous manifest unchanged, plus the refused listings as `held` (P80): its
    inputs, code version, checksums and assets still describe the published outputs, so
    the month that was new in this run is not marked published without being uploaded."""
    doc: dict[str, Any] = json.loads(json.dumps(previous))
    sources = discover.manifest_months(plan_obj, frozenset(held))
    for m in held:
        doc["months"][m]["held"] = sources[m]["held"]
    return doc


def prepare(
    *,
    plan_path: Path,
    stage_report_path: Path,
    status_dir: Path,
    target_dir: Path,
    warehouse: Path,
    manifest_path: Path,
    out: Path,
    run_tag: str,
) -> tuple[int, dict[str, Any]]:
    plan = _load(plan_path)
    status = _load(status_dir / "status.json")
    run = _load(status_dir / "run.json")
    stage_report = _load(stage_report_path)
    months = check_build(plan, status)
    previous = _load(manifest_path) if manifest_path.exists() else None
    if previous is not None:
        discover.load_manifest(manifest_path)  # same validation discover applies
    plan_obj = _plan_obj(plan)
    base_sha = sha256_file(manifest_path) if previous is not None else None

    prev_assets: dict[str, Any] = (previous or {}).get("outputs", {}).get("assets", {})
    held = holds(plan, stage_report, previous)
    if held:
        if previous is None:  # pragma: no cover - hold_decision publishes a first month
            raise PublishError("a hold without a published manifest")
        rows = held_rows(held, stage_report, previous)
        for m in held:
            before, now = rows[m]["published"], rows[m]["refused"]
            print(
                f"::error::{m}: staged rows {before} -> {now} "
                f"({(now - before) / before:+.1%}, more than -5 %); held, outputs kept (P16)"
            )
        doc: dict[str, Any] = {
            "action": "hold",
            "held": held,
            "held_rows": rows,  # what the operator compares before release_holds
            "base_manifest_sha256": base_sha,
            "base_assets": sorted(prev_assets),  # prune's grace generation (P89)
            "upload": [],
            "manifest": hold_manifest(previous, plan_obj, held),
        }
        return EXIT_HOLD, doc

    outputs = export(warehouse, target_dir, status_dir, out / "assets", run_tag, months)
    fct = {o.month: o for o in outputs if o.kind == "fct"}
    vers = versions(run)
    fp = status["inputs"]["fingerprint"]
    identical = None
    if previous is not None and plan.get("reasons") == ["force"]:
        same_inputs = (
            (previous.get("inputs") or {}).get("fingerprint") == fp
            and previous.get("code_version") == plan.get("code_version")
            and previous.get("versions") == vers
        )
        if not same_inputs:
            print(
                "::notice::forced rebuild: inputs, code or versions differ from the published"
                " build, so checksums are not compared (criterion 6 needs a same-input run)"
            )
        else:
            prev_content = {m: e.get("content") for m, e in (previous.get("months") or {}).items()}
            identical = previous.get("outputs", {}).get("checksums") == status[
                "checksums"
            ] and prev_content == {m: o.content for m, o in fct.items()}
            if not identical:
                raise PublishError(
                    "forced rebuild on the same inputs, code and versions changed the content "
                    "checksums: the build is not deterministic (criterion 6)"
                )

    assets: dict[str, Any] = {}
    upload = []
    for o in outputs:
        if o.name in prev_assets:  # same content as a published asset: reuse it
            assets[o.name] = prev_assets[o.name]
            o.path.unlink()
            continue
        assets[o.name] = {
            "kind": o.kind,
            "month": o.month,
            "sha256": sha256_file(o.path),
            "size": o.path.stat().st_size,
        }
        upload.append(o.name)

    month_entries = discover.manifest_months(plan_obj)
    for m, entry in month_entries.items():
        st = stage_report["months"][m]
        entry.update(
            staged_rows=int(st["staged_rows"]),
            checksum=str(st["checksum"]),
            content=fct[m].content,
            asset=fct[m].name,
        )
    manifest = {
        "schema_version": discover.MANIFEST_VERSION,
        "window": months,
        "months": month_entries,
        "inputs": {"fingerprint": fp, "gbfs": plan["gbfs"]},
        "code_version": plan.get("code_version"),
        "versions": vers,
        "outputs": {"checksums": status["checksums"], "assets": assets},
        "published_by": run_tag,
    }
    action = "upload" if upload else "manifest_only"
    doc = {
        "action": action,
        "identical": identical,
        "reasons": plan.get("reasons"),
        "base_manifest_sha256": base_sha,
        "base_assets": sorted(prev_assets),  # prune's grace generation (P89)
        "upload": upload,
        "manifest": manifest,
    }
    return 0, doc


def _plan_obj(plan: dict[str, Any]) -> discover.Plan:
    diffs = [
        discover.MonthDiff(
            m["month"],
            m["status"],
            [discover.SourceRef.from_json(s) for s in m["sources"]],
            [discover.SourceRef.from_json(s) for s in m["previous"]],
        )
        for m in plan["months"]
    ]
    return discover.Plan(diffs, list(plan.get("errors") or []), plan.get("released_holds") or [])


# --- finalize ----------------------------------------------------------------------------


def _release_assets(release: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {a["name"]: a for a in release.get("assets") or []}


def finalize(publish: dict[str, Any], before: dict[str, Any],
             after: dict[str, Any]) -> None:  # fmt: skip
    """Verify every asset the manifest lists against the release (`digest` = the SHA-256
    GitHub computes for each uploaded asset). Raises PublishError on a missing, unfinished
    or different asset. An asset this run asked to upload that was already in the release
    (an earlier attempt of the same content-addressed name, P81) is recorded with the
    release's size and digest, since Parquet bytes differ between builds (P11)."""
    pre = _release_assets(before)
    rel = _release_assets(after)
    uploaded = set(publish["upload"])
    for name, meta in publish["manifest"]["outputs"]["assets"].items():
        a = rel.get(name)
        if a is None:
            raise PublishError(f"asset {name} is not in the release")
        if a.get("state") != "uploaded":
            raise PublishError(f"asset {name} is in state {a.get('state')}")
        digest = str(a.get("digest") or "")
        if not digest.startswith("sha256:"):
            raise PublishError(f"asset {name}: the release gives no sha256 digest")
        got = digest.removeprefix("sha256:")
        if name in uploaded and name in pre:
            meta["size"], meta["sha256"] = int(a["size"]), got
            continue
        if int(a["size"]) != int(meta["size"]):
            raise PublishError(f"asset {name}: size {a['size']} != {meta['size']}")
        if got != meta["sha256"]:
            raise PublishError(f"asset {name}: sha256 {got} != {meta['sha256']}")


def check_base(publish: dict[str, Any], remote: Path | None) -> int:
    """0: the remote manifest is still the one prepare read; EXIT_ALREADY_DONE: it is this
    run's manifest (a retried commit step); else PublishError."""
    if remote is None or not remote.exists():
        if publish["base_manifest_sha256"] is None:
            return 0
        raise PublishError("data:manifest.json disappeared since prepare")
    if sha256_file(remote) == publish["base_manifest_sha256"]:
        return 0
    if _load(remote) == publish["manifest"]:
        return EXIT_ALREADY_DONE
    raise PublishError("data:manifest.json changed since prepare; rerun the workflow")


# --- prune -------------------------------------------------------------------------------


def prune_plan(publish: dict[str, Any], remote: dict[str, Any],
               release: dict[str, Any]) -> dict[str, Any]:  # fmt: skip
    """The release assets to delete after this run's manifest commit (P89).

    keep = the committed manifest's assets ∪ the replaced manifest's (`base_assets`, saved
    by prepare: after the commit, the data worktree only holds the new manifest). Raises
    PublishError, deleting nothing, unless the remote manifest is exactly this run's (so
    `base_assets` is the generation it replaced) and every asset it lists is in the release
    and fully uploaded. Everything else goes: superseded outputs older than one generation,
    leftovers of failed attempts, unfinished uploads."""
    if remote != publish["manifest"]:
        raise PublishError("data:manifest.json is not this run's manifest; nothing pruned")
    if "base_assets" not in publish:
        raise PublishError("publish.json has no base_assets; nothing pruned")
    current = set(remote["outputs"]["assets"])
    if not current:
        raise PublishError("the committed manifest lists no assets; nothing pruned")
    rel = _release_assets(release)
    broken = sorted(n for n in current if (rel.get(n) or {}).get("state") != "uploaded")
    if broken:
        raise PublishError(f"manifest assets missing or unfinished in the release: {broken}")
    keep = current | set(publish["base_assets"])
    delete = [
        {"id": a["id"], "name": n, "state": a.get("state")}
        for n, a in sorted(rel.items())
        if n not in keep
    ]
    return {
        "keep": sorted(keep & set(rel)),
        "delete": delete,
        "remaining": len(rel) - len(delete),
    }


# --- CLI ---------------------------------------------------------------------------------


def _summary(lines: list[str]) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="citibike-flow-publish")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--stage-report", type=Path, required=True)
    p.add_argument("--status-dir", type=Path, required=True, help="report's --out-dir")
    p.add_argument("--target-dir", type=Path, required=True, help="dbt build's target copy")
    p.add_argument("--warehouse", type=Path, required=True)
    p.add_argument("--manifest", type=Path, required=True, help="data:manifest.json")
    p.add_argument("--out", type=Path, required=True, help="publish dir")
    p.add_argument("--run-tag", required=True, help="<run_id>.<attempt>")
    f = sub.add_parser("finalize")
    f.add_argument("--out", type=Path, required=True, help="publish dir from prepare")
    f.add_argument("--release-before", type=Path, required=True)
    f.add_argument("--release-after", type=Path, required=True)
    f.add_argument("--manifest-out", type=Path, required=True)
    c = sub.add_parser("check-base")
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--remote-manifest", type=Path)
    r = sub.add_parser("prune")
    r.add_argument("--out", type=Path, required=True, help="publish dir from prepare")
    r.add_argument("--remote-manifest", type=Path, required=True, help="re-read after commit")
    r.add_argument("--release", type=Path, required=True, help="paged asset list, now")
    r.add_argument("--prune-out", type=Path, required=True, help="where to write prune.json")
    a = ap.parse_args(argv)
    log.configure()
    log.bind(step=f"publish-{a.cmd}", run_id=os.environ.get("GITHUB_RUN_ID", "local"))
    try:
        if a.cmd == "prepare":
            shutil.rmtree(a.out, ignore_errors=True)
            rc, doc = prepare(
                plan_path=a.plan, stage_report_path=a.stage_report, status_dir=a.status_dir,
                target_dir=a.target_dir, warehouse=a.warehouse, manifest_path=a.manifest,
                out=a.out, run_tag=a.run_tag,
            )  # fmt: skip
            write_atomic(a.out / "publish.json", dumps(doc))
            gh_out = os.environ.get("GITHUB_OUTPUT")
            if gh_out:
                with open(gh_out, "a", encoding="utf-8") as fh:
                    fh.write(f"action={doc['action']}\n")
            _summary([f"publish: **{doc['action']}**, {len(doc['upload'])} asset(s) to upload,"
                      f" identical={doc.get('identical')}"])  # fmt: skip
            log.event(logger, "prepared", action=doc["action"], upload=len(doc["upload"]),
                      identical=doc.get("identical"))  # fmt: skip
            return rc
        doc = _load(a.out / "publish.json")
        if a.cmd == "finalize":
            finalize(doc, _load(a.release_before), _load(a.release_after))
            # publish.json keeps the finalized manifest, so check-base compares against
            # exactly what is committed (a retried push then sees its own manifest).
            write_atomic(a.out / "publish.json", dumps(doc))
            write_atomic(a.manifest_out, dumps(doc["manifest"]))
            log.event(logger, "finalized", assets=len(doc["manifest"]["outputs"]["assets"]))
            return 0
        if a.cmd == "prune":
            plan = prune_plan(doc, _load(a.remote_manifest), _load(a.release))
            write_atomic(a.prune_out, dumps(plan))
            names = [d["name"] for d in plan["delete"]]
            _summary([f"prune: keep {len(plan['keep'])}, delete {len(names)}: {names}"])
            if plan["remaining"] > ASSET_WARN:
                print(f"::warning::release keeps {plan['remaining']} assets after prune "
                      f"(> {ASSET_WARN}): prune is not keeping up (P89)")  # fmt: skip
            log.event(logger, "prune_planned", keep=len(plan["keep"]), delete=names,
                      remaining=plan["remaining"])  # fmt: skip
            return 0
        return check_base(doc, a.remote_manifest)
    except (PublishError, ValueError, KeyError, duckdb.Error) as exc:
        print(f"::error::publish {a.cmd}: {type(exc).__name__}: {exc}")
        log.event(logger, "publish_failed", error=str(exc))
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
