import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from momotron_lib import graph_execute as X
from momotron_lib import native_controller as native
from momotron_lib.errors import MomoError
from test_graph_execute import ENTRY, _env, _x

pytestmark = [
    pytest.mark.req("REQ-MOMO-008"),
    pytest.mark.req("REQ-MOMO-015"),
    pytest.mark.req("REQ-MOMO-016"),
    pytest.mark.req("REQ-MOMO-018"),
]


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
@pytest.mark.parametrize("verb", ["execute", "run"])
def test_native_final_observation(setup, workspace, tmp_path, fake_acpx, backend, verb):
    pl = setup(backend=backend)
    code, out = _x(
        tmp_path,
        pl,
        fake_acpx,
        verb,
        "--workspace",
        workspace,
        *(["--wait"] if verb == "execute" else []),
        historical=verb == "execute",
    )
    assert code == 0 and out["result"] == "completed", out
    assert out["receipt"]["mode"] == "native" and out["receipt"]["protocol"] == 1
    assert out["receipt"]["ready"]
    assert not (pl.run.path / "sessions" / "controller.json").exists()


def until(path, predicate):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if path.exists():
            doc = json.loads(path.read_text())
            if predicate(doc):
                return doc
        time.sleep(0.05)
    pytest.fail(f"timed out reading {path}")


@pytest.mark.parametrize("wait", [(), ("--wait", "--wait-timeout", "1")])
@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_detached_execution(setup, workspace, tmp_path, fake_acpx, wait, backend):
    pl = setup(backend=backend)
    gate = tmp_path / "gate"
    gate.touch()

    def invoke(verb, *args):
        return _x(
            tmp_path,
            pl,
            fake_acpx,
            verb,
            "--workspace",
            workspace,
            *args,
            env={"FAKE_WORKER_PAUSE": str(gate)},
        )

    try:
        code, out = invoke("execute", "--controller", "native", *wait)
        assert code == (12 if wait else 0), out
        assert out["result"] == ("in-progress" if wait else "ok"), out
        receipt = out["receipt"]
        path = pl.run.path / "controller" / receipt["launch_id"] / "receipt.json"
        until(pl.run.path / "controller.json", lambda d: d.get("phase") == "dispatch")
        for verb, args in [("execute", ("--controller", "native")), ("controller-step", ()), ("publish", ())]:
            code, error = invoke(verb, *args)
            assert code and "controller-busy" in str(error), error
        _, view = invoke("observe", "--compact")
        assert view["controller"]["state"] == "running"
    finally:
        gate.unlink()
    done = until(path, lambda d: "outcome" in d)
    assert done["pid"] == receipt["pid"] and done["outcome"]["result"] == "completed", done


def test_killed_waiter(setup, workspace, tmp_path, fake_acpx):
    pl = setup()
    gate = tmp_path / "gate"
    gate.touch()
    env = _env(tmp_path, Path(pl.pim.__file__).resolve().parents[1])
    env.update(
        PATH=str(fake_acpx["bin"]) + os.pathsep + env["PATH"],
        FAKE_ACPX_LOG=str(fake_acpx["log"]),
        FAKE_WORKER_PAUSE=str(gate),
    )
    path = pl.run.path / "controller.json"
    with subprocess.Popen(
        [
            sys.executable,
            str(ENTRY),
            "run",
            str(pl.run.plan.path),
            "--project",
            str(pl.run.plan.project_root),
            "--controller",
            "native",
            "--workspace",
            str(workspace),
        ],
        env=env,
        cwd=tmp_path,
        stdout=subprocess.DEVNULL,
    ) as client:
        try:
            launch = until(path, lambda d: d.get("phase") == "dispatch")["native"]
            client.kill()
            client.wait(timeout=5)
        finally:
            gate.unlink()
    done = until(path, lambda d: d.get("phase") == "completed")
    assert done["native"]["launch_id"] == launch["launch_id"]
    assert done["native"]["pid"] == launch["pid"]
    assert done["lease"] is None
    assert len(done["native"]["outcome"]["closed"]) == 6


@pytest.mark.parametrize("flag", ["--controller-timeout", "--wait-timeout"])
def test_invalid_budget(setup, tmp_path, fake_acpx, flag):
    pl = setup()
    code, error = _x(tmp_path, pl, fake_acpx, "execute", "--controller", "native", flag, "10")
    assert code and "usage" in str(error), error
    assert not (pl.run.path / "controller.json").exists()


def test_late_start_cannot_claim(setup, workspace, monkeypatch, tmp_path):
    pl = setup()
    gate = tmp_path / "startup"
    gate.touch()
    spawn = subprocess.Popen
    children = []

    def held(argv, **kwargs):
        argv[2] = (
            f"import time, pathlib\nwhile pathlib.Path({str(gate)!r}).exists(): time.sleep(.02)\n" + argv[2]
        )
        children.append(spawn(argv, **kwargs))
        return children[-1]

    monkeypatch.setattr(native, "START_TIMEOUT", 0.3)
    monkeypatch.setattr(subprocess, "Popen", held)
    try:
        with pytest.raises(MomoError, match="startup"):
            native.launch(pl, X.Sessions(pl.run, cwd=workspace), workspace, None, False, None)
    finally:
        gate.unlink()
        for child in children:
            child.wait(timeout=10)
    doc = X._controller_doc(pl.run)
    assert doc["native"]["phase"] == "failed" and not doc.get("lease")
    assert not (pl.run.path / "sessions" / "worker.json").exists()


def test_renew_and_fence(setup, workspace, tmp_path, fake_acpx, monkeypatch):
    pl = setup()
    gate = tmp_path / "gate"
    gate.touch()
    monkeypatch.setenv("FAKE_ACPX_LOG", str(fake_acpx["log"]))
    monkeypatch.setenv("FAKE_WORKER_PAUSE", str(gate))
    monkeypatch.setattr(native, "LEASE_TTL", 1.5)
    sessions = X.Sessions(pl.run, cwd=workspace, exe=str(fake_acpx["bin"] / "acpx"))
    path = pl.run.path / "controller.json"
    try:
        receipt = native.launch(pl, sessions, workspace, 20, False, None)["receipt"]
        dispatch = until(path, lambda d: d.get("phase") == "dispatch")
        renewed = until(path, lambda d: d["lease"]["expires"] > dispatch["lease"]["expires"] + 1.5)
        assert renewed["token"] == receipt["token"]
        with X._controller_lock(pl.run):
            doc = X._controller_doc(pl.run)
            doc["token"] += 1
            doc["lease"].update(token=doc["token"], owner="successor", pid=os.getpid())
            X._write_controller_doc(pl.run, doc)
    finally:
        gate.unlink()
    os.waitpid(receipt["pid"], 0)
    assert X._controller_doc(pl.run) == doc
    assert not (pl.run.path / "attempts" / dispatch["current"]["attempt"] / "ack.json").exists()


@pytest.mark.parametrize("mode", ["agent", "native", "legacy"])
def test_mode_relaunch(setup, workspace, tmp_path, fake_acpx, mode):
    pl = setup()
    choice = "agent" if mode == "legacy" else mode
    code, first = _x(
        tmp_path, pl, fake_acpx, "execute", "--controller", choice, "--wait", "--workspace", workspace
    )
    assert code == 0 and first["receipt"]["mode"] == choice, first
    doc = X._controller_doc(pl.run)
    if mode == "legacy":
        receipt = pl.run.path / "controller" / "prompt-001" / "receipt.json"
        for record in (doc, doc["prompt"]):
            for key in ("protocol", "mode", "worker_timeout", "launch_run_id", "worker_timeout_source"):
                record.pop(key, None)
        X._write_controller_doc(pl.run, doc)
        receipt.write_text(json.dumps(doc["prompt"]))
    other = "native" if choice == "agent" else "agent"
    code, error = _x(tmp_path, pl, fake_acpx, "execute", "--controller", other, "--workspace", workspace)
    assert code == 2 and error["error"]["code"] == "controller-conflict", error
    code, again = _x(tmp_path, pl, fake_acpx, "run", "--workspace", workspace, historical=False)
    assert code == 0 and again["receipt"]["mode"] == choice, again
    doc = X._controller_doc(pl.run)
    doc["protocol"] = 999
    X._write_controller_doc(pl.run, doc)
    code, error = _x(tmp_path, pl, fake_acpx, "execute", "--workspace", workspace)
    assert code == 2 and error["error"]["code"] == "controller-pin", error


def test_native_failed_exit(setup, workspace, tmp_path, fake_acpx):
    pl = setup()
    code, reported = _x(
        tmp_path, pl, fake_acpx, "execute", "--wait", "--workspace", workspace, env={"FAKE_GRAPH_FAIL": "t1"}
    )
    assert code == 11 and reported["result"] == "blocked-human", reported
    assert reported["interventions"][0]["options"]
    assert not X._controller_doc(pl.run).get("lease")


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
@pytest.mark.parametrize("verb", ["execute", "run"])
def test_native_final_observation_missing_adapter(setup, workspace, tmp_path, fake_acpx, backend, verb):
    pl = setup(backend=backend)
    (fake_acpx["bin"] / "acpx").unlink()
    code, reported = _x(
        tmp_path,
        pl,
        fake_acpx,
        verb,
        "--workspace",
        workspace,
        *(["--wait"] if verb == "execute" else []),
        historical=verb == "execute",
        env={"PATH": str(fake_acpx["bin"])},
    )
    assert code == 1 and reported["result"] == "failed", reported
    assert reported["receipt"]["phase"] == "failed" and not X._controller_doc(pl.run).get("lease")
