"""Exercise agent turn ownership through independent CLI processes."""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from test_graph_execute import _agent, _db, _env, _wait_dead

pytestmark = [pytest.mark.req("REQ-MOMO-008"), pytest.mark.req("REQ-MOMO-016")]


def wait_for(predicate):
    for _ in range(600):
        if predicate():
            return
        time.sleep(0.05)
    pytest.fail("controller did not reach barrier")


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_turn(setup, workspace, tmp_path, fake_acpx, backend):
    pl = setup(backend=backend)
    before = tmp_path / "before"
    pause = tmp_path / "pause"
    before.touch()
    pause.touch()
    options = ("--workspace", workspace)
    env = {"FAKE_CONTROLLER_BEFORE": str(before), "FAKE_CONTROLLER_PAUSE": str(pause)}
    code, out = _agent(tmp_path, pl, fake_acpx, "execute", *options, env=env)
    assert code == 0, out
    receipt = out["receipt"]
    packet = json.loads(Path(receipt["packet"]).read_bytes())
    heartbeat = Path(receipt["heartbeat_file"])
    grant = Path(
        Path(receipt["packet"])
        .with_name("prompt.md")
        .read_text()
        .split("redirect stdin from: ")[1]
        .splitlines()[0]
    )
    wait_for(grant.exists)
    proof = grant.read_bytes()
    history = heartbeat.parent / "sessions/write-denials.jsonl"
    cli_env = _env(tmp_path, Path(pl.pim.__file__).resolve().parents[1])
    cli_env["PATH"] = str(fake_acpx["bin"]) + os.pathsep + cli_env["PATH"]

    def refuse(argv, data):
        original = heartbeat.read_bytes()
        result = subprocess.run(
            [*argv, "--controller-fd", "0"], input=data, env=cli_env, capture_output=True, timeout=30
        )
        assert result.returncode == 2, result.stdout
        assert json.loads(result.stdout)["error"]["code"] == "controller-unauthorized"
        assert original == heartbeat.read_bytes()

    try:
        original = heartbeat.read_bytes()
        attempts = set((pl.run.path / "attempts").rglob("*"))
        graph = _agent(tmp_path, pl, fake_acpx, "observe")[1]["graph"]
        for metadata in ({}, {"MOMOTRON_PROMPT_ROLE": "controller", "MOMOTRON_PROMPT_PARENT": "execute"}):
            code, denied = _agent(tmp_path, pl, fake_acpx, "controller-step", *options, env=metadata)
            assert code == 2 and denied["error"]["code"] == "controller-unauthorized", denied
        refuse(packet["verbs"]["step"], bytes(32))
        first = json.loads(history.read_bytes().splitlines()[0])
        assert first["actor"] == "unknown" and first["attempt"] is None
        assert first["launch"] == receipt["prompt_id"] and first["run"] == pl.run.run_id
        assert first["operation"] == "controller-step" and first["disposition"] == "denied"
        step = packet["verbs"]["step"].copy()
        step[step.index("--workspace") + 1] = str(tmp_path)
        refuse(step, proof)
        assert heartbeat.read_bytes() == original
        assert _agent(tmp_path, pl, fake_acpx, "observe")[1]["graph"] == graph
        assert set((pl.run.path / "attempts").rglob("*")) == attempts
        before.unlink()
        wait_for(lambda: json.loads(heartbeat.read_bytes()).get("phase") == "decided")
        refuse([arg.replace("{attempt}", "0" * 64) for arg in packet["verbs"]["dispatch"]], proof)
        refuse([arg.replace("{owner}", "wrong") for arg in packet["verbs"]["close"]], proof)
        refuse(packet["verbs"]["step"], proof)
        latest = json.loads(history.read_bytes().splitlines()[-1])
        assert (
            latest["actor"] == "controller"
            and latest["attempt"] == json.loads(heartbeat.read_bytes())["current"]["attempt"]
        )
        assert latest["reason"] == "controller-unauthorized"
        for item in [
            history,
            heartbeat,
            Path(receipt["packet"]),
            Path(receipt["packet"]).with_name("prompt.md"),
            Path(receipt["log"]),
        ]:
            assert proof not in item.read_bytes()
    finally:
        before.unlink(missing_ok=True)
        pause.unlink(missing_ok=True)
        _wait_dead(receipt["pid"])
    wait_for(lambda: not grant.exists())
    verbs = _db(fake_acpx)["controller"]
    assert verbs[1]["verb"] == "dispatch" and verbs[1]["exit"] == 0, verbs[:2]
    assert any(row["verb"] == "close" and row["exit"] == 0 for row in verbs)
    decisions = [row["out"]["decision"] for row in verbs if row["out"].get("result") == "work-ready"]
    completed = [row for row in verbs if row["verb"] in ("dispatch", "close")]
    for decision, row in zip(decisions, completed, strict=True):
        assert row["verb"] == decision["action"] and row["exit"] == 0
        target = "attempt" if row["verb"] == "dispatch" else "owner"
        assert row["out"][target] == decision[target]
    before.touch()
    code, second = _agent(tmp_path, pl, fake_acpx, "execute", *options, env=env)
    assert code == 0, second
    try:
        assert second["receipt"]["sessions"]["controller"] == receipt["sessions"]["controller"]
        second_packet = json.loads(Path(second["receipt"]["packet"]).read_bytes())
        refuse(second_packet["verbs"]["step"], proof)
    finally:
        before.unlink()
        _wait_dead(second["receipt"]["pid"])


@pytest.mark.parametrize("mode", ["native", "agent"])
def test_live_writer_excludes_other_verbs(setup, workspace, tmp_path, fake_acpx, mode):
    from test_graph_execute import _x

    pl = setup(backend="edn")
    gate = tmp_path / "hold"
    gate.touch()
    options = ("--workspace", workspace)

    def call(*args, **kwargs):
        return _x(tmp_path, pl, fake_acpx, *args, **kwargs)

    code, launched = call("execute", "--controller", mode, *options, env={"FAKE_WORKER_PAUSE": str(gate)})
    assert code == 0, launched
    try:
        root = pl.run.path / "attempts"
        wait_for(lambda: any(root.glob("*/worker-deadline.json")))
        directory = next(root.glob("*/worker-deadline.json")).parent
        reply = tmp_path / "reply.json"
        reply.write_text(json.dumps({"status": "failed", "summary": "unrelated"}))
        state = call("observe")[1]["graph"]
        for argv in [
            ("controller-step", *options),
            ("execute", "--controller", "native", *options),
            ("worker-reply", "--attempt", directory.name, "--result", reply),
            ("mount",),
            ("sessions", *options),
            ("policy-resolve",),
            ("publish",),
            ("plan-next",),
        ]:
            code, out = call(*argv)
            assert code and out.get("error"), (argv, out)
        code, denied = call(
            "controller-step",
            *options,
            env={
                "MOMOTRON_PROMPT_ROLE": "worker",
                "MOMOTRON_PROMPT_PARENT": "dispatch:" + "a" * 64,
                "MOMOTRON_FAKE_TOKEN": "PRIVATE-PROBE",
            },
        )
        assert code and denied.get("error")
        evidence = pl.run.path / "sessions/write-denials.jsonl"
        event = json.loads(evidence.read_bytes().splitlines()[-1])
        assert event["actor"] == "unknown" and event["claimed"] == "worker"
        assert event["attempt"] == directory.name and event["launch"]
        assert b"PRIVATE-PROBE" not in evidence.read_bytes() and b"/" not in evidence.read_bytes()
        assert call("observe")[1]["graph"] == state
        assert not (directory / "pending.json").exists()
        assert not (directory / "ack.json").exists()
    finally:
        gate.unlink()
        _wait_dead(launched["receipt"]["pid"])
    assert (directory / "ack.json").exists()


@pytest.mark.parametrize("damage", ["redirect", "pending", "alias", "failure"])
def test_claim_cannot_be_replaced(setup, workspace, tmp_path, fake_acpx, damage):
    pl = setup(backend="edn")
    pause = tmp_path / "decided"
    pause.touch()
    opts = ("--workspace", workspace)
    code, out = _agent(tmp_path, pl, fake_acpx, "execute", *opts, env={"FAKE_CONTROLLER_PAUSE": str(pause)})
    assert code == 0, out
    receipt = out["receipt"]
    heartbeat = Path(receipt["heartbeat_file"])
    try:
        wait_for(lambda: json.loads(heartbeat.read_bytes()).get("phase") == "decided")
        attempt = json.loads(heartbeat.read_bytes())["current"]["attempt"]
        directory = pl.run.path / "attempts" / attempt
        path = directory / "packet.json"
        packet = json.loads(path.read_bytes())
        protected = Path(receipt["packet"])
        original = protected.read_bytes()
        if damage == "redirect":
            packet["result_path"] = str(protected)
            path.write_text(json.dumps(packet))
            assert json.loads(path.read_bytes())["result_path"] == str(protected)
        elif damage == "alias":
            (workspace / "alias").symlink_to(protected)
            (directory / "result.json").symlink_to(workspace / "alias")
            assert (directory / "result.json").resolve() == protected.resolve()
        else:
            from momotron_lib import graph_execute as X

            outcome = (
                X.T.Outcome("fail", reason="consume the retry")
                if damage == "failure"
                else X.T.Outcome("complete", {}, {})
            )
            pending = X._pending(packet, attempt, outcome, packet["actor"])
            (directory / "pending.json").write_text(json.dumps(pending))
            assert json.loads((directory / "pending.json").read_bytes()) == pending
        graph = _agent(tmp_path, pl, fake_acpx, "observe")[1]["graph"]
    finally:
        pause.unlink()
        _wait_dead(receipt["pid"])
    assert _db(fake_acpx)["controller"][1]["exit"] != 0
    material = pl.run.path / "sessions/write-denials.jsonl"
    row = json.loads(material.read_bytes().splitlines()[-1])
    assert row["actor"] == "controller" and row["operation"] == "dispatch"
    assert row["launch"] == receipt["prompt_id"] and row["attempt"] == attempt
    assert row["reason"] in ("controller-busy", "result-conflict"), row
    code, resumed = _agent(tmp_path, pl, fake_acpx, "execute", *opts, "--wait")
    assert code or resumed.get("result") == "blocked-human", resumed
    assert protected.read_bytes() == original
    assert not (directory / "ack.json").exists()
    assert not (directory / "attempt.json").exists()
    assert not [p for p in _db(fake_acpx)["prompts"] if p["role"] == "worker"]
    assert _agent(tmp_path, pl, fake_acpx, "observe")[1]["graph"] == graph


def test_expiry_before_mount(setup, workspace):
    from momotron_lib import graph_execute as X

    pl = setup(backend="edn")
    ctl = X.Controller(pl, workspace, None)
    ctl.acquire()
    with X._controller_lock(pl.run):
        doc = X._controller_doc(pl.run)
        doc["lease"]["expires"] = 0
        X._write_controller_doc(pl.run, doc)
    with pytest.raises(X.MomoError, match="no longer current"):
        ctl.prepare()
    ctl.release("late")
    assert X._controller_doc(pl.run) == doc
    assert not ctl.pol.resolutions()


def test_takeover_during_automatic_effect(setup, workspace, monkeypatch):
    from momotron_lib import graph_execute as X
    from test_graph_execute import Worker

    pl = setup(backend="edn")
    ctl = X.Controller(pl, workspace, Worker())
    original = X.T.Dispatcher.execute
    replacements = []

    def paused(dispatcher, step, attempt):
        result = original(dispatcher, step, attempt)
        with X._controller_lock(pl.run):
            doc = X._controller_doc(pl.run)
            doc["token"] += 1
            doc["lease"].update(token=doc["token"], owner="replacement")
            X._write_controller_doc(pl.run, doc)
            replacements.append((attempt, doc))
        return result

    monkeypatch.setattr(X.T.Dispatcher, "execute", paused)
    with pytest.raises(X.MomoError) as refused:
        ctl.run_loop()
    assert refused.value.code == "controller-fenced"
    ((attempt, successor),) = replacements
    assert X._controller_doc(pl.run) == successor
    directory = pl.run.path / "attempts" / attempt
    assert not (directory / "pending.json").exists()
    assert not (directory / "ack.json").exists()


def test_artifact_alias_refused_before_formatter(setup, workspace, monkeypatch):
    from momotron_lib import graph_execute as X
    from test_graph_execute import Worker

    pl = setup(backend="edn")
    ctl = X.Controller(pl, workspace, None)
    decision = ctl.controller_step()["decision"]
    path = Path(decision["packet"])
    packet = json.loads(path.read_bytes())
    reply: dict = Worker()(packet)
    protected = path.read_bytes()
    (workspace / "link.txt").symlink_to(path)
    reply["outputs"]["artifacts"] = ["link.txt"]
    monkeypatch.setattr(X, "format_artifacts", lambda *_: pytest.fail("formatted run data"))
    with pytest.raises(X.MomoError) as denied:
        X.submit_worker_reply(pl, decision["attempt"], reply)
    assert denied.value.code == "result-conflict"
    assert path.read_bytes() == protected
    assert not path.with_name("pending.json").exists()
    assert not path.with_name("ack.json").exists()


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_denials_travel_with_sealed_graph(setup, workspace, tmp_path, fake_acpx, backend):
    from momotron_lib import graph_denials as audit
    from momotron_lib import graph_record as records
    from test_graph_execute import PLAN
    from test_graph_policy import policy
    from test_graph_record import _archive_cli

    pl = setup(text=PLAN.replace(' :hooks {:docs-sync "include"}', ""), pol=policy(), backend=backend)
    path = pl.run.path / audit.FILE
    gate = tmp_path / "before-first-step"
    gate.touch()
    opts = ("--workspace", workspace)
    rc, out = _agent(tmp_path, pl, fake_acpx, "execute", *opts, env={"FAKE_CONTROLLER_BEFORE": str(gate)})
    assert rc == 0, out
    try:
        status, refused = _agent(
            tmp_path,
            pl,
            fake_acpx,
            "controller-step",
            *opts,
            env={"MOMOTRON_PROMPT_ROLE": "PRIVATE-CLAIM", "MOMOTRON_PROMPT_PARENT": str(tmp_path)},
        )
        assert status and refused["error"]["code"] == "controller-unauthorized"
        event = json.loads(path.read_bytes())
        assert event["attempt"] is None and event["actor"] == event["claimed"] == "unknown"
        assert event["run"] == pl.run.run_id and event["launch"] == out["receipt"]["prompt_id"]
        assert b"PRIVATE-CLAIM" not in path.read_bytes() and str(tmp_path).encode() not in path.read_bytes()
        for _ in range(audit.LIMIT + 2):
            audit.record(pl.run, "controller-step", "controller-unauthorized")
        assert len(path.read_bytes().splitlines()) == audit.LIMIT
        assert path.stat().st_size <= audit.LIMIT * audit.MAX_LINE
    finally:
        gate.unlink()
        _wait_dead(out["receipt"]["pid"])
    evidence = path.read_bytes()
    status, view = _agent(tmp_path, pl, fake_acpx, "observe")
    assert status == 0 and view["result"] == "ok", view
    assert all(row["closed"] for row in view["graph"].values())
    assert evidence == path.read_bytes()
    status, sealed = _agent(tmp_path, pl, fake_acpx, "publish", *opts)
    assert status == 0, sealed
    assert evidence == path.read_bytes()
    saved = {
        p.relative_to(pl.run.path): p.read_bytes()
        for p in pl.run.path.rglob("*")
        if p.is_file() and "store" not in p.parts
    }
    status, refused = _agent(tmp_path, pl, fake_acpx, "controller-step", *opts)
    assert status and refused.get("error")
    assert all((pl.run.path / rel).read_bytes() == content for rel, content in saved.items())
    copy = tmp_path / "detached record"
    shutil.copytree(pl.run.path, copy, ignore=shutil.ignore_patterns("store"))
    assert (copy / audit.FILE).read_bytes() == evidence
    index = json.loads((copy / records.INDEX_REL).read_bytes())
    assert "file:" + audit.FILE in [item["dsn"] for item in index["files"]]
    for verb in ("verify", "inspect"):
        status, checked = _archive_cli(tmp_path, pl, verb, copy)
        assert status == 0 and not checked["problems"], checked
    (copy / audit.FILE).write_bytes(evidence[:-1])
    assert _archive_cli(tmp_path, pl, "verify", copy)[0]
