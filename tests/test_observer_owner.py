# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""A Ladybug owner started for a disposable observation can acquire other clients."""

import multiprocessing
import os
import time
from types import SimpleNamespace

import pytest
from momotron_lib import graph_layout as G
from momotron_lib import observer_status as observer
from test_graph_layout import _owners

pytestmark = [pytest.mark.req("REQ-MOMO-021"), pytest.mark.pim]


@pytest.fixture
def cold_run(pim_binding, tmp_path):
    plan = G.create_plan(tmp_path, "probe-owner")
    run = plan.run(G.start(plan, pim_binding, backend="ladybug")["run_id"])
    scope = str(tmp_path.resolve())
    assert not _owners(scope)
    yield run
    # Querying `pim-owner status` would itself connect and reset the idle timer.
    limit = time.monotonic() + 3
    while _owners(scope) and time.monotonic() < limit:
        time.sleep(0.05)
    if _owners(scope):
        G.owner_stop(pim_binding, run.store_dir)
        pytest.fail("the temporary owner did not retire after the last client disconnected")


def test_cold_observation_releases_owner(cold_run, monkeypatch):
    monkeypatch.setenv("PIM_OWNER_IDLE_TIMEOUT_MS", "0")
    args = SimpleNamespace(
        action="observe", run=None, expect_run=None, compact=False, snapshot=False, workspace=None
    )
    before = time.monotonic()
    view = observer.status(args, cold_run.plan, {})
    assert time.monotonic() - before < 1
    assert view["source"] == "live", view
    assert not _owners(str(cold_run.store_dir))
    assert os.environ["PIM_OWNER_IDLE_TIMEOUT_MS"] == "0"


@pytest.mark.parametrize("timeout", [True, False], ids=["cancel", "finish"])
@pytest.mark.parametrize("replace", [False, True], ids=["shared", "replacement"])
def test_client_attaching_during_probe_survives(cold_run, pim_binding, timeout, replace):
    run = cold_run
    ctx = multiprocessing.get_context("fork")
    opened, attached = ctx.Event(), ctx.Event()

    def probe(sender, *_):
        os.setsid()
        with G.open_run_store(pim_binding, run):
            opened.set()
            if timeout:
                time.sleep(10)
            else:
                assert attached.wait(4)
        os.write(sender.fileno(), b"true")
        sender.close()

    def observe():
        result = observer._live(None, run.plan, {}, time.monotonic() + (2 if timeout else 5), target=probe)
        assert result is (None if timeout else True)

    def generation():
        status = G.owner_status(pim_binding, run.store_dir)
        assert status["state"] == "running", status
        return status["owner"]["generation"]

    observer_process = ctx.Process(target=observe)
    observer_process.start()
    try:
        assert opened.wait(3)
        original = generation()
        if replace:
            G.owner_stop(pim_binding, run.store_dir)
        with G.open_run_store(pim_binding, run) as client:
            current = generation()
            assert (current != original) == replace
            assert client.store_identity()["store_id"] == run.meta["store"]["store_uuid"]
            assert observer_process.is_alive()
            attached.set()
            observer_process.join(6)
            assert observer_process.exitcode == 0
            # Keep the new connection idle past the temporary owner's idle period.
            time.sleep(0.7)
            assert generation() == current
            assert client.graph_mounts()["mounts"]
        del client
    finally:
        attached.set()
        observer_process.join(6)


def test_service_disconnected_owner(cold_run, tmp_path, monkeypatch):
    import json
    import signal
    import sqlite3

    from momotron_lib import service_scheduler as scheduler

    monkeypatch.setenv("PIM_OWNER_IDLE_TIMEOUT_MS", "0")
    marker = tmp_path / "disconnected"
    db = sqlite3.connect(tmp_path / "owner.sqlite", isolation_level=None)
    db.execute("CREATE TABLE registry(id TEXT PRIMARY KEY, spec TEXT, status TEXT)")
    scheduler.initialize(db)
    for rid in ("A", "B"):
        spec = dict(project=rid, probe=5, poll=30, plan="exec", run="same", restart_limit=3)
        db.execute("INSERT INTO registry VALUES (?, ?, 'active')", (rid, json.dumps(spec)))
        scheduler.reset(db, rid, dict(desired="running", generation=1), spec)

    def probe(rid, spec, previous, deadline):
        if rid == "A":
            args = SimpleNamespace(
                action="observe", run=None, expect_run=None, compact=False, snapshot=False, workspace=None
            )
            view = observer.status(args, cold_run.plan, {})
            assert view["source"] == "live"
            marker.write_text(str(time.monotonic()))
            signal.pause()
        while not marker.exists():
            time.sleep(0.01)
        return dict(observed="validated", fresh=True)

    try:
        started = time.monotonic()
        report = scheduler.serve(db, once=True, probe=probe)
        a = scheduler.inspect_cached(db, "A")
        b = scheduler.inspect_cached(db, "B")
        assert not report["unknown"] and not _owners(str(cold_run.store_dir))
        assert a["observed"] == "unknown" and b["observed"] == "validated"
        assert b["sampled"] < a["sampled"]
        assert a["sampled"] - started <= 6
        print(
            "owner release, B progress, A timeout",
            float(marker.read_text()) - started,
            b["sampled"] - started,
            a["sampled"] - started,
        )
    finally:
        db.close()
