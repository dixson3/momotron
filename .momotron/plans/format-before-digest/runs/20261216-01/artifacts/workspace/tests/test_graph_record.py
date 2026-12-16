# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""momotron-graph-runtime `record`: publish a finished run (terminal record, export at a terminal
head, verified artifact index, result.edn last), move it to a fresh checkout, verify and trace it
offline, restore it under a fresh owner, detect missing artifacts. Real pim binding."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from momotron_lib import graph_execute as X
from momotron_lib import graph_layout as G
from momotron_lib import graph_record as R
from momotron_lib.errors import MomoError
from test_graph_execute import DOCS_MAY, EPIC_ADR, Worker
from test_graph_execute import _x as _xcli
from test_graph_layout import _owners, no_leaked_owners  # noqa: F401 - owner hygiene
from test_graph_policy import policy

pytestmark = [pytest.mark.pim, pytest.mark.req("REQ-MOMO-019")]

TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


class LeakyWorker(Worker):
    """Puts a fake credential into its artifact and its attempt log."""

    def __call__(self, packet):
        out = super().__call__(packet)
        if not packet.get("hook") and out["status"] == "succeeded":
            ws = Path(packet["workspace"])
            with open(ws / f"{packet['owner']}.txt", "a") as fh:
                fh.write(f"deploy with token={TOKEN}\n")
            log = Path(packet["result_path"]).parent / "worker.log"
            log.write_text(f"worker used GITHUB_TOKEN {TOKEN}\n")
        return out


def _cli(tmp_path, pl, fake, verb, *args, env=None) -> tuple[int, Any]:
    return _xcli(tmp_path, pl, fake, verb, *args, env=env)


def _archive_cli(tmp_path, pl, verb, target: Path, *args) -> tuple[int, Any]:
    """`graph inspect|verify|restore <run dir>` in a new process, from an unrelated directory."""
    import sys

    from test_graph_layout import ENTRY, _env

    site = Path(pl.pim.__file__).resolve().parents[1]
    p = subprocess.run(
        [sys.executable, str(ENTRY), "graph", verb, str(target), *map(str, args)],
        capture_output=True,
        text=True,
        env=_env(tmp_path, site),
        cwd=str(tmp_path),
        timeout=600,
    )
    try:
        return p.returncode, json.loads(p.stdout)
    except ValueError:
        return p.returncode, {"stdout": p.stdout[-2000:], "stderr": p.stderr[-2000:]}


def _strip(trace: dict) -> list:
    return trace["epics"]


BACKENDS = pytest.mark.parametrize("backend", ["edn", "ladybug"])


@BACKENDS
def test_a_published_run_moves_verifies_traces_and_restores(setup, workspace, tmp_path, fake_acpx, backend):
    pl = setup(pol=policy(EPIC_ADR, DOCS_MAY), backend=backend)
    assert pl.run.backend == backend
    assert X.Controller(pl, workspace, LeakyWorker()).run_loop()["result"] == "completed"
    run_dir = pl.run.path
    ws = ("--workspace", workspace)

    # interrupted publishes: after the terminal record, then after the export; no result.edn yet
    code, out = _cli(tmp_path, pl, fake_acpx, "publish", *ws, env={R.CRASH_ENV: "after-terminal"})
    assert code == 71 and not (run_dir / R.RESULT_FILE).exists(), out
    code, out = _cli(tmp_path, pl, fake_acpx, "publish", *ws, env={R.CRASH_ENV: "after-export"})
    assert code == 71 and not (run_dir / R.RESULT_FILE).exists(), out
    head = json.loads((run_dir / R.ARCHIVE_FILE).read_text())["head"]
    assert (run_dir / R.GRAPH_FILE).is_file()
    code, out = _cli(tmp_path, pl, fake_acpx, "publish", *ws)
    assert code == 0 and out["outcome"] == "completed", out
    assert out["head"] == head  # the resumed export reached the same terminal head
    assert len(pl._nodes(R.RESULT_LABEL)) == 1  # one terminal record
    res = R.read_edn((run_dir / R.RESULT_FILE).read_text())
    assert res["graph"]["head"] == head and res["outcome"] == "completed"
    # the store is named relative to the run directory, with its backend; the archive holds
    # every command from genesis (Momotron never compresses a run store)
    assert res["store"] == {
        "dsn": "file:store",
        "backend": backend,
        "store_uuid": pl.run.meta["store"]["store_uuid"],
        "retained": True,
    }
    assert res["graph"]["from_genesis"] is True and res["graph"]["snapshot_seq"] is None
    assert res["graph"]["store_id"] and res["graph"]["journal_id"] and res["graph"]["commands"] > 0
    # the artifact index leaves out the store: its file, lock and any sidecar live in store/
    listed = [f["dsn"] for f in json.loads((run_dir / R.INDEX_REL).read_text())["files"]]
    assert listed and not any(d.startswith("file:store") for d in listed)
    if backend == "edn":
        assert sorted(p.name for p in (run_dir / "store").iterdir()) == ["store.edn", "store.edn.lock"]
    # result.edn is published last
    newest = max(
        (p.stat().st_mtime_ns for p in run_dir.rglob("*") if p.is_file() and "store" not in p.relative_to(run_dir).parts and p.name not in (R.RESULT_FILE, X.CONTROLLER_FILE)),
    )  # fmt: skip
    assert (run_dir / R.RESULT_FILE).stat().st_mtime_ns >= newest
    # session references and prompt events are part of the archive
    assert "prompts" in res["sessions"] and res["index"]["dsn"] == f"file:{R.INDEX_REL}"

    # credentials are not exported verbatim; each redaction is recorded without the value
    kinds = {(r["path"].split("/")[0], r["kind"]) for r in res["redactions"]}
    assert ("artifacts", "assigned-secret") in kinds or ("artifacts", "github-token") in kinds
    assert ("attempts", "github-token") in kinds
    for f in run_dir.rglob("*"):
        if f.is_file() and "store" not in f.relative_to(run_dir).parts:
            assert TOKEN not in f.read_text(errors="ignore"), f
    assert all(TOKEN not in json.dumps(r) for r in res["redactions"])

    # move the finished plan directory to a fresh checkout (another absolute path, with spaces)
    checkout = tmp_path / "fresh checkout" / "plans copy" / pl.run.plan.name
    shutil.copytree(pl.run.plan.path, checkout, ignore=shutil.ignore_patterns("store"))
    moved = checkout / "runs" / pl.run.run_id
    scope = str(tmp_path.resolve())
    before = _owners(scope)
    code, seen = _archive_cli(tmp_path, pl, "inspect", moved)
    assert code == 0 and seen["result"] == "ok" and seen["problems"] == [], seen
    assert _owners(scope) == before  # offline: no owner was started, the original store untouched
    prov = seen["provenance"]
    assert prov["store"].startswith("offline:") and str(moved) in prov["store"]
    epics = {e["owner"]: e for e in prov["epics"]}
    assert set(epics) == {"e1", "e2", "e3"} and all(e["closed"] for e in epics.values())
    assert {h["hook"] for h in epics["e1"]["hooks"]} == {"adr-sync", "docs-sync"}
    adr = {o: next(h for h in e["hooks"] if h["hook"] == "adr-sync") for o, e in epics.items()}
    for o, h in adr.items():  # close -> seal -> hook run -> accepted attempts -> checked artifact
        assert epics[o]["seal"]["hooks"] and "adr-sync" in epics[o]["seal"]["hooks"]
        assert h["status"] == "satisfied" and h["outcome"] == "succeeded" and h["satisfies"]
        assert h["attempts"] and h["evidence"]["ok"] and h["evidence"]["path"].endswith("evidence.json")
    runs = {h["run"] for h in adr.values()}
    attempts = {a["attempt"] for h in adr.values() for a in h["attempts"]}
    files = {h["evidence"]["path"] for h in adr.values()}
    assert len(runs) == 3 and len(files) == 3  # each epic close traces to its own hook run and file
    assert len(attempts) == sum(len(h["attempts"]) for h in adr.values())  # distinct attempts
    assert seen["sessions"]["prompts"]["dsn"] in (None, "file:sessions/prompts.jsonl")

    # restore as a fork into a fresh store of the archive's backend: the same provenance answers
    code, restored = _archive_cli(tmp_path, pl, "restore", moved, "--dest", tmp_path / "restored here")
    assert code == 0, restored
    assert _strip(restored["provenance"]) == _strip(prov)
    assert restored["import"]["forked"] is True and restored["backend"] == backend
    assert G.backend_at(Path(restored["store"])) == backend
    assert G.store_identity(pl.pim, Path(restored["store"])) != pl.run.meta["store"]["store_uuid"]
    assert _owners(scope) == before  # a restored Ladybug owner was stopped again; EDN has none

    # an archive published before EDN run stores existed has no backend in result.edn: Ladybug
    doc = R.read_edn((moved / R.RESULT_FILE).read_text())
    if backend == "ladybug":
        del doc["store"]["backend"], doc["graph"]["from_genesis"], doc["graph"]["snapshot_seq"]
        (moved / R.RESULT_FILE).write_text(R.edn(doc) + "\n")
        code, old = _archive_cli(tmp_path, pl, "inspect", moved)
        assert code == 0 and old["result"] == "ok" and _strip(old["provenance"]) == _strip(prov), old
        code, old = _archive_cli(tmp_path, pl, "restore", moved, "--dest", tmp_path / "restored old")
        assert code == 0 and old["backend"] == "ladybug", old
    else:
        # an EDN archive needs a binding that offers the backend: gated before anything is read
        real = pl.pim.capabilities()
        older = {**real, "backends": {k: v for k, v in real["backends"].items() if k != "edn"}}
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(pl.pim, "capabilities", lambda **kw: older)
            mp.setattr(R, "trace", lambda *a, **kw: pytest.fail("the archive was read"))
            for verb in (
                lambda: R.verify(moved, offline_pim=pl.pim),
                lambda: R.inspect(moved, pl.pim),
                lambda: R.restore(moved, tmp_path / "never", pl.pim),
            ):
                with pytest.raises(MomoError) as ei:
                    verb()
                assert ei.value.code == "pim-capabilities-unsupported"
                assert ei.value.detail["missing"][0]["backend"] == "edn"
            assert not (tmp_path / "never").exists()
    # result.edn and run.json must name the same backend
    doc["store"]["backend"] = "ladybug" if backend == "edn" else "edn"
    (moved / R.RESULT_FILE).write_text(R.edn(doc) + "\n")
    code, bad = _archive_cli(tmp_path, pl, "inspect", moved)
    assert code == 2 and bad["error"]["code"] == "archive-invalid" and "run.json" in bad["error"]["message"]
    doc["store"]["backend"] = backend
    (moved / R.RESULT_FILE).write_text(R.edn(doc) + "\n")

    # a missing (or altered) artifact in the copy fails verification, naming it
    ev = moved.parents[1] / adr["e2"]["evidence"]["path"]
    ev.unlink()
    altered = next(p for p in (moved / "attempts").rglob("ack.json"))
    altered.write_text(altered.read_text() + " ")
    code, bad = _archive_cli(tmp_path, pl, "verify", moved)
    assert code == 2 and bad["error"]["code"] == "archive-invalid", bad
    probs = {p["dsn"]: p["problem"] for p in bad["error"]["detail"]["problems"]}
    rel_ev = ev.relative_to(moved).as_posix()
    assert probs[f"file:{rel_ev}"] == "missing"
    assert probs[f"file:{altered.relative_to(moved).as_posix()}"] == "digest-mismatch"
    assert rel_ev in bad["error"]["message"]


@BACKENDS
def test_publish_refuses_unfinished_runs_live_controllers_and_a_moved_head(
    setup, workspace, tmp_path, fake_acpx, backend
):
    pl = setup(pol=policy(EPIC_ADR, DOCS_MAY), backend=backend)
    w = Worker(fail={"t2"})
    assert X.Controller(pl, workspace, w).run_loop()["result"] == "blocked-human"
    rec = R.Recorder(pl, workspace)
    with pytest.raises(MomoError) as ei:
        rec.publish()
    assert ei.value.code == "run-not-terminal" and "t2" in ei.value.message
    # a live controller prompt holds the run: no publish (no new claims race the record)
    doc = json.loads((pl.run.path / X.CONTROLLER_FILE).read_text())
    live = {
        **doc,
        "prompt": {"prompt_id": "prompt-001", "pid": os.getpid(), "host": platform.node(), "exit": None},
    }
    (pl.run.path / X.CONTROLLER_FILE).write_text(json.dumps(live))
    with pytest.raises(MomoError) as ei:
        rec.publish(terminal="exception", reason="operator stopped")
    assert ei.value.code == "controller-busy"
    (pl.run.path / X.CONTROLLER_FILE).write_text(json.dumps(doc))
    # an explicit terminal exception, interrupted after the export ...
    code, out = _cli(
        tmp_path, pl, fake_acpx, "publish", "--workspace", workspace, "--terminal", "exception", "--reason", "stop",
        env={R.CRASH_ENV: "after-export"},
    )  # fmt: skip
    assert code == 71, out
    # ... cannot resume once the store moved past the recorded terminal head
    pl._call(
        "node-create", pl._h(pl.pns).node_create, {"kind": "task", "by": "operator", "prop": ['title="late"']}
    )
    with pytest.raises(MomoError) as ei:
        rec.publish(terminal="exception", reason="stop")
    assert ei.value.code == "head-moved"
    assert not (pl.run.path / R.RESULT_FILE).exists()


# ------------------------------------------------------------ drift since acceptance


class SharingWorker(Worker):
    """Every task also rewrites and declares ``shared.txt``, so the path has several accepted
    digests and only the last one describes the workspace."""

    def __call__(self, packet):
        out: dict[str, Any] = super().__call__(packet)
        if not packet.get("hook") and out["status"] == "succeeded":
            (Path(packet["workspace"]) / "shared.txt").write_text(f"last written by {packet['owner']}\n")
            out["outputs"]["artifacts"].append("shared.txt")
        return out


def test_publish_reports_artifacts_that_changed_since_their_last_acceptance(setup, workspace):
    pl = setup(pol=policy(DOCS_MAY))
    assert X.Controller(pl, workspace, SharingWorker()).run_loop()["result"] == "completed"
    run = pl.run.path
    accepted = {}
    for pf in run.glob("attempts/*/pending.json"):
        doc = json.loads(pf.read_text())
        for rel, digest in ((doc.get("result") or {}).get("artifacts") or {}).items():
            accepted.setdefault(rel, {})[doc["accepted_seq"]] = (doc["attempt"], digest)
    assert len(accepted["shared.txt"]) == 3  # declared by three attempts, each with its own digest
    assert len({d for _, d in accepted["shared.txt"].values()}) == 3
    (workspace / "t1.txt").write_text("rewritten by a formatter\n")  # changed after acceptance
    (workspace / "t3.txt").unlink()  # gone
    expected = [
        {
            "path": "t1.txt",
            "attempt": next(iter(accepted["t1.txt"].values()))[0],
            "accepted_sha256": next(iter(accepted["t1.txt"].values()))[1],
            "observed_sha256": hashlib.sha256(b"rewritten by a formatter\n").hexdigest(),
        },
        {
            "path": "t3.txt",
            "attempt": next(iter(accepted["t3.txt"].values()))[0],
            "accepted_sha256": next(iter(accepted["t3.txt"].values()))[1],
            "observed_sha256": None,
        },
    ]
    rec = R.Recorder(pl, workspace)
    with pytest.raises(MomoError) as ei:
        rec.publish(refuse_drift=True)
    assert ei.value.code == "artifacts-drifted" and ei.value.detail["drift"] == expected
    assert "Restore the accepted bytes" in ei.value.message and "without --refuse-drift" in ei.value.message
    for name in (R.INDEX_REL, R.GRAPH_FILE, R.RESULT_FILE):
        assert not (run / name).exists()
    assert not (run / "artifacts" / "workspace").exists() and pl._nodes(R.RESULT_LABEL) == []
    # without the option the report is recorded with the run
    out = rec.publish()
    idx = json.loads((run / R.INDEX_REL).read_text())
    assert out["drift"] == expected and idx["drift"] == expected
    # shared.txt differs from two earlier digests and matches the last: that is not drift
    copies = {(e["path"], e["sha256"]): e["copied"] for e in idx["workspace"]}
    last = accepted["shared.txt"][max(accepted["shared.txt"])][1]
    assert copies[("shared.txt", last)] == "artifacts/workspace/shared.txt"
    assert [c for (path, d), c in copies.items() if path == "shared.txt" and d != last] == [None, None]
    # a drifted file is not copied
    assert copies[("t1.txt", expected[0]["accepted_sha256"])] is None
    assert not (run / "artifacts" / "workspace" / "t1.txt").exists()
    assert R.verify(run, offline_pim=pl.pim)["problems"] == []
    # a second publish returns the stored report
    again = rec.publish()
    assert again["existing"] is True and again["drift"] == expected


def test_an_unchanged_run_reports_no_drift(setup, workspace, tmp_path, fake_acpx):
    pl = setup(pol=policy(DOCS_MAY))
    assert X.Controller(pl, workspace, SharingWorker()).run_loop()["result"] == "completed"
    code, out = _cli(tmp_path, pl, fake_acpx, "publish", "--workspace", workspace, "--refuse-drift")
    assert code == 0 and out["outcome"] == "completed" and out["drift"] == [], out
    assert json.loads((pl.run.path / R.INDEX_REL).read_text())["drift"] == []


def test_publish_without_a_workspace_reports_no_comparison(setup, workspace):
    pl = setup(pol=policy(DOCS_MAY))
    assert X.Controller(pl, workspace, Worker()).run_loop()["result"] == "completed"
    with pytest.raises(MomoError) as ei:
        R.Recorder(pl, None).publish(refuse_drift=True)
    assert ei.value.code == "usage" and "--workspace" in ei.value.message
    out = R.Recorder(pl, None).publish()
    assert out["drift"] is None  # not an empty list: nothing was compared
    assert json.loads((pl.run.path / R.INDEX_REL).read_text())["drift"] is None
