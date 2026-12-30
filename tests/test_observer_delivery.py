# Copyright (c) 2026 James Dixson (dixson3). MIT License.
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from momotron_lib import graph_execute as X
from momotron_lib import observer_delivery as D
from momotron_lib import observer_watch as watch


@pytest.mark.parametrize('backend', ['edn', 'ladybug'])
@pytest.mark.parametrize('point', ['after-result', 'before-submit', 'after-submit'])
def test_native_reconciliation(setup, workspace, tmp_path, fake_acpx, backend, point):
    from test_native_recovery import execute, check_recovered

    pl = setup(backend=backend)
    run = pl.run
    args = SimpleNamespace(workspace=str(workspace), tick_seconds=30, probe_seconds=5)
    control = watch._claim(run, args)
    code, out = execute(tmp_path, pl, fake_acpx, workspace, '--timeout', '20',
                        **{X.CRASH_ENV: f'{point}:do:t1'})
    assert code, out
    directory = next((run.path / 'attempts').glob('*/worker-completion.json')).parent
    assert not (directory / 'ack.json').exists()
    doc = X._controller_doc(run)
    events = D.discover(run, doc, [directory.name, directory.name], planner=pl)
    key = f"{control['generation']}:{directory.name}:worker"
    assert key in events
    view = X.observe(pl)
    view.update(run_id=run.run_id, handoff_events=events)
    watch._publish(run, control, (watch.time.time(), view), args, watch._clock())
    assert key in D._read(run)['events']
    check_recovered(tmp_path, pl, fake_acpx, workspace, directory)
    assert D._read(run)['events'][key]['state'] == 'acknowledged'


@pytest.mark.parametrize('backend', ['edn', 'ladybug'])
def test_original_verification_budget(setup, workspace, backend):
    import os
    import time

    pl = setup(backend=backend)
    run = pl.run
    args = SimpleNamespace(workspace=str(workspace), tick_seconds=30, probe_seconds=5)
    watch._claim(run, args)
    attempt = 'd' * 64
    directory = run.path / 'attempts' / attempt
    directory.mkdir()
    start = time.monotonic()
    pin = dict(control_generation=1, start=start, deadline=start + 120, pgid=os.getpgrp())
    with X._controller_lock(run):
        doc = X._controller_doc(run)
        doc['worker_starts'] = {attempt: pin}
        X._write_controller_doc(run, doc)
    test = dict(attempt=attempt, boot=D.W.boot(), pid=os.getpid(), tick=D.W.process_identity(os.getpid()),
                start=start, deadline=pin['deadline'], checkpoint=1, test='quiet', outcome='running')
    record = directory / 'verification.json'
    record.write_text(json.dumps(test))
    ctl = X.Controller(pl, workspace, lambda packet: pytest.fail('duplicate prompt'))
    for _ in range(2):
        view = ctl.controller_step()
        assert view['result'] == 'in-progress'
        assert view['verification']['deadline'] == pin['deadline']
        assert not (directory / 'pending.json').exists()
    for outcome in ('failed', 'stopped'):
        record.write_text(json.dumps({**test, 'outcome': outcome}))
        first = ctl.controller_step()
        assert first['result'] == 'blocked-human'
        assert first['verification']['outcome'] == outcome
        assert ctl.controller_step()['verification']['operation'] == first['verification']['operation']
    assert not (directory / 'ack.json').exists()


def fixture(setup, workspace):
    pl = setup(backend="edn")
    run = pl.run
    ctl = X.Controller(pl, workspace, None)
    ctl.acquire()
    args = SimpleNamespace(workspace=str(workspace), tick_seconds=30, probe_seconds=5)
    control = watch._claim(run, args)
    key = "a" * 64
    folder = run.path / "attempts" / key
    folder.mkdir()
    (folder / "result.json").write_text(json.dumps(dict(attempt=key, status="succeeded")))
    with X._controller_lock(run):
        doc = X._controller_doc(run)
        doc["worker_starts"] = {key: {"control_generation": control["generation"], "deadline": 8}}
        X._write_controller_doc(run, doc)
    status = dict(
        run_id=run.run_id, result="ok", graph={"a": {"closed": False}}, controller={"state": "running"}
    )
    now = watch._clock()
    control = watch._publish(run, control, (watch.time.time(), status.copy()), args, now)
    assert control is not None
    return ctl, control, doc, status, folder


def test_duplicate_and_reordered_delivery(setup, workspace, monkeypatch):
    ctl, control, doc, status, folder = fixture(setup, workspace)
    run = ctl.run
    hints = ["missing", folder.name, folder.name]
    events = D.discover(run, doc, hints)
    assert events == D.discover(run, doc, reversed(hints)) == D.discover(run, doc)
    assert len(events) == 1

    def publish():
        with X._controller_lock(run):
            return D.publish(run, control, status, events)

    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = [pool.submit(publish) for _ in range(2)]
        assert receipts[0].result(timeout=3) == receipts[1].result(timeout=3)
    assert len(D._read(run)["events"]) == 1
    monkeypatch.setattr(X, "observe", lambda pl: status.copy())
    monkeypatch.setattr(D.W, "activity", lambda *args: {})
    monkeypatch.setattr(X.recovery, "held", lambda *args: False)
    save = D._save

    for fail_at in ("claimed", "acknowledged"):

        def crash(run, journal, fail_at=fail_at):
            if next(iter(journal["events"].values()))["state"] == fail_at:
                if fail_at == "claimed":
                    save(run, journal)
                raise InterruptedError
            save(run, journal)

        with monkeypatch.context() as patch:
            patch.setattr(D, "_save", crash)
            with pytest.raises(InterruptedError):
                D.boundary(ctl)
    assert D.boundary(ctl) == []
    assert len(X._controller_doc(run)["observer_wakes"]) == 1
    assert next(iter(D._read(run)["events"].values()))["state"] == "acknowledged"
    assert publish() == []


def test_stop_between_observation_and_claim(setup, workspace, monkeypatch):
    from threading import Event

    from momotron_lib import observer_control as C

    ctl, control, doc, status, folder = fixture(setup, workspace)
    run = ctl.run
    (folder / "verification.json").write_text(
        json.dumps(dict(attempt=folder.name, deadline=8, outcome="passed"))
    )
    events = D.discover(run, doc, [folder.name, folder.name])
    assert {row["kind"] for row in events.values()} == {"worker", "verification"}
    with X._controller_lock(run):
        assert len(D.publish(run, control, status, events)) == 2
    entered, release = Event(), Event()

    def stalled(pl):
        entered.set()
        assert release.wait(6)
        return status.copy()

    monkeypatch.setattr(X, "observe", stalled)
    with ThreadPoolExecutor(max_workers=2) as pool:
        claim = pool.submit(D.boundary, ctl)
        try:
            assert entered.wait(3)
            assert pool.submit(C.stop, run).result(timeout=2)["stopped"]
        finally:
            release.set()
        with pytest.raises(X.MomoError, match="stop"):
            claim.result(timeout=3)
    assert not X._controller_doc(run, allow_stopped=True).get("observer_wakes")
    assert all(row["state"] == "pending" for row in D._read(run)["events"].values())


def test_public_foreground_without_controller(setup, workspace):
    from momotron_lib import observer_status

    ctl, control, doc, status, folder = fixture(setup, workspace)
    ctl.release("idle")
    run = ctl.run
    args = SimpleNamespace(
        run=run.run_id, expect_run=None, snapshot=True, compact=False, tick_seconds=30, probe_seconds=5
    )
    sample = dict(status, controller={"state": "stopped"}, handoff_events=D.discover(run, doc))
    updated = watch._publish(run, control, (watch.time.time(), sample), args, watch._clock())
    view = observer_status.status(args, run.plan, {})
    assert updated is not None
    assert view["continuations"] == [
        {"key": f"{control['generation']}:{folder.name}:worker", "route": "foreground"}
    ]
    assert updated["cursor"] == control["cursor"]
    assert not X._controller_doc(run).get("observer_wakes")
    assert not X._controller_doc(run).get("lease")


def test_gates_and_generation(setup, workspace, monkeypatch):
    ctl, control, doc, status, folder = fixture(setup, workspace)
    run = ctl.run
    events = D.discover(run, doc)
    with X._controller_lock(run):
        for change in (
            {"result": "blocked-human"},
            {"recovery": {"decision": "hold"}},
            {"graph": {"a": {"closed": True}}},
            {"work": {"decision": "waiting"}},
            {"activity": {"worker": "live"}},
        ):
            assert not D.publish(run, control, {**status, **change}, events)
        assert not D.publish(run, {**control, "generation": 3}, status, events)
        wake = D.publish(run, control, {**status, "controller": {}}, events)
        assert wake[0]["route"] == "foreground"
        (folder / "pending.json").write_text(json.dumps(dict(attempt=folder.name, kind="complete")))
        (folder / "ack.json").write_text(json.dumps(dict(kind="complete", ack="accepted")))
        # A local acknowledgement cannot establish PIM acceptance on its own.
        assert D.publish(run, control, status, D.discover(run, doc))
        monkeypatch.setattr(D, "_accepted", lambda pl, pending: True)
        assert D.publish(run, control, status, D.discover(run, doc)) == []
        assert next(iter(D._read(run)["events"].values()))["disposition"] == "settled"
