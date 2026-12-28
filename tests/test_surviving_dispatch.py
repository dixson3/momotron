"""Interrupt real CLI processes only in the disposable graph fixture."""

import ctypes
import errno
import json
import os
import signal
import struct
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from momotron_lib import worker_deadline as wd
from test_graph_execute import Worker, X, _agent, _x
from test_native_controller import until
from test_native_recovery import check_recovered, resume


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("mismatch", [False, True])
def test_local_acpx_worker(setup, workspace, tmp_path, fake_acpx, wrapped, mismatch):
    real = os.getenv("MOMOTRON_TEST_ACPX")
    if not real:
        pytest.skip("set MOMOTRON_TEST_ACPX to the acpx 0.27.4 executable")
    from test_graph_execute import PLAN
    from test_graph_policy import policy

    pl = setup(text=PLAN.replace(' :hooks {:docs-sync "include"}', ""), pol=policy())
    transport = Path(__file__).resolve().parents[1] / "skills/momorun/scripts/transport/acpx"
    home = tmp_path / "home"
    config = home / ".acpx/config.json"
    config.parent.mkdir(parents=True)
    server = Path(__file__).with_name("scripted_acp.py").resolve()
    config.write_text(
        json.dumps({"agents": {"local": {"command": f'{sys.executable} "{server}"'}}, "ttl": 3})
    )
    (fake_acpx["bin"] / "acpx").unlink()
    (fake_acpx["bin"] / "acpx").symlink_to(transport if wrapped else real)
    if mismatch:
        (workspace / "mismatch").touch()
    code, out = _x(
        tmp_path,
        pl,
        fake_acpx,
        "execute",
        "--controller",
        "native",
        "--workspace",
        workspace,
        "--acpx-agent",
        "local",
        "--wait",
        env={"HOME": str(home), "MOMORUN_ACPX": real},
    )
    attempts = pl.run.path / "attempts"
    proofs = [json.loads(p.read_bytes()) for p in attempts.glob("*/worker-completion.json")]
    assert proofs, out
    assert len({p["acpx_record_id"] for p in proofs}) == 1
    assert all(p["acp_session_id"] == "local-test" and p["ownership"] == "delegated" for p in proofs)
    assert len(proofs) == (1 if mismatch else 3), out
    assert bool(code) == mismatch, out
    if mismatch:
        failed = next(
            p.parent
            for p in attempts.glob("*/packet.json")
            if json.loads(p.read_bytes()).get("owner") == "t2"
        )
        assert (failed / "result.json").exists()
        assert not (failed / "worker-completion.json").exists()
        assert not (failed / "pending.json").exists()
    assert json.loads((pl.run.path / "sessions/worker.json").read_bytes())["reused"]
    assert "PRIVATE-ACP-MARKER" not in json.dumps(out)
    for path in pl.run.path.rglob("*"):
        if path.is_file() and path.suffix in (".log", ".json", ".jsonl"):
            assert b"PRIVATE-ACP-MARKER" not in path.read_bytes()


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


@pytest.mark.parametrize(
    "backend,kill_dispatch,damage", [("edn", False, "reply"), ("ladybug", True, "proof"), ("edn", True, None)]
)
def test_background_dispatch(setup, workspace, tmp_path, fake_acpx, backend, kill_dispatch, damage):
    pl = setup(backend=backend)
    gate = tmp_path / "pause"
    gate.touch()
    barrier = tmp_path / "dispatcher"
    doc = pl.run.path / "controller.json"

    def cli(verb, *args, **kw):
        if not damage and (tmp_path / "sitecustomize.py").exists():
            kw.setdefault("env", {})["PYTHONPATH"] = str(tmp_path)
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
        if damage:
            record = json.loads(doc.read_bytes())
            record["lease"]["expires"] = time.time() - 1
            doc.write_text(json.dumps(record))
        else:
            (tmp_path / "sitecustomize.py").write_text(
                "import time\nwall = time.time\ntime.time = lambda: wall()+60\n"
            )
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
    if damage:
        verify_proof_before_recovery(directory, kill_dispatch, cli, workspace)
        return
    original = path.read_bytes()
    resume(tmp_path, pl, fake_acpx)
    finish_and_replay(tmp_path, workspace, fake_acpx, directory, original, kill_dispatch, cli)


def verify_proof_before_recovery(directory, kill_dispatch, cli, workspace):
    attempt = directory.name
    if kill_dispatch:
        evidence_file = directory / "worker-completion.json"
        evidence_file.unlink()
        code, out = cli("execute", "--wait", "--workspace", workspace)
        assert code and attempt in str(out)
        assert not (directory / "pending.json").exists()
    else:
        result = directory / "result.json"
        result.write_bytes(result.read_bytes() + b" ")
        code, out = cli("worker-reply", "--attempt", attempt)
        assert code and not (directory / "pending.json").exists(), out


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


@pytest.mark.parametrize("fault", ["copy", "session", "request"])
def test_reused_worker_requires_its_own_turn(setup, workspace, tmp_path, fake_acpx, fault):
    pl = setup()
    code, out = _agent(
        tmp_path, pl, fake_acpx, "execute", "--workspace", workspace, "--wait", env={"FAKE_TURN_FAULT": fault}
    )
    assert code, out
    directory = next(
        p.parent
        for p in (pl.run.path / "attempts").glob("*/packet.json")
        if json.loads(p.read_bytes()).get("owner") == "t2"
    )
    until(directory / "worker-deadline.json", lambda row: "exit" in row)
    assert (directory / "result.json").exists()
    assert not (directory / "worker-completion.json").exists()
    assert_refused(tmp_path, pl, fake_acpx, directory, workspace)


def assert_refused(tmp_path, pl, fake_acpx, directory, workspace):
    attempt = directory.name
    before = json.loads(fake_acpx["db"].read_bytes())["prompts"]
    for verb, args in [("worker-reply", ()), ("dispatch", ("--workspace", workspace))]:
        code, out = _agent(tmp_path, pl, fake_acpx, verb, "--attempt", attempt, *args)
        assert code, out
        assert not (directory / "pending.json").exists()
        assert not (directory / "ack.json").exists()
    assert json.loads(fake_acpx["db"].read_bytes())["prompts"] == before


def test_interrupted_prompt_cannot_adopt_synthetic_success(setup, workspace, tmp_path, fake_acpx):
    pl = setup()
    code, out = _agent(
        tmp_path,
        pl,
        fake_acpx,
        "execute",
        "--workspace",
        workspace,
        "--wait",
        env={"FAKE_INTERRUPT_DISPATCH": "1"},
    )
    assert code == 1, out
    directory = next(p.parent for p in (pl.run.path / "attempts").glob("*/worker-deadline.json"))
    until(directory / "worker-deadline.json", lambda data: data.get("retry_released"))
    reply = {"status": "succeeded", "summary": "on time", "outputs": {"summary": "on time"}}
    (directory / "result.json").write_text(json.dumps(reply))
    assert_refused(tmp_path, pl, fake_acpx, directory, workspace)
    assert not (directory / "worker-completion.json").exists()


def test_result_before_worker_launch(setup, workspace, tmp_path, fake_acpx):
    pl = setup()
    code, out = _agent(
        tmp_path,
        pl,
        fake_acpx,
        "execute",
        "--workspace",
        workspace,
        "--wait",
        env={"FAKE_CONTROLLER_CRASH": "step=after-claim:do:t1"},
    )
    assert code == 1, out
    claim = next(a for a in X.Controller(pl, workspace, Worker()).attempts() if a["owner"] == "t1")
    directory = pl.run.path / "attempts" / claim["attempt"]
    directory.mkdir(exist_ok=True)
    (workspace / "t1.txt").write_text("injected")
    (directory / "result.json").write_text(
        json.dumps(
            dict(
                status="succeeded",
                summary="injected",
                outputs={"summary": "injected", "artifacts": ["t1.txt"]},
            )
        )
    )
    assert_refused(tmp_path, pl, fake_acpx, directory, workspace)
    code, out = _agent(tmp_path, pl, fake_acpx, "execute", "--workspace", workspace, "--wait")
    assert code and not (directory / "pending.json").exists(), out
    assert not any(p["role"] == "worker" for p in json.loads(fake_acpx["db"].read_bytes())["prompts"])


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
