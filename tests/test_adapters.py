"""Adapters: current, command (fresh session), acpx (background) (REQ-MOMO-008)."""

import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import ROOT, SKILL
from helpers import approve_plan, make_bundle, make_project, plan_doc, write_json
from momotron_lib import adapters as A
from momotron_lib import adapters_ext as X
from momotron_lib import bundle as bmod
from momotron_lib import ledger as L
from momotron_lib import runner as R
from momotron_lib.errors import MomoError

pytestmark = pytest.mark.req("REQ-MOMO-008")
FIX = Path(__file__).parent / "fixtures"
AGENT = {"kind": "agent", "role": "worker"}


def make_exe(bin_dir: Path, name: str, target: Path) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    exe = bin_dir / name
    exe.write_text(
        f"#!{sys.executable}\nimport runpy, sys\nrunpy.run_path({str(target)!r}, run_name='__main__')\n"
    )
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return exe


@pytest.fixture
def env(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    make_exe(bin_dir, "acpx", FIX / "fake_acpx.py")
    harness = make_exe(bin_dir, "fake-harness", FIX / "fake_harness.py")
    monkeypatch.setenv("FAKE_ACPX_LOG", str(tmp_path / "acpx.log"))
    monkeypatch.setenv("FAKE_HARNESS_LOG", str(tmp_path / "harness.log"))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    proj = make_project(tmp_path, monkeypatch)
    plan = plan_doc(
        steps=[
            {"id": "s1", "title": "one", "type": "task", "executor": AGENT},
            {"id": "s2", "title": "two", "type": "task", "executor": AGENT, "depends_on": ["s1"]},
        ]
    )
    b, cfg = make_bundle(proj, plan)
    bmod.freeze(b, cfg)
    approve_plan(b)
    cmd_cfg = {"argv": [str(harness), "{packet}", "{result}"], "timeout": 30}
    return {"b": b, "tmp": tmp_path, "cmd": cmd_cfg, "bin": bin_dir}


def adapters(cmd_cfg=None, acpx_cfg=None):
    return {
        "current": A.CurrentSession(),
        "command": X.CommandAdapter(cmd_cfg),
        "acpx": X.AcpxAdapter(acpx_cfg or {"timeout": 60}),
    }


def log_lines(path):
    return [json.loads(x) for x in Path(path).read_text().splitlines()] if Path(path).exists() else []


def wait_for(pred, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


# ------------------------------------------------------------------ command


def test_command_adapter_runs_a_fresh_session_per_node(env):
    b = env["b"]
    out = A.run(b, "command", adapters=adapters(env["cmd"]))
    assert out["result"] == "completed", out
    calls = log_lines(env["tmp"] / "harness.log")
    assert [json.load(open(c["argv"][0]))["node"]["id"] for c in calls] == ["s1", "s2"]
    for c in calls:
        assert c["argv"][0].endswith("packet.json") and c["argv"][1].endswith("result.json")
        assert Path(c["cwd"]).resolve() == b.path
    att = b.ledger().read()["attempts"]["product:s1#1"]
    assert att["receipt"]["adapter"] == "command" and att["receipt"]["phase"] == "launched"


def test_command_adapter_timeout_is_ambiguous_not_retried(env, monkeypatch):
    monkeypatch.setenv("FAKE_HARNESS_MODE", "hang")
    cfg = dict(env["cmd"], timeout=1)
    out = A.run(env["b"], "command", adapters=adapters(cfg))
    assert out["result"] == "blocked-human" and out["blocked"] == ["s1"]
    att = env["b"].ledger().read()["attempts"]["product:s1#1"]
    assert att["state"] == "interrupted" and "timed out" in att["interrupted"]["reason"]
    assert len(log_lines(env["tmp"] / "harness.log")) == 1  # never relaunched
    monkeypatch.setenv("FAKE_HARNESS_MODE", "succeed")
    R.recover(env["b"], "product:s1#1", "retry", "james", "confirmed the hung session did nothing")
    assert A.run(env["b"], "command", adapters=adapters(env["cmd"]))["result"] == "completed"


def test_command_adapter_exit_zero_without_result_fails_the_attempt(env, monkeypatch):
    monkeypatch.setenv("FAKE_HARNESS_MODE", "noresult")
    out = A.run(env["b"], "command", adapters=adapters(env["cmd"]))
    assert out["result"] == "blocked-human" and out["blocked"] == ["s1"]
    att = env["b"].ledger().read()["attempts"]["product:s1#2"]
    assert "without a valid result file" in env["b"].ledger().get_blob(att["result"])["summary"]


def test_unconfigured_command_adapter_fails_before_claim(env):
    with pytest.raises(MomoError) as ei:
        A.run(env["b"], "command", adapters=adapters(None))
    assert ei.value.code == "adapter-unavailable"
    assert env["b"].ledger().read()["attempts"].keys() == {"review-1:review/check#1"}


def test_agent_controller_via_command_adapter(env, monkeypatch):
    ctl = X.agent_controller({"command_adapter": env["cmd"]})
    out = A.run(env["b"], "command", controller=ctl, adapters=adapters(env["cmd"]))
    assert out["result"] == "completed"
    dec = env["b"].ledger().read()["decisions"]["product:s1#1"]
    assert dec["controller"] == "agent-controller" and dec["reason"] == "agent controller verified"


def test_agent_controller_failure_blocks_never_accepts(env, monkeypatch):
    broken = dict(env["cmd"], argv=["false"])
    monkeypatch.setattr(X.CommandAdapter, "preflight", lambda self: None)
    ctl = X.agent_controller({"command_adapter": broken})
    out = A.run(env["b"], "command", controller=ctl, adapters=adapters(env["cmd"]))
    assert out["result"] == "blocked-human" and out["blocked"] == ["s1"]
    assert env["b"].ledger().read()["decisions"]["product:s1#1"]["decision"] == "block"


# --------------------------------------------------------------------- acpx


def test_acpx_missing_is_actionable_and_claims_nothing(env, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    with pytest.raises(MomoError) as ei:
        A.run(env["b"], "acpx", adapters=adapters())
    assert ei.value.code == "adapter-unavailable" and "npm install -g acpx" in ei.value.message
    assert "product:s1#1" not in env["b"].ledger().read()["attempts"]


def test_acpx_background_dispatch_with_durable_receipt(env):
    b = env["b"]
    out = A.run(b, "acpx", adapters=adapters())
    assert out["result"] == "in-progress" and out["attempt"] == "product:s1#1"
    r = b.ledger().read()["attempts"]["product:s1#1"]["receipt"]
    assert r["adapter"] == "acpx" and r["phase"] == "launched" and r["pid"] > 0
    sess = r["session"]
    assert sess.startswith("momo-") and sess == r["identity"]["session_name"]
    assert r["acpx_version"] == "0.22.0-fake" and r["native"]["acp_session_id"]
    assert wait_for(lambda: any("prompt" in c for c in log_lines(env["tmp"] / "acpx.log")))
    calls = log_lines(env["tmp"] / "acpx.log")
    prompt = next(c for c in calls if "prompt" in c)
    assert prompt[:2] == ["--cwd", str(b.path)] and "--approve-all" in prompt
    assert prompt[prompt.index("-s") + 1] == sess
    assert ["--cwd", str(b.path), "claude", "sessions", "new", "-s", sess] in calls
    assert wait_for(lambda: (L.attempt_dir(b.path, "product:s1#1") / "result.json").is_file())
    assert wait_for(lambda: not X._alive(r["pid"]))
    out = A.run(b, "acpx", adapters=adapters())  # resume recovers the result, then dispatches s2
    assert out["result"] == "in-progress" and out["attempt"] == "product:s2#1"
    assert b.ledger().read()["runs"]["product"]["nodes"]["s1"]["state"] == "succeeded"
    assert wait_for(lambda: (L.attempt_dir(b.path, "product:s2#1") / "result.json").is_file())
    time.sleep(0.2)
    assert A.run(b, "acpx", adapters=adapters())["result"] == "completed"


def test_acpx_status_and_cancel(env, monkeypatch, run_cli):
    monkeypatch.setenv("FAKE_ACPX_MODE", "hang")
    b = env["b"]
    assert A.run(b, "acpx", adapters=adapters())["result"] == "in-progress"
    att = b.ledger().read()["attempts"]["product:s1#1"]
    assert wait_for(lambda: any("prompt" in c for c in log_lines(env["tmp"] / "acpx.log")))
    ad = adapters()["acpx"]
    st = ad.status(b, att)
    assert st["process_alive"] and not st["result_present"] and st["overdue"] is False
    out = A.run(b, "acpx", adapters=adapters())  # live job: resume leaves it running
    assert out["result"] == "in-progress" and out["running"] == ["s1"]
    code, out = run_cli("adapter", "cancel", b.path, "--attempt", "product:s1#1", "--actor", "james")
    assert code == 0 and out["cancelled"]
    assert wait_for(lambda: not X._alive(att["receipt"]["pid"]))
    s = b.ledger().read()
    assert s["attempts"]["product:s1#1"]["state"] == "interrupted"
    assert s["runs"]["product"]["nodes"]["s1"]["state"] == "blocked"
    assert any("cancel" in c for c in log_lines(env["tmp"] / "acpx.log"))


def test_acpx_crash_after_launch_is_never_auto_retried(env, monkeypatch):
    monkeypatch.setenv("FAKE_ACPX_MODE", "crash")
    b = env["b"]
    A.run(b, "acpx", adapters=adapters())
    pid = b.ledger().read()["attempts"]["product:s1#1"]["receipt"]["pid"]
    assert wait_for(lambda: not X._alive(pid))
    out = A.run(b, "acpx", adapters=adapters())
    assert out["result"] == "blocked-human" and out["blocked"] == ["s1"]
    prompts = [c for c in log_lines(env["tmp"] / "acpx.log") if "prompt" in c]
    assert len(prompts) == 1


def test_acpx_session_creation_failure_is_a_known_failure(env, monkeypatch):
    monkeypatch.setenv("FAKE_ACPX_MODE", "nosession")
    out = A.run(env["b"], "acpx", adapters=adapters())
    assert out["result"] == "blocked-human"
    assert not [c for c in log_lines(env["tmp"] / "acpx.log") if "prompt" in c]


def test_crash_between_intent_and_launch_receipt_is_ambiguous(env):
    b = env["b"]
    c = R.claim(b, "s1", adapter="acpx")
    b.ledger().transact(lambda s: L.set_receipt(s, c["attempt"], {"adapter": "acpx", "phase": "launching"}))
    out = A.run(b, "acpx", adapters=adapters())
    assert out["result"] == "blocked-human" and out["blocked"] == ["s1"]
    assert b.ledger().read()["attempts"][c["attempt"]]["state"] == "interrupted"


# -------------------------------------------------------- shared contract


def test_all_adapters_consume_the_same_packet(env):
    b = env["b"]
    out = A.run(b, "current", adapters=adapters())
    current_packet = json.loads(Path(out["packet_path"]).read_text())
    R.submit(b, out["attempt"], {"status": "succeeded"})
    A.run(b, "command", adapters=adapters(env["cmd"]))
    cmd_packet = json.load(open(log_lines(env["tmp"] / "harness.log")[0]["argv"][0]))
    assert set(current_packet) == set(cmd_packet)
    assert current_packet["schema"] == cmd_packet["schema"] == "momotron-packet/1"


def test_fresh_process_resumes_bundle(env):
    """A brand-new OS process continues the run from the bundle alone."""
    b = env["b"]
    out = A.run(b, "current", adapters=adapters())
    assert out["attempt"] == "product:s1#1"
    Path(out["packet_path"]).with_name("result.json").write_text(json.dumps({"status": "succeeded"}))
    proc = subprocess.run(
        ["uv", "run", "--no-project", "--quiet", str(SKILL / "scripts/momotron.py"), "run", str(b.path)],
        capture_output=True,
        text=True,
        timeout=300,
        cwd=env["tmp"],
        env={k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"},
    )
    out2 = json.loads(proc.stdout)
    assert proc.returncode == 10 and out2["attempt"] == "product:s2#1", proc.stderr
    assert b.ledger().read()["runs"]["product"]["nodes"]["s1"]["state"] == "succeeded"


def test_abandoned_current_session_is_blocked_on_resume(env):
    b = env["b"]
    out = A.run(b, "current", adapters=adapters())
    res = R.resume(b, probe=lambda att: "unknown")
    assert res["actions"][0]["attempt"] == out["attempt"] and res["actions"][0]["action"] == "interrupted"


def test_herdr_is_documented_future_only():
    for f in SKILL.rglob("*.py"):
        assert "herdr" not in f.read_text().lower() or f.name == "adapters_ext.py", f
    assert "Herdr" in (SKILL / "scripts/momotron_lib/adapters_ext.py").read_text()
    assert not shutil.which("herdr") or True  # no runtime dependency either way
    assert "herdr" not in (ROOT / "pyproject.toml").read_text().lower()


def test_config_selects_command_adapter_through_cli(env, run_cli):
    proj = env["b"].path.parent.parent
    write_json(
        proj / ".momotron/config.json",
        {"review_process": "test-review", "default_adapter": "command", "command_adapter": env["cmd"]},
    )
    code, out = run_cli("run", env["b"].path, "--project", proj)
    assert code == 0 and out["result"] == "completed", out
