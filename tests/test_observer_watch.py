# Copyright (c) 2026 James Dixson (dixson3). MIT License.
import json
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from momotron_lib import graph_execute as X
from momotron_lib import graph_tools as T
from momotron_lib import observer_delivery as delivery
from momotron_lib import observer_watch as watch

pytestmark = [pytest.mark.req("REQ-MOMO-021"), pytest.mark.req("REQ-MOMO-024")]


def test_gap_and_stalled_probe(setup, workspace, monkeypatch):
    run = setup(backend="edn").run
    args = SimpleNamespace(workspace=str(Path(workspace).resolve()), tick_seconds=30, probe_seconds=5)
    monkeypatch.setattr(watch, "_clock", lambda: 100)
    generation = watch._control(run)["generation"]
    owner = watch._claim(run, args)
    assert owner["generation"] == generation
    assert not owner["gap"] and "gap_start" not in owner
    sample = (100, {"run_id": run.run_id, "result": "ok", "cursor": ["first"]})
    owner = watch._publish(run, owner, sample, args, 100)
    assert owner and "last_gap" not in owner
    monkeypatch.setattr(watch, "_clock", lambda: 1000)
    monkeypatch.setattr(watch.time, "time", lambda: -100)
    successor = watch._reconcile(run, owner, args)
    assert successor is not None and owner is not None
    assert successor["generation"] == generation
    assert successor["lease"]["epoch"] != owner["lease"]["epoch"]
    assert successor["gap"] and successor["decision"] == "unknown"
    assert watch._publish(run, owner, sample, args, 100) is None

    def hang(sender, *unused):
        os.setsid()
        time.sleep(3)

    start = time.monotonic()
    assert watch._live(args, run.plan, {}, start + 0.2, target=hang) is None
    assert time.monotonic() - start < 1
    failed = watch._publish(run, successor, None, args, 1000)
    assert failed is not None
    assert failed["cursor"] == ["first"] and failed["failure"]
    assert datetime.fromisoformat(failed["next_check"]) == datetime.fromtimestamp(-70, UTC)
    assert json.loads((run.path / "snapshot.json").read_text())["cursor"] == ["first"]
    monkeypatch.setattr(watch.time, "time", lambda: 999999)
    sample = (999999, {"run_id": run.run_id, "result": "ok", "cursor": ["first", "second"]})
    recovered = watch._publish(run, failed, sample, args, 1001)
    assert recovered is not None
    assert recovered["last_gap"] == {"start": 100, "end": 1001}
    assert json.loads((run.path / "snapshot.json").read_text())["status"]["new_attempts"] == ["second"]


def test_suspend_opens_gap_without_expiring_verification(setup, workspace, monkeypatch):
    run = setup(backend="edn").run
    args = SimpleNamespace(workspace=str(workspace), tick_seconds=30, probe_seconds=5)
    attempt = "c" * 64
    directory = run.path / "attempts" / attempt
    directory.mkdir()
    start = time.monotonic()
    pin = dict(start=start, deadline=start + 120, pgid=os.getpgrp())
    with X._controller_lock(run):
        doc = X._controller_doc(run)
        doc["worker_starts"] = {attempt: pin}
        X._write_controller_doc(run, doc)
    test = dict(
        attempt=attempt,
        boot=watch.W.boot(),
        pid=os.getpid(),
        tick=watch.W.process_identity(os.getpid()),
        start=start,
        deadline=pin["deadline"],
        checkpoint=1,
        test="quiet",
        outcome="running",
    )
    (directory / "verification.json").write_text(json.dumps(test))
    monkeypatch.setattr(watch.W, "activity", lambda *args: dict(attempt=attempt, worker="live"))
    monkeypatch.setattr(watch, "_clock", lambda: start)
    control = watch._claim(run, args)
    first = watch._tick(run, control, args, {}, start)
    assert first and first.status["work"]["decision"] == "working"
    control = watch._publish(run, control, first, args, start)
    assert control

    resumed = start + 3600
    monkeypatch.setattr(watch, "_clock", lambda: resumed)
    control = watch._reconcile(run, control, args)
    assert control and control["gap"]
    sample = watch._tick(run, control, args, {}, resumed)
    assert sample and sample.status["work"]["decision"] == "waiting"
    assert sample.status["work"]["deadline"] == pin["deadline"]
    assert sample.status["recipe"]["route"] == "deferred"
    updated = watch._publish(run, control, sample, args, resumed)
    assert updated and updated["last_gap"] == {"start": start, "end": resumed}


def test_watch_race(setup, workspace):
    pl = setup(backend="edn")
    run = pl.run
    cli = Path(watch.__file__).resolve().parents[1] / "momotron.py"
    command = [
        sys.executable,
        str(cli),
        "graph",
        "watch",
        str(run.plan.path),
        "--run",
        run.run_id,
        "--workspace",
        str(workspace),
        "--tick-seconds",
        "0.3",
        "--probe-seconds",
        "2",
    ]
    env = {**os.environ, "PYTHONPATH": str(Path(pl.pim.__file__).resolve().parents[1])}
    children = []
    try:
        for _ in range(2):
            children.append(
                subprocess.Popen(
                    command,
                    cwd=run.plan.project_root,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            )
        deadline = time.monotonic() + 6
        path = run.path / "snapshot.json"
        while time.monotonic() < deadline and not path.exists():
            time.sleep(0.05)
        for child in children:
            if child.poll() is not None:
                out, err = child.communicate(timeout=1)
                assert "watch-busy" in out, (out, err)
        assert path.exists()
        assert sum(child.poll() is None for child in children) == 1
        sample = json.loads(path.read_text())
        assert sample["identity"] == watch._control(run)
        assert sample["status"]["run_id"] == run.run_id
        assert set(sample["status"]["recipe"]["steps"]) == {"observe", "classify", "decide"}
        assert sample["identity"]["next_check"] == sample["status"]["next_check"]
        assert datetime.fromisoformat(sample["status"]["next_check"]).tzinfo == UTC
        predecessor = next(child for child in children if child.poll() is None)
        predecessor.send_signal(signal.SIGSTOP)
        time.sleep(3.5)
        successor = subprocess.Popen(
            command,
            cwd=run.plan.project_root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        children.append(successor)
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            current = json.loads(path.read_text())["identity"]
            if current["lease"]["pid"] == successor.pid:
                break
            time.sleep(0.05)
        else:
            raise AssertionError("successor did not publish its lease")
        assert current["lease"]["epoch"] != sample["identity"]["lease"]["epoch"]
        assert current["last_gap"]["start"] == sample["identity"]["last_sample"]
        assert current["last_gap"]["end"] > current["last_gap"]["start"]
        predecessor.send_signal(signal.SIGCONT)
        assert predecessor.wait(timeout=3) == 0
        assert json.loads(path.read_text())["identity"]["lease"]["pid"] == successor.pid
        from momotron_lib.observer_status import update_control

        update_control(run, current["generation"], stop=True)
        for child in children:
            child.wait(timeout=4)
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=3)


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
@pytest.mark.parametrize("route", ["foreground", "controller"])
def test_real_tick_dispatches_pinned_steps_once_and_routes(
    setup, workspace, monkeypatch, tmp_path, backend, route
):
    pl = setup(backend=backend)
    run = pl.run
    args = SimpleNamespace(run=run.run_id, workspace=str(workspace), tick_seconds=30, probe_seconds=5)
    attempt = "b" * 64
    directory = run.path / "attempts" / attempt
    directory.mkdir()
    (directory / "result.json").write_text(json.dumps(dict(attempt=attempt, status="succeeded")))
    with X._controller_lock(run):
        doc = X._controller_doc(run)
        doc["worker_starts"] = {attempt: {"control_generation": 1, "deadline": 10}}
        if route == "controller":
            packet = run.path / "controller" / "prompt-001" / "packet.json"
            packet.parent.mkdir(parents=True, exist_ok=True)
            packet.write_text(
                json.dumps(dict(run_id=run.run_id, prompt_id="prompt-001", workspace=str(workspace)))
            )
            doc["prompt"] = dict(
                pid=os.getpid(), host=watch.socket.gethostname(), prompt_id="prompt-001", packet=str(packet)
            )
        X._write_controller_doc(run, doc)
    before = pl.store.store_identity()["head"]
    attempts = set((run.path / "attempts").iterdir())
    trace = tmp_path / "calls.jsonl"
    invoke = T.Dispatcher._invoke

    def traced(dispatcher, call, argv):
        result = invoke(dispatcher, call, argv)
        with trace.open("a") as log:
            print(
                json.dumps(
                    [
                        call.tool,
                        str(call.script),
                        str(dispatcher.workspace),
                        dispatcher.store.store_uri,
                        result["exit"],
                        result["parsed"],
                    ]
                ),
                file=log,
            )
        return result

    monkeypatch.setattr(T.Dispatcher, "_invoke", traced)
    control = watch._claim(run, args)
    started = watch._clock()
    first = watch._tick(run, control, args, {}, started)
    second = watch._tick(run, control, args, {}, started)
    assert first and second
    assert first[1]["recipe"] == second[1]["recipe"]
    assert first[1]["work"] == second[1]["work"]
    assert first[1]["recipe"]["route"] == route
    calls = [json.loads(line) for line in trace.read_text().splitlines()]
    assert [call[0] for call in calls] == ["observer-observe", "observer-classify", "observer-decide"] * 2
    assert [c[5] for c in calls[:3]] == [c[5] for c in calls[3:]]
    for _, script, scratch, store, code, _ in calls:
        assert code == 0 and Path(script) == run.inputs_dir / "tools/scripts/plan_observer.py"
        assert store.startswith("edn:") and scratch in store and store != pl.store.store_uri
        assert not Path(scratch).exists()
    assert not (run.path / "handoffs.json").exists()
    updated = watch._publish(run, control, first, args, started)
    assert updated and updated["cursor"] == [attempt]
    key = f"1:{attempt}:worker"
    assert delivery._read(run)["events"][key]["route"] == route
    assert first[1]["continuations"] == [{"key": key, "route": route}]
    assert pl.store.store_identity()["head"] == before
    assert set((run.path / "attempts").iterdir()) == attempts
    assert X._controller_doc(run) == doc
    assert len(trace.read_text().splitlines()) == 6


@pytest.mark.parametrize("threshold", [0, -1, float("inf"), float("-inf"), float("nan")])
def test_invalid_silence_threshold_is_rejected_before_open(workspace, threshold):
    args = SimpleNamespace(
        run="run", workspace=workspace, tick_seconds=30, probe_seconds=5, silence_seconds=threshold
    )
    with pytest.raises(watch.G.MomoError) as error:
        watch.watch(args, None, {})
    assert error.value.code == "usage"


def test_sealed_watch_rejects_claim_reconciliation_and_publication(setup, workspace):
    run = setup(backend="edn").run
    args = SimpleNamespace(workspace=str(workspace), tick_seconds=30, probe_seconds=5)
    control = watch._claim(run, args)
    sealed = dict(control, sealed=True)
    watch._write(run, "control.json", sealed)
    with pytest.raises(watch.G.MomoError, match="sealed"):
        watch._claim(run, args)
    assert watch._reconcile(run, sealed, args) is None
    assert watch._publish(run, sealed, None, args, watch._clock()) is None
    assert watch._control(run) == sealed
