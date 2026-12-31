import os

import pytest
from momotron_lib import cli
from momotron_lib.verbs_service import service

pytestmark = pytest.mark.req("REQ-MOMO-026")


@pytest.fixture(params=["edn", "ladybug"])
def registration(setup, fake_acpx, monkeypatch, tmp_path, request):
    pl = setup(backend=request.param)
    project = pl.run.plan.project_root
    monkeypatch.setenv("MOMOTRON_SERVICE_ROOT", str(tmp_path / "registry"))
    monkeypatch.setenv("PATH", str(fake_acpx["bin"]) + os.pathsep + os.environ["PATH"])
    parser = cli.build_parser()
    args = parser.parse_args(
        [
            "service",
            "register",
            "exec",
            "--project",
            str(project),
            "--workspace",
            str(project),
            "--run",
            pl.run.run_id,
        ]
    )
    return pl, parser, args, fake_acpx


def test_registration(registration):
    pl, parser, args, fake_acpx = registration
    first = service(args)
    assert service(args) == first
    assert service(parser.parse_args(["service", "inspect", first["id"]]))["id"] == first["id"]
    assert not fake_acpx["log"].exists()
    from momotron_lib.errors import MomoError

    with pytest.raises(MomoError):
        service(parser.parse_args(["service", "inspect", "unknown"]))
    args.model = "different"
    with pytest.raises(MomoError):
        service(args)
    args.model = None
    args.run = "other"
    assert service(args) == dict(result="superseded", expected_run_id="other", actual_run_id=pl.run.run_id)
    assert service(parser.parse_args(["service", "unregister", first["id"]]))["status"] == "removed"


def test_interrupted_registration(registration, monkeypatch, tmp_path):
    from momotron_lib import verbs_service as registry
    from momotron_lib.errors import MomoError

    planner, parser, args, _ = registration
    original = registry.persist

    def interrupt(path, state):
        original(path, state)
        raise OSError("interrupted after durable write")

    with monkeypatch.context() as patch:
        patch.setattr(registry, "persist", interrupt)
        with pytest.raises(MomoError):
            service(args)
    first = service(args)
    with monkeypatch.context() as patch:
        patch.setenv("MOMOTRON_SERVICE_ROOT", str(tmp_path / "wrong"))
        with pytest.raises(MomoError):
            service(args)
    remove = parser.parse_args(["service", "unregister", first["id"]])
    with monkeypatch.context() as patch:
        patch.setattr(registry, "persist", interrupt)
        with pytest.raises(MomoError):
            service(remove)
    assert service(remove)["status"] == "removed"
    assert (planner.run.path / "supervision.json").is_file()


def test_same_run_different_projects(registration, setup, tmp_path):
    from pathlib import Path

    from momotron_lib.errors import MomoError

    planner, parser, args, _ = registration
    from momotron_lib import service_launch, service_policy

    args.model = "adapter-one"
    args.acpx_agent = "agent-one"
    args.timeout = 61
    first = service(args)
    other = setup(project=tmp_path / "second" / "exec project", plans_root="custom")
    assert other.run.run_id == planner.run.run_id
    assert other.run.store_dir != planner.run.store_dir
    args.project = args.workspace = str(other.run.plan.project_root)
    args.model = "adapter-two"
    args.acpx_agent = "agent-two"
    args.timeout = 77
    second = service(args)
    assert second["id"] != first["id"]
    a, b = [service_policy.require_state(p.run)["spec"] for p in (planner, other)]
    assert (a["model"], a["acpx_agent"], a["timeout"]) == ("adapter-one", "agent-one", 61)
    assert (b["model"], b["acpx_agent"], b["timeout"]) == ("adapter-two", "agent-two", 77)
    env_a = service_launch.environment(planner.run, a)
    env_b = service_launch.environment(other.run, b)
    assert env_a["HOME"] != env_b["HOME"]
    assert env_a["HOME"] not in env_b.values() and env_b["HOME"] not in env_a.values()
    assert all("GRANT" not in key and "TOKEN" not in key for key in env_a.keys() | env_b.keys())
    inspect = parser.parse_args(["service", "inspect", first["id"]])
    cached = service(inspect)
    policy = Path(args.project) / ".momotron/policy.json"
    policy.write_bytes(policy.read_bytes() + b"\n")
    with pytest.raises(MomoError):
        service(args)
    assert service(inspect) == cached


def test_missing_authority(registration):
    from momotron_lib.errors import MomoError

    planner, _, args, _ = registration
    service(args)
    (planner.run.path / "supervision.json").unlink()
    with pytest.raises(MomoError):
        service(args)


def test_child_evidence(registration, monkeypatch):
    from momotron_lib import graph_execute as execute
    from momotron_lib import native_controller
    from momotron_lib.errors import MomoError

    planner, parser, args, fake = registration
    run = planner.run
    doc = execute._controller_doc(run)
    receipt: dict = dict(
        mode="native",
        protocol=1,
        launch_id="native-test",
        run_id=run.run_id,
        store_uuid=run.meta["store"]["store_uuid"],
        workspace=args.workspace,
        worker_timeout=args.timeout,
        agent="claude",
        model=None,
        exe=str(fake["bin"] / "acpx"),
        ready=True,
        phase="running",
        boot=execute.boot(),
        pid=12345,
        tick="test",
    )
    monkeypatch.setattr(execute, "process_identity", lambda pid: "test")
    native_controller.record(run, doc, receipt)
    with pytest.raises(MomoError):
        service(args)
    assert not (run.path / "supervision.json").exists()
    receipt["supervision_capable"] = True
    native_controller.record(run, doc, receipt)
    entry = service(args)
    assert service(parser.parse_args(["service", "inspect", entry["id"]]))["id"] == entry["id"]
    receipt["store_uuid"] = "wrong"
    native_controller.record(run, doc, receipt)
    with pytest.raises(MomoError):
        service(args)
    receipt.update(
        store_uuid=run.meta["store"]["store_uuid"], phase="completed", outcome={"result": "completed"}
    )
    native_controller.record(run, doc, receipt)
    remove = parser.parse_args(["service", "unregister", entry["id"]])
    monkeypatch.setattr(execute, "_alive", lambda pid: True)
    with pytest.raises(MomoError):
        service(remove)
    monkeypatch.setattr(execute, "_alive", lambda pid: False)
    assert service(remove)["status"] == "removed"
    assert not fake["log"].exists()


def test_branch_and_recreated_workspace(registration, tmp_path):
    import subprocess
    from pathlib import Path

    from momotron_lib.errors import MomoError

    _, parser, args, _ = registration
    workspace = Path(args.workspace)
    subprocess.run(["git", "init", "-q", "-b", "first", str(workspace)], check=True)
    first = service(args)
    inspect = parser.parse_args(["service", "inspect", first["id"]])
    assert service(inspect)["id"] == first["id"]
    subprocess.run(["git", "-C", str(workspace), "symbolic-ref", "HEAD", "refs/heads/second"], check=True)
    with pytest.raises(MomoError):
        service(args)
    workspace.rename(tmp_path / "original")
    workspace.mkdir()
    with pytest.raises(MomoError):
        service(args)


def test_competition(registration):
    from concurrent.futures import ThreadPoolExecutor

    from momotron_lib.errors import MomoError

    _, _, args, _ = registration
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(service, args) for _ in range(2)]
        results = [future.result() for future in futures]
    assert results[0] == results[1]
    args.timeout += 1
    with pytest.raises(MomoError):
        service(args)


def test_project_credentials(registration, tmp_path):
    import json
    from pathlib import Path

    from momotron_lib.errors import MomoError

    planner, parser, args, _ = registration
    project = Path(args.project)
    credential = project / "local.auth"
    credential.write_text("disposable-secret-value")
    settings = {"acpx": {"agent": "local", "credential_files": {"LOCAL_AUTH": "local.auth"}}}
    (project / ".momotron/config.json").write_text(json.dumps(settings))
    service(args)
    state = (planner.run.path / "supervision.json").read_text()
    assert "disposable-secret-value" not in state
    assert json.loads(state)["spec"]["acpx_agent"] == "local"
    credential.rename(tmp_path / "previous.auth")
    credential.write_text("different")
    with pytest.raises(MomoError):
        service(args)


def test_copied_project(registration, tmp_path):
    import shutil
    from pathlib import Path

    from momotron_lib.errors import MomoError

    _, _, args, _ = registration
    service(args)
    project = Path(args.project)
    previous = tmp_path / "previous checkout"
    project.rename(previous)
    shutil.copytree(previous, project)
    with pytest.raises(MomoError):
        service(args)


def test_agent_mode(registration):
    from momotron_lib import graph_execute as execute
    from momotron_lib.errors import MomoError

    planner, _, args, _ = registration
    doc = execute._controller_doc(planner.run)
    doc.update(mode="agent", protocol=1)
    execute._write_controller_doc(planner.run, doc)
    with pytest.raises(MomoError):
        service(args)
    assert not (planner.run.path / "supervision.json").exists()


def test_control_boundaries(registration):
    from momotron_lib import graph_execute as execute
    from momotron_lib import observer_control, supervision
    from momotron_lib.errors import MomoError

    planner, parser, args, _ = registration
    run = planner.run
    rid = service(args)["id"]
    generation = observer_control.control(run)["generation"]

    def change(action):
        return service(parser.parse_args(["service", action, rid]))

    assert change("drain")["desired"] == "suspended"
    with pytest.raises(MomoError):
        supervision.require_claim(run)
    assert change("resume")["desired"] == "running"
    doc = execute._controller_doc(run)
    doc["dispatch_attempt"] = "current"
    execute._write_controller_doc(run, doc)
    assert change("drain")["desired"] == "draining"
    supervision.require_effect(run, "current")
    with pytest.raises(MomoError):
        supervision.require_effect(run, "next")
    assert change("suspend")["desired"] == "suspended"
    with pytest.raises(MomoError):
        supervision.require_effect(run, "current")
    assert observer_control.control(run)["generation"] == generation
    assert change("resume")["desired"] == "running"
    assert change("stop")["shutdown"]["complete"]
    assert supervision.require_state(run)["desired"] == "stopped"
    with pytest.raises(MomoError):
        change("resume")


def test_submission_barrier(registration):
    from threading import Barrier, Thread

    from momotron_lib import graph_execute as execute
    from momotron_lib import observer_control, supervision
    from momotron_lib.errors import MomoError
    from momotron_lib.verbs_service import persist

    planner, parser, args, _ = registration
    run = planner.run
    rid = service(args)["id"]
    planner.control_generation = observer_control.control(run)["generation"]
    pending = dict(attempt="assignment", control_generation=planner.control_generation)
    before = Barrier(2, timeout=15)
    after = Barrier(2, timeout=15)
    accepted = []
    rejected = []

    def change(action):
        return service(parser.parse_args(["service", action, rid]))

    def submit():
        before.wait()
        after.wait()
        try:
            with execute._submission_guard(planner, pending):
                accepted.append("assignment")
        except MomoError as exc:
            rejected.append(exc.code)

    state = supervision.require_state(run)
    old_generation = state["generation"]
    state.update(probes=["queued"], wakes=["queued"], reservation={"generation": old_generation})
    persist(run.path / "supervision.json", state)
    writer = Thread(target=submit)
    writer.start()
    before.wait()
    change("suspend")
    after.wait()
    writer.join(15)
    assert not writer.is_alive()
    assert rejected == ["service-parked"] and not accepted
    state = supervision.require_state(run)
    assert not state["probes"] and not state["wakes"] and not state["reservation"]
    change("resume")
    assert not supervision.eligible(supervision.require_state(run), old_generation)
    with execute._submission_guard(planner, pending):
        accepted.append("assignment")
    assert accepted == ["assignment"]
    doc = execute._controller_doc(run)
    doc["dispatch_attempt"] = "assignment"
    execute._write_controller_doc(run, doc)
    change("drain")
    assert change("inspect")["unfinished_attempt"] == "assignment"
    with execute._submission_guard(planner, pending):
        ack = run.path / "attempts" / "assignment" / "ack.json"
        ack.parent.mkdir(exist_ok=True, parents=True)
        ack.write_text("{}")
    with pytest.raises(MomoError):
        supervision.require_claim(run)
    assert supervision.require_state(run)["desired"] == "suspended"
    with pytest.raises(MomoError):
        with execute._submission_guard(planner, pending):
            pytest.fail("duplicate submission")


def test_adopt_paused_worker(registration, tmp_path, workspace):
    import json
    import time

    from momotron_lib import supervision
    from test_graph_execute import _x
    from test_native_controller import until

    planner, parser, args, fake = registration
    run = planner.run
    args.workspace = str(workspace)
    gate = tmp_path / "pause-first-worker"
    gate.touch()
    barrier = tmp_path / "worker-start"
    code, launched = _x(
        tmp_path,
        planner,
        fake,
        "execute",
        "--controller",
        "native",
        "--workspace",
        args.workspace,
        env={"FAKE_WORKER_PAUSE": str(gate), "FAKE_BACKGROUND_DISPATCH": str(barrier)},
    )
    assert code == 0, launched
    receipt = launched["receipt"]
    rid = None
    child = run.path / "controller" / receipt["launch_id"] / "receipt.json"
    args.acpx_agent = receipt["agent"]
    args.model = receipt["model"]
    args.timeout = receipt["worker_timeout"]
    try:
        doc = until(run.path / "controller.json", lambda d: d.get("dispatch_attempt"))
        attempt = doc["dispatch_attempt"]
        directory = run.path / "attempts" / attempt
        until(barrier.with_suffix(".ready"), lambda pid: bool(pid))
        issued = set((run.path / "attempts").glob("*/packet.json"))
        rid = service(args)["id"]

        def change(action):
            return service(parser.parse_args(["service", action, rid]))

        change("suspend")
        gate.unlink()
        deadline = time.monotonic() + 25
        while not (directory / "result.json").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert (directory / "result.json").exists(), list(directory.iterdir())
        assert not (directory / "ack.json").exists()
        assert not (directory / "pending.json").exists()
        assert json.loads(child.read_text())["phase"] == "running"
        from momotron_lib import graph_execute as execute

        def assignments():
            # A disposable reader releases Ladybug's store handle before the writer resumes.
            import subprocess
            import sys

            reader = """
import json, sys
from pathlib import Path
sys.path[:0] = json.loads(sys.argv[1])
from momotron_lib import config, graph_layout as layout, graph_planning, graph_execute
cfg = config.resolve(Path(sys.argv[2]))
run = layout.locate(cfg, 'exec').run(sys.argv[3])
pim = layout.binding(cfg.values)
with layout.open_run_store(pim, run) as store:
    planner = graph_planning.Planner(run, pim, store)
    rows = graph_execute.Controller(planner, Path(sys.argv[4]), None).attempts()
    print(json.dumps([dict(attempt=r['attempt'], status=r['status']) for r in rows]))
"""
            return json.loads(
                subprocess.check_output(
                    [
                        sys.executable,
                        "-c",
                        reader,
                        json.dumps(sys.path),
                        str(args.project),
                        run.run_id,
                        args.workspace,
                    ],
                    timeout=25,
                )
            )

        def accepted(rows):
            return [row for row in rows if row["attempt"] == attempt and row["status"] == "succeeded"]

        before = assignments()
        assert not accepted(before)
        with execute._controller_lock(run):
            change("resume")
            assert change("drain")["desired"] == "draining"
        until(run.path / "supervision.json", lambda d: d["desired"] == "suspended")
        assert (directory / "ack.json").is_file()
        assert supervision.require_state(run)["drain_attempt"] == attempt
        assert set((run.path / "attempts").glob("*/packet.json")) == issued
        settled = assignments()
        assert len(accepted(settled)) == 1
        assert {row["attempt"] for row in settled} == {row["attempt"] for row in before}
        first_ack = (directory / "ack.json").stat().st_mtime_ns
        change("resume")
        outcome = until(child, lambda d: "outcome" in d)["outcome"]
        assert outcome["result"] == "completed", outcome
        assert (directory / "ack.json").stat().st_mtime_ns == first_ack
        assert len(accepted(assignments())) == 1
    finally:
        gate.unlink(missing_ok=True)
        if "rid" in locals() and "outcome" not in json.loads(child.read_text()):
            service(parser.parse_args(["service", "stop", rid, "--hard"]))


@pytest.mark.parametrize("entrypoint", ["graph", "service"])
def test_stop_with_open_store(registration, entrypoint, monkeypatch):
    import json
    import subprocess
    import sys

    from momotron_lib import graph_layout, observer_control, supervision
    from momotron_lib.errors import MomoError

    planner, parser, args, _ = registration
    run = planner.run
    rid = service(args)["id"]
    holder = """
import json, sys
from pathlib import Path
sys.path[:0] = json.loads(sys.argv[1])
from momotron_lib import config, graph_layout as layout, graph_planning, graph_execute
cfg = config.resolve(Path(sys.argv[2]))
run = layout.locate(cfg, 'exec').run(sys.argv[3])
pim = layout.binding(cfg.values)
with layout.open_run_store(pim, run) as store:
    planner = graph_planning.Planner(run, pim, store)
    graph_execute.Controller(planner, Path(sys.argv[2]), None).attempts()
    print('held', flush=True)
    sys.stdin.readline()
"""
    with subprocess.Popen(
        [sys.executable, "-c", holder, json.dumps(sys.path), str(args.project), run.run_id],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        try:
            assert process.stdout is not None
            assert process.stdout.readline().strip() == "held"
            with monkeypatch.context() as patch:

                def unavailable(*args, **kwargs):
                    pytest.fail("stop reopened the store")

                patch.setattr(graph_layout, "open_run_store", unavailable)
                if entrypoint == "service":
                    result = service(parser.parse_args(["service", "stop", rid]))
                else:
                    result = observer_control.stop(run)
                assert result["shutdown"]["complete"]
                assert observer_control.control(run)["stop"]
                assert supervision.require_state(run)["desired"] == "stopped"
                assert process.poll() is None
        finally:
            assert process.stdin is not None
            process.stdin.close()
            process.wait(timeout=15)
    with pytest.raises(MomoError):
        service(parser.parse_args(["service", "resume", rid]))
    assert observer_control.stop(run)["shutdown"]["complete"]


def test_stop_rearm_order(registration, monkeypatch):
    from pathlib import Path

    from momotron_lib import observer_control, observer_shutdown, supervision
    from momotron_lib.errors import MomoError

    planner, parser, args, _ = registration
    run = planner.run
    rid = service(args)["id"]
    resume = parser.parse_args(["service", "resume", rid])
    remove = parser.parse_args(["service", "unregister", rid])
    with monkeypatch.context() as patch:
        patch.setattr(observer_shutdown, "inspect", lambda *_: dict(gone=[], live=["child"], unknown=[]))
        with pytest.raises(MomoError):
            service(remove)
        patch.setattr(observer_shutdown, "inspect", lambda *_: dict(gone=[], live=[], unknown=["child"]))
        with pytest.raises(MomoError):
            service(remove)
    observer_control.stop(run)
    generation = observer_control.control(run)["generation"]
    with pytest.raises(MomoError):
        service(resume)
    with pytest.raises(MomoError):
        observer_control.resume(run, {}, generation - 1, Path(args.workspace))
    observer_control.resume(run, {}, generation, Path(args.workspace))
    assert supervision.require_state(run)["desired"] == "stopped"
    with pytest.raises(MomoError):
        supervision.require_claim(run)
    assert service(resume)["desired"] == "running"
    supervision.require_claim(run)


def test_cached_service(registration, monkeypatch):
    import time

    from momotron_lib import graph_layout

    _, parser, args, _ = registration
    entry = service(args)
    inspect = parser.parse_args(["service", "inspect", entry["id"]])
    assert service(inspect)["observed"] == "unknown"
    report = service(parser.parse_args(["service", "serve", "--once"]))
    assert report["joined"] and not report["unknown"]
    monkeypatch.setattr(graph_layout, "locate", lambda *_: pytest.fail("inspect touched project"))
    start = time.monotonic()
    sample = service(inspect)
    elapsed = time.monotonic() - start
    assert elapsed < 1, elapsed
    assert sample["observed"] == "validated", sample


def test_independent_samples(tmp_path):
    import json
    import sqlite3
    import time

    from momotron_lib import service_scheduler as scheduler

    db = sqlite3.connect(tmp_path / "isolated.sqlite", isolation_level=None)
    db.execute("CREATE TABLE registry(id TEXT PRIMARY KEY, spec TEXT, status TEXT)")
    scheduler.initialize(db)
    for rid in ("A", "B"):
        spec = dict(project=rid, probe=0.6, poll=30, plan="exec", run="same", restart_limit=3)
        db.execute("INSERT INTO registry VALUES (?, ?, 'active')", (rid, json.dumps(spec)))
        scheduler.reset(db, rid, dict(desired="running", generation=1), spec)

    def probe(rid, spec, previous, deadline):
        if rid == "A":
            import signal

            signal.pause()
        return dict(observed="active", fresh=True, reason="productive")

    started = time.monotonic()
    report = scheduler.serve(db, once=True, probe=probe)
    assert not report["unknown"]
    assert time.monotonic() - started < 1.6
    a = scheduler.inspect_cached(db, "A")
    b = scheduler.inspect_cached(db, "B")
    assert a["observed"] == "unknown" and b["observed"] == "active"
    assert b["sampled"] < a["sampled"]
    scheduler.reset(db, "B", dict(desired="suspended", generation=2), spec)
    scheduler.publish(db, "B", 1, b)
    assert scheduler.inspect_cached(db, "B")["desired"] == "suspended"
    db.close()


def test_heartbeat_and_quiet_verification(monkeypatch):
    import time

    from momotron_lib import service_scheduler as scheduler

    now = time.monotonic()
    native = dict(boot=scheduler.W.boot(), pid=os.getpid(), tick=scheduler.W.process_identity(os.getpid()))
    sample = dict(last_progress=now, heartbeat=None)
    status = dict(facts={})
    assert scheduler.classify_sample(sample, status, native, now) == "active"
    sample["last_progress"] = now - 400
    status["facts"]["verification"] = dict(identity="live", outcome="running", deadline=now + 60)
    assert scheduler.classify_sample(sample, status, native, now) == "quiet-verification"
    status["facts"]["verification"]["deadline"] = now - 1
    assert scheduler.classify_sample(sample, status, native, now) == "suspected-stall"
    monkeypatch.setattr(scheduler.W, "process_state", lambda *_: "dead")
    status["activity"] = dict(worker="live")
    assert scheduler.classify_sample(sample, status, native, now) == "surviving-dispatch"
    assert scheduler.inert(sample, now + 1) is None


def test_event_before_poll(registration, tmp_path):
    import sqlite3
    import time
    from pathlib import Path

    from momotron_lib import service_scheduler as scheduler

    planner, _, args, _ = registration
    args.poll = 120
    rid = service(args)["id"]
    root = Path(os.environ["MOMOTRON_SERVICE_ROOT"])
    db = sqlite3.connect(root / "registry.sqlite", isolation_level=None)
    started = time.monotonic()
    first = None
    event = None

    def stop():
        nonlocal first, event
        body = scheduler.inspect_cached(db, rid)
        if body.get("fresh") and first is None:
            first = body["sampled"]
            event = time.monotonic()
            (planner.run.path / "answers").mkdir(exist_ok=True)
            (planner.run.path / "answers" / "hint").touch()
        if first and body.get("sampled", 0) > first:
            return True
        return time.monotonic() - started > 15

    try:
        report = scheduler.serve(db, stopping=stop)
        observed = scheduler.inspect_cached(db, rid)
        assert event and observed["sampled"] > first
        latency = observed["sampled"] - event
        assert latency <= 2, latency
        assert not report["unknown"]
        print("event seconds", latency)
    finally:
        db.close()


def test_shutdown_probe_group(tmp_path):
    import json
    import sqlite3
    import subprocess
    import sys
    import time

    from momotron_lib import service_scheduler as scheduler

    db = sqlite3.connect(tmp_path / "shutdown.sqlite", isolation_level=None)
    db.execute("CREATE TABLE registry(id TEXT PRIMARY KEY, spec TEXT, status TEXT)")
    scheduler.initialize(db)
    for rid in ("blocked", "detached"):
        spec = dict(project=rid, probe=5, poll=30, plan="exec", run="same", restart_limit=3)
        db.execute("INSERT INTO registry VALUES (?, ?, 'active')", (rid, json.dumps(spec)))
        scheduler.reset(db, rid, dict(desired="running", generation=1), spec)
    barrier = tmp_path / "entered"
    with subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE, start_new_session=True
    ) as controller:
        try:

            def probe(rid, spec, previous, deadline):
                if rid == "blocked":
                    import signal

                    barrier.write_text(str(os.getpid()))
                    signal.pause()
                return dict(
                    observed="active",
                    fresh=True,
                    owner=controller.pid,
                    writer=scheduler.W.process_identity(controller.pid),
                )

            start = time.monotonic()

            def done():
                return (
                    barrier.exists() and scheduler.inspect_cached(db, "detached")["fresh"]
                ) or time.monotonic() - start > 3

            report = scheduler.serve(db, probe=probe, stopping=done)
            elapsed = time.monotonic() - start
            assert elapsed < 10 and not report["unknown"]
            assert int(barrier.read_text()) in report["joined"]
            assert report["detached"] == {"detached": controller.pid}
            assert controller.poll() is None
            print("shutdown elapsed", elapsed)
        finally:
            assert controller.stdin is not None
            controller.stdin.close()
            controller.wait(timeout=3)
            db.close()


def test_serve_preserves_watch(registration):
    from types import SimpleNamespace

    from momotron_lib import observer_watch as watch

    planner, parser, args, _ = registration
    rid = service(args)["id"]
    watch_args = SimpleNamespace(workspace=args.workspace, tick_seconds=30, probe_seconds=5)
    owner = watch._claim(planner.run, watch_args)
    assert owner["lease"]["epoch"]
    assert service(parser.parse_args(["service", "serve", "--once"]))["result"] == "ok"
    assert watch._control(planner.run)["lease"] == owner["lease"]
    assert service(parser.parse_args(["service", "inspect", rid]))["fresh"]


def test_missed_and_reordered_hints(registration, monkeypatch):
    import json
    import time

    from momotron_lib import service_scheduler as scheduler

    planner, _, args, _ = registration
    rid = service(args)["id"]
    state = json.loads((planner.run.path / "supervision.json").read_text())
    spec = state["spec"]
    mounts = planner.store.graph_mounts()
    old = scheduler.observe(rid, spec, {}, time.monotonic() + 5)
    assert old["first_launch"] and old["observed"] == "validated"
    assert planner.store.graph_mounts() == mounts
    old.update(sampled=time.monotonic(), boot=scheduler.W.boot())
    assert scheduler.observe(rid, spec, old, time.monotonic() + 5) == {"unchanged": True}
    # Reordered notifications cannot force an earlier snapshot back into the cache.
    old["sampled"] -= spec["poll"] + 1
    seen = []

    def callback(sample, deadline):
        assert time.monotonic() < deadline
        assert sample["registration"] == rid and sample["generation"] == state["generation"]
        seen.append(sample["observed"])

    old["binding"] = {"run": spec["run"]}
    scheduler.evaluate(scheduler.observe, callback, rid, spec, old, time.monotonic() + 5)
    assert seen == ["validated"]
    assert planner.store.graph_mounts() == mounts
    old["sampled"] = time.monotonic()
    monkeypatch.setattr(type(planner.run.plan), "latest_run_id", lambda self: "newer")
    changed = scheduler.observe(rid, spec, old, time.monotonic() + 5)
    assert changed["observed"] == "superseded"
    assert (changed["expected_run_id"], changed["actual_run_id"]) == (spec["run"], "newer")


def test_interrupted_startup_requires_receipt(registration):
    import time

    from momotron_lib import service_policy, service_scheduler, supervision, verbs_service
    from momotron_lib.native_controller import START_TIMEOUT

    planner, _, args, _ = registration
    rid = service(args)["id"]
    run = planner.run
    state = supervision.require_state(run)
    state["reservation"] = dict(
        phase="starting",
        launch_id="native-absent",
        boot=service_policy.W.boot(),
        started=time.monotonic() - START_TIMEOUT - 1,
    )
    verbs_service.persist(run.path / "supervision.json", state)
    sample = service_scheduler.observe(rid, state["spec"], {}, time.monotonic() + 5)
    assert sample["observed"] == "hold" and sample["reason"] == "startup-unconfirmed"
    assert sample["next_action"] == "operator-review"
    assert not service_policy.reconcile(run, rid)
    assert supervision.require_state(run) == state


def test_project_lock_isolation(registration, tmp_path):
    import json
    import sqlite3
    import time

    from momotron_lib import graph_execute as execute
    from momotron_lib import service_scheduler as scheduler

    planner, parser, args, _ = registration
    rid = service(args)["id"]
    root = tmp_path / "registry"
    db = sqlite3.connect(root / "registry.sqlite", isolation_level=None)
    ready = tmp_path / "blocked"
    free = tmp_path / "unrelated"
    free.mkdir()
    for name in ("locked", "queued"):
        spec = dict(project=str(free), probe=1, poll=120, plan="exec", run=name, restart_limit=3)
        db.execute(
            "INSERT INTO registry VALUES (?, ?, ?, 'active')", (str(free / name), name, json.dumps(spec))
        )
        scheduler.reset(db, name, dict(desired="running", generation=1), spec)

    def probe(key, spec, previous, deadline):
        if key == "locked":
            ready.touch()
            with execute._exclusive_lock(free):
                raise AssertionError("escaped held lock")
        return scheduler.observe(key, spec, previous, deadline)

    def finished():
        if ready.exists():
            start = time.monotonic()
            service(parser.parse_args(["service", "inspect", rid]))
            assert time.monotonic() - start < 1
        return False

    try:
        with execute._exclusive_lock(free):
            start = time.monotonic()
            report = scheduler.serve(db, once=True, capacity=2, probe=probe, stopping=finished)
        blocked = scheduler.inspect_cached(db, "locked")
        healthy = scheduler.inspect_cached(db, rid)
        assert ready.exists() and not report["unknown"]
        assert blocked["reason"] == "deadline" and healthy["fresh"]
        assert healthy["sampled"] - start < 60
        assert scheduler.inspect_cached(db, "queued")["sampled"] >= blocked["sampled"]
        print("unrelated progress, lock timeout", healthy["sampled"] - start, blocked["sampled"] - start)
    finally:
        db.close()


def test_service_launch_fence(registration, monkeypatch):
    import time

    from momotron_lib import graph_execute as execute
    from momotron_lib import observer_control, service_scheduler
    from momotron_lib import service_launch as launch
    from momotron_lib import service_policy as policy
    from momotron_lib.errors import MomoError

    planner, _, args, fake = registration
    run = planner.run
    rid = service(args)["id"]
    spec = policy.require_state(run)["spec"]
    deadline = time.monotonic() + 20
    sample = service_scheduler.observe(rid, spec, {}, deadline)
    sample.update(
        registration=rid,
        boot=policy.W.boot(),
        binding=dict(project=args.project, plan=args.plan, run=args.run),
    )
    reserved = policy.observation_action(sample, deadline)
    assert reserved["action"] == "reserved", reserved
    calls = []
    policy.start_reserved(run, rid, reserved["id"], lambda *_: True, calls.append)
    (ticket,) = calls
    monkeypatch.setenv("SERVICE_SECRET", "forbidden")
    child_env = launch.environment(run, spec)
    assert "SERVICE_SECRET" not in child_env and "MOMOTRON_SERVICE_ROOT" not in child_env
    with execute.launch_guard(run), execute._controller_lock(run):
        assert launch.authority_locked(run, ticket) == spec
        with pytest.raises(MomoError):
            launch.authority_locked(run, None)
        with pytest.raises(MomoError):
            launch.authority_locked(run, dict(ticket, owner="other"))
        with pytest.raises(MomoError):
            launch.authority_locked(run, dict(ticket, id="0" * 32))
        from momotron_lib import native_controller

        sessions = execute.Sessions(
            run, agent=spec["acpx_agent"], model=spec["model"], cwd=args.workspace, exe=spec["executable"]
        )
        # The guard itself is already held. Test the direct path after releasing it.
        control = observer_control.control(run)
        receipt = dict(
            launch_id=ticket["launch_id"],
            host=launch.platform.node(),
            boot=policy.W.boot(),
            pid=os.getpid(),
            tick=policy.W.process_identity(os.getpid()),
            owner="forged",
            control_generation=control["generation"],
        )
        with pytest.raises(MomoError):
            launch.authority_locked(run, ticket, receipt=receipt)
    with pytest.raises(MomoError) as denial:
        native_controller.launch(planner, sessions, args.workspace, None, False, None)
    assert denial.value.code == "service-fenced"
    observer_control.stop(run)
    with execute.launch_guard(run), execute._controller_lock(run):
        with pytest.raises(MomoError):
            launch.authority_locked(run, ticket)
    assert not fake["log"].exists()


def test_service_fake_launch(registration, monkeypatch, tmp_path, workspace):
    import json
    import time

    from momotron_lib import service_launch, service_policy, service_scheduler
    from test_native_controller import until

    planner, parser, args, fake = registration
    args.workspace = str(workspace)
    run = planner.run
    adapter = fake["bin"] / "acpx"
    script = adapter.read_text().splitlines(keepends=True)
    script.insert(
        1,
        f"import os\nassert 'PROVIDER_SECRET' not in os.environ\nos.environ['FAKE_ACPX_LOG'] = {str(fake['log'])!r}\n",
    )
    adapter.write_text("".join(script))
    monkeypatch.setenv("PROVIDER_SECRET", "must-stay-in-parent")
    rid = service(args)["id"]
    spec = service_policy.require_state(run)["spec"]
    assert spec["executable"] == str(adapter.resolve())
    deadline = time.monotonic() + 25
    sample = service_scheduler.observe(rid, spec, {}, deadline)
    sample.update(
        registration=rid,
        binding=dict(project=args.project, plan=args.plan, run=args.run),
        boot=service_policy.W.boot(),
    )
    try:
        probe, pipe = service_scheduler.start(
            service_scheduler.evaluate,
            (
                service_scheduler.observe,
                service_launch.perform,
                rid,
                spec,
                {"binding": sample["binding"]},
                deadline,
            ),
        )
        try:
            assert pipe.poll(max(0, deadline - time.monotonic()))
            observation = pipe.recv()
            assert observation.get("fresh"), observation
        finally:
            assert service_scheduler.reap(probe, pipe)
        state = service_policy.require_state(run)
        launch_id = state["launch_id"] or state["reservation"]["launch_id"]
        path = run.path / "controller" / launch_id / "receipt.json"
        receipt = until(path, lambda r: r.get("ready") or r.get("phase") == "failed")
        assert receipt["ready"], receipt
        assert receipt["launch_id"] == state["launch_id"] and not state["reservation"]
        assert receipt["service_ticket"]["scope"][0] == rid
        done = until(path, lambda row: "outcome" in row)
        failure = done["outcome"]
        if failure.get("attempt"):
            directory = run.path / "attempts" / failure["attempt"]
            meta = json.loads((directory / "worker-deadline.json").read_text())
            failure["process_proof"] = [
                bool(meta.get(name)) for name in ("dispatcher_tick", "waiter_tick", "adapter_tick")
            ]
        assert done["outcome"]["result"] == "completed", str(failure.get("process_proof")) + str(
            failure.get("reason")
        )
        assert fake["log"].exists()
    finally:
        service(parser.parse_args(["service", "stop", rid, "--hard"]))


def test_racing_service_launch(registration, workspace, monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    from momotron_lib import native_controller, service_launch, service_policy, service_scheduler

    planner, parser, args, fake = registration
    args.workspace = str(workspace)
    run = planner.run
    rid = service(args)["id"]
    state = service_policy.require_state(run)
    deadline = time.monotonic() + 30
    sample = service_scheduler.observe(rid, state["spec"], {}, deadline)
    sample.update(
        registration=rid,
        binding=dict(project=args.project, plan=args.plan, run=args.run),
        boot=service_policy.W.boot(),
    )
    barrier = threading.Barrier(2, timeout=10)
    announced = []
    original = native_controller.launch

    def track(*pos, **kw):
        announced.append(kw["service_ticket"]["launch_id"])
        return original(*pos, **kw)

    def compete():
        barrier.wait()
        service_launch.perform(sample.copy(), deadline)

    monkeypatch.setattr(native_controller, "launch", track)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(compete) for _ in range(2)]
            for job in jobs:
                job.result(timeout=35)
        assert len(announced) == 1
        assert service_policy.require_state(run)["launch_id"] == announced[0]
        assert len(list((run.path / "controller").glob("native-*/receipt.json"))) == 1
    finally:
        service(parser.parse_args(["service", "stop", rid, "--hard"]))


def test_stop_after_spawn_before_claim(registration, workspace, monkeypatch, tmp_path):
    import sys
    import time
    from concurrent.futures import ThreadPoolExecutor

    from momotron_lib import native_controller, service_launch, service_policy, service_scheduler
    from momotron_lib.errors import MomoError

    planner, parser, args, fake = registration
    run = planner.run
    args.workspace = str(workspace)
    rid = service(args)["id"]
    spec = service_policy.require_state(run)["spec"]
    deadline = time.monotonic() + 25
    sample = service_scheduler.observe(rid, spec, {}, deadline)
    sample.update(
        registration=rid,
        binding=dict(project=args.project, plan=args.plan, run=args.run),
        boot=service_policy.W.boot(),
    )
    previous = {p: p.read_bytes() for p in (run.path / "attempts").glob("*/packet.json")}
    gate = tmp_path / "unclaimed"
    original = native_controller.child_argv

    def barrier(*parts):
        child = original(*parts)
        code = 'import os, sys, signal; open(sys.argv[1], "w").close(); signal.pause()'
        return [sys.executable, "-c", code, str(gate), *child]

    monkeypatch.setattr(native_controller, "child_argv", barrier)
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(service_launch.perform, sample, deadline)
        try:
            while not gate.exists() and not job.done() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert gate.exists()
        finally:
            report = service(parser.parse_args(["service", "stop", rid, "--hard"]))
        assert report["shutdown"]["complete"]
        with pytest.raises(MomoError):
            job.result(timeout=10)
    assert not fake["log"].exists()
    assert service_policy.require_state(run)["desired"] == "stopped"
    assert {p: p.read_bytes() for p in (run.path / "attempts").glob("*/packet.json")} == previous
