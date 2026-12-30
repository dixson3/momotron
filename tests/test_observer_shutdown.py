# Copyright (c) 2026 James Dixson (dixson3). MIT License.
import json
import os
import subprocess
import sys

import pytest
from momotron_lib import observer_control as C
from momotron_lib import observer_shutdown as H

pytestmark = pytest.mark.req("REQ-MOMO-022")


@pytest.mark.skipif(not hasattr(os, "pidfd_open"), reason="requires stable kernel handles")
def test_owned_children(setup):
    run = setup(backend="edn").run
    children = []
    owned = set()
    try:
        for role in ("waiter", "adapter"):
            entry = H.intent(run.path, 1, role, "turn")
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1,flush=True); time.sleep(10)",
                ],
                stdout=subprocess.PIPE,
                start_new_session=True,
            )
            children.append(proc)
            assert proc.stdout is not None
            assert proc.stdout.readline() == b"1\n"
            H.spawned(run.path, entry, proc.pid)
            owned.add(entry["launch"])
        from momotron_lib import graph_execute as X

        with X._controller_lock(run):
            doc = X._controller_doc(run)
            doc["lease"] = dict(
                pid=entry["pid"], tick=entry["tick"], host=entry["host"], control_generation=1
            )
            X._write_controller_doc(run, doc)
        reply = C.stop(run)
        assert X._controller_doc(run, allow_stopped=True)["lease"] is None
        assert reply["shutdown"]["complete"] and owned <= set(reply["shutdown"]["gone"]), reply
        for proc in children:
            assert proc.wait(timeout=1) == -9
        assert C.control(run)["shutdown"] == reply["shutdown"]
    finally:
        for proc in children:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=2)


@pytest.mark.skipif(not hasattr(os, "pidfd_open"), reason="requires stable kernel handles")
def test_orphan_poller(setup):
    run = setup(backend="edn").run
    receipt = H.intent(run.path, 1, "poller", "private-turn")
    script = """
import subprocess, sys
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, start_new_session=True)
print(child.pid, flush=True)
sys.stdin.readline()
"""
    with subprocess.Popen(
        [sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as parent:
        assert parent.stdin is not None and parent.stdout is not None
        pid = int(parent.stdout.readline())
        H.spawned(run.path, receipt, pid)
        parent.stdin.close()
        parent.wait(timeout=2)
    assert H._state(receipt, run, 2) == "live"
    try:
        reply = C.stop(run)
        assert receipt["launch"] in reply["shutdown"]["gone"]
    finally:
        if H._state(receipt, run, 2) == "live":
            H._signal(receipt, run, 2, H.signal.SIGKILL)


@pytest.mark.skipif(not hasattr(os, "pidfd_open"), reason="requires kernel process handles")
def test_turn_poller_revokes_private_grant(setup, tmp_path):
    from momotron_lib import graph_execute as X

    run = setup(backend="edn").run
    private = tmp_path / "private-grant"
    private.mkdir(mode=0o700)
    grant = private / "proof"
    with X._controller_lock(run):
        prompt = H.launch(
            run,
            "controller-prompt",
            lambda: subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(10)"], start_new_session=True
            ),
            turn="prompt-001",
        )
        X._publish_grant(grant, os.urandom(32), prompt, 10, run, "prompt-001")
    try:
        assert grant.exists()
        rows = H.inventory(run, 2)
        poller = next(row for row in rows.values() if row["role"] == "turn-poller")
        assert poller["turn"] == "prompt-001"
        reply = C.stop(run)
        assert reply["shutdown"]["complete"]
        assert poller["launch"] in reply["shutdown"]["gone"]
        assert not private.exists()
        prompt.wait(timeout=1)
    finally:
        if prompt.poll() is None:
            prompt.kill()
        prompt.wait(timeout=2)


def test_uncertain_inventory(setup, workspace, monkeypatch):
    from momotron_lib import graph_execute as X

    planner = setup(backend="edn")
    run = planner.run
    for changes in ({"host": "other"}, {"boot": "different"}, {"tick": 99}, {}):
        doc = H.intent(run.path, 1, "probe")
        if changes:
            doc.update(phase="spawned", pid=123456, tick=2)
            doc.update(changes)
            H._save(run.path, doc)
    monkeypatch.setattr(H.W, "process_state", lambda pid, tick: "unknown" if pid == 123456 else "dead")
    monkeypatch.setattr(H, "_signal", lambda *a: pytest.fail("signaled uncertain process"))
    reply = C.stop(run)
    assert reply["result"] == "error" and len(reply["shutdown"]["unknown"]) == 4
    with pytest.raises(C.G.MomoError, match="inventory"):
        C.resume(run, {}, 2, workspace)
    with pytest.raises(C.G.MomoError, match="stop"):
        X.Controller(planner, workspace, None).dispatch("c" * 64)
    assert C.control(run)["shutdown"] == reply["shutdown"]


def test_identity_changes_after_handle_open(setup, monkeypatch):
    run = setup(backend="edn").run
    entry = H.intent(run.path, 1, "adapter", "attempt")
    entry.update(pid=123456, tick=333, phase="spawned")
    H._save(run.path, entry)
    reused = set()

    def fake_open(pid):
        assert pid == 123456
        reused.add(pid)
        return os.open(os.devnull, os.O_RDONLY)

    def state(pid, tick):
        if pid != 123456:
            return "dead"
        return "unknown" if pid in reused else "live"

    monkeypatch.setattr(H.W, "process_state", state)
    monkeypatch.setattr(H.os, "pidfd_open", fake_open, raising=False)
    monkeypatch.setattr(
        H.signal, "pidfd_send_signal", lambda *a: pytest.fail("reused identity"), raising=False
    )
    reply = C.stop(run)
    assert reused and reply["shutdown"]["unknown"] == [entry["launch"]]
    assert not reply["shutdown"]["complete"]


@pytest.mark.parametrize("binding", ["store_uuid", "run_path", "launch"])
def test_misplaced_receipt_cannot_authorize_signal(setup, monkeypatch, binding):
    run = setup(backend="edn").run
    receipt = H.intent(run.path, 1, "adapter", "my-turn")
    receipt.update(pid=123456, tick=123, phase="spawned")
    path = run.path / "owned" / (receipt["launch"] + ".json")
    receipt[binding] = "0" * 32
    path.write_text(json.dumps(receipt))
    monkeypatch.setattr(H.W, "process_state", lambda pid, tick: "live" if pid == 123456 else "dead")
    monkeypatch.setattr(H.os, "pidfd_open", lambda *a: pytest.fail("foreign receipt"), raising=False)
    report = C.stop(run)["shutdown"]
    assert report["unknown"] == [path.stem] and not report["complete"]


def test_denied_signal(setup, monkeypatch):
    run = setup(backend="edn").run
    doc = H.intent(run.path, 1, "probe")
    doc.update(phase="spawned", pid=123456, tick=123)
    H._save(run.path, doc)
    monkeypatch.setattr(H.W, "process_state", lambda pid, tick: "live" if pid == 123456 else "dead")
    monkeypatch.setattr(H, "_signal", lambda *args: False)
    reply = C.stop(run)
    assert reply["shutdown"]["live"] == [doc["launch"]]
    assert not reply["shutdown"]["complete"]
