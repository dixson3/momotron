# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Attempt-local deadline and writer recovery without the graph runtime."""

import json
import os
import signal
import subprocess
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from momotron_lib import worker_deadline as WD
from momotron_lib.errors import MomoError

pytestmark = pytest.mark.req("REQ-MOMO-031")


@pytest.fixture
def reopen(tmp_path):
    run = SimpleNamespace(run_id="run", meta={})
    doc = {}

    def load():
        return WD.Deadline(run, "a", tmp_path, nullcontext, lambda _: doc, lambda *_: None)

    return load


def prompt(deadline, script, seconds=10):
    return deadline.run_prompt(
        [sys.executable, "-c", script, "--timeout", str(seconds)], deadline.path.parent, {}, seconds
    )


RELEASE = """
import os
with open(os.environ['MOMOTRON_WRITER_DONE'], 'w') as f:
    f.write(os.environ['MOMOTRON_WRITER_ID'])
"""
REPLY = """
import json
with open('result.json', 'w') as f:
    json.dump({'status': 'succeeded', 'summary': 'private reply'}, f)
"""


def test_mac_boot_session(monkeypatch, reopen):
    uid = b"44727CA2-350E-4A68-A86E-25F1A3DA8D4A"

    def sysctl(name, buf, *_):
        assert name == b"kern.bootsessionuuid"
        buf.value = uid
        return 0

    monkeypatch.setattr(WD.sys, "platform", "darwin")
    monkeypatch.setattr(WD.ctypes, "CDLL", lambda _, **kwargs: SimpleNamespace(sysctlbyname=sysctl))
    assert WD.boot() == uid.decode().lower()
    deadline = reopen()
    assert prompt(deadline, RELEASE) == 0
    assert reopen().remaining() > 0
    uid = b"5EBA6182-5201-4F08-B583-5F1D18609C1D"
    with pytest.raises(MomoError, match="boot changed"):
        reopen()
    uid = b"private value"
    with pytest.raises(MomoError, match="session unavailable") as caught:
        reopen()
    assert "private value" not in str(caught.value.to_json())


def test_terminal_reply_allows_a_live_idle_queue(reopen, tmp_path):
    deadline = reopen()
    # The queue keeps the process group alive after the adapter has returned a result.
    script = (
        REPLY
        + """
import subprocess, sys
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])
with open('pid', 'w') as f:
    f.write(str(child.pid))
print('private output')
"""
    )
    try:
        assert prompt(deadline, script) == 0
        assert WD.alive(json.loads(deadline.path.read_text())["pgid"])
        assert "private" not in deadline.path.read_text()
        assert reopen().remaining() > 0
        deadline.result.write_text('{"status": "failed"}')
        with pytest.raises(MomoError, match="terminal reply changed"):
            reopen()
    finally:
        if (tmp_path / "pid").is_file():
            os.kill(int((tmp_path / "pid").read_text()), signal.SIGKILL)


@pytest.mark.parametrize(
    "event",
    [
        {"type": "result", "stopReason": "end_turn"},
        {"jsonrpc": "2.0", "id": 17, "result": {"stopReason": "end_turn"}},
    ],
)
def test_terminal_event_without_result_returns_to_worker_failure(reopen, event):
    deadline = reopen()
    script = f"print('private text' * 20000)\nprint({json.dumps(event)!r})"
    assert prompt(deadline, script) == 0
    assert not deadline.result.exists()
    assert "private" not in deadline.path.read_text()
    assert reopen().remaining() > 0


def test_unstructured_end_turn_text_is_not_completion(reopen):
    deadline = reopen()
    with pytest.raises(MomoError, match="completion unconfirmed"):
        prompt(deadline, "print('private text stopReason end_turn')")
    assert "private" not in deadline.path.read_text()


def test_no_reply_or_unconfirmed_interruption_blocks_relaunch(reopen):
    deadline = reopen()
    with pytest.raises(MomoError, match="completion unconfirmed"):
        prompt(deadline, "pass")
    evidence = json.loads(deadline.path.read_text())
    for key in ("terminated_at", "exit"):
        evidence.pop(key)
    deadline.path.write_text(json.dumps(evidence))
    for token in (None, "wrong-token"):
        if token:
            deadline.done.write_text(token)
        with pytest.raises(MomoError, match="completion unconfirmed"):
            reopen()
    deadline.done.write_text(evidence["writer_id"])
    recovered = reopen()
    assert prompt(recovered, RELEASE, seconds=100) == 0
    resumed = json.loads(deadline.path.read_text())
    assert resumed["writer_id"] != evidence["writer_id"]
    assert resumed["deadline"] == evidence["deadline"]
    assert resumed["argv_seconds"] <= evidence["seconds"]


@pytest.mark.parametrize(
    "fragment", ["worker-started", "worker-writer.done", "worker-output.fifo", "worker.log"]
)
def test_missing_pin_with_partial_evidence_blocks_new_budget(tmp_path, reopen, fragment):
    (tmp_path / fragment).touch()
    with pytest.raises(MomoError, match="start evidence unavailable"):
        reopen()


def test_mismatched_or_incomplete_launch_evidence_blocks_recovery(reopen):
    deadline = reopen()
    assert prompt(deadline, RELEASE) == 0
    evidence = json.loads(deadline.path.read_text())
    for key in ("host", "boot", "pgid", "writer_id", "started_at", "seconds", "launched_at"):
        partial = evidence.copy()
        partial.pop(key)
        deadline.path.write_text(json.dumps(partial))
        with pytest.raises(MomoError, match="start evidence"):
            reopen()


def test_result_observation_does_not_authorize_a_different_late_reply(reopen, monkeypatch):
    deadline = reopen()
    assert prompt(deadline, RELEASE) == 0
    deadline.result.write_text('{"status":"succeeded"}')
    deadline.observe_result(deadline.result)
    start = WD.time.monotonic()
    monkeypatch.setattr(WD.time, "monotonic", lambda: start + 12)
    late = reopen()
    assert late.expired()  # Manual submission hasn't identified the timely file.
    late.observe_result(deadline.result)
    assert not late.expired()
    deadline.result.write_text('{"status":"failed"}')
    late.observe_result(deadline.result)
    assert late.expired()


def test_missing_or_partial_reply_never_counts_as_observed(reopen, monkeypatch):
    deadline = reopen()
    assert prompt(deadline, RELEASE) == 0
    deadline.observe_result(deadline.result)
    deadline.result.write_text('{"status":')
    deadline.observe_result(deadline.result)
    start = WD.time.monotonic()
    monkeypatch.setattr(WD.time, "monotonic", lambda: start + 12)
    assert deadline.expired()


def test_launch_failure_does_not_disclose_adapter_details(reopen, monkeypatch):
    deadline = reopen()
    monkeypatch.setattr(WD.subprocess, "Popen", Mock(side_effect=OSError("private adapter argument")))
    with pytest.raises(MomoError, match="launch failed") as caught:
        prompt(deadline, "private adapter argument")
    assert "private" not in str(caught.value.to_json())


def test_failed_evidence_write_closes_gate_and_reaps_child(reopen, monkeypatch):
    deadline = reopen()
    processes = []
    popen = subprocess.Popen

    def spawn(*args, **kwargs):
        proc = popen(*args, **kwargs)
        processes.append(proc)
        return proc

    monkeypatch.setattr(WD.subprocess, "Popen", spawn)
    monkeypatch.setattr(deadline, "save", Mock(side_effect=OSError("write failed")))
    with pytest.raises(OSError, match="write failed"):
        prompt(deadline, REPLY)
    assert len(processes) == 1 and processes[0].returncode is not None
    assert processes[0].stdin.closed
    assert not deadline.result.exists()
    with pytest.raises(MomoError, match="start evidence unreadable"):
        reopen()
