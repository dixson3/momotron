"""Service control races at the last authorized effect, without launching any adapter."""

import io
import json
import os
import platform
import time
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from momotron_lib import graph_execute as X
from momotron_lib import graph_tools as T
from momotron_lib import worker_deadline as W
from momotron_lib.errors import MomoError

pytestmark = pytest.mark.req("REQ-MOMO-028")

ATTEMPT = "work#1"
LAUNCH = "native-current"


@pytest.fixture
def run(tmp_path):
    meta = {"store": {"store_uuid": "store"}}
    (tmp_path / "run.json").write_text(json.dumps(meta))
    (tmp_path / "attempts" / ATTEMPT).mkdir(parents=True)
    return SimpleNamespace(path=tmp_path, run_id=tmp_path.name, meta=meta)


def supervise(run, desired="running", generation=1, **changes):
    state = dict(id="registration", generation=generation, desired=desired, launch_id=LAUNCH)
    state.update(changes)
    with X._controller_lock(run):
        (run.path / "supervision.json").write_text(json.dumps(state))


def assert_locked(run):
    with pytest.raises(BlockingIOError), X._exclusive_lock(run.path, blocking=False):
        pytest.fail("effect ran without controller exclusion")


class Spawned(Exception):
    """Stop at Popen, before any external process runs."""


@pytest.mark.parametrize("boundary", ["deferred", "spawn", "other-drain", "pinned-drain", "running"])
def test_tool_start(run, monkeypatch, boundary):
    supervise(run)
    X._write_controller_doc(run, {"mode": "native"})
    directory = run.path / "attempts" / ATTEMPT
    marker = directory / "native-effect"
    dispatcher = object.__new__(T.Dispatcher)
    dispatcher.run, dispatcher.workspace, dispatcher.control_generation = run, run.path, 0
    step = SimpleNamespace(pr=SimpleNamespace(pid="work"), element="tool", kind="tool", occurrence="step")
    monkeypatch.setattr(dispatcher, "resolve", Mock(return_value=step))
    monkeypatch.setattr(dispatcher, "require_current", Mock())
    driver = X.Driver(Mock(run=run, _disp=Mock(return_value=dispatcher)), run.path, None)
    driver.controller = Mock(native_id=LAUNCH, _lease_guard=partial(X._controller_lock, run))

    def execute(*_):
        if boundary == "spawn":
            supervise(run, "suspended", 2)
        if boundary.endswith("drain"):
            supervise(run, "draining", 2, drain_attempt=ATTEMPT if boundary == "pinned-drain" else "other")
        dispatcher._invoke(Mock(script=run.path / "tool.py"), [])

    def spawn(*args, **kwargs):
        assert_locked(run)
        assert marker.is_file()
        raise Spawned

    monkeypatch.setattr(dispatcher, "execute", execute)
    monkeypatch.setattr(T.subprocess, "Popen", spawn)
    with X._controller_lock(run):
        start = driver._issue(step.pr, {"element": step.element}, ATTEMPT, {}, None, "actor")
    assert callable(start)
    if boundary == "deferred":
        supervise(run, "suspended", 2)
    if boundary in ("running", "pinned-drain"):
        with pytest.raises(Spawned):
            start()
        with pytest.raises(MomoError, match="unconfirmed"):
            driver._issue(step.pr, {"element": step.element}, ATTEMPT, {}, None, "actor")
    else:
        with pytest.raises(MomoError) as parked:
            start()
        assert parked.value.code == "service-parked"
        assert not marker.exists()


def test_suspend_between_gate_and_close(run):
    supervise(run)
    ctl = Mock(run=run, _lease_guard=partial(X._controller_lock, run))
    ctl.state.return_value = {"owner": dict(closed=False, open_children=[], children=["done"])}
    ctl.beat.side_effect = lambda *_args, **_kwargs: supervise(run, "suspended", 2)
    with pytest.raises(MomoError) as parked:
        X.Controller.close_owner(ctl, "owner")
    assert parked.value.code == "service-parked"
    ctl.pol.close.assert_not_called()


def queue_worker(run, monkeypatch, ticket=None):
    pid = os.getpid()
    tick = W.process_identity(pid)
    native = dict(
        launch_id=LAUNCH,
        phase="running",
        ready=True,
        supervision_capable=True,
        pid=pid,
        tick=tick,
        owner="owner",
        token=3,
        boot=W.boot(),
        host=platform.node(),
        control_generation=0,
    )
    if ticket:
        native["service_ticket"] = ticket
    lease = dict(owner="owner", token=3, expires=time.time() + 60, pid=pid, tick=tick, host=platform.node())
    if not (run.path / "controller.json").exists():
        X._write_controller_doc(run, dict(mode="native", token=3, native=native, lease=lease))
    directory = run.path / "attempts" / ATTEMPT
    packet = {"workspace": str(run.path), "control_generation": 0}
    (directory / "packet.json").write_text(json.dumps(packet))
    prompt = directory / "prompt.md"
    prompt.write_text("worker prompt")
    deadline = W.Deadline(
        run, ATTEMPT, directory, partial(X._controller_lock, run), X._controller_doc, X._write_controller_doc
    )
    deadline.native = True
    deadline.session = dict(session_name="session", native=dict(acpx_record_id="id", acp_session_id="acp"))
    deadline.challenge = "challenge"
    waiter = Mock(pid=pid, stdin=io.BytesIO())
    monkeypatch.setattr(X, "_bound_packet", Mock(return_value=packet))
    monkeypatch.setattr(W.subprocess, "Popen", Mock(return_value=waiter))
    _, authorized = deadline._launch(["adapter", "--timeout", "30", str(prompt)], run.path, {}, 30, Mock())
    assert authorized
    return deadline


def check_spawn(run, deadline, monkeypatch, permitted):
    def spawn(*args, **kwargs):
        assert_locked(run)
        raise Spawned

    monkeypatch.setattr(W.os, "read", lambda *_: b"1")
    monkeypatch.setattr(W.subprocess, "Popen", spawn)
    if permitted:
        with pytest.raises(Spawned):
            W.wait_native(str(deadline.path), "adapter")
    else:
        return W.wait_native(str(deadline.path), "adapter")


@pytest.mark.parametrize("ticketed", [False, True], ids=["adopted", "ticketed"])
@pytest.mark.parametrize("change", ["suspend", "resume", "replace", "drain", "different-drain", "running"])
def test_worker_final_authority(run, monkeypatch, ticketed, change):
    ticket = dict(launch_id=LAUNCH, scope=["registration", 1, 0]) if ticketed else None
    # The same controller can legitimately dispatch after a previous suspend/resume.
    supervise(run, generation=3)
    deadline = queue_worker(run, monkeypatch, ticket)
    if change == "suspend":
        supervise(run, "suspended", 4)
    elif change == "resume":
        supervise(run, "running", 5)
    elif change == "replace":
        supervise(run, generation=3, id="replacement")
    elif change.endswith("drain"):
        supervise(run, "draining", 4, drain_attempt=ATTEMPT if change == "drain" else "other")
    check_spawn(run, deadline, monkeypatch, change in ("running", "drain"))
    assert json.loads(deadline.path.read_text())["service_scope"] == ["registration", 3, 0]


@pytest.mark.parametrize("desired", ["suspended", "draining"])
def test_refusal_before_waiter_creation(run, monkeypatch, desired):
    supervise(run, desired, 2, drain_attempt="other")
    with pytest.raises(MomoError) as parked:
        queue_worker(run, monkeypatch)
    assert parked.value.code == "service-parked"
    assert not (run.path / "attempts" / ATTEMPT / "native-worker").exists()
    assert not X._controller_doc(run).get("worker_starts")


@pytest.mark.parametrize("adopted", [False, True])
def test_registration_between_waiter_and_spawn(run, monkeypatch, adopted):
    deadline = queue_worker(run, monkeypatch)
    if adopted:
        supervise(run, "suspended", 2)
    check_spawn(run, deadline, monkeypatch, not adopted)


@pytest.mark.parametrize("reconciled", [False, True])
def test_ticketed_wake_during_reconciliation(run, monkeypatch, reconciled):
    ticket = dict(launch_id=LAUNCH, scope=["registration", 1, 0], phase="starting")
    supervise(run, launch_id="previous", reservation=ticket)
    deadline = queue_worker(run, monkeypatch, ticket)
    if reconciled:
        supervise(run, reservation=None)
    check_spawn(run, deadline, monkeypatch, True)


@pytest.mark.parametrize("change", ["lease", "ack", "removed", "lost", "launch"])
def test_lost_worker_authority(run, monkeypatch, change):
    supervise(run)
    deadline = queue_worker(run, monkeypatch)
    if change == "lease":
        doc = X._controller_doc(run)
        doc["lease"]["token"] += 1
        X._write_controller_doc(run, doc)
    elif change == "ack":
        supervise(run, "draining", 2, drain_attempt=ATTEMPT)
        deadline.path.with_name("ack.json").touch()
    elif change == "removed":
        supervise(run, "removed", 2)
    elif change == "lost":
        (run.path / "supervision.json").unlink()
    else:
        supervise(run, launch_id="replacement")
    assert check_spawn(run, deadline, monkeypatch, False) == "fenced"


@pytest.mark.parametrize("change", ["resume", "adopt", "interrupted", "changed-pin"])
def test_retry_only_confirmed_unstarted_waiter(run, monkeypatch, change):
    if change != "adopt":
        supervise(run)
    deadline = queue_worker(run, monkeypatch)
    supervise(run, "suspended", 2)
    with monkeypatch.context() as patch:
        patch.setattr(W.os, "read", lambda *_: b"1")
        patch.setattr(W.subprocess, "Popen", lambda *_a, **_kw: pytest.fail("spawn during suspension"))
        with pytest.raises(SystemExit) as refused:
            W.waiter_main(str(deadline.path), "adapter")
    assert refused.value.code == os.EX_TEMPFAIL
    waiter = Mock(returncode=-9 if change == "interrupted" else refused.value.code)
    waiter.poll.return_value = waiter.returncode
    if change == "changed-pin":
        doc = X._controller_doc(run)
        doc["worker_starts"][ATTEMPT]["writer_id"] = "changed"
        X._write_controller_doc(run, doc)
    monkeypatch.setattr(deadline, "_launch", Mock(return_value=(waiter, True)))
    with pytest.raises(MomoError) as denied:
        deadline.run_prompt([], run.path, {}, 30)
    if change in ("interrupted", "changed-pin"):
        assert denied.value.code == "controller-busy"
        assert deadline.path.is_file() and deadline.path.with_name("native-worker").is_file()
        return
    assert denied.value.code == "service-parked"
    assert ATTEMPT not in X._controller_doc(run)["worker_starts"]
    supervise(run, "running", 3)
    fresh = queue_worker(run, monkeypatch)
    check_spawn(run, fresh, monkeypatch, True)
