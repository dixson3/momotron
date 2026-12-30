# Copyright (c) 2026 James Dixson (dixson3). MIT License.
import fcntl
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from momotron_lib import observer_status as observer

pytestmark = pytest.mark.req("REQ-MOMO-021")


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_partial_probe(setup, monkeypatch, backend):
    pl = setup(backend=backend)
    args = SimpleNamespace(run=None, expect_run=None, compact=False, snapshot=False)

    def partial(sender, *unused):
        os.setsid()
        os.write(sender.fileno(), b"[123,")
        time.sleep(1.3)

    monkeypatch.setattr(observer, "_probe", partial)
    start = time.monotonic()
    result = observer.status(args, pl.run.plan, {})
    assert time.monotonic() - start < 1
    assert result["reason"] == "observation-timeout"


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_stalled_binding(setup, monkeypatch, backend):
    pl = setup(backend=backend)
    args = SimpleNamespace(run=None, expect_run=None, compact=False, snapshot=False)

    def stalled(values):
        time.sleep(1.3)

    with monkeypatch.context() as patch:
        patch.setattr(observer.G, "binding", stalled)
        start = time.monotonic()
        result = observer.status(args, pl.run.plan, {})
        assert time.monotonic() - start < 1
        assert result["reason"] == "observation-timeout"


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_watched_lock(setup, monkeypatch, backend):
    from momotron_lib import graph_execute, ledger

    pl = setup(backend=backend)
    run = pl.run
    control = observer.update_control(run, 1, watched=True, fresh_seconds=15)
    with pytest.raises(ValueError):
        observer.update_control(run, 1, watched=False)
    record = dict(
        identity=control,
        sample_utc=datetime.now(UTC).isoformat(),
        success=True,
        status={"result": "blocked-human", "run_id": run.run_id, "interventions": []},
    )
    ledger.atomic_write(run.path / "snapshot.json", json.dumps(record).encode(), durable=True)
    monkeypatch.setattr(observer, "_live", lambda *args: pytest.fail("unexpected probe"))
    with graph_execute._controller_lock(run):
        for snapshot in (True, False):
            args = SimpleNamespace(run=None, expect_run=run.run_id, compact=True, snapshot=snapshot)
            start = time.monotonic()
            result = observer.status(args, run.plan, {})
            assert time.monotonic() - start < 1
            assert result["source"] == "snapshot" and result["result"] == "blocked-human"
    observer.update_control(run, control["generation"], stop=True)
    assert observer.status(args, run.plan, {})["reason"] == "stopped"


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_store_deadline(setup, tmp_path, backend):
    from contextlib import nullcontext

    from momotron_lib import graph_execute, ledger

    pl = setup(backend=backend)
    plan = pl.run.plan
    scripts = Path(observer.__file__).resolve().parents[2]
    cli = scripts / "scripts/momotron.py"
    progress = scripts.parent / "momorun/scripts/progress"
    base = [sys.executable, str(cli), "graph", "observe", str(plan.path)]
    env = {
        **os.environ,
        "MOMOTRON_STORE_BUSY_BUDGET_MS": "3000",
        "PIM_EDN_LOCK_TIMEOUT_MS": "1300",
        "PYTHONPATH": str(Path(pl.pim.__file__).resolve().parents[1]),
    }

    def invoke(command):
        start = time.monotonic()
        proc = subprocess.run(
            command, cwd=plan.project_root, env=env, capture_output=True, text=True, timeout=3
        )
        elapsed = time.monotonic() - start
        assert elapsed < 1, (elapsed, proc.stderr)
        return proc.returncode, json.loads(proc.stdout)

    wrapper = [str(progress), str(plan.project_root), str(plan.path), pl.run.run_id]
    # Provision the script environment before timing observation. A first uv
    # dependency resolution may need the network and is not a store read.
    cold = subprocess.run(
        [*wrapper[:-1], "previous"], cwd=plan.project_root, env=env, capture_output=True, timeout=60
    )
    assert cold.returncode == 13
    commands = [base, [*base, "--compact"], [*base, "--compact", "--expect-run", pl.run.run_id], wrapper]
    if backend == "ladybug":
        (tmp_path / "sitecustomize.py").write_text("""
import sys, time
def stall(frame, event, arg):
    if event == 'call' and frame.f_code.co_name == 'open_run_store':
        time.sleep(1.3)
sys.setprofile(stall)
""")
        env["PYTHONPATH"] = str(tmp_path) + os.pathsep + env["PYTHONPATH"]
    with (pl.run.store_dir / "store.edn.lock").open("rb") if backend == "edn" else nullcontext() as lock:
        if lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
        for command in commands:
            code, view = invoke(command)
            assert code == 2 and view["status"] == "unknown", view
        code, view = invoke([*base, "--expect-run", "previous"])
        assert code == 13 and view["actual_run_id"] == pl.run.run_id and view["expected_run_id"] == "previous"
    env["PYTHONPATH"] = str(Path(pl.pim.__file__).resolve().parents[1])
    code, view = invoke(base)
    assert code == 0 and view["source"] == "live", view
    assert view["generation"] == 1 and view["counts"]["total"] == len(view["graph"])
    assert {
        "heartbeat",
        "owner",
        "phase",
        "attempt",
        "last_progress",
        "decision",
        "pending_requests",
        "dispatch",
        "recovery",
        "deadlines",
        "next_check",
    } <= view.keys()
    control = observer.update_control(pl.run, 1, watched=True, fresh_seconds=30)
    sample = dict(
        identity=control,
        sample_utc=datetime.now(UTC).isoformat(),
        success=True,
        status={"result": "blocked-human", "run_id": pl.run.run_id},
    )
    ledger.atomic_write(pl.run.path / "snapshot.json", json.dumps(sample).encode(), durable=True)
    with graph_execute._controller_lock(pl.run):
        for command in [*commands, [*base, "--snapshot"]]:
            code, view = invoke(command)
            assert code == (0 if command == wrapper else 11) and view["source"] == "snapshot"


def test_probe_timeout_reaps_only_temporary_owner(pim_binding, tmp_path):
    from test_graph_layout import _owners

    plan = observer.G.create_plan(tmp_path, "probe-owner")
    run = plan.run(observer.G.start(plan, pim_binding, backend="ladybug")["run_id"])
    marker = tmp_path / "opened"

    def hang(sender, *_):
        os.setsid()
        with observer.G.open_run_store(pim_binding, run):
            marker.touch()
            time.sleep(10)

    def timeout():
        marker.unlink(missing_ok=True)
        assert observer._live(None, plan, {}, time.monotonic() + 1.5, target=hang) is None
        assert marker.exists()

    timeout()
    limit = time.monotonic() + 3
    while _owners(str(tmp_path.resolve())) and time.monotonic() < limit:
        time.sleep(0.05)
    assert not _owners(str(tmp_path.resolve()))
    with observer.G.open_run_store(pim_binding, run):
        owners = _owners(str(tmp_path.resolve()))
        assert len(owners) == 1
        timeout()
        assert _owners(str(tmp_path.resolve())) == owners


def test_manifest_fifo_is_never_opened_for_read(setup):
    pl = setup(backend="edn")
    manifest = pl.run.path / "inputs/manifest.json"
    manifest.unlink()
    os.mkfifo(manifest)
    command = [
        sys.executable,
        str(Path(observer.__file__).parents[1] / "momotron.py"),
        "graph",
        "observe",
        str(pl.run.plan.path),
        "--project",
        str(pl.run.plan.project_root),
        "--snapshot",
    ]
    proc = subprocess.run(command, timeout=1, capture_output=True)
    assert proc.returncode == 2 and json.loads(proc.stdout)["reason"] == "invalid-control"


def test_saved_status(tmp_path, monkeypatch):
    run = SimpleNamespace(path=tmp_path)
    control = dict(generation=1, watched=True, fresh_seconds=5, backend="edn", run_id="test")
    sample = dict(
        identity=control,
        sample_utc=datetime.fromtimestamp(100, UTC).isoformat(),
        success=True,
        status={"result": "ok", "phase": "completed", "run_id": "test"},
    )
    path = tmp_path / "snapshot.json"
    unknown = {"result": "error", "status": "unknown"}
    assert observer._saved(run, control, unknown)["status"] == "unknown"
    path.write_text(json.dumps(sample))
    monkeypatch.setattr(observer.time, "time", lambda: 101)
    assert observer._saved(run, control, unknown)["age_ms"] == 1000
    failed = observer._saved(run, dict(control, failure=True, gap=True, decision="unknown"), unknown)
    assert failed["historical"]["phase"] == "completed" and failed["age_ms"] == 1000
    assert failed["result"] == "error" and failed["decision"] == "unknown"
    assert "historical" not in observer._saved(run, dict(control, store_uuid="different"), unknown)
    historic = observer._saved(run, control, unknown, "observation-timeout")
    assert historic["status"] == "unknown" and historic["historical"]["phase"] == "completed"
    monkeypatch.setattr(observer.time, "time", lambda: 106)
    assert observer._saved(run, control, unknown)["historical"]["age_ms"] == 6000
    control["generation"] = 2
    assert "historical" not in observer._saved(run, control, unknown)
    for data in ("{", " " * 1048577):
        path.write_text(data)
        assert observer._saved(run, control, unknown)["status"] == "unknown"
