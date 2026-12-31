"""Service decisions against parked native receipts and PIM interventions."""

import os
import platform
import sqlite3
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
from momotron_lib import cli, native_controller, observer_control, observer_shutdown, supervision
from momotron_lib import graph_execute as X
from momotron_lib import service_policy as decisions
from momotron_lib import service_scheduler as scheduler
from momotron_lib import verbs_service as registry
from momotron_lib.errors import MomoError
from test_graph_policy import plan_text, policy, rule

pytestmark = pytest.mark.req("REQ-MOMO-027")


def current(run) -> dict:
    state = supervision.state_for(run)
    assert state is not None
    return state


@pytest.fixture
def registered(setup, fake_acpx, tmp_path, monkeypatch, request):
    exclude = ':hooks {:adr-sync "exclude"}'
    pl = setup(
        text=plan_text(e2=exclude, e3=exclude),
        pol=policy(rule("required", "adr-sync", "must")),
        backend=getattr(request, "param", "edn"),
    )
    run = pl.run
    project = str(run.plan.project_root)
    monkeypatch.setenv("MOMOTRON_SERVICE_ROOT", str(tmp_path / "registry"))
    monkeypatch.setenv("PATH", str(fake_acpx["bin"]) + os.pathsep + os.environ["PATH"])
    parser = cli.build_parser()
    args = parser.parse_args(
        ["service", "register", "exec", "--project", project, "--workspace", project, "--run", run.run_id]
    )
    receipt = dict(
        mode="native",
        protocol=1,
        launch_id="native-park",
        run_id=run.run_id,
        store_uuid=run.meta["store"]["store_uuid"],
        workspace=project,
        worker_timeout=args.timeout,
        agent="claude",
        model=None,
        exe=str(fake_acpx["bin"] / "acpx"),
        ready=True,
        phase="running",
        supervision_capable=True,
        host=platform.node(),
        boot=X.boot(),
        pid=2**31 - 1,
        tick=123,
        control_generation=observer_control.control(run)["generation"],
        token=1,
    )

    def record(**updates):
        receipt.update(updates)
        native_controller.record(run, X._controller_doc(run), receipt)

    record()
    # Only the initial, live controller can be adopted. Its PID is gone for all later probes.
    with pytest.raises(MomoError):
        registry.service(args)
    with monkeypatch.context() as patch:
        patch.setattr(X, "process_identity", lambda pid: receipt["tick"])
        patch.setattr(observer_shutdown.W, "process_identity", lambda pid: receipt["tick"])
        entry = observer_shutdown.intent(run.path, receipt["control_generation"], "native-controller")
        observer_shutdown.spawned(run.path, entry, receipt["pid"])
        rid = registry.service(args)["id"]

    def command(action, *options):
        return registry.service(parser.parse_args(["service", action, rid, *options]))

    def observe():
        spec = current(run)["spec"]
        sample: dict = scheduler.observe(rid, spec, {}, time.monotonic() + 20)
        sample.update(registration=rid, boot=X.boot(), binding=command("inspect")["binding"])
        return sample

    yield pl, record, command, observe
    assert not fake_acpx["log"].exists()


def park(pl, record):
    pol = X.Controller(pl, pl.run.plan.project_root, None).pol
    pol.mount_revision()
    result = pol.resolve()
    assert result["result"] == "blocked-human" and len(result["interventions"]) == 2
    record(phase="blocked-human", outcome=result)
    return result["interventions"]


@pytest.mark.parametrize("registered", ["edn", "ladybug"], indirect=True)
def test_parked_policy_requires_complete_accepted_set(registered):
    pl, record, command, observe = registered
    first, second = park(pl, record)
    assert command("suspend")["desired"] == "suspended"
    assert command("resume")["desired"] == "running"
    sample = observe()
    assert sample["observed"] == "human-wait"
    assert sample["decision_id"] in {first["request_id"], second["request_id"]}
    pl.answer(first["request_id"], first["generation"], "keep-must", "operator")
    partial = observe()
    assert partial["observed"] == "human-wait" and partial["decision_id"] == second["request_id"]
    assert decisions.observation_action(partial, partial["deadline"])["action"] == "wait"
    assert not current(pl.run)["wakes"]
    pl.answer(second["request_id"], second["generation"], "keep-must", "operator")
    answered = observe()
    assert answered["observed"] == "validated"
    # A single valid answer cannot stand in for a receipt naming two requests.
    subset = dict(kind="human", request_id=first["request_id"], generation=first["generation"])
    evidence = dict(wait=subset, predecessor="native-park", verified=True, ownership="clear")
    assert decisions.reserve(pl.run, answered, evidence)["reason"] == "unmatched-request"
    reply = decisions.observation_action(answered, answered["deadline"])
    assert reply["reason"] == "continuation", reply
    assert decisions.observation_action(answered, answered["deadline"])["action"] == "wait"
    state = current(pl.run)
    assert len(state["wakes"]) == 1 and not state["wakes"][0]["consumed"] and not state["restarts"]

    def repeat(ticket):
        outcome = dict(result="blocked-human", interventions=[second, first])
        record(launch_id=ticket["launch_id"], phase="blocked-human", outcome=outcome)

    decisions.start_reserved(pl.run, state["id"], reply["id"], lambda *_: True, repeat)
    assert decisions.reconcile(pl.run, state["id"])
    replay = observe()
    assert decisions.observation_action(replay, replay["deadline"])["reason"] == "duplicate-event"
    state = current(pl.run)
    assert len(state["wakes"]) == 1 and state["wakes"][0]["consumed"] and not state["restarts"]


def test_revision_request_never_wakes(registered):
    pl, record, _, observe = registered
    first, second = park(pl, record)
    pl.answer(first["request_id"], first["generation"], "keep-must", "operator")
    pl.answer(second["request_id"], second["generation"], "revise-plan", "operator")
    sample = observe()
    assert decisions.observation_action(sample, sample["deadline"])["reason"] == "awaiting-acceptance"
    assert not current(pl.run)["wakes"] and not current(pl.run)["reservation"]


def test_dead_controller_on_resume(registered, monkeypatch):
    pl, record, command, observe = registered
    command("suspend")
    record(launch_id="native-other")
    with pytest.raises(MomoError):
        command("resume")
    record(launch_id="native-park", control_generation=0)
    with pytest.raises(MomoError):
        command("resume")
    record(control_generation=observer_control.control(pl.run)["generation"])
    with monkeypatch.context() as patch:
        patch.setattr(X, "process_state", lambda *_: "unknown")
        with pytest.raises(MomoError):
            command("resume")
    assert command("resume")["desired"] == "running"
    sample = observe()
    assert sample["observed"] == "lost"
    assert decisions.observation_action(sample, sample["deadline"])["reason"] == "replacement"
    assert not current(pl.run)["restarts"]


def test_explicit_stop_rearm_preserves_parked_decisions(registered):
    pl, record, command, observe = registered
    requests = park(pl, record)
    stopped = command("stop")
    with pytest.raises(MomoError):
        command("resume")
    result = observer_control.resume(pl.run, {}, stopped["generation"], pl.run.plan.project_root)
    pl.control_generation = result["generation"]
    assert command("resume")["desired"] == "running"
    assert observe()["observed"] == "human-wait"
    for row in requests:
        pl.answer(row["request_id"], row["generation"], "keep-must", "operator")
    sample = observe()
    reply = decisions.observation_action(sample, sample["deadline"])
    assert reply["reason"] == "continuation" and reply["scope"][2] == result["generation"]


def test_unregister_requires_quiescent_park(registered, monkeypatch):
    pl, record, command, _ = registered
    with pytest.raises(MomoError):
        command("unregister")
    park(pl, record)
    for kind in ("live", "unknown"):
        with monkeypatch.context() as patch:
            patch.setattr(X, "process_state", lambda *_, kind=kind: kind)
            with pytest.raises(MomoError):
                command("unregister")
        with monkeypatch.context() as patch:
            owners = {"live": [], "unknown": []}
            owners[kind].append("child")
            patch.setattr(observer_shutdown, "inspect", lambda *_, owners=owners: owners)
            with pytest.raises(MomoError):
                command("unregister")
    assert command("unregister")["status"] == "removed"
    assert all(row["status"] == "open" for row in pl.interventions())


@pytest.mark.parametrize(
    ("hook", "options", "accepted"),
    [
        ("policy", ["keep-must", "revise-plan"], "keep-must"),
        ("exhausted", ["retry", "stop"], "retry"),
        ("decision", ["proceed", "reject"], "proceed"),
        ("decision", ["continue", "approve"], "approve"),
        ("validation", ["extend", "stop"], None),
        ("unknown", ["continue", "stop"], None),
    ],
)
def test_answer_follows_execution_hook(hook, options, accepted):
    wait = dict(kind="human", request_id="request", generation=3)
    row = dict(wait, status="answered", answered_by="operator", hook=hook, options=options)
    pl = SimpleNamespace(interventions=lambda: [row])
    for action in options:
        row.update(action=action)
        assert bool(decisions.accepted_event(pl, wait)) == (action == accepted)


@pytest.mark.parametrize(
    ("hook", "choice"), [("okf-tree", "continue"), ("okf-review", "approve"), ("okf-reconcile", "reconcile")]
)
def test_okf_requires_live_sealed_answer(monkeypatch, hook, choice):
    wait = dict(kind="human", request_id="okf", generation=4)
    row = dict(
        wait, status="answered", answered_by="operator", hook=hook, options=[choice, "stop"], action=choice
    )
    pl = SimpleNamespace(interventions=lambda: [row], run=object())
    verified = []
    monkeypatch.setattr(X.R, "approved", lambda iv, run: verified.append((iv, run)))
    monkeypatch.setattr(X.R, "live", lambda *_: False)
    assert decisions.accepted_event(pl, wait) is None and not verified
    monkeypatch.setattr(X.R, "live", lambda *_: True)
    assert decisions.accepted_event(pl, wait) and verified == [(row, pl.run)]
    row["action"] = "stop"
    assert decisions.accepted_event(pl, wait) is None and len(verified) == 1


def test_complete_set_is_order_independent_and_exact():
    requests = [dict(request_id=name, generation=1) for name in ("a", "b")]
    wait = dict(kind="human", requests=requests)
    rows = [
        dict(
            req,
            hook="policy",
            options=["keep-must", "revise-plan"],
            status="answered",
            answered_by="operator",
            action="keep-must",
        )
        for req in requests
    ]
    pl = SimpleNamespace(interventions=lambda: rows)
    event = decisions.accepted_event(pl, wait)
    assert event
    rows.reverse()
    assert decisions.accepted_event(pl, dict(wait, requests=requests[::-1])) == event
    for change in [
        dict(generation=2),
        dict(status="open"),
        dict(action="revise-plan"),
        dict(answered_by=None),
    ]:
        invalid = [rows[0], dict(rows[1], **change)]
        assert (
            decisions.accepted_event(SimpleNamespace(interventions=lambda invalid=invalid: invalid), wait)
            is None
        )
    rows.append(rows[0])
    assert decisions.accepted_event(pl, wait) is None


def test_wait_precedes_loss_but_not_unresolved_ownership(monkeypatch):
    monkeypatch.setattr(scheduler.W, "process_state", lambda *_: "dead")
    native = dict(boot=X.boot(), phase="in-progress")
    status = dict(facts={}, foreground=dict(attempt="proof"))
    sample = {}
    assert scheduler.classify_sample(sample, status, native, 1) == "foreground-wait"
    assert sample["decision_id"] == "proof"
    status["activity"] = dict(worker="live")
    assert scheduler.classify_sample(sample, status, native, 1) == "surviving-dispatch"
    status["activity"] = dict(worker="unknown")
    with pytest.raises(ValueError):
        scheduler.classify_sample(sample, status, native, 1)


def test_inspect_budget_tracks_window_and_escalation(registered, monkeypatch):
    pl, _, command, observe = registered
    state = current(pl.run)
    now = time.monotonic()
    state["spec"]["restart_window"] = 10
    state["restarts"] = [dict(id=str(i), boot=X.boot(), charged=now - i) for i in (1, 9, 10, 11)]
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE registry(id TEXT, status TEXT)")
        db.execute("INSERT INTO registry VALUES ('reg', 'active')")
        scheduler.initialize(db)
        scheduler.reset(db, "reg", state, state["spec"])
        assert scheduler.inspect_cached(db, "reg")["budget"] == 1
        with monkeypatch.context() as patch:
            patch.setattr(scheduler.time, "monotonic", lambda: now + 1)
            assert scheduler.inspect_cached(db, "reg")["budget"] == 2
            patch.setattr(scheduler.time, "monotonic", lambda: now + 10)
            assert scheduler.inspect_cached(db, "reg")["budget"] == 3
            patch.setattr(scheduler.W, "boot", lambda: "other")
            assert scheduler.inspect_cached(db, "reg")["budget"] is None
    state["spec"]["restart_window"] = 1800
    state["escalation"] = dict(reason="restart-limit", required_action="review", evidence=["1"])
    registry.persist(pl.run.path / "supervision.json", state)
    assert observe()["budget"] == 0
    command("suspend")
    cached = command("inspect")
    assert cached["budget"] == 0 and cached["escalation"] == state["escalation"]
    assert command("resume")["desired"] == "running"
    assert command("inspect")["escalation"] == state["escalation"]
    with monkeypatch.context() as patch:
        patch.setattr(scheduler.time, "monotonic", lambda: now + 1800)
        cached = command("inspect")
        assert cached["budget"] == 0 and cached["next_action"] == "operator-review"
    with pytest.raises(MomoError):
        command("resume", "--reviewed-restart", "1")
    state = current(pl.run)
    for charge in state["restarts"]:
        charge["charged"] -= 1800
    registry.persist(pl.run.path / "supervision.json", state)
    with pytest.raises(MomoError):
        command("resume", "--reviewed-restart", "obsolete")
    command("resume", "--reviewed-restart", "1")
    assert command("inspect")["budget"] == 3
    assert current(pl.run)["last_review"]["escalation"] == state["escalation"]
    with pytest.raises(MomoError):
        command("resume", "--reviewed-restart", "1")
