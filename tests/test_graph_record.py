# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""momotron-graph-runtime `record`: publish a finished run (terminal record, export at a terminal
head, verified artifact index, result.edn last), move it to a fresh checkout, verify and trace it
offline, restore it under a fresh owner, detect missing artifacts. Real pim binding."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from momotron_lib import graph_execute as X
from momotron_lib import graph_record as R
from momotron_lib.errors import MomoError
from test_graph_execute import (  # noqa: F401 - fixtures used by name
    DOCS_MAY,
    EPIC_ADR,
    Worker,
    fake_acpx,
    setup,
    workspace,
)
from test_graph_execute import _x as _xcli
from test_graph_execute import fake_acpx as _fake_acpx_fixture  # noqa: F401 - registers `fake_acpx`
from test_graph_execute import setup as _setup_fixture  # noqa: F401 - registers `setup`
from test_graph_execute import workspace as _workspace_fixture  # noqa: F401 - registers `workspace`
from test_graph_layout import no_leaked_owners  # noqa: F401 - owner hygiene
from test_graph_policy import policy

pytestmark = pytest.mark.pim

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


def _owners() -> list[str]:
    p = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, check=True)
    return [ln for ln in p.stdout.splitlines() if "pim-owner" in ln and " serve " in ln]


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


def test_a_published_run_moves_verifies_traces_and_restores(setup, workspace, tmp_path, fake_acpx):
    pl = setup(pol=policy(EPIC_ADR, DOCS_MAY))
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
    before = _owners()
    code, seen = _archive_cli(tmp_path, pl, "inspect", moved)
    assert code == 0 and seen["result"] == "ok" and seen["problems"] == [], seen
    assert _owners() == before  # offline: no owner was started, the original store untouched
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

    # restore under a fresh owner (fork): the same provenance answers
    code, restored = _archive_cli(tmp_path, pl, "restore", moved, "--dest", tmp_path / "restored here")
    assert code == 0, restored
    assert _strip(restored["provenance"]) == _strip(prov)
    assert restored["import"]["forked"] is True
    assert _owners() == before  # the restored owner was stopped again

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


def test_publish_refuses_unfinished_runs_live_controllers_and_a_moved_head(
    setup, workspace, tmp_path, fake_acpx
):
    pl = setup(pol=policy(EPIC_ADR, DOCS_MAY))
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
