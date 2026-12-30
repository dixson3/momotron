"""Interrupt real CLI processes only in the disposable graph fixture."""

import base64
import ctypes
import errno
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from momotron_lib import worker_deadline as wd
from test_graph_execute import Worker, X, _agent, _x
from test_native_controller import until
from test_native_recovery import check_recovered, resume

pytestmark = [
    pytest.mark.req("REQ-MOMO-007"),
    pytest.mark.req("REQ-MOMO-017"),
    pytest.mark.req("REQ-MOMO-019"),
]


def _instrument_adapter(home, server, config, request):
    # A unique HOME and adapter marker keep cleanup inside this fixture, even on timeout.
    marker = home / "server-processes"
    # Record exec arguments separately from acpx's own logs. No environment dump.
    capture = home / "capture"
    capture.mkdir()
    argv_log = capture / "launched.jsonl"
    (capture / "sitecustomize.py").write_text(
        "import json, os, sys\n"
        "def note(event, items):\n"
        '    if event in ("subprocess.Popen", "os.exec"):\n'
        f'        with open({str(argv_log)!r}, "a") as out:\n'
        "            print(json.dumps(items[1], default=str), file=out)\n"
        "sys.addaudithook(note)\n"
    )

    def stop_fixture():
        if not marker.exists():
            return
        deadline = time.monotonic() + 7
        pids = [int(pid) for pid in marker.read_text().splitlines()]
        while time.monotonic() < deadline and any(wd.process_identity(pid) for pid in pids):
            time.sleep(0.1)
        for pid in pids:
            if wd.process_identity(pid):
                command = subprocess.run(
                    ["ps", "-o", "args=", "-p", str(pid)], text=True, capture_output=True, timeout=5
                )
                if str(marker) in command.stdout and str(server) in command.stdout:
                    os.kill(pid, signal.SIGTERM)

    request.addfinalizer(stop_fixture)
    cfg = json.loads(config.read_bytes())
    cfg["agents"]["local"]["command"] += f' --process-log "{marker}"'
    config.write_text(json.dumps(cfg))
    return capture, argv_log


def _verify_actor_receipts(
    tmp_path, pl, fake_acpx, workspace, home, argv_log, isolated, proofs, attempts, out, reply
):
    first, second = (workspace / "controller-sessions").read_text().splitlines()
    assert first == second and first != proofs[0]["acp_session_id"]
    report = (workspace / "private-probe-report").read_text().splitlines()
    assert report == ["worker 2"] * 3 + ["stale 2"], report
    assert reply["result"] == out["result"] == "completed", reply
    events = [
        json.loads(line) for line in (pl.run.path / "sessions/write-denials.jsonl").read_bytes().splitlines()
    ]
    assert {event["attempt"] for event in events if event["claimed"] == "worker"} == {
        p["attempt"] for p in proofs
    }
    assert all(evt["actor"] == "unknown" for evt in events)
    assert events[-1]["launch"] == reply["receipt"]["prompt_id"] and events[-1]["attempt"] is None
    from test_graph_record import _archive_cli

    saved = home / ".controller-test-proof"
    token = saved.read_bytes()
    saved.unlink()
    assert len(token) == 32
    args_log = argv_log.read_bytes()
    assert b"--controller-fd" in args_log and b"--timeout" in args_log
    assert b"controller-step" in args_log and b"dispatch" in args_log
    sealed, result = _x(tmp_path, pl, fake_acpx, "publish", "--workspace", workspace, env=isolated)
    assert sealed == 0, result
    moved = tmp_path / "published"
    shutil.copytree(pl.run.path, moved, ignore=shutil.ignore_patterns("store"))
    assert _archive_cli(tmp_path, pl, "verify", moved)[0] == 0
    private = (token, token.hex().encode(), base64.b64encode(token))
    assert not any(value in json.dumps([out, reply, result]).encode() for value in private)
    for path in tmp_path.rglob("*"):
        if path.is_file() and not path.is_symlink():
            data = path.read_bytes()
            assert not any(s in data for s in private), path
    assert (workspace / "transport-receipts").read_text().splitlines() == ["worker"] * 3
    for launch in (out["receipt"], reply["receipt"]):
        assert (
            launch["worker_timeout"] == 37
            and launch["controller_timeout"] == 85
            and launch["wait_timeout"] == 100
        )
    assert all(
        json.loads(path.read_bytes())["seconds"] == 37 for path in attempts.glob("*/worker-deadline.json")
    )


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize(("mode", "mismatch"), [("native", False), ("native", True), ("agent", False)])
def test_local_acpx_worker(
    setup, workspace, tmp_path, fake_acpx, wrapped, mismatch, mode, request, monkeypatch
):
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
    command = f'{sys.executable} "{server}"'
    if mode == "agent":
        command += " --unique-sessions"
    config.write_text(json.dumps({"agents": {"local": {"command": command}}, "ttl": 3}))
    capture, argv_log = _instrument_adapter(home, server, config, request)
    (fake_acpx["bin"] / "acpx").unlink()
    (fake_acpx["bin"] / "acpx").symlink_to(transport if wrapped else real)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("MOMORUN_ACPX", real)
    isolated = {"HOME": str(home), "MOMORUN_ACPX": real, "PYTHONPATH": str(capture)}
    if mismatch:
        (workspace / "mismatch").touch()
    bounded = (
        ("--controller-timeout", "85", "--wait-timeout", "100", "--timeout", "37") if mode == "agent" else ()
    )
    code, out = _x(
        tmp_path,
        pl,
        fake_acpx,
        "execute",
        "--controller",
        mode,
        *bounded,
        "--workspace",
        workspace,
        "--acpx-agent",
        "local",
        "--wait",
        env=isolated,
    )
    attempts = pl.run.path / "attempts"
    proofs = [json.loads(p.read_bytes()) for p in attempts.glob("*/worker-completion.json")]
    assert proofs, out
    assert len({p["acpx_record_id"] for p in proofs}) == 1
    assert len({p["acp_session_id"] for p in proofs}) == 1
    if mode == "native":
        assert all(p["acp_session_id"] == "local-test" for p in proofs)
    assert all(p["ownership"] == "delegated" for p in proofs)
    if mode == "agent":
        assert code == 0, out
        again, reply = _x(
            tmp_path,
            pl,
            fake_acpx,
            "execute",
            *bounded,
            "--workspace",
            workspace,
            "--acpx-agent",
            "local",
            "--wait",
            env=isolated,
        )
        assert again == 0, reply
        _verify_actor_receipts(
            tmp_path, pl, fake_acpx, workspace, home, argv_log, isolated, proofs, attempts, out, reply
        )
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


@pytest.mark.parametrize(
    "controller,point,change",
    [
        ("agent", "before-submit", "edit"),
        ("agent", "before-submit", "remove"),
        ("agent", "before-submit", "escape"),
        ("agent", "after-submit", "edit"),
        ("native", "before-submit", "edit"),
    ],
)
def test_pending_first_acceptance(setup, workspace, tmp_path, fake_acpx, controller, point, change):
    from test_graph_execute import _format_policy
    from test_native_recovery import execute

    pl = setup(pol=_format_policy(tmp_path))
    root = pl.run.path / "attempts"
    log = tmp_path / "formatter.log"
    artifact = workspace / "t1.txt"

    def run(**env):
        if controller == "native":
            return execute(tmp_path, pl, fake_acpx, workspace, **env)
        return _agent(tmp_path, pl, fake_acpx, "execute", "--wait", "--workspace", workspace, env=env)

    def state():
        X.PB.discard_read_view()
        return next(
            a for a in X.Controller(pl, workspace, Worker()).attempts() if a["attempt"] == directory.name
        )

    def formats():
        return log.read_text().splitlines().count("t1.txt")

    if controller == "native":
        code, out = run(**{X.CRASH_ENV: f"{point}:do:t1"})
    else:
        code, out = run(FAKE_CONTROLLER_CRASH=f"dispatch={point}:do:t1")
    assert code, out
    directory = next(root.glob("*/pending.json")).parent
    journal = directory / "pending.json"
    original = journal.read_bytes()
    saved = json.loads(original)
    receipt = directory / "ack.json"
    formatted = artifact.read_bytes()
    assert formatted == b"WRITE THE ENGINE\n" and formats() == 1
    assert saved["result"]["artifacts"] == {"t1.txt": X.T.sha256_file(artifact)}
    assert saved["claimant"] == "worker" and saved["attempt"] == directory.name
    assert not receipt.exists()
    assert not (directory / "refusal.json").exists()
    committed = point == "after-submit"
    assert state()["status"] == ("succeeded" if committed else "running")
    if change == "escape":
        outside = tmp_path / "outside.txt"
        outside.write_bytes(formatted)
        artifact.unlink()
        artifact.symlink_to(outside)
    elif change == "remove":
        artifact.unlink()
    else:
        artifact.write_bytes(b"other writer\n")
    if controller == "native":
        resume(tmp_path, pl, fake_acpx)
    other = tmp_path / "conflict.json"
    reply = json.loads((directory / "result.json").read_bytes())
    other.write_text(json.dumps({**reply, "summary": "unrelated"}))
    worker = ("worker-reply", "--attempt", directory.name)
    code, out = _x(tmp_path, pl, fake_acpx, *worker, "--result", other)
    assert code and not receipt.exists(), out
    if not committed:
        if change == "edit":
            check_parked(
                pl, workspace, tmp_path, fake_acpx, directory, "formatted-artifact-mismatch", controller
            )
        code, out = run()
        assert code, out
        assert state()["status"] == "running"
        assert journal.read_bytes() == original and formats() == 1
        assert not any((directory / name).exists() for name in ("ack.json", "refusal.json"))
        assert not (workspace / "t2.txt").exists()
        assert not (pl.run.path / "result.json").exists()
        if controller == "agent":
            code, out = _x(tmp_path, pl, fake_acpx, *worker)
            assert code and not receipt.exists(), out
        artifact.unlink(missing_ok=True)
        artifact.write_bytes(formatted)
    code, out = run()
    assert code == 0 and out["result"] == "completed", out
    assert journal.read_bytes() == original and formats() == 1
    ack = json.loads(receipt.read_bytes())
    assert ack["replayed"] == committed
    assert ack["ack"]["attempt"] == directory.name
    assert ack["ack"]["result_sha256"] == saved["result_sha256"]
    accepted = state()
    assert accepted["status"] == "succeeded" and accepted["actor"] == saved["claimant"]
    assert accepted["result"] == saved["result"]
    assert (
        sum(directory.name in line for line in fake_acpx["log"].read_text().splitlines() if "prompt" in line)
        == 1
    )
    if committed:
        code, out = _x(tmp_path, pl, fake_acpx, *worker)
        assert code == 0 and out["replayed"] and out["result_sha256"] == saved["result_sha256"], out
        assert formats() == 1
        code, out = _x(tmp_path, pl, fake_acpx, "publish", "--workspace", workspace, "--refuse-drift")
        assert code and "t1.txt" in str(out), out


def test_first_send_rechecks_manual_artifacts(setup, workspace, tmp_path, monkeypatch):
    from test_graph_execute import _format_policy

    pl = setup(pol=_format_policy(tmp_path))
    ctl = X.Controller(pl, workspace, None)
    decision = ctl.controller_step()["decision"]
    directory = Path(decision["packet"]).parent
    packet = json.loads(Path(decision["packet"]).read_bytes())
    reply = Worker()(packet)
    artifact = workspace / "t1.txt"
    send = X._send

    def change_after_format(*args, **kwargs):
        assert artifact.read_bytes() == b"WRITE THE ENGINE\n"
        artifact.write_text("changed before first send")
        return send(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(X, "_send", change_after_format)
        with pytest.raises(X.MomoError, match="formatted artifacts"):
            X.submit_worker_reply(pl, directory.name, reply)
    journal = (directory / "pending.json").read_bytes()
    # A second manual input and every route that can find a pending entry must
    # encounter the same acceptance check, without another format or prompt.
    process = X.T.ProcRun(packet["pid"], packet["process_run"], packet["namespace"])
    driver = X.Driver(pl, workspace, None)
    driver.controller = ctl
    ctl.acquire()
    try:
        for recover in (ctl.settle, lambda: driver.drive(process), lambda: ctl.dispatch(directory.name)):
            with pytest.raises(X.MomoError, match="formatted artifacts"):
                recover()
            assert not (directory / "ack.json").exists()
    finally:
        ctl.release("test")
    other = {**reply, "summary": "different"}
    with pytest.raises(X.MomoError) as conflict:
        X.submit_worker_reply(pl, directory.name, other)
    assert conflict.value.code == "pim-result-conflict"
    assert (directory / "pending.json").read_bytes() == journal
    assert not (directory / "ack.json").exists()
    assert next(a for a in ctl.attempts() if a["attempt"] == directory.name)["status"] == "running"
    artifact.write_bytes(b"WRITE THE ENGINE\n")
    ack = X.submit_worker_reply(pl, directory.name, reply)
    assert not ack["replayed"] and ack["result_sha256"] == json.loads(journal)["result_sha256"]
    assert (tmp_path / "formatter.log").read_text().splitlines() == ["t1.txt"]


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
    "backend,kill_dispatch,damage",
    [("edn", False, "reply"), ("ladybug", True, "proof"), ("edn", True, "artifact"), ("edn", True, None)],
)
def test_background_dispatch(setup, workspace, tmp_path, fake_acpx, backend, kill_dispatch, damage):
    from test_graph_policy import policy

    plan = (
        '(pim {:format :pim/document :version 1 :role :definition :id "recover"}'
        ' (namespace work {:app issue} (epic e1 {:title "Engine"})'
        ' (issue t1 {:title "Write the engine"}) (contains c1 e1 t1)))\n'
    )
    pl = setup(text=plan, backend=backend, pol=policy())
    gate = tmp_path / "pause"
    gate.touch()
    barrier = tmp_path / "dispatcher"
    doc = pl.run.path / "controller.json"

    def cli(verb, *args, **kw):
        if (tmp_path / "sitecustomize.py").exists():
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
        # Exercise lease expiry through the observing processes' clock only.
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
            assert view["recovery"]["decision"] == "wait"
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
            if verb == "execute":
                assert code == 12 and out["recovery"]["decision"] == "wait", out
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
    if damage in ("artifact", "proof"):
        target = workspace / "t1.txt"
        expected = target.read_bytes()
        if damage == "proof":
            (directory / "worker-completion.json").unlink()
            reason = "missing-completion"
        else:
            target.write_text("edits to preserve")
            reason = "released-artifact-mismatch"
        decision = check_parked(pl, workspace, tmp_path, fake_acpx, directory, reason)
        assert decision["launch"] and decision["evidence"]["missing" if damage == "proof" else "mismatched"]
        assert_refused(tmp_path, pl, fake_acpx, directory, workspace)
        if damage == "proof":
            # Observation must neither open the workspace nor follow unsafe evidence.
            target.unlink()
            os.mkfifo(target)
            marker = pl.run.path / "controller/worker-recovery.json"
            cached = marker.read_bytes()
            for compact in ((), ("--compact", "--expect-run", pl.run.run_id)):
                code, view = cli("observe", *compact, historical=not compact)
                assert code == 0 and view["recovery"] == decision, view
            assert marker.read_bytes() == cached
            # Only damage the negative branch. Never use edited evidence for recovery.
            secret = tmp_path / "private"
            secret.write_text('{"message":"PRIVATE-RECOVERY-SENTINEL"}')
            for fixture in ("link", "fifo", "malformed", "oversize"):
                marker.unlink()
                if fixture == "link":
                    marker.symlink_to(secret)
                elif fixture == "fifo":
                    os.mkfifo(marker)
                elif fixture == "malformed":
                    marker.write_bytes(secret.read_bytes())
                else:
                    marker.write_bytes(b"[" * 8192)
                code, out = cli("observe", "--compact", "--expect-run", pl.run.run_id, historical=False)
                assert code == 0 and out["recovery"]["decision"] == "hold", out
                assert "PRIVATE-RECOVERY-SENTINEL" not in json.dumps(out)
                assert os.path.lexists(marker)
        if damage == "artifact":
            target.write_bytes(expected)
            code, out = cli("execute", "--wait", "--workspace", workspace)
            assert code == 0 and out["result"] == "completed", out
            assert not (pl.run.path / "controller/worker-recovery.json").exists()
        return
    if damage:
        verify_proof_before_recovery(directory, cli)
        return
    original = path.read_bytes()
    code, verified = cli("resume")
    assert code == 0 and Path(verified["run_dir"]) == pl.run.path, verified
    assert verified["store"]["store_uuid"] == pl.run.meta["store"]["store_uuid"] == pin["store_uuid"]
    assert pin["run"] == pl.run.run_id and pin["attempt"] == attempt
    assert json.loads((directory / "worker-deadline.json").read_bytes()) == json.loads(original)
    finish_and_replay(tmp_path, workspace, fake_acpx, directory, original, kill_dispatch, cli)
    assert (directory / "packet.json").read_bytes() == packet
    assert json.loads(packet)["attempt"] == attempt
    verify_delivery(pl, workspace, tmp_path, fake_acpx, directory)


def check_parked(pl, workspace, tmp_path, fake, directory, reason, controller="agent"):
    run = pl.run
    attempt = directory.name

    def snapshot():
        X.PB.discard_read_view()
        return (
            (run.path / "controller.json").read_bytes(),
            {p.parent.name: p.read_bytes() for p in (run.path / "controller").glob("*/receipt.json")},
            fake["log"].read_bytes(),
            json.loads(fake["db"].read_bytes())["prompts"],
            X.Controller(pl, workspace, Worker()).attempts(),
            {p.name: p.read_bytes() for p in directory.glob("*.json") if p.is_file()},
        )

    before = snapshot()
    for flags in (("--wait",), ()):
        resume(tmp_path, pl, fake)
        code, out = _x(
            tmp_path, pl, fake, "execute", "--controller", controller, "--workspace", workspace, *flags
        )
        assert code == 11 and out["result"] == "blocked-human", out
        hold = out["recovery"]
        assert hold["reason"] == reason and hold["decision"] == "hold", hold
        assert hold["attempt"] == attempt and hold["owner"] == "t1"
        assert hold["run"] == run.run_id and hold["store_uuid"] == run.meta["store"]["store_uuid"]
        assert hold["next_action"].startswith("Preserve edits")
        for args in ((), ("--compact", "--expect-run", run.run_id)):
            code, view = _x(tmp_path, pl, fake, "observe", *args, historical=not args)
            assert code == 0 and view["recovery"] == hold, view
            assert view["dispatch"]["reason"] == reason and not view["interventions"]
        assert snapshot() == before
        assert not (directory / "ack.json").exists()
    code, out = _x(
        tmp_path, pl, fake, "run", "--controller", controller, "--workspace", workspace, historical=False
    )
    assert code == 11 and out["recovery"] == hold, out
    assert snapshot() == before
    return hold


def verify_delivery(pl, workspace, tmp_path, fake, directory):
    from test_graph_record import _archive_cli, _cli

    attempt = directory.name
    packet = json.loads((directory / "packet.json").read_bytes())
    X.PB.discard_read_view()
    ctl = X.Controller(pl, workspace, Worker())
    assert {alias: row["closed"] for alias, row in ctl.state().items()} == {"t1": True, "e1": True}
    assert packet["run_id"] == pl.run.run_id and packet["attempt"] == attempt
    agents = [a for a in ctl.attempts() if a["actor"] == "worker"]
    assert len(agents) == 1
    accepted = agents[0]
    assert accepted["attempt"] == attempt and accepted["status"] == "succeeded"
    journal = json.loads((directory / "pending.json").read_bytes())
    assert accepted["result"] == journal["result"]
    assert (
        pl.pim.result_digest("complete", accepted["outputs"], accepted["result"]) == journal["result_sha256"]
    )
    assert journal["result"]["artifacts"] == {"t1.txt": X.T.sha256_file(workspace / "t1.txt")}
    assert Path(packet["workspace"]) == workspace
    assert (workspace / "t1.txt").read_bytes() == b"Write the engine\n"
    code, published = _cli(tmp_path, pl, fake, "publish", "--workspace", workspace, "--refuse-drift")
    assert code == 0 and published["outcome"] == "completed" and published["drift"] == [], published
    root = Path(published["result_file"]).parent
    assert root == pl.run.path
    archived = tmp_path / "detached archive"
    shutil.copytree(root, archived, ignore=shutil.ignore_patterns("store"))
    assert not (archived / "store").exists()
    original = (directory / "ack.json").read_bytes()
    code, reply = _cli(tmp_path, pl, fake, "worker-reply", "--attempt", attempt)
    assert code == 0 and reply["replayed"] and (directory / "ack.json").read_bytes() == original
    workspace.rename(tmp_path / "retired checkout")
    pl.run.plan.project_root.rename(tmp_path / "retired project")
    for verb in ("verify", "inspect"):
        code, out = _archive_cli(tmp_path, pl, verb, archived)
        assert code == 0 and out["result"] == "ok" and not out["problems"], out
    assert out["provenance"]["store"].startswith("offline:")
    assert (archived / "attempts" / attempt / "ack.json").read_bytes() == original


def verify_proof_before_recovery(directory, cli):
    attempt = directory.name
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
    assert code == 11 and not (directory / "pending.json").exists(), out
    assert out["recovery"]["reason"] == "missing-launch" and out["recovery"]["attempt"] == directory.name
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
