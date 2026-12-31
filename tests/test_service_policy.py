import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from momotron_lib import service_policy as policy

pytestmark = pytest.mark.req("REQ-MOMO-027")


@pytest.fixture
def inputs():
    state = dict(
        id="reg",
        generation=3,
        desired="running",
        spec=dict(run="selected", restart_window=1800, restart_limit=3),
        policy=dict(boot="host", last=0),
        restarts=[],
        wakes=[],
        reservation=None,
        launch_id="prior",
    )
    control = dict(generation=2, stop=False)
    sample = dict(
        registration="reg",
        generation=3,
        control_generation=2,
        fresh=True,
        boot="host",
        deadline=100000,
        observed="lost",
    )
    evidence = dict(verified=True, ownership="clear", proven_loss=True, predecessor="prior")
    return state, control, sample, evidence


def now(value):
    return policy.Clock("host", value, 100000 + value)


def finish(inputs, intent):
    state, control, _, evidence = inputs
    receipt = dict(
        launch_id=intent["launch_id"],
        ready=True,
        supervision_capable=True,
        token=42,
        owner="owner",
        control_generation=2,
        run_id="selected",
    )
    assert not policy.reconcile_receipt(state, control, receipt, {}, None)
    assert policy.reconcile_receipt(state, control, receipt, dict(owner="owner", token=42), None)
    evidence["predecessor"] = state["launch_id"]


@pytest.mark.parametrize("jitter", [0, 0.1])
@pytest.mark.parametrize("window", [1800, 200])
def test_budget(inputs: tuple[dict, dict, dict, dict], jitter, window):
    contract = json.loads((Path(__file__).parent / "fixtures/supervisor/contract.json").read_text())
    state, control, sample, evidence = inputs
    state["spec"]["restart_window"] = window
    start = 1
    for delay in contract["delays"]:
        decision = policy.decide(*inputs, now(start), lambda: jitter)
        assert decision["ready_at"] == start + delay * (1 + jitter)
        state.update(json.loads(json.dumps(state)))
        assert not policy.commit_start(state, control, now(decision["ready_at"] - 0.001))
        start = decision["ready_at"]
        intent = policy.commit_start(state, control, now(start))
        assert not policy.commit_start(state, control, now(start))
        finish(inputs, intent)
    assert len(state["restarts"]) == 3
    assert policy.decide(*inputs, now(start), lambda: 0)["reason"] == "restart-limit"
    assert policy.decide(*inputs, now(start + window), lambda: 0)["action"] == "wait"
    state.pop("escalation")
    assert policy.decide(*inputs, now(state["restarts"][0]["charged"] + window), lambda: 0)["delay"] == 120


@pytest.mark.parametrize(
    "observed",
    [
        "unknown",
        "stopped",
        "superseded",
        "human-wait",
        "foreground-wait",
        "quiet-verification",
        "hold",
        "surviving-dispatch",
        "suspected-stall",
    ],
)
def test_inhibited(inputs: tuple[dict, dict, dict, dict], observed):
    inputs[2]["observed"] = observed
    assert policy.decide(*inputs, now(1), lambda: 0)["action"] == "wait"
    assert not inputs[0]["reservation"]


def test_answer(inputs: tuple[dict, dict, dict, dict]):
    state, control, sample, evidence = inputs
    wait = dict(kind="human", request_id="prompt", generation=7)
    row = dict(
        request_id="prompt",
        generation=7,
        status="answered",
        options=["continue", "reject"],
        action="continue",
        answered_by="human",
    )
    planner = SimpleNamespace(interventions=lambda: [row])
    for change in [dict(request_id="other"), dict(generation=8), dict(action="reject"), dict(status="open")]:
        assert not policy.accepted_event(
            SimpleNamespace(interventions=lambda change=change: [{**row, **change}]), wait
        )
    evidence.update(wait=wait, event=policy.accepted_event(planner, wait))
    assert policy.decide(*inputs, now(1), lambda: 0)["reason"] == "continuation"
    intent = policy.commit_start(state, control, now(1))
    assert not state["wakes"][0]["consumed"]
    finish(inputs, intent)
    assert state["wakes"][0]["consumed"] and not state["restarts"]
    assert policy.decide(*inputs, now(2), lambda: 0)["reason"] == "duplicate-event"


def test_competing_and_lost_response(inputs: tuple[dict, dict, dict, dict], setup, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from momotron_lib import observer_control

    run = setup(backend="edn").run
    state, control, sample, evidence = inputs
    control.update(observer_control.control(run))
    sample["control_generation"] = control["generation"]
    monkeypatch.setattr(
        policy.X, "_controller_doc", lambda *args, **kwargs: {"native": {"launch_id": "prior"}}
    )
    state["spec"]["pins"] = dict(paths=[None] * 4 + [policy.identity(run.path)])
    policy.persist(run.path / "supervision.json", state)
    monkeypatch.setattr(policy, "check_binding", lambda spec, **kwargs: spec["pins"])

    def reserve(_):
        return policy.reserve(run, sample, evidence, read_clock=lambda: now(1), random=lambda: 0)

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(reserve, range(2)))
    assert sorted(item["action"] for item in replies) == ["reserved", "wait"]
    rid = policy.require_state(run)["reservation"]["id"]
    calls = []

    def lost(ticket):
        calls.append(ticket)
        raise TimeoutError("lost readiness")

    def start():
        return policy.start_reserved(run, "reg", rid, lambda *_: True, lost, read_clock=lambda: now(6))

    with pytest.raises(TimeoutError):
        start()
    assert start()["action"] == "wait"
    assert len(calls) == 1 and len(policy.require_state(run)["restarts"]) == 1


def test_initial_and_generation(inputs: tuple[dict, dict, dict, dict]):
    state, control, sample, evidence = inputs
    sample["observed"] = "validated"
    state["launch_id"] = evidence["predecessor"] = None
    assert policy.decide(*inputs, now(1), lambda: 0)["reason"] == "initial"
    control["generation"] += 1
    assert not policy.commit_start(state, control, now(1))
    assert not state["restarts"]
    sample["control_generation"] += 1
    assert policy.decide(*inputs, now(2), lambda: 0)["reason"] == "obsolete-intent"
    assert not state["reservation"]


def test_injected_callback(setup, fake_acpx, tmp_path, monkeypatch):
    import os
    import time

    from momotron_lib import cli, service_scheduler, verbs_service

    planner = setup(backend="edn")
    project = str(planner.run.plan.project_root)
    monkeypatch.setenv("MOMOTRON_SERVICE_ROOT", str(tmp_path / "registry"))
    monkeypatch.setenv("PATH", str(fake_acpx["bin"]) + os.pathsep + os.environ["PATH"])
    args = cli.build_parser().parse_args(
        [
            "service",
            "register",
            "exec",
            "--project",
            project,
            "--workspace",
            project,
            "--run",
            planner.run.run_id,
        ]
    )
    rid = verbs_service.service(args)["id"]
    state = policy.require_state(planner.run)
    deadline = time.monotonic() + 10
    observed = service_scheduler.observe(rid, state["spec"], {}, deadline)
    observed.update(
        registration=rid, boot=policy.W.boot(), binding=dict(project=project, plan=args.plan, run=args.run)
    )
    first = policy.observation_action(observed, deadline)
    assert first["action"] == "reserved", first
    assert policy.observation_action(observed, deadline)["action"] == "wait"
    assert not fake_acpx["log"].exists()


@pytest.mark.parametrize("delay", [0.25, 1.5])
def test_custom_pre_spawn_failure(inputs: tuple[dict, dict, dict, dict], setup, monkeypatch, delay):
    state, control, sample, evidence = inputs
    run = setup(backend="edn").run
    control.update(policy.observer_control.control(run))
    sample["control_generation"] = control["generation"]
    state["spec"].update(restart_delays=[delay], pins={})
    monkeypatch.setattr(policy, "check_binding", lambda *a, **kw: {})
    monkeypatch.setattr(policy.X, "_controller_doc", lambda *a, **kw: dict(native=dict(launch_id="prior")))
    choice = policy.decide(*inputs, now(10), lambda: 0)
    policy.persist(run.path / "supervision.json", state)

    def fail(ticket):
        raise policy.BeforeSpawn()

    def start():
        return policy.start_reserved(
            run, "reg", choice["id"], lambda *_: True, fail, read_clock=lambda: now(10 + delay)
        )

    assert start()["reason"] == "failed-before-spawn"
    assert start()["action"] == "wait"
    saved = policy.require_state(run)
    assert len(saved["restarts"]) == 1 and saved["reservation"] is None
    retry = policy.decide(saved, control, sample, evidence, now(10 + delay), lambda: 0)
    assert retry["ready_at"] == 10 + 2 * delay


def test_foreground_evidence(tmp_path, monkeypatch, inputs: tuple[dict, dict, dict, dict]):
    from momotron_lib import observer_delivery

    attempt = "a" * 64
    planner = SimpleNamespace(run=SimpleNamespace(path=tmp_path))
    wait = dict(kind="foreground", attempt=attempt)
    monkeypatch.setattr(policy.X, "_bound_packet", lambda *_: {"attempt": attempt})
    monkeypatch.setattr(policy.X.Q, "protected", lambda packet: True)
    directory = tmp_path / "attempts" / attempt
    directory.mkdir(parents=True)
    (directory / "result.json").write_text("malformed")
    assert policy.accepted_event(planner, wait) is None
    pending = dict(attempt=attempt, result_sha256="1" * 64)
    policy.persist(directory / "pending.json", pending)
    monkeypatch.setattr(observer_delivery, "_accepted", lambda *_: False)
    assert policy.accepted_event(planner, wait) is None
    monkeypatch.setattr(observer_delivery, "_accepted", lambda *_: True)
    state, control, sample, evidence = inputs
    sample["observed"] = "terminal"
    evidence.update(wait=wait, event=policy.accepted_event(planner, wait))
    assert policy.decide(*inputs, now(1), lambda: 0)["reason"] == "continuation"
    intent = policy.commit_start(state, control, now(1))
    finish(inputs, intent)
    state.update(json.loads(json.dumps(state)))
    assert policy.decide(*inputs, now(2), lambda: 0)["reason"] == "duplicate-event"
    assert not state["restarts"]


@pytest.mark.parametrize("flag", ["blocked", "terminal_failure", "completed"])
def test_no_eligibility_from_loss_alone(inputs: tuple[dict, dict, dict, dict], flag):
    inputs[3][flag] = True
    assert policy.decide(*inputs, now(1), lambda: 0)["action"] == "wait"
    assert not inputs[0]["reservation"] and not inputs[0]["restarts"]


def test_adoption_does_not_spend(inputs: tuple[dict, dict, dict, dict]):
    state, _, sample, evidence = inputs
    sample["observed"] = "active"
    evidence.update(live_id="prior", ownership="owned")
    assert policy.decide(*inputs, now(1), lambda: 0)["action"] == "adopt"
    assert not state["restarts"] and not state["reservation"]
    evidence.update(live_id="different")
    assert policy.decide(*inputs, now(2), lambda: 0)["action"] == "wait"


def test_ambiguous_time_and_progress(inputs: tuple[dict, dict, dict, dict]):
    state, _, sample, evidence = inputs
    state["policy"]["last"] = 100
    assert policy.decide(*inputs, now(90), lambda: 0)["reason"] == "ambiguous-clock"
    sample["observed"] = "terminal"
    assert policy.decide(*inputs, now(101), lambda: 0)["action"] == "wait"
    evidence.update(pass_progress=True)
    assert policy.decide(*inputs, now(102), lambda: 0)["reason"] == "progress"
    assert not state["restarts"]


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_persisted_graph_answer(setup, workspace, action, inputs: tuple[dict, dict, dict, dict]):
    from test_graph_execute import DOCS_MAY, EPIC_ADR, GATE, Worker
    from test_graph_execute import policy as graph_policy

    planner = setup(pol={**graph_policy(EPIC_ADR, DOCS_MAY), "gates": [GATE]})
    result = policy.X.Controller(planner, workspace, Worker()).run_loop()
    request = result["interventions"][0]
    wait = dict(kind="human", request_id=request["request_id"], generation=request["generation"])
    planner.answer(request["request_id"], request["generation"], action, "operator")
    event = policy.accepted_event(planner, wait)
    assert bool(event) == (action == "approve")
    assert not policy.accepted_event(planner, dict(wait, generation=request["generation"] + 1))
    assert not policy.accepted_event(planner, dict(wait, request_id="unrelated"))
    state, control, sample, evidence = inputs
    sample["observed"] = "terminal"
    evidence.update(wait=wait, event=event)
    reply = policy.decide(*inputs, now(1), lambda: 0)
    if action == "reject":
        assert reply["action"] == "wait" and not state["wakes"]
        return
    assert reply["reason"] == "continuation"
    finish(inputs, policy.commit_start(state, control, now(1)))
    state.update(json.loads(json.dumps(state)))
    assert policy.decide(*inputs, now(2), lambda: 0)["reason"] == "duplicate-event"


def test_reconcile_scope_and_terminal_evidence(inputs: tuple[dict, dict, dict, dict]):
    state, control, sample, evidence = inputs
    evidence.update(wait=dict(kind="foreground", attempt="b" * 64), event="accepted")
    policy.decide(*inputs, now(1), lambda: 0)
    intent = policy.commit_start(state, control, now(1))
    assert intent
    outcome = dict(result="in-progress", closed=["t1"])
    receipt = dict(
        launch_id=intent["launch_id"],
        ready=True,
        supervision_capable=True,
        token=42,
        owner="owner",
        control_generation=2,
        run_id="selected",
        outcome=outcome,
        phase="in-progress",
    )
    for patch in [
        dict(launch_id="other"),
        dict(control_generation=3),
        dict(run_id="other"),
        dict(ready=False),
    ]:
        assert not policy.reconcile_receipt(state, control, dict(receipt, **patch), None, outcome)
    for key in ["id", "generation"]:
        stale = dict(state, **{key: "other"})
        assert not policy.reconcile_receipt(stale, control, receipt, None, outcome)
    assert not policy.reconcile_receipt(state, dict(control, generation=3), receipt, None, outcome)
    assert not policy.reconcile_receipt(state, control, receipt, None, dict(result="failed"))
    assert not state["wakes"][0]["consumed"]
    assert policy.reconcile_receipt(state, control, receipt, None, outcome)
    assert not policy.reconcile_receipt(state, control, receipt, None, outcome)
    assert state["wakes"][0]["consumed"] and not state["restarts"]


@pytest.mark.parametrize("flag", ["stop", "sealed"])
def test_control_fence_after_reservation(inputs: tuple[dict, dict, dict, dict], flag):
    state, control, _, _ = inputs
    policy.decide(*inputs, now(1), lambda: 0)
    control[flag] = True
    assert policy.commit_start(state, control, now(100)) is None
    assert not state["restarts"]
