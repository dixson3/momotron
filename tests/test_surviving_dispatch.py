"""Interrupt real CLI processes only in the disposable graph fixture."""

import ctypes
import errno
import json
import os
import signal
import struct
import time
from types import SimpleNamespace

import pytest
from momotron_lib import worker_deadline as wd
from test_graph_execute import _agent, _x
from test_native_controller import until
from test_native_recovery import check_recovered, resume


def test_process_identity_on_host():
    pid = os.getpid()
    tick = wd.process_identity(pid)
    assert tick and wd.process_state(pid, tick) == "live"
    assert wd.process_state(pid, tick + 1) == "unknown"


def test_darwin_identity(monkeypatch):
    record = bytearray(136)
    struct.pack_into("=I", record, 4, 2)
    struct.pack_into("=I", record, 12, 123)
    struct.pack_into("=QQ", record, 120, 100, 456)
    count, error = 136, 0

    def pidinfo(pid, flavor, arg, buf, size):
        assert (pid, flavor, arg, size) == (123, 3, 0, 136)
        buf.raw = bytes(record)
        ctypes.set_errno(error)
        return count

    monkeypatch.setattr(wd, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(ctypes, "CDLL", lambda *a, **kw: SimpleNamespace(proc_pidinfo=pidinfo))
    tick = wd.process_identity(123)
    assert tick == 100_000_456 and wd.process_state(123, tick) == "live"
    assert wd.process_state(123, tick + 1) == "unknown"
    struct.pack_into("=I", record, 4, 5)
    assert wd.process_state(123, tick) == "dead"
    struct.pack_into("=I", record, 12, 234)
    assert wd.process_state(123, tick) == "unknown"
    struct.pack_into("=II", record, 4, 2, 0)
    struct.pack_into("=I", record, 12, 123)
    for response in [(64, 0), (0, errno.EPERM), (0, errno.ESRCH)]:
        count, error = response
        assert wd.process_identity(123) is None
        assert wd.process_state(123, tick) == ("dead" if error == errno.ESRCH else "unknown")


@pytest.mark.parametrize("backend,kill_dispatch", [("edn", False), ("ladybug", True)])
def test_background_dispatch(setup, workspace, tmp_path, fake_acpx, backend, kill_dispatch):
    pl = setup(backend=backend)
    gate = tmp_path / "pause"
    gate.touch()
    barrier = tmp_path / "dispatcher"
    doc = pl.run.path / "controller.json"

    def cli(verb, *args, **kw):
        return _agent(tmp_path, pl, fake_acpx, verb, *args, **kw)

    try:
        code, out = cli(
            "execute",
            "--wait",
            "--workspace",
            workspace,
            "--timeout",
            "12",
            env={"FAKE_BACKGROUND_DISPATCH": str(barrier), "FAKE_WORKER_PAUSE": str(gate)},
        )
        assert code == 12, out
        assert out["dispatch"]["reason"] == "surviving-dispatch", out
        pid = int(barrier.read_text())
        worker = int(barrier.with_suffix(".ready").read_text())
        attempt = out["dispatch"]["attempt"]
        directory = pl.run.path / "attempts" / attempt
        path = directory / "worker-deadline.json"
        pin = json.loads(path.read_bytes())
        assert pin["dispatcher_pid"] == pid and pin["adapter_pid"] == worker
        if kill_dispatch:
            os.kill(pid, signal.SIGKILL)
        evidence = path.read_bytes()
        packet = (directory / "packet.json").read_bytes()
        # Shorten the disposable lease after the prompt exits, retaining the original token.
        record = json.loads(doc.read_bytes())
        record["lease"]["expires"] = time.time() - 1
        doc.write_text(json.dumps(record))
        before = doc.read_bytes()
        for args in [(), ("--compact", "--expect-run", pl.run.run_id)]:
            code, view = cli("observe", *args, historical=not args)
            assert code == 0, view
            info = view["dispatch"]
            assert info["reason"] == ("orphan-worker" if kill_dispatch else "surviving-dispatch"), info
            assert info["worker"] == info["waiter"] == "live"
            assert info["next_action"] == "wait and observe"
            assert view["controller"]["health"] == "lost"
        assert doc.read_bytes() == before
        other = tmp_path / "other.json"
        other.write_text(json.dumps({"status": "succeeded", "summary": "conflict", "outputs": {}}))
        for verb, args in [
            ("controller-step", ()),
            ("close", ("--owner", out["dispatch"]["owner"])),
            ("worker-reply", ("--attempt", attempt, "--result", other)),
            ("dispatch", ("--attempt", attempt, "--workspace", workspace)),
            ("execute", ("--wait", "--workspace", workspace)),
        ]:
            code, out = cli(verb, *args)
            assert code != 0, out
            assert doc.read_bytes() == before
            assert not (directory / "pending.json").exists()
            assert (directory / "packet.json").read_bytes() == packet
            assert path.read_bytes() == evidence
    finally:
        gate.unlink(missing_ok=True)
    until(path, lambda row: row.get("released"))
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        code, view = cli("observe", "--compact")
        if view.get("dispatch", {}).get("reason") == "completion-awaiting-validation":
            break
        time.sleep(0.05)
    assert view.get("dispatch", {}).get("reason") == "completion-awaiting-validation", view
    verify_proof_before_recovery(directory, kill_dispatch, cli, workspace)
    original = path.read_bytes()
    resume(tmp_path, pl, fake_acpx)
    finish_and_replay(tmp_path, workspace, fake_acpx, directory, original, kill_dispatch, cli)


def verify_proof_before_recovery(directory, kill_dispatch, cli, workspace):
    attempt = directory.name
    if kill_dispatch:
        evidence_file = directory / "worker-completion.json"
        proof = evidence_file.read_bytes()
        evidence_file.unlink()
        try:
            code, out = cli("execute", "--wait", "--workspace", workspace)
            assert code and attempt in str(out)
            assert not (directory / "pending.json").exists()
        finally:
            evidence_file.write_bytes(proof)
    else:
        result = directory / "result.json"
        contents = result.read_bytes()
        try:
            result.write_bytes(contents + b" ")
            code, out = cli("worker-reply", "--attempt", attempt)
            assert code and not (directory / "pending.json").exists(), out
        finally:
            result.write_bytes(contents)


def finish_and_replay(tmp_path, workspace, fake_acpx, directory, original, kill_dispatch, cli):
    attempt = directory.name
    path = directory / "worker-deadline.json"
    # Delay only the recovery clock. The adapter finished under the original launch budget.
    env = {}
    if kill_dispatch:
        (tmp_path / "sitecustomize.py").write_text(
            "import time\nmono, wall = time.monotonic, time.time\n"
            "time.monotonic = lambda: mono() + 60\ntime.time = lambda: wall() + 60\n"
        )
        env["PYTHONPATH"] = str(tmp_path)
    code, out = cli("execute", "--workspace", workspace, "--wait", env=env)
    assert code == 0, out
    assert path.read_bytes() == original
    pending = json.loads((directory / "pending.json").read_bytes())
    ack = json.loads((directory / "ack.json").read_bytes())["ack"]
    assert ack["result_sha256"] == pending["result_sha256"] and pending["claimant"] == "worker"
    submission = (directory / "pending.json").read_bytes()
    code, replay = cli("worker-reply", "--attempt", attempt, env=env)
    assert code == 0 and replay["replayed"], replay
    assert (directory / "pending.json").read_bytes() == submission
    assert json.loads((directory / "ack.json").read_bytes())["ack"] == ack
    assert sum(attempt in line for line in fake_acpx["log"].read_text().splitlines() if "prompt" in line) == 1


def test_unreleased_turn_never_authorizes_recovery(setup, workspace, tmp_path, fake_acpx):
    pl = setup()

    def cli(verb, *args, **kw):
        return _agent(tmp_path, pl, fake_acpx, verb, *args, **kw)

    code, out = cli("execute", "--workspace", workspace, "--wait", env={"FAKE_UNCERTAIN_TURN": "yes"})
    assert code, out
    attempt = out["dispatch"]["attempt"]
    directory = pl.run.path / "attempts" / attempt
    assert (directory / "result.json").exists()
    assert not (directory / "worker-completion.json").exists()
    code, view = cli("observe", "--compact")
    assert code == 0 and view["dispatch"]["reason"] == "uncertain-worker-effects", view
    before = {f.name: f.read_bytes() for f in directory.iterdir() if f.is_file()}
    for name, args in [
        ("worker-reply", ("--attempt", attempt)),
        ("controller-step", ()),
        ("dispatch", ("--attempt", attempt, "--workspace", workspace)),
        ("execute", ("--wait", "--workspace", workspace)),
    ]:
        code, out = cli(name, *args)
        assert code, out
    assert before == {f.name: f.read_bytes() for f in directory.iterdir() if f.is_file()}


def test_native_controller_loss_after_caller_timeout(setup, workspace, tmp_path, fake_acpx):
    pl = setup()
    gate = tmp_path / "pause"
    gate.touch()
    control = pl.run.path / "controller.json"

    def cli(verb, *args, **kw):
        return _x(tmp_path, pl, fake_acpx, verb, *args, historical=verb != "run", **kw)

    try:
        code, out = cli(
            "run", "--workspace", workspace, "--wait-timeout", "2", env={"FAKE_WORKER_PAUSE": str(gate)}
        )
        assert code == 12 and out["reason"] == "caller-wait-timeout", out
        doc = until(control, lambda c: c.get("dispatch_attempt"))
        directory = pl.run.path / "attempts" / doc["dispatch_attempt"]
        path = directory / "worker-deadline.json"
        pin = until(path, lambda data: data.get("adapter_pid"))
        code, view = cli("observe", "--compact")
        assert code == 0 and view["dispatch"]["reason"] == "dispatch-running", view
        assert view["controller"]["state"] == "running"
        assert pin["dispatcher_pid"] == doc["native"]["pid"]
        os.kill(pin["dispatcher_pid"], signal.SIGKILL)
        code, view = cli("observe")
        assert code == 0 and view["controller"]["health"] == "lost", view
        assert view["dispatch"]["reason"] == "orphan-worker", view
        assert view["dispatch"]["waiter"] == view["dispatch"]["worker"] == "live"
        original = path.read_bytes()
        for replacement in ({"host": "foreign"}, {"boot": "stale"}, {"adapter_tick": 1}, None):
            try:
                if replacement is None:
                    path.unlink()
                    os.mkfifo(path)
                else:
                    path.write_text(json.dumps({**pin, **replacement}))
                code, view = cli("observe", "--compact")
                assert code == 0 and view["dispatch"]["reason"] == "unverified-worker", view
            finally:
                path.unlink(missing_ok=True)
                path.write_bytes(original)
    finally:
        gate.unlink(missing_ok=True)
    until(path, lambda row: row.get("released"))
    check_recovered(tmp_path, pl, fake_acpx, workspace, directory)
