# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""A failed or incomplete recipe must never become a published observation."""

import json
import shutil
import sys
import time
from types import SimpleNamespace

import pytest
from momotron_lib import graph_execute as X
from momotron_lib import graph_layout as G
from momotron_lib import graph_tools as T
from momotron_lib import observer_classify as classifier
from momotron_lib import observer_delivery as delivery
from momotron_lib import observer_recipe as recipe
from momotron_lib import observer_status
from momotron_lib import observer_watch as watch

pytestmark = [pytest.mark.req("REQ-MOMO-021"), pytest.mark.pim]


def _args(run, workspace):
    return SimpleNamespace(
        run=run.run_id,
        workspace=str(workspace),
        tick_seconds=30,
        probe_seconds=5,
        snapshot=True,
        expect_run=None,
        compact=False,
    )


def _baseline(run, args):
    control = watch._claim(run, args)
    started = watch._clock()
    sample = watch._tick(run, control, args, {}, started)
    assert sample is not None
    control = watch._publish(run, control, sample, args, started)
    assert control and not control["failure"]
    # Evidence first visible on the tick that will fail.
    attempt = "d" * 64
    directory = run.path / "attempts" / attempt
    directory.mkdir()
    (directory / "result.json").write_text(json.dumps(dict(attempt=attempt, status="succeeded")))
    with X._controller_lock(run):
        doc = X._controller_doc(run)
        doc["worker_starts"] = {attempt: {"control_generation": 1, "deadline": 10}}
        X._write_controller_doc(run, doc)
    return control, attempt


def _unknown(run, control, args):
    snapshot = (run.path / "snapshot.json").read_bytes()
    started = watch._clock()
    sample = watch._tick(run, control, args, {}, started)
    assert sample is None or "probe_error" in sample.status
    failed = watch._publish(run, control, sample, args, started)
    assert failed and failed["decision"] == "unknown" and failed["failure"] and failed["gap"]
    assert failed["work"]["intervention"] == "foreground inspection required"
    assert failed["cursor"] == control["cursor"] and failed["last_progress"] == control["last_progress"]
    assert (run.path / "snapshot.json").read_bytes() == snapshot
    assert not delivery._read(run)["events"]
    assert observer_status.status(args, run.plan, {})["freshness"] == "unknown"
    return failed


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_pin_drift_is_refused_at_startup_and_each_tick(setup, workspace, backend, monkeypatch, tmp_path):
    pl = setup(backend=backend)
    run = pl.run
    args = _args(run, workspace)
    control, _ = _baseline(run, args)
    head = pl.store.store_identity()["head"]
    invoked = tmp_path / "invoked"
    monkeypatch.setattr(T.Dispatcher, "_invoke", lambda *a: invoked.touch())
    for member in (
        "processes/plan-observer/process.edn",
        "tools/registry.json",
        "tools/scripts/plan_observer.py",
    ):
        path = run.inputs_dir / member
        original = path.read_bytes()
        try:
            path.write_bytes(original + b"\n")
            with pytest.raises(G.MomoError) as error:
                watch.watch(_args(run, workspace), run.plan, {})
            assert error.value.code == "watch-unverified"
            control = _unknown(run, control, args)
            assert control["failure_reason"] == "observer-pin-mismatch"
        finally:
            path.write_bytes(original)
    # Simulate a changed installation using a private copy. Keep the run's manifest and pins intact.
    bundled = tmp_path / "tools"
    shutil.copytree(T.REGISTRY_DIR, bundled)
    monkeypatch.setattr(T, "REGISTRY_DIR", bundled)
    (bundled / "scripts/plan_observer.py").write_text("# changed since run creation")
    control = _unknown(run, control, args)
    assert control["failure_reason"] == "observer-pin-mismatch"
    assert not invoked.exists()
    assert pl.store.store_identity()["head"] == head


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_old_manifest_reads_but_cannot_watch_without_process_or_tool_pins(
    setup, workspace, backend, monkeypatch
):
    pin = T.pin_tools

    def legacy(inputs):
        pins = pin(inputs)
        for name, _ in recipe.STEPS:
            pins["tools"].pop(f"observer-{name}")
        return pins

    with monkeypatch.context() as patch:
        patch.setattr(G, "BUNDLED_PROCESSES", tuple(p for p in G.BUNDLED_PROCESSES if p != recipe.PROCESS))
        patch.setattr(T, "pin_tools", legacy)
        pl = setup(backend=backend)
    run = pl.run
    before = (run.inputs_dir / "manifest.json").read_bytes()
    assert G.resume(run.plan, pl.pim, run.run_id)["run_id"] == run.run_id
    assert X.observe(pl)["result"] == "ok"
    with pytest.raises(G.MomoError) as error:
        watch.watch(_args(run, workspace), run.plan, {})
    assert error.value.code == "watch-unverified" and error.value.detail["decision"] == "unknown"
    assert (run.inputs_dir / "manifest.json").read_bytes() == before
    assert not watch._control(run).get("watched")


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_malformed_oversized_and_late_decisions_never_replay(
    setup, workspace, backend, tmp_path, monkeypatch
):
    run = setup(backend=backend).run
    args = _args(run, workspace)
    control, attempt = _baseline(run, args)
    trace = tmp_path / "invocations"
    command = recipe.command

    def inject(scratch, call, argv):
        cmd = command(scratch, call, argv)
        with trace.open("a") as stream:
            print(argv[0], file=stream)
        if argv[0] == "decide":
            return [sys.executable, "-I", "-S", "-c", fault]
        return cmd

    with monkeypatch.context() as patch:
        patch.setattr(recipe, "command", inject)
        patch.setattr(classifier, "classify", lambda *a: trace.write_text("fallback"))
        for fault in (
            "print('{')",
            'print(\'{"recommendation":{"route":"dispatch","decision":"working"}}\')',
            "print('x' * 1000000)",
            "import time; time.sleep(10)",
        ):
            trace.write_text("")
            start = time.monotonic()
            control = _unknown(run, control, args)
            assert time.monotonic() - start < args.probe_seconds + 0.5
            assert trace.read_text().splitlines() == ["observe", "classify", "decide"], fault
            for path in (run.path / "owned").glob("*.json"):
                receipt = json.loads(path.read_bytes())
                if receipt["role"] == "tool":
                    assert watch.W.process_state(receipt["pid"], receipt["tick"]) == "dead"
    args.probe_seconds = 5
    started = watch._clock()
    sample = watch._tick(run, control, args, {}, started)
    assert sample and sample[1]["recipe"]["route"] == "foreground"
    updated = watch._publish(run, control, sample, args, started)
    assert updated and updated["cursor"] == [attempt] and not updated["gap"]
    assert list(delivery._read(run)["events"]) == [f"1:{attempt}:worker"]


def test_probe_deadline_includes_all_three_steps(setup, workspace, tmp_path, monkeypatch):
    run = setup(backend="edn").run
    args = _args(run, workspace)
    control, _ = _baseline(run, args)
    args.probe_seconds = 1.5
    invoked = tmp_path / "steps"
    command = recipe.command

    def slow_step(scratch, call, argv):
        cmd = command(scratch, call, argv)
        with invoked.open("a") as stream:
            print(argv[0], file=stream)
        # Each invocation fits its two-second tool limit. The process cannot fit the tick.
        prefix = "import runpy,sys,time; time.sleep(.8); sys.argv.pop(0); runpy.run_path(sys.argv[0],run_name='__main__')"
        return [*cmd[:4], "-c", prefix, *cmd[4:]]

    monkeypatch.setattr(recipe, "command", slow_step)
    start = time.monotonic()
    _unknown(run, control, args)
    assert time.monotonic() - start < 2
    assert invoked.read_text().splitlines() == ["observe", "classify"]


def test_only_bounded_work_facts_reach_the_tools(setup, workspace, monkeypatch, tmp_path):
    run = setup(backend="edn").run
    args = _args(run, workspace)
    control = watch._claim(run, args)
    probe_input = tmp_path / "captured.json"
    invoke = T.Dispatcher._invoke

    def capture(dispatcher, call, argv):
        if call.tool == "observer-observe":
            probe_input.write_bytes((dispatcher.workspace / argv[1]).read_bytes())
        return invoke(dispatcher, call, argv)

    monkeypatch.setattr(T.Dispatcher, "_invoke", capture)
    facts = {
        "frontier": [["task", True, False]],
        "transcript": "private",
        "heartbeat": 45,
        "verification": {
            "attempt": "a" * 64,
            "identity": "live",
            "deadline": 500,
            "outcome": "running",
            "checkpoint": 1,
            "test": "quiet",
            "environment": "private",
        },
    }
    status = dict(
        run_id=run.run_id,
        result="ok",
        graph={"task": {"closed": False}},
        sessions={"token": "private"},
        facts=facts,
    )
    sample = watch._tick(run, control, args, {}, 10, supplied=(0, status))
    assert sample and sample[1]["recipe"]["route"] == "deferred"
    assert "private" not in probe_input.read_text()
    observed = json.loads(probe_input.read_bytes())
    assert set(observed["facts"]) == {"frontier", "verification"}
    assert sample[1]["work"] == classifier.classify({}, observed["facts"], 10)
    # Settling an attempt removes it from live verification evidence on the next tick.
    control = watch._publish(run, control, sample, args, 10)
    assert control and control["work"]["verification"]["outcome"] == "running"
    done = dict(
        status, facts={"outcome": [["a" * 64, "complete"]]}, handoff_events={"event": {"generation": 1}}
    )
    finished = watch._tick(run, control, args, {}, 11, supplied=(0, done))
    assert finished and finished[1]["recipe"]["route"] == "foreground"
    assert "verification" not in finished[1]["work"]
    assert finished[1]["work"] == classifier.classify(control["work"], done["facts"], 11)
    for invalid in ("a" * recipe.LIMIT, "password=NeverIncludeThis"):
        probe_input.unlink(missing_ok=True)
        facts["verification"]["test"] = invalid
        rejected = watch._tick(run, control, args, {}, 10, supplied=(0, status))
        assert rejected and rejected.status["probe_error"] == "invalid-observation"
        assert not probe_input.exists()
