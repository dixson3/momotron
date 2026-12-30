# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Public status, stop and real local acpx under an independently running watch."""

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from momotron_lib import observer_control as control
from test_graph_execute import ENTRY, PLAN
from test_graph_policy import policy
from test_surviving_dispatch import _instrument_adapter

pytestmark = pytest.mark.req("REQ-MOMO-022")


def until(condition, seconds=15):
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        if condition():
            return
        time.sleep(0.05)
    pytest.fail("observation barrier timed out")


@contextmanager
def watching(pl, workspace, tmp_path, extra=None):
    run = pl.run
    environment = dict(os.environ, MOMOTRON_PIM_SITE=str(Path(pl.pim.__file__).resolve().parents[1]))
    environment.update(extra or {})

    def command(verb, *args):
        return [
            sys.executable,
            str(ENTRY),
            "graph",
            verb,
            str(run.plan.given_path),
            "--project",
            str(run.plan.given_project_root),
            "--run",
            run.run_id,
            *args,
        ]

    def call(verb, *args, expected=0):
        result = subprocess.run(
            command(verb, *args), capture_output=True, timeout=12, cwd=tmp_path, env=environment, text=True
        )
        assert result.returncode == expected, (result.stdout[-400:], result.stderr[-400:])
        return json.loads(result.stdout)

    watch = subprocess.Popen(
        command(
            "watch",
            "--workspace",
            str(workspace),
            "--tick-seconds",
            "1",
            "--probe-seconds",
            "5",
            "--silence-seconds",
            "1",
        ),
        stdout=subprocess.DEVNULL,
        cwd=tmp_path,
        env=environment,
        text=True,
    )
    try:
        until(lambda: (run.path / "snapshot.json").is_file() or watch.poll() is not None)
        assert watch.poll() is None
        yield call, watch
    finally:
        if watch.poll() is None:
            try:
                call("stop", "--hard")
            finally:
                if watch.poll() is None:
                    watch.terminate()
                watch.wait(timeout=5)


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_public_stop_resume(setup, workspace, tmp_path, backend):
    pl = setup(backend=backend)
    with subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(45)"], start_new_session=True
    ) as other:
        try:
            with watching(pl, workspace, tmp_path) as (call, watch):
                start = time.monotonic()
                snapshot = call("observe", "--compact")
                elapsed = time.monotonic() - start
                assert elapsed < 1 and snapshot["source"] == "snapshot"
                assert snapshot["total_tasks"] and "graph" not in snapshot
                assert snapshot["generation"] == 1 and snapshot["age_ms"] >= 0
                assert "pending_requests" in snapshot and "last_progress" in snapshot
                report = call("stop", "--hard")
                watch.wait(timeout=5)
                assert report["generation"] == 2 and report["shutdown"]["complete"]
                assert call("stop", "--hard")["generation"] == 2
                stopped = call("observe", "--snapshot", expected=2)
                assert stopped["shutdown"]["live"] == stopped["shutdown"]["unknown"] == []
                args = ["--workspace", str(workspace), "--control-generation"]
                call("control-resume", *args, "1", expected=2)
                assert call("control-resume", *args, "2")["generation"] == 3
                assert other.poll() is None
                print(backend, "compact_ms", round(elapsed * 1000), "stop", report["shutdown"]["complete"])
        finally:
            other.terminate()


@pytest.mark.skipif(not hasattr(os, "pidfd_open"), reason="requires stable process handles")
@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_stop_during_live_prompt(setup, workspace, tmp_path, fake_acpx, backend):
    pl = setup(backend=backend)
    run = pl.run
    gate = tmp_path / "worker-pause"
    gate.touch()
    extra = dict(
        PATH=str(fake_acpx["bin"]) + os.pathsep + os.environ["PATH"],
        FAKE_ACPX_LOG=str(fake_acpx["log"]),
        FAKE_WORKER_PAUSE=str(gate),
    )
    with watching(pl, workspace, tmp_path, extra) as (call, watch):
        try:
            call("execute", "--controller", "native", "--timeout", "35", "--workspace", str(workspace))

            def prompted():
                try:
                    return [
                        p for p in json.loads(fake_acpx["db"].read_bytes())["prompts"] if p.get("attempt")
                    ]
                except (FileNotFoundError, ValueError):
                    return []

            until(prompted)
            attempt = prompted()[0]["attempt"]
            directory = run.path / "attempts" / attempt
            until(lambda: attempt in control.control(run).get("cursor", []))
            until(lambda: (control.control(run).get("work") or {}).get("decision") == "suspected_stall", 20)
            status = call("observe", "--snapshot")
            assert status["work"]["intervention"]
            # A dedicated pytest process declares ownership even when the adapter
            # delegates work beyond its own process group. It keeps the original deadline.
            case = tmp_path / "test_sleep.py"
            case.write_text("import time\ndef test_checkpoint():\n    time.sleep(40)\n")
            env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONPATH=str(ENTRY.parent))
            verify = [sys.executable, "-m", "momotron_lib.observer_classify", str(directory), str(case), "-q"]
            proc = subprocess.Popen(verify, cwd=tmp_path, env=env, stdout=subprocess.DEVNULL)
            try:
                until(lambda: (control.control(run).get("work") or {}).get("decision") == "waiting", 12)
                waiting = call("observe", "--snapshot")
                assert waiting["work"]["reason"].endswith("test_checkpoint")
                assert (
                    waiting["work"]["deadline"]
                    == json.loads((directory / "worker-deadline.json").read_bytes())["deadline"]
                )
                assert (
                    subprocess.run(verify, cwd=tmp_path, env=env, capture_output=True, timeout=4).returncode
                    != 0
                )
                report = call("stop", "--hard")
                assert report["shutdown"]["complete"]
                assert proc.wait(timeout=3) < 0
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=3)
            watch.wait(timeout=5)
            assert not (directory / "ack.json").exists()
            call("execute", "--controller", "native", "--workspace", str(workspace), expected=2)
            call("control-resume", "--workspace", str(workspace), "--control-generation", "2", expected=2)
            assert len(prompted()) == 1
            print(backend, "stopped during prompt", len(report["shutdown"]["gone"]), "gone")
        finally:
            gate.unlink(missing_ok=True)


@pytest.mark.parametrize("mode", ["native", "agent"])
def test_resume_preserves_gate(setup, workspace, tmp_path, fake_acpx, mode):
    from test_graph_execute import DOCS_MAY, EPIC_ADR, GATE, _x

    pl = setup(backend="edn", pol={**policy(EPIC_ADR, DOCS_MAY), "gates": [GATE]})

    def cli(action, *args):
        return _x(tmp_path, pl, fake_acpx, action, *args)

    execute = ("execute", "--controller", mode, "--workspace", workspace, "--wait")
    code, blocked = cli(*execute)
    assert code == 11, blocked
    code, before = cli("observe", "--compact")
    assert code == 11, before
    request = before["interventions"][0]
    code, stop = cli("stop", "--hard")
    assert code == 0, stop
    other = tmp_path / "wrong-workspace"
    other.mkdir()
    code, refused = cli(
        "control-resume", "--control-generation", str(stop["generation"]), "--workspace", other
    )
    assert code == 2 and "workspace" in refused["error"]["message"], refused
    code, out = cli(
        "control-resume", "--control-generation", str(stop["generation"]), "--workspace", workspace
    )
    assert code == 0, out
    code, seen = cli("observe", "--compact")
    assert code == 11 and request in seen["interventions"]
    code, answer = cli(
        "answer",
        "--request",
        request["request_id"],
        "--generation",
        str(request["generation"]),
        "--choice",
        "approve",
        "--actor",
        "operator",
    )
    assert code == 0, answer
    code, out = cli(*execute)
    assert code == 0 and out["result"] == "completed", out


def test_bounded_local_acpx(setup, workspace, tmp_path, request):
    real = os.getenv("MOMOTRON_TEST_ACPX")
    if not real:
        pytest.skip("set MOMOTRON_TEST_ACPX to the acpx executable")
    pl = setup(backend="edn", text=PLAN.replace(' :hooks {:docs-sync "include"}', ""), pol=policy())
    home = tmp_path / "private-home"
    config = home / ".acpx/config.json"
    config.parent.mkdir(parents=True)
    server = Path(__file__).with_name("scripted_acp.py").resolve()
    command = f'{sys.executable} "{server}" --observe-barrier'
    config.write_text(json.dumps({"agents": {"local": {"command": command}}, "ttl": 3}))
    capture, _ = _instrument_adapter(home, server, config, request)
    transport = Path(__file__).resolve().parents[1] / "skills/momorun/scripts/transport"
    extra = dict(
        HOME=str(home), MOMORUN_ACPX=real, PYTHONPATH=str(capture), PATH=f"{transport}:{os.environ['PATH']}"
    )
    gate = workspace / "hold-prompt"
    gate.touch()
    run = pl.run
    with watching(pl, workspace, tmp_path, extra) as (call, watch):
        try:
            call(
                "execute",
                "--controller",
                "native",
                "--timeout",
                "50",
                "--workspace",
                str(workspace),
                "--acpx-agent",
                "local",
            )
            until(lambda: (workspace / "observing").exists(), 25)
            until(lambda: bool(control.control(run).get("cursor")))
            start = time.monotonic()
            view = call("observe", "--snapshot")
            elapsed = time.monotonic() - start
            assert elapsed < 1 and view["freshness"] == "current"
            assert view["work"] and view["age_ms"] >= 0
        finally:
            gate.unlink(missing_ok=True)
        assert watch.wait(timeout=100) == 0
        final = call("observe", "--compact", "--snapshot")
        assert final["all_owners_closed"], final
        proofs = list((run.path / "attempts").glob("*/worker-completion.json"))
        assert proofs and all((p.parent / "ack.json").is_file() for p in proofs)
        print(
            "acpx snapshot_ms", round(elapsed * 1000), "age_ms", view["age_ms"], "acknowledged", len(proofs)
        )
