"""Public same-store recovery with a synchronous adapter and no writer token."""

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from momotron_lib import graph_execute as X
from test_graph_execute import ENTRY, _env, _x
from test_graph_record import _archive_cli
from test_native_controller import until

pytestmark = [
    pytest.mark.req("REQ-MOMO-005"),
    pytest.mark.req("REQ-MOMO-007"),
    pytest.mark.req("REQ-MOMO-017"),
    pytest.mark.req("REQ-MOMO-019"),
]


def execute(tmp_path, pl, fake, workspace, *budgets, **env):
    return _x(
        tmp_path,
        pl,
        fake,
        "execute",
        "--controller",
        "native",
        "--wait",
        "--workspace",
        workspace,
        *budgets,
        env=env,
    )


def resume(tmp_path, pl, fake):
    code, result = _x(tmp_path, pl, fake, "resume")
    assert code == 0, result
    assert result["store"]["store_uuid"] == pl.run.meta["store"]["store_uuid"]


def check_recovered(tmp_path, pl, fake, workspace, adir):
    pin = json.loads((adir / "worker-deadline.json").read_text())
    packet = (adir / "packet.json").read_bytes()
    resume(tmp_path, pl, fake)
    code, out = execute(tmp_path, pl, fake, workspace, "--timeout", "45")
    assert code == 0 and out["result"] == "completed", out
    assert (adir / "packet.json").read_bytes() == packet
    assert json.loads((adir / "worker-deadline.json").read_text()) == pin
    pending = json.loads((adir / "pending.json").read_bytes())
    ack = json.loads((adir / "ack.json").read_bytes())["ack"]
    assert ack["attempt"] == adir.name and ack["result_sha256"] == pending["result_sha256"]
    assert pending["claimant"] == "worker"
    for name, digest in ((pending.get("result") or {}).get("artifacts") or {}).items():
        assert X.T.sha256_file(workspace / name) == digest
    code, replay = _x(tmp_path, pl, fake, "worker-reply", "--attempt", adir.name)
    assert code == 0 and replay["replayed"], replay
    assert not (adir / "worker-writer.done").exists()
    assert sum(adir.name in line for line in fake["log"].read_text().splitlines() if "prompt" in line) == 1
    assert len(out["closed"]) == 6


@pytest.mark.parametrize("point", ["after-result", "before-submit", "after-submit"])
def test_saved_success(setup, workspace, tmp_path, fake_acpx, point):
    pl = setup()
    code, out = execute(
        tmp_path, pl, fake_acpx, workspace, "--timeout", "4", **{X.CRASH_ENV: f"{point}:do:t1"}
    )
    assert code, out
    adir = next((pl.run.path / "attempts").glob("*/worker-completion.json")).parent
    assert (adir / "pending.json").exists() == (point != "after-result")
    assert not (adir / "ack.json").exists()
    if point == "after-result":
        pin = json.loads((adir / "worker-deadline.json").read_bytes())
        assert pin["seconds"] == 4
        time.sleep(max(0, pin["deadline"] - time.monotonic() + 0.02))
    check_recovered(tmp_path, pl, fake_acpx, workspace, adir)


def test_orphan_waiter(setup, workspace, tmp_path, fake_acpx):
    pl = setup(plans_root="docs/product/v2/plans")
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
            "graph",
            "execute",
            str(pl.run.plan.path),
            "--project",
            str(pl.run.plan.project_root),
            "--run",
            pl.run.run_id,
            "--wait",
            "--workspace",
            str(workspace),
            "--controller",
            "native",
        ],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.DEVNULL,
    ) as client:
        try:
            doc = until(path, lambda d: d.get("worker_starts"))
            attempt = next(iter(doc["worker_starts"]))
            # The launch record precedes the final guarded release of the adapter.
            # Kill only once the worker has actually received this prompt.
            until(fake_acpx["db"], lambda db: any(p.get("attempt") == attempt for p in db["prompts"]))
            adir = pl.run.path / "attempts" / attempt
            receipt = doc["native"]
            assert Path(receipt["plan"]) == pl.run.plan.path
            assert Path(receipt["project"]) == pl.run.plan.project_root
            assert Path(receipt["run_dir"]) == pl.run.path
            assert Path(receipt["heartbeat_file"]) == path
            assert Path(receipt["workspace"]) == workspace
            (pl.run.plan.project_root / ".momotron/config.json").write_text(
                json.dumps({"plans_root": "docs/replacement"})
            )
            os.kill(receipt["pid"], signal.SIGKILL)
            client.wait(timeout=10)
            resume(tmp_path, pl, fake_acpx)
            _, out = execute(tmp_path, pl, fake_acpx, workspace)
            assert out.get("attempt") == attempt and "inspect" in out["message"], out
            assert not (adir / "pending.json").exists()
        finally:
            gate.unlink()
    until(adir / "worker-completion.json", lambda r: r["released"])
    until(adir / "worker-deadline.json", lambda r: r.get("released"))
    check_recovered(tmp_path, pl, fake_acpx, workspace, adir)
    code, record = _x(tmp_path, pl, fake_acpx, "publish", "--workspace", workspace, "--refuse-drift")
    assert code == 0, record
    moved = tmp_path / "renamed recovery archive"
    shutil.copytree(pl.run.path, moved, ignore=shutil.ignore_patterns("store"))
    for verb in ["verify", "inspect"]:
        code, view = _archive_cli(tmp_path, pl, verb, moved)
        assert code == 0, view


@pytest.mark.parametrize(
    "change", ["packet", "deadline", "completion", "result", "pending", "late", "artifact"]
)
def test_damaged_evidence(setup, workspace, tmp_path, fake_acpx, change):
    pl = setup()
    point = "before-submit" if change == "pending" else "after-result"
    code, out = execute(tmp_path, pl, fake_acpx, workspace, **{X.CRASH_ENV: f"{point}:do:t1"})
    assert code, out
    adir = next((pl.run.path / "attempts").glob("*/worker-completion.json")).parent
    if change == "artifact":
        (workspace / "t1.txt").write_text("different work")
    elif change == "late":
        from datetime import datetime

        end = datetime.fromisoformat(
            json.loads((adir / "worker-deadline.json").read_text())["deadline_at"]
        ).timestamp()
        os.utime(adir / "result.json", (end + 1, end + 1))
    else:
        name = {"deadline": "worker-deadline", "completion": "worker-completion"}.get(change, change)
        (adir / f"{name}.json").write_text("{}")
    before = set((pl.run.path / "attempts").iterdir())
    for verb, args in [
        ("worker-reply", ("--attempt", adir.name)),
        ("dispatch", ("--attempt", adir.name, "--workspace", workspace)),
        ("execute", ("--wait", "--controller", "native", "--workspace", workspace, "--timeout", "45")),
    ]:
        code, out = _x(tmp_path, pl, fake_acpx, verb, *args)
        assert code, out
        if verb == "execute":
            assert adir.name in str(out), out
    assert not (adir / "ack.json").exists()
    assert set((pl.run.path / "attempts").iterdir()) == before


def test_uncertain_tool_effect(setup, workspace, tmp_path, fake_acpx):
    pl = setup()
    code, out = execute(tmp_path, pl, fake_acpx, workspace, **{X.CRASH_ENV: "after-effect:verify:e1"})
    assert code, out
    marker = next(
        p
        for p in (pl.run.path / "attempts").glob("*/native-effect")
        if not p.with_name("pending.json").is_file()
    )
    code, out = execute(tmp_path, pl, fake_acpx, workspace)
    assert code and out["attempt"] == marker.parent.name and "inspect" in out["message"], out
    assert not marker.with_name("pending.json").exists()


def test_held_adapter_expires_once(setup, workspace, tmp_path, fake_acpx):
    pl = setup()
    gate = tmp_path / "hold"
    gate.touch()
    try:
        code, out = execute(tmp_path, pl, fake_acpx, workspace, "--timeout", "2", FAKE_WORKER_PAUSE=str(gate))
        assert code and out["result"] == "blocked-human", out
        adir = pl.run.path / "attempts" / out["attempt"]
        pin = json.loads((adir / "worker-deadline.json").read_bytes())
        assert pin["expiry"] == "worker-timeout"
        assert not (adir / "worker-completion.json").exists()
        resume(tmp_path, pl, fake_acpx)
        code, out = execute(tmp_path, pl, fake_acpx, workspace, "--timeout", "90")
        assert code and out["attempt"] == adir.name, out
        assert not (adir / "pending.json").is_file()
        assert json.loads((adir / "worker-deadline.json").read_text()) == pin
    finally:
        gate.unlink()


def test_forged_ack_after_store_acceptance(setup, workspace, tmp_path, fake_acpx):
    planner = setup()
    code, failure = execute(tmp_path, planner, fake_acpx, workspace, **{X.CRASH_ENV: "after-submit:do:t1"})
    assert code, failure
    directory = next((planner.run.path / "attempts").glob("*/worker-completion.json")).parent
    pending = directory / "pending.json"
    contents = pending.read_bytes()
    ack = directory / "ack.json"
    assert not ack.exists()
    forged = dict(kind=json.loads(contents)["kind"], ack=dict(attempt=directory.name, result_sha256="0" * 64))
    ack.write_text(json.dumps(forged))
    log = fake_acpx["log"].read_bytes()
    code, result = execute(tmp_path, planner, fake_acpx, workspace)
    assert code and result["result"] != "completed", result
    assert pending.read_bytes() == contents and json.loads(ack.read_bytes()) == forged
    assert fake_acpx["log"].read_bytes() == log
