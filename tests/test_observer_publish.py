# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Verified publication against a disposable local bare repository, then offline replay."""

import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from momotron_lib import graph_execute as X
from momotron_lib import graph_layout as G
from momotron_lib import graph_record as R
from momotron_lib import observer_control as control
from momotron_lib import observer_publish as publication
from momotron_lib import observer_watch as watch
from momotron_lib.errors import MomoError
from test_graph_execute import Worker
from test_graph_execute import _x as _cli
from test_graph_record import _archive_cli

pytestmark = [pytest.mark.req("REQ-MOMO-023"), pytest.mark.pim]
REF = "refs/heads/release/fixture"


def git(path, *args):
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True, capture_output=True, text=True, timeout=10
    ).stdout.strip()


@pytest.fixture(params=["edn", "ladybug"])
def prepared(setup, workspace, tmp_path, monkeypatch, request):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG_COUNT"):
        monkeypatch.delenv(name, raising=False)
    remote = tmp_path / "private remote.git"
    git(tmp_path, "init", "--bare", str(remote))
    git(workspace, "init", "-b", "main")
    git(workspace, "config", "user.name", "Fixture")
    git(workspace, "config", "user.email", "fixture@example.invalid")
    git(workspace, "remote", "add", "origin", str(remote))
    git(workspace, "add", ".")
    git(workspace, "commit", "-m", "fixture base")
    return setup(backend=request.param), remote


def push_artifacts(workspace):
    git(workspace, "add", ".")
    git(workspace, "commit", "-m", "fixture artifacts")
    git(workspace, "push", "origin", f"HEAD:{REF}")
    commit = git(workspace, "rev-parse", "HEAD")
    return dict(remote="origin", ref=REF, expected_commit=commit, refuse_drift=True)


@pytest.fixture
def delivered(prepared, workspace):
    pl, remote = prepared
    worker = Worker(fail={"t1"})

    def retry_once(packet):
        result = worker(packet)
        if result["status"] == "failed":
            worker.fail.clear()
        return result

    assert X.Controller(pl, workspace, retry_once).run_loop()["result"] == "completed"
    return pl, remote, push_artifacts(workspace)


def test_live_observe_rejects_replaced_store(setup, tmp_path, fake_acpx):
    pl = setup(backend="edn")
    run = pl.run
    other = run.plan.run(G.rerun(run.plan, pl.pim, backend="edn")["run_id"])
    assert other.meta["store"]["store_uuid"] != run.meta["store"]["store_uuid"]
    shutil.copyfile(other.store_dir / "store.edn", run.store_dir / "store.edn")
    code, view = _cli(tmp_path, pl, fake_acpx, "observe")
    assert code == 2 and view["error"]["code"] == "store-identity-mismatch", view
    assert view["source"] == "unknown" and "graph" not in view


@pytest.mark.parametrize("mode", ["native", "agent"])
def test_seal_and_offline_replay(prepared, workspace, tmp_path, fake_acpx, mode):
    pl, remote = prepared
    code, done = _cli(
        tmp_path, pl, fake_acpx, "execute", "--controller", mode, "--wait", "--workspace", workspace
    )
    assert code == 0 and done["result"] == "completed", done
    options = push_artifacts(workspace)
    run, commit = pl.run, options["expected_commit"]
    args = SimpleNamespace(workspace=str(workspace), tick_seconds=30, probe_seconds=5)
    owner = watch._claim(run, args)
    gap = watch._publish(run, owner, None, args, watch._clock())
    assert gap and gap["gap"] and gap["failure"]
    attempt = next(
        p.parent.name
        for p in run.path.glob("attempts/*/pending.json")
        if json.loads(p.read_text())["kind"] == "complete"
    )
    key = f"{owner['generation']}:{attempt}:worker"
    event = dict(attempt=attempt, generation=owner["generation"], kind="worker", evidence="pim-accepted")
    sample = {
        "run_id": run.run_id,
        "result": "ok",
        "cursor": [attempt],
        "facts": {"outcome": [[attempt, "complete"]]},
        "handoff_events": {key: event},
        "private": "private-snapshot-value",
    }
    tick = watch._publish(run, gap, (100, sample), args, watch._clock())
    assert tick and tick["last_progress"]["source"] == "outcome"
    cli = (
        "--remote",
        "origin",
        "--ref",
        REF,
        "--expected-commit",
        commit,
        "--refuse-drift",
        "--workspace",
        workspace,
    )
    queued = X.Controller(pl, workspace, None)
    code, result = _cli(tmp_path, pl, fake_acpx, "publish", *cli)
    assert code == 0 and result["result"] == "ok", result
    proof = result["delivery"]
    assert proof["verified_commit"] == proof["remote_oid"] == git(remote, "rev-parse", REF) == commit
    assert proof["ref"] == REF and result["absolute_paths"] == [] and result["drift"] == []
    sealed = control.control(run)
    assert sealed["sealed"] and not sealed["watched"] and "lease" not in sealed
    before = {p: p.stat().st_mtime_ns for p in run.path.rglob("*") if p.is_file() and "store" not in p.parts}
    with pytest.raises(MomoError) as stale:
        queued.acquire()
    assert stale.value.code == "run-sealed"
    for command in (
        ("sessions", "--workspace", workspace),
        ("execute", "--controller", mode, "--wait", "--workspace", workspace),
        ("run", "--controller", mode, "--workspace", workspace),
        ("stop", "--hard"),
        ("rebuild",),
    ):
        code, denied = _cli(tmp_path, pl, fake_acpx, *command, historical=command[0] != "run")
        assert code == 2 and denied["error"]["code"] == "run-sealed", (command, denied)
    code, status = _cli(tmp_path, pl, fake_acpx, "plan-status")
    assert code == 0 and status["result"] == "ok", status
    code, view = _cli(tmp_path, pl, fake_acpx, "observe", "--compact")
    assert code == 0 and view["source"] == "live" and view["all_owners_closed"], view
    code, verified = _archive_cli(tmp_path, pl, "verify", run.path)
    assert code == 0 and verified["result"] == "ok", verified
    assert watch._publish(run, tick, None, args, watch._clock()) is None
    assert watch._reconcile(run, tick, args) is None
    with pytest.raises(MomoError) as exc:
        watch._claim(run, args)
    assert exc.value.code == "watch-inactive"
    index = json.loads((run.path / R.INDEX_REL).read_text())
    assert index["delivery"] == proof
    files = {f["dsn"][5:] for f in index["files"]}
    private = {"control.json", "snapshot.json", "handoffs.json", "controller.json", "owned", "store"}
    assert {Path(f).parts[0] for f in files}.isdisjoint(private)
    assert publication.OBSERVATION in files
    obs = json.loads((run.path / publication.OBSERVATION).read_text())
    assert obs["counts"]["total"] == obs["counts"]["closed"] > 0
    assert obs["last_progress"] == tick["last_progress"] and obs["last_gap"] == tick["last_gap"]
    assert obs["decision"] == tick["decision"] and obs["inventory"]["gone"]
    assert obs["handoffs"][0]["disposition"] == "settled" and obs["handoffs"][0]["attempt"] == attempt
    assert any(row["artifacts"] for row in obs["checks"])
    assert "private-snapshot-value" not in json.dumps(obs) and str(workspace) not in json.dumps(obs)

    # No current Git or private state is needed to inspect the sealed result.
    remote.rename(tmp_path / "offline")
    code, retry = _cli(tmp_path, pl, fake_acpx, "publish", *cli)
    assert code == 0 and retry["existing"] and retry["delivery"] == proof, retry
    with pytest.raises(MomoError, match="archived delivery"):
        R.Recorder(pl, workspace).publish(**{**options, "ref": "refs/heads/different"})
    assert before == {
        p: p.stat().st_mtime_ns for p in run.path.rglob("*") if p.is_file() and "store" not in p.parts
    }
    copy = tmp_path / "offline archive"
    for name in files | {R.RESULT_FILE, R.GRAPH_FILE, R.INDEX_REL}:
        (copy / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(run.path / name, copy / name)
    code, verified = _archive_cli(tmp_path, pl, "verify", copy)
    assert code == 0 and verified["result"] == "ok", verified
    result_file = copy / R.RESULT_FILE
    original_result = result_file.read_bytes()
    tampered = R.read_edn(original_result.decode())
    tampered["delivery"]["verified_commit"] = "0" * 40
    result_file.write_text(R.edn(tampered))
    assert R.verify(copy)["problems"] == [{"dsn": f"file:{R.INDEX_REL}", "problem": "delivery-mismatch"}]
    result_file.write_bytes(original_result)
    (copy / publication.OBSERVATION).write_text("{}")
    code, failed = _archive_cli(tmp_path, pl, "verify", copy)
    assert code != 0 and publication.OBSERVATION in json.dumps(failed)


def test_refusals_despite_tracking_ref(delivered, workspace, tmp_path):
    pl, remote, options = delivered
    rec = R.Recorder(pl, workspace)
    commit = options["expected_commit"]
    parent = git(workspace, "rev-parse", "HEAD^")

    def refused(code, **changes):
        with pytest.raises(MomoError) as exc:
            rec.publish(**{**options, **changes})
        assert exc.value.code == code
        assert not (pl.run.path / R.RESULT_FILE).exists()
        assert not control.control(pl.run).get("sealed")
        assert git(workspace, "rev-parse", "origin/release/fixture") == commit

    refused("usage", refuse_drift=False)
    refused("usage", ref="release/fixture")
    refused("usage", remote=None)
    refused("usage", expected_commit=commit[:10])
    refused("head-mismatch", expected_commit=parent)
    artifact = workspace / "t1.txt"
    original = artifact.read_bytes()
    artifact.write_text("different")
    refused("artifacts-drifted")
    artifact.write_bytes(original)
    pending = next(
        p
        for p in pl.run.path.glob("attempts/*/pending.json")
        if (json.loads(p.read_text()).get("result") or {}).get("artifacts")
    )
    original = pending.read_bytes()
    pending.unlink()
    refused("checks-incomplete")
    pending.write_bytes(original)
    ack = pending.with_name("ack.json")
    receipt = ack.read_bytes()
    changed = json.loads(receipt)
    changed["ack"]["result_sha256"] = "0" * 64
    ack.write_text(json.dumps(changed))
    refused("checks-incomplete")
    ack.write_bytes(receipt)
    verification = pending.with_name("verification.json")
    verification.write_text(json.dumps(dict(attempt=pending.parent.name, outcome="running")))
    refused("checks-incomplete")
    verification.unlink()
    git(remote, "update-ref", REF, parent)
    refused("remote-mismatch")
    git(remote, "update-ref", "-d", REF)
    refused("git-check-failed")
    # Git also returns refs matching the requested suffix.
    git(remote, "update-ref", "refs/heads/decoy/" + REF, commit)
    refused("remote-mismatch")
    remote.rename(tmp_path / "unreachable")
    refused("git-check-failed")
    assert not rec.terminal_nodes()
    offline = rec.publish()
    assert offline["result"] == "ok" and "delivery" not in offline
    with pytest.raises(MomoError, match="archived delivery"):
        rec.publish(**options)


def test_remote_timeout_is_bounded_and_private(tmp_path, monkeypatch):
    remote = str(tmp_path / "private.git")

    def timeout(command, **kwargs):
        assert command[1] == "ls-remote" and command[-1] == REF
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert kwargs["stdin"] == subprocess.DEVNULL and 0 < kwargs["timeout"] <= 30
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(MomoError) as exc:
        publication._git(tmp_path, "ls-remote", "--", remote, REF)
    assert exc.value.code == "git-check-failed" and remote not in str(exc.value)


def test_stop_during_remote_check(delivered, workspace, monkeypatch):
    pl, _, options = delivered
    entered, release = Event(), Event()
    original = publication._git

    def barrier(root, *args):
        result = original(root, *args)
        if args[0] == "ls-remote":
            entered.set()
            assert release.wait(8)
        return result

    monkeypatch.setattr(publication, "_git", barrier)
    recorder = R.Recorder(pl, workspace)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(recorder.publish, **options)
        try:
            assert entered.wait(15)
            assert control.stop(pl.run)["stopped"]
        finally:
            release.set()
        with pytest.raises(MomoError, match="stop"):
            pending.result(timeout=10)
    assert not (pl.run.path / R.RESULT_FILE).exists()
    assert not recorder.terminal_nodes()
