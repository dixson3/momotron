# Copyright (c) 2026 James Dixson (dixson3). MIT License.
import json
import os
import time
from types import SimpleNamespace

import pytest
from momotron_lib import observer_classify as C

pytestmark = pytest.mark.req("REQ-MOMO-021")


def test_public_checkpoint(setup, workspace):
    from momotron_lib import observer_status
    from momotron_lib import observer_watch as watch

    run = setup(backend="edn").run
    args = SimpleNamespace(
        workspace=str(workspace),
        tick_seconds=30,
        probe_seconds=5,
        run=run.run_id,
        expect_run=None,
        compact=False,
        snapshot=True,
    )
    control = watch._claim(run, args)
    started = watch._clock()
    for offset, closed in enumerate([False, False, True]):
        facts = {"frontier": [["task", True, closed]], "heartbeat": offset}
        status = {"run_id": run.run_id, "result": "ok", "facts": facts}
        control = watch._publish(run, control, (time.time(), status), args, started + offset / 1000)
        time.sleep(0.003)
        view = observer_status.status(args, run.plan, {})
        assert view["last_progress"]["time"] == started + (0.002 if closed else 0)


def test_settled_between_ticks(tmp_path):
    name = "b" * 64
    directory = tmp_path / "attempts" / name
    directory.mkdir(parents=True)
    doc = {"worker_starts": {name: {}}}
    run = SimpleNamespace(path=tmp_path)
    state = C.classify({}, C.evidence(run, doc, {}), 0)
    pending = {
        "attempt": name,
        "kind": "failed",
        "outputs": {"artifacts": ["output.md"]},
        "result": {"artifacts": {"output.md": "a" * 64}},
    }
    (directory / "pending.json").write_text(json.dumps(pending))
    (directory / "ack.json").write_text(json.dumps({"kind": "failed"}))
    facts = C.evidence(run, doc, {})
    assert facts["outcome"] == [[name, "failed"]]
    state = C.classify(state, facts, 50)
    assert state["last_progress"]["source"] == "artifacts"
    (directory / "ack.json").touch()
    assert C.classify(state, C.evidence(run, doc, {}), 100)["last_progress"]["time"] == 50
    (directory / "ack.json").write_text("{}")
    assert C.classify(state, C.evidence(run, doc, {}), 110)["decision"] == "unknown"


def test_silent_turn():
    state = C.classify({}, {"frontier": ["ready"]}, 0)
    for now in (100, 200, 300, 330, 360):
        state = C.classify(state, {"frontier": ["ready"], "cpu": now, "mtime": now, "heartbeat": now}, now)
        assert state["last_progress"]["time"] == 0
        if now == 300:
            assert state["decision"] == "checking"
    assert state["decision"] == "suspected_stall" and state["intervention"]
    state = C.classify(state, {"artifacts": "changed"}, 400)
    assert state["last_progress"]["time"] == 400 and "intervention" not in state
    state = C.classify(state, {"identity": "unknown"}, 800)
    assert state["decision"] == "unknown" and state["intervention"]


def test_missing_verification_only_optional_for_live_or_released_workers(tmp_path):
    attempt = "a" * 64
    directory = tmp_path / "attempts" / attempt
    directory.mkdir(parents=True)
    run = SimpleNamespace(path=tmp_path)
    doc = {"worker_starts": {attempt: {}}}

    def facts(worker):
        return C.evidence(run, doc, {"activity": {"attempt": attempt, "worker": worker}})

    for worker in ("dead", "unknown", None):
        assert facts(worker)["identity"] == "unknown"
    for worker in ("live", "released"):
        assert "identity" not in facts(worker)
    (directory / "verification.json").write_text("{}")
    assert facts("released")["identity"] == "unknown"


def test_verification(tmp_path, monkeypatch):
    name = "a" * 64
    directory = tmp_path / "attempts" / name
    directory.mkdir(parents=True)
    pin = dict(
        attempt=name,
        boot=C.W.boot(),
        start=time.monotonic(),
        deadline=time.monotonic() + 1000,
        pgid=os.getpgrp(),
    )
    (directory / "worker-deadline.json").write_text(json.dumps(pin))
    case = tmp_path / "test_case.py"
    case.write_text("def test_failure():\n    assert False\n")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    assert C.verify(directory, [str(case), "-q", "-p", "no:cacheprovider"]) == 1
    facts = C.evidence(
        SimpleNamespace(path=tmp_path), {"worker_starts": {name: pin}}, {"activity": {"attempt": name}}
    )
    test = facts["verification"]
    assert test["outcome"] == "failed" and test["test"].endswith("test_failure")
    state = C.classify({}, facts, 0)
    test["outcome"] = "running"
    state = C.classify(state, facts, 301)
    assert state["decision"] == "waiting" and state["deadline"] == pin["deadline"]
    for now in (331, 361):
        state = C.classify(state, facts, now)
    assert state["decision"] == "suspected_stall"
    assert C.classify(state, facts, pin["deadline"])["decision"] == "unknown"
    test["checkpoint"] += 1
    assert C.classify(state, facts, 365)["last_progress"]["time"] == 365
    test["deadline"] += 100
    assert C.classify(state, facts, 370)["decision"] == "unknown"
    record = directory / "verification.json"
    saved = C._record(record)
    saved["outcome"] = "running"
    record.write_text(json.dumps(saved))
    monkeypatch.setattr(C.W, "process_state", lambda *args: "dead")
    stopped = C.evidence(
        SimpleNamespace(path=tmp_path), {"worker_starts": {name: pin}}, {"activity": {"attempt": name}}
    )["verification"]
    assert stopped["outcome"] == "stopped" and stopped["test"] == saved["test"]
