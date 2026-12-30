# Copyright (c) 2026 James Dixson (dixson3). MIT License.
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from momotron_lib import graph_execute as X
from momotron_lib import observer_control as C
from momotron_lib import observer_status as S

pytestmark = [pytest.mark.req("REQ-MOMO-016"), pytest.mark.req("REQ-MOMO-022")]


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_stalled_answer(setup, workspace, monkeypatch, backend):
    import subprocess
    import sys
    from contextlib import contextmanager
    from pathlib import Path

    from momotron_lib import verbs_graph
    from test_graph_execute import DOCS_MAY, EPIC_ADR, GATE, Worker, policy

    pl = setup(backend=backend, pol={**policy(EPIC_ADR, DOCS_MAY), "gates": [GATE]})
    view = X.Controller(pl, workspace, Worker()).run_loop()
    request = next(item for item in view["interventions"] if item["hook"] == X.GATE_HOOK)
    args = SimpleNamespace(
        action="answer",
        run=pl.run.run_id,
        request=request["request_id"],
        generation=request["generation"],
        choice="approve",
        actor="operator",
        note=None,
        workspace=None,
    )
    entered, release = Event(), Event()

    @contextmanager
    def stalled(*unused):
        entered.set()
        assert release.wait(8)
        yield pl.store

    monkeypatch.setattr(C.G, "open_run_store", stalled)
    with ThreadPoolExecutor(max_workers=2) as pool:
        answer = pool.submit(verbs_graph._planning, args, pl.run.plan, pl.pim)
        try:
            assert entered.wait(4)
            cli = Path(verbs_graph.__file__).resolve().parents[1] / "momotron.py"
            stop = subprocess.run(
                [
                    sys.executable,
                    str(cli),
                    "graph",
                    "stop",
                    str(pl.run.plan.path),
                    "--run",
                    pl.run.run_id,
                    "--hard",
                    "--project",
                    str(pl.run.plan.project_root),
                ],
                capture_output=True,
                text=True,
                timeout=2,
            )
            assert stop.returncode == 0, (stop.stdout, stop.stderr)
            assert json.loads(stop.stdout)["stopped"]
            assert C.control(pl.run)["stop"]
        finally:
            release.set()
        with pytest.raises(C.G.MomoError, match="stop"):
            answer.result(timeout=4)
    assert request in pl.interventions()
    C.resume(pl.run, {}, 2, workspace)
    assert request in pl.interventions()


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_queued_claim(setup, workspace, backend):
    pl = setup(backend=backend)
    queued = X.Controller(pl, workspace, None)
    C.stop(pl.run)
    with pytest.raises(C.G.MomoError, match="stop"):
        queued.acquire()
    assert X._controller_doc(pl.run, allow_stopped=True).get("lease") is None


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_resume_after_validation(setup, workspace, backend):
    run = setup(backend=backend).run
    stopped = C.stop(run)
    assert C.resume(run, {}, stopped["generation"], workspace)["generation"] == stopped["generation"] + 1


def test_restart(setup, workspace, monkeypatch):
    pl = setup(backend="edn")
    plan = pl.run.plan
    run = plan.run(C.G.rerun(plan, pl.pim, backend="edn")["run_id"])
    from momotron_lib import graph_planning, graph_record

    with C.G.open_run_store(pl.pim, run) as store:
        queued = graph_planning.Planner(run, pl.pim, store)
        old_controller = X.Controller(queued, workspace, None)
        old_recorder = graph_record.Recorder(queued, workspace)
    save = C._save

    def interrupt(run, doc):
        save(run, doc)
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(C, "_save", interrupt)
        patch.setattr(C.G, "binding", lambda *args: pytest.fail("stop opened store"))
        with pytest.raises(InterruptedError):
            C.stop(run)
    reopened = run.plan.run(run.run_id)
    assert C.stop(reopened)["generation"] == 2
    args = SimpleNamespace(run=run.run_id, expect_run=None, snapshot=False, compact=False)
    assert S.status(args, run.plan, {})["reason"] == "stopped"
    with pytest.raises(C.G.MomoError):
        X._controller_doc(run)
    monkeypatch.setattr(C.G, "binding", lambda values: pl.pim)
    assert C.resume(reopened, {}, 2, workspace)["generation"] == 3
    with pytest.raises(C.G.MomoError):
        C.resume(run, {}, 2, workspace)
    with pytest.raises(C.G.MomoError, match="generation"):
        old_controller.acquire()
    with pytest.raises(C.G.MomoError, match="generation"):
        old_recorder.publish()
    assert X._controller_doc(run)["token"] == 0
    with C.G.open_run_store(pl.pim, reopened) as store:
        fresh = graph_planning.Planner(reopened, pl.pim, store)
        controller = X.Controller(fresh, workspace, None)
        with pytest.raises(C.G.MomoError, match="generation"):
            queued.answer("previous-request", 1, "approve", "operator")
        import os
        import platform

        stale = {"prompt": {"pid": os.getpid(), "host": platform.node(), "control_generation": 1}}
        with pytest.raises(C.G.MomoError, match="generation"):
            X._check_turn(controller, stale, b"a" * 32)
        with pytest.raises(C.G.MomoError, match="generation"):
            with X._prepared_launch(queued, None, "agent"):
                pytest.fail("stale launch")
        from momotron_lib import native_controller

        with pytest.raises(C.G.MomoError, match="generation"):
            native_controller.launch(queued, None, workspace, None, False, None)
        records = SimpleNamespace(ensure=lambda role: {"role": role})
        with X._prepared_launch(fresh, records, "agent") as prepared:
            assert set(prepared) == set(X.ROLES)
        old_packet = run.path / "attempts" / ("b" * 64)
        old_packet.mkdir()
        packet = {"attempt": old_packet.name, "control_generation": 1}
        (old_packet / "packet.json").write_text(json.dumps(packet))
        with pytest.raises(C.G.MomoError, match="generation"):
            X.accept_reply(fresh, old_packet.name, {"status": "failed", "summary": "late"})
        assert not (old_packet / "pending.json").exists()
        assert not (old_packet / "ack.json").exists()
        next_step = fresh.next()
        assert next_step["packet"]["control_generation"] == 3
        from test_graph_planning import reviewer

        handoff = run.path / "attempts" / next_step["attempt"] / "packet.json"
        original = handoff.read_bytes()
        handoff.write_text(json.dumps({**next_step["packet"], "control_generation": 1}))
        reply = reviewer(next_step["packet"])
        with pytest.raises(C.G.MomoError, match="generation"):
            fresh.submit(next_step["attempt"], reply)
        handoff.write_bytes(original)
        assert fresh.submit(next_step["attempt"], reply)["result"] == "ok"
        controller.acquire()
        controller.release("idle")
        assert X._controller_doc(reopened)["lease"] is None


def test_competing_resume(setup, workspace, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    pl = setup(backend="edn")
    plan = pl.run.plan
    run = plan.run(C.G.rerun(plan, pl.pim, backend="edn")["run_id"])
    C.stop(run)
    barrier = Barrier(2, timeout=5)

    def bind(values):
        barrier.wait()
        return pl.pim

    def compete():
        try:
            return C.resume(run, {}, 2, workspace)["generation"]
        except C.G.MomoError as exc:
            assert "changed" in str(exc)
            return 0

    monkeypatch.setattr(C.G, "binding", bind)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(compete) for _ in range(2)]
        assert sorted(f.result(timeout=10) for f in futures) == [0, 3]


def test_unknown_inventory_and_supersession(setup, workspace):
    pl = setup(backend="edn")
    run = pl.run
    # Settled plan reviews are quiescent. An unidentified attempt is not.
    (run.path / "attempts" / ("f" * 64)).mkdir()
    C.stop(run)
    with pytest.raises(C.G.MomoError, match="inventory"):
        C.resume(run, {}, 2, workspace)
    C.G.rerun(run.plan, pl.pim, backend="edn")
    with pytest.raises(C.G.MomoError, match="superseded"):
        C.resume(run, {}, 2, workspace)
    assert C.stop(run)["generation"] == 2


def test_stopped_automatic_effect(setup, workspace, monkeypatch):
    from test_graph_execute import Worker

    pl = setup(backend="edn")
    ctl = X.Controller(pl, workspace, Worker())
    original = X.T.Dispatcher.execute
    attempts = []

    def paused(driver, step, attempt):
        attempts.append(attempt)
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(C.stop, pl.run).result(timeout=2)["stopped"]
        return original(driver, step, attempt)

    monkeypatch.setattr(X.T.Dispatcher, "execute", paused)
    with pytest.raises(C.G.MomoError, match="stop"):
        ctl.run_loop()
    assert len(attempts) == 1
    folder = pl.run.path / "attempts" / attempts[0]
    assert not (folder / "pending.json").exists()
    assert not (folder / "ack.json").exists()


def test_tool_spawn_after_controller_replacement(setup, workspace, monkeypatch):
    from test_graph_execute import Worker

    pl = setup(backend="edn")
    ctl = X.Controller(pl, workspace, Worker())
    original = X.T.Dispatcher._invoke
    entered = []

    def replace(driver, call, argv):
        with X._controller_lock(pl.run):
            doc = X._controller_doc(pl.run)
            doc["token"] += 1
            doc["lease"]["token"] = doc["token"]
            X._write_controller_doc(pl.run, doc)
        entered.append(call)
        monkeypatch.setattr(X.T.subprocess, "Popen", lambda *a, **kw: pytest.fail("stale spawn"))
        return original(driver, call, argv)

    monkeypatch.setattr(X.T.Dispatcher, "_invoke", replace)
    with pytest.raises(C.G.MomoError) as denied:
        ctl.run_loop()
    assert entered and denied.value.code == "controller-fenced"


def test_publish_stale_reservation(setup, workspace, monkeypatch):
    from momotron_lib import graph_record

    pl = setup(backend="edn")
    recorder = graph_record.Recorder(pl, workspace)
    acquire = X.Controller.acquire

    def queued(ctl):
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(C.stop, pl.run).result(timeout=2)["stopped"]
        return acquire(ctl)

    monkeypatch.setattr(X.Controller, "acquire", queued)
    with pytest.raises(C.G.MomoError, match="stop"):
        recorder.publish()
    assert not (pl.run.path / graph_record.RESULT_FILE).exists()


def test_session_reservation_stop(setup):
    pl = setup(backend="edn")
    entered, release = Event(), Event()

    def ensure(role):
        entered.set()
        assert release.wait(6)
        return {"role": role}

    def launch():
        with X._prepared_launch(pl, SimpleNamespace(ensure=ensure), "agent"):
            pytest.fail("prompt launched after stop")

    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(launch)
        try:
            assert entered.wait(3)
            assert pool.submit(C.stop, pl.run).result(timeout=2)["stopped"]
        finally:
            release.set()
        with pytest.raises(C.G.MomoError, match="stop"):
            future.result(timeout=3)
    assert not X._controller_doc(pl.run, allow_stopped=True).get("prompt")


@pytest.mark.parametrize("kind", ["complete", "fail"])
def test_stopped_submission(setup, monkeypatch, kind):
    pl = setup(backend="edn")
    pending = dict(kind=kind, namespace="test", attempt="b" * 64, control_generation=pl.control_generation)
    entered, release = Event(), Event()

    def validate(*args):
        entered.set()
        assert release.wait(6)

    monkeypatch.setattr(X, "_check_worker_acceptance", validate)
    monkeypatch.setattr(pl, "_h", lambda ns: SimpleNamespace())
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(X._send_verified, pl, pending, owner=None, persist_ack=True)
        try:
            assert entered.wait(3)
            assert pool.submit(C.stop, pl.run).result(timeout=2)["stopped"]
        finally:
            release.set()
        with pytest.raises(C.G.MomoError, match="stop"):
            future.result(timeout=3)
    assert not (pl.run.path / "attempts" / pending["attempt"] / "ack.json").exists()


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_native_gate_before_actual_spawn(setup, monkeypatch, backend):
    import os
    import platform
    import time
    from contextlib import contextmanager

    from momotron_lib import worker_deadline as W

    run = setup(backend=backend).run
    path = run.path / "attempts" / ("a" * 64) / "worker-deadline.json"
    path.parent.mkdir()
    pin = dict(
        attempt=path.parent.name,
        run=run.run_id,
        pgid=os.getpid(),
        host=platform.node(),
        boot=W.boot(),
        deadline=time.monotonic() + 30,
        control_generation=C.capture_generation(run),
    )
    path.write_text(json.dumps(pin))
    entered, unblock = Event(), Event()
    original = X._exclusive_lock
    read = os.read
    gate, writer = os.pipe()

    @contextmanager
    def before_lock(directory, **options):
        if directory == run.path and not entered.is_set():
            entered.set()
            assert unblock.wait(6)
        with original(directory, **options):
            yield

    monkeypatch.setattr(X, "_exclusive_lock", before_lock)
    monkeypatch.setattr(W.os, "read", lambda fd, size: read(gate if fd == 0 else fd, size))
    monkeypatch.setattr(W.subprocess, "Popen", lambda *a, **kw: pytest.fail("spawned after stop"))
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            child = pool.submit(W.wait_native, str(path), "forbidden-adapter")
            try:
                os.write(writer, b"1")
                assert entered.wait(3)
                assert pool.submit(C.stop, run).result(timeout=2)["stopped"]
            finally:
                unblock.set()
            assert child.result(timeout=3) is None
        assert json.loads(path.read_text()) == pin
    finally:
        os.close(gate)
        os.close(writer)


def test_invalid_control(setup):
    run = setup(backend="edn").run
    path = run.path / "control.json"
    doc = json.loads(path.read_text())
    path.unlink()
    with pytest.raises(C.G.MomoError):
        C.stop(run)
    doc["generation"] = False
    path.write_text(json.dumps(doc))
    with pytest.raises(C.G.MomoError):
        X._controller_doc(run)
