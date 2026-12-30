# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Controller lease and prompt races without a PIM store or acpx subprocess."""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest
from momotron_lib import graph_execute as X
from momotron_lib.errors import MomoError

pytestmark = [pytest.mark.req("REQ-MOMO-016"), pytest.mark.req("REQ-MOMO-018")]


@pytest.fixture
def planner(tmp_path) -> Any:
    run = SimpleNamespace(path=tmp_path, run_id="run-1", meta={"plan": {"namespace": "plan"}})
    run.plan = SimpleNamespace(project_root=tmp_path, path=tmp_path, state_base=tmp_path)
    run.store_dir = tmp_path / "store"
    run.meta["store"] = {"dsn": "edn:store/store.edn", "store_uuid": "lease-test"}
    store = SimpleNamespace(store_identity=lambda: {"store_id": "lease-test"})
    return SimpleNamespace(pim=None, run=run, store=store)


def launch_sessions(planner, launch):
    return SimpleNamespace(
        cwd=planner.run.path,
        agent="fake",
        model=None,
        name=lambda r: r,
        ensure=lambda r: {"session_name": r, "native": {}},
        launch=launch,
    )


def controller(planner, owner="owner", **kwargs):
    return X.Controller(planner, planner.run.path, kwargs.pop("worker", None), owner=owner, **kwargs)


def test_acquire_serializes_contenders(planner):
    barrier = threading.Barrier(2)

    def compete(owner):
        ctl = controller(planner, owner)
        barrier.wait(timeout=5)
        try:
            return ctl.acquire()["token"]
        except MomoError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(compete, "first")
        second = pool.submit(compete, "second")
        assert {first.result(timeout=5), second.result(timeout=5)} == {1, "controller-busy"}
    assert X._controller_doc(planner.run)["token"] == 1


def test_expired_token_cannot_renew_or_release(planner, monkeypatch):
    now = 100.0
    monkeypatch.setattr(X, "time", SimpleNamespace(time=lambda: now))
    old = controller(planner, ttl=10)
    assert old.acquire()["token"] == 1
    # Successive CLI objects in a live prompt reuse the token.
    assert controller(planner, ttl=10).acquire()["token"] == 1
    now += 10
    before = old.file.read_bytes()
    for renew in (old.acquire, lambda: old.beat("late")):
        with pytest.raises(MomoError, match="no longer current") as exc:
            renew()
        assert exc.value.code == "controller-fenced"
    old.release("late")
    assert old.file.read_bytes() == before

    # Even the same owner and PID need a new token after expiration.
    new = controller(planner)
    assert new.acquire()["token"] == 2
    new.beat("new")
    before = new.file.read_bytes()
    old.release("late")
    with pytest.raises(MomoError, match="no longer current"):
        old.beat("late")
    assert new.file.read_bytes() == before


def test_live_lease_with_same_name_but_different_pid_is_busy(planner, monkeypatch):
    monkeypatch.setattr(X, "_alive", lambda pid: True)
    assert controller(planner, lease_pid=10).acquire()["token"] == 1
    with pytest.raises(MomoError) as exc:
        controller(planner, lease_pid=20).acquire()
    assert exc.value.code == "controller-busy"


def dispatch_packet(planner, monkeypatch):
    adir = planner.run.path / "attempts" / "attempt-1"
    adir.mkdir(parents=True)
    packet = {"kind": "agent", "owner": "task"}
    (adir / "packet.json").write_text(json.dumps(packet))
    monkeypatch.setattr(X.Controller, "state", lambda self: {})
    monkeypatch.setattr(X.Controller, "_require_ready", lambda self, alias, state: None)
    return adir


def test_long_dispatch_renews_and_excludes_duplicate_worker(planner, monkeypatch):
    dispatch_packet(planner, monkeypatch)
    started = threading.Event()
    done = threading.Event()
    ttl = 0.6

    def worker(packet):
        started.set()
        assert done.wait(timeout=5)
        return {"status": "succeeded"}

    monkeypatch.setattr(X, "accept_reply", lambda *args: {"attempt": args[1]})
    ctl = controller(planner, worker=worker, ttl=ttl)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(ctl.dispatch, "attempt-1")
        try:
            assert started.wait(timeout=5)
            expires = X._controller_doc(planner.run)["lease"]["expires"]
            time.sleep(max(0, expires - time.time()) + 0.05)
            with pytest.raises(MomoError) as exc:
                controller(planner, "other").acquire()
            assert exc.value.code == "controller-busy"
            with pytest.raises(MomoError) as exc:
                controller(planner, ttl=ttl).dispatch("attempt-1")
            assert exc.value.code == "controller-busy"
            assert X._controller_doc(planner.run)["phase"] == "dispatch"
        finally:
            done.set()
        assert result.result(timeout=5)["attempt"] == "attempt-1"
    assert X._controller_doc(planner.run)["phase"] == "dispatched"


def test_dispatch_fences_reply_after_takeover(planner, monkeypatch):
    adir = dispatch_packet(planner, monkeypatch)
    now = 100.0
    monkeypatch.setattr(X, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setattr(X.Controller, "_keepalive", lambda self: contextlib.nullcontext())
    replacement = controller(planner, "replacement")

    def worker(packet):
        nonlocal now
        now += 10
        assert replacement.acquire()["token"] == 2
        replacement.beat("replacement")
        return {"status": "succeeded"}

    def accept(*args):
        pytest.fail("a fenced dispatch submitted its worker reply")

    monkeypatch.setattr(X, "accept_reply", accept)
    with pytest.raises(MomoError) as exc:
        controller(planner, worker=worker, ttl=10).dispatch("attempt-1")
    assert exc.value.code == "controller-fenced"
    assert X._controller_doc(planner.run)["phase"] == "replacement"
    assert not (adir / "pending.json").exists()


def test_launch_serializes_prompt_registration(planner, monkeypatch):
    monkeypatch.setattr(X, "controller_packet", lambda *args: {"sessions": {}})
    # The fake controller borrows pytest's PID. Don't start a real turn poller for it.
    monkeypatch.setattr(X, "_publish_grant", lambda grant, *_: grant.parent.rmdir())
    launched = threading.Event()
    can_register = threading.Event()
    calls = []

    def launch(*args, **kwargs):
        calls.append(args)
        launched.set()
        assert can_register.wait(timeout=5)
        return SimpleNamespace(pid=os.getpid())

    sessions: Any = launch_sessions(planner, launch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(X.launch_controller, planner, sessions, planner.run.path, controller="agent")
        try:
            assert launched.wait(timeout=5)
            second = pool.submit(X.launch_controller, planner, sessions, planner.run.path, controller="agent")
        finally:
            can_register.set()
        assert first.result(timeout=5)["receipt"]["prompt_id"] == "prompt-001"
        with pytest.raises(MomoError) as exc:
            second.result(timeout=5)
        assert exc.value.code == "controller-busy"
    assert len(calls) == 1


def test_old_waiter_does_not_overwrite_new_prompt(planner, monkeypatch):
    pid = os.getpid()
    alive = {pid}
    monkeypatch.setattr(X, "_alive", lambda p: p in alive)
    monkeypatch.setattr(X, "process_identity", lambda p: str(p))
    monkeypatch.setattr(X, "controller_packet", lambda *args: {"sessions": {r: r for r in X.ROLES}})
    grants = {}

    def publish(path, proof, proc, timeout, run, prompt_id):
        grants[proc.pid] = proof
        path.parent.rmdir()

    monkeypatch.setattr(X, "_publish_grant", publish)

    def final_observation(pl, pinned, directory):
        assert pinned.uuid == "lease-test" and directory.name == "prompt-001"
        return {"result": "ok", "graph": {"task": {"closed": True}}}

    monkeypatch.setattr(X, "_final_observation", final_observation)
    run = planner.run
    workspace = run.path

    def wait(timeout):
        alive.remove(pid)
        alive.add(pid + 1)
        X.finish_prompt(run)
        assert (
            X.launch_controller(planner, sessions, workspace, controller="agent")["receipt"]["prompt_id"]
            == "prompt-002"
        )
        sessions.receipt = sessions.ensure
        ctl = controller(planner, owner=X.CONTROLLER, sessions=sessions)
        ctl.request = (
            SimpleNamespace(
                action="controller-step",
                controller=None,
                controller_timeout=None,
                wait_timeout=None,
                wait=False,
                timeout=None,
                launch_prompt_id=None,
                max_steps=500,
            ),
            grants[pid + 1],
        )
        ctl.acquire()
        return 0

    def launch(*args, **kwargs):
        return SimpleNamespace(pid=pid if pid in alive else pid + 1, wait=wait)

    sessions: Any = launch_sessions(planner, launch)
    out = X.launch_controller(planner, sessions, workspace, wait=True, controller="agent")
    assert out["receipt"]["prompt_id"] == "prompt-001" and out["receipt"]["exit"] == 0
    doc = X._controller_doc(run)
    assert doc["prompt"]["prompt_id"] == "prompt-002" and doc["prompt"]["exit"] is None
    assert doc["prompts"] == ["prompt-001", "prompt-002"]
    assert doc["lease"]["token"] == 1
