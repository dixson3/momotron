# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Exercise the operator workflow with the installed acpx and a local-only ACP worker."""

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from momotron_lib import worker_deadline as wd
from test_graph_execute import ENTRY, PLAN, _env
from test_graph_policy import policy
from test_observer_incidents import until
from test_surviving_dispatch import _instrument_adapter

pytestmark = pytest.mark.req("REQ-MOMO-026")


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_service_delivery(setup, tmp_path, workspace, request, backend):
    real = os.getenv("MOMOTRON_TEST_ACPX")
    if not real:
        pytest.skip("set MOMOTRON_TEST_ACPX to the local acpx executable")
    pl = setup(backend=backend, text=PLAN.replace(' :hooks {:docs-sync "include"}', ""), pol=policy())
    run = pl.run
    cli = [sys.executable, str(ENTRY)]
    target = [
        "exec",
        "--project",
        str(run.plan.project_root),
        "--run",
        run.run_id,
        "--workspace",
        str(workspace),
        "--acpx-agent",
        "local",
        "--timeout",
        "60",
    ]
    home = run.path / "service-home"
    home.mkdir(mode=0o700)
    config = home / ".acpx/config.json"
    config.parent.mkdir()
    adapter = Path(__file__).with_name("scripted_acp.py").resolve()
    command = f'"{sys.executable}" "{adapter}" --observe-barrier'
    config.write_text(json.dumps({"agents": {"local": {"command": command}}, "ttl": 5}))
    _instrument_adapter(home, adapter, config, request)
    env = _env(tmp_path, Path(pl.pim.__file__).resolve().parents[1])
    env.update(
        HOME=str(home),
        MOMOTRON_SERVICE_ROOT=str(tmp_path / "registry"),
        PATH=str(Path(real).parent) + os.pathsep + env["PATH"],
    )
    assert shutil.which("acpx", path=env["PATH"]) == real

    def call(*args):
        result = subprocess.run([*cli, *args], cwd=tmp_path, env=env, capture_output=True, timeout=30)
        assert result.returncode == 0, result.stdout[-512:]
        return json.loads(result.stdout)

    def controller():
        return json.loads((run.path / "controller.json").read_bytes())["native"]

    def start_service():
        return subprocess.Popen([*cli, "service", "serve"], cwd=tmp_path, env=env, stdout=subprocess.PIPE)

    def shutdown(process):
        process.terminate()
        output, _ = process.communicate(timeout=10)
        inventory = json.loads(output)
        assert process.returncode == 0 and not inventory["unknown"] and not inventory["detached"]

    def supervision():
        return json.loads((run.path / "supervision.json").read_bytes())

    gate = workspace / "hold-prompt"
    gate.touch()
    caller = subprocess.Popen(
        [*cli, "graph", "execute", *target, "--wait"],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.DEVNULL,
        start_new_session=True,
    )
    server = None
    registration = None
    try:
        until(lambda: (workspace / "observing").exists(), 30)
        initial = controller()
        registration = call("service", "register", *target, "--poll", "1")["id"]
        assert caller.poll() is None
        caller.terminate()
        caller.wait(timeout=5)
        # The waiter and adapter remain independent of both original processes.
        pid = initial["pid"]
        assert initial["boot"] == wd.boot() and initial["tick"] == wd.process_identity(pid)
        os.kill(pid, signal.SIGKILL)
        until(lambda: wd.process_state(pid, initial["tick"]) == "dead")
        started = time.monotonic()
        server = start_service()
        gate.unlink()
        until(lambda: (supervision().get("reservation") or {}).get("phase") == "reserved", 30)
        intent = supervision()["reservation"]
        shutdown(server)
        server = start_service()
        until(lambda: controller()["launch_id"] != initial["launch_id"] and controller().get("ready"), 60)
        ready = time.monotonic()
        assert ready - intent["ready_at"] <= 60
        assert controller()["launch_id"] == "native-" + intent["id"]
        assert len(supervision()["restarts"]) == 1
        until(
            lambda: controller().get("outcome") or server.poll() is not None,
            max(0, int(90 - (ready - started))),
        )
        assert controller()["phase"] == "completed", controller().get("outcome")
        assert server.poll() is None
        assert len(list((run.path / "controller").glob("native-*/receipt.json"))) == 2
        attempts = list(run.path.glob("attempts/*/worker-completion.json"))
        assert len(attempts) == 3
        for proof in attempts:
            data = json.loads(proof.read_bytes())
            ack = json.loads(proof.with_name("ack.json").read_bytes())["ack"]
            assert data["released"] and data["finished"] <= data["deadline"]
            assert ack["attempt"] == data["attempt"] and ack["kind"] == "complete"
            assert (
                ack["result_sha256"]
                == json.loads(proof.with_name("pending.json").read_bytes())["result_sha256"]
            )
        print(
            backend,
            run.run_id,
            "safe/backoff/ready/finished seconds from loss",
            [round(t - started, 2) for t in (intent["created"], intent["ready_at"], ready, time.monotonic())],
            "acknowledged",
            len(attempts),
        )

        def terminal():
            status = call("service", "inspect", registration)
            return status["observed"] == "terminal"

        try:
            until(terminal, 15)
        except pytest.fail.Exception:
            view = call("service", "inspect", registration)
            pytest.fail(str({k: view.get(k) for k in ("observed", "reason", "phase", "next_action")}))
        call("service", "unregister", registration)
        registration = None
    finally:
        gate.unlink(missing_ok=True)
        if caller.poll() is None:
            caller.terminate()
            caller.wait(timeout=5)
        if server is not None:
            shutdown(server)
        if registration:
            call("service", "stop", registration, "--hard")
    call("graph", "publish", *target[:7], "--refuse-drift")
    index = json.loads((run.path / "artifacts/index.json").read_bytes())
    assert not any(
        item["dsn"].startswith(("file:service-home/", "file:supervision.json")) for item in index["files"]
    )
    archive = tmp_path / "relocated"
    shutil.copytree(
        run.path, archive, ignore=shutil.ignore_patterns("service-home", "supervision.json", "store")
    )
    assert not call("graph", "verify", str(archive))["problems"]
