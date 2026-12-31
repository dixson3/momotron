"""Decision-only native reservations. The launcher consumes one durable intent by ID."""

import math
import secrets
import time
from dataclasses import dataclass

from . import graph_execute as X
from . import observer_control
from . import worker_deadline as W
from .supervision import (
    digest,
    matches_generation,
    recent_restarts,
    require_state,
    state_for,
    valid_restart_clock,
)
from .verbs_service import check_binding, identity, persist


@dataclass(frozen=True)
class Clock:
    boot: str
    elapsed: float
    utc: float


def clock():
    return Clock(W.boot(), time.monotonic(), time.time())


def scope(state, control):
    return [state["id"], state["generation"], control["generation"]]


def park(state, reason, trigger="new-evidence", **details):
    state["wait"] = dict(reason=reason, trigger=trigger, **details)
    return dict(action="wait", **state["wait"])


def human_wait(requests) -> dict | None:
    """Canonicalize the complete receipt, retaining the original single-request wake key."""
    if not isinstance(requests, list) or not requests:
        return None
    generations = {}
    for request in requests:
        if not isinstance(request, dict):
            return None
        rid, generation = request.get("request_id"), request.get("generation")
        if not isinstance(rid, str) or not rid or rid in generations or type(generation) is not int:
            return None
        generations[rid] = generation
    keys = [dict(request_id=rid, generation=generations[rid]) for rid in sorted(generations)]
    return dict(kind="human", **keys[0]) if len(keys) == 1 else dict(kind="human", requests=keys)


def _continues(planner, row):
    options = row.get("options")
    action = row.get("action")
    if (
        row.get("status") != "answered"
        or not row.get("answered_by")
        or not isinstance(options, list)
        or not action
        or action not in options
    ):
        return False
    hook = row.get("hook", X.GATE_HOOK)
    if hook == X.GATE_HOOK:
        return action == X.Controller._approval(row)
    if hook in X.R.HOOKS:
        if action != options[0] or not X.R.live(planner, row):
            return False
        X.R.approved(row, planner.run)
        return True
    return action == {"policy": "keep-must", X.EXHAUSTED_HOOK: "retry"}.get(hook)


def accepted_event(planner, wait):
    """Reconstruct acceptance from the graph or a guarded, digest-verified worker submission."""
    if wait["kind"] == "human":
        canonical = human_wait(wait.get("requests", [wait]))
        if not canonical:
            return None
        rows = planner.interventions()
        if any(row["status"] == "open" for row in rows):
            return None
        answers = []
        for key in canonical.get("requests", [canonical]):
            matches = [row for row in rows if row["request_id"] == key["request_id"]]
            if len(matches) != 1 or matches[0]["generation"] != key["generation"]:
                return None
            row = matches[0]
            if not _continues(planner, row):
                return None
            answers.extend([row["action"], row["answered_by"]])
        return digest([canonical, *answers])
    if wait["kind"] == "foreground":
        from .observer_delivery import _accepted

        attempt = X._require_attempt(wait["attempt"])
        packet = X._bound_packet(planner.run, attempt)
        if not packet or not X.Q.protected(packet):
            return None
        directory = planner.run.path / "attempts" / attempt
        if directory.is_symlink() or directory.parent.is_symlink():
            return None
        pending = X._read(directory / "pending.json")
        if (
            isinstance(pending, dict)
            and pending.get("attempt") == attempt
            and pending.get("result_sha256")
            and _accepted(planner, pending)
        ):
            return digest([wait, pending["result_sha256"]])
    return None


def replacement(state, now, random):
    recent = recent_restarts(state, now.elapsed)
    spec = state["spec"]
    window = spec["restart_window"]
    if len(recent) >= spec["restart_limit"]:
        state["escalation"] = dict(
            reason="restart-limit",
            evidence=[r["id"] for r in recent],
            required_action="review controller failures and explicitly rearm",
        )
        return park(state, "restart-limit", "operator-review")
    delays = spec.get("restart_delays", [5, 30, 120])
    delay = delays[min(len(recent), len(delays) - 1)]
    jitter = random()
    if not 0 <= jitter <= 0.1 or not math.isfinite(delay) or delay <= 0:
        raise ValueError("invalid restart policy")
    return dict(delay=delay, jitter=jitter, window=window, ready_at=now.elapsed + delay * (1 + jitter))


def decide(state, control, sample, evidence, now, random):
    """Caller holds controller exclusion. Evidence must come from the matching fresh read."""
    current = scope(state, control)
    if (
        control.get("stop")
        or control.get("sealed")
        or state["desired"] != "running"
        or state.get("escalation")
        or sample.get("generation") != current[1]
        or sample.get("registration") != current[0]
        or sample.get("control_generation") != current[2]
        or not sample.get("fresh")
        or sample.get("boot") != now.boot
        or not now.boot
        or now.elapsed >= sample["deadline"]
        or not evidence.get("verified")
        or evidence.get("blocked")
    ):
        return park(state, "inhibited")
    if state.get("reservation"):
        if state["reservation"]["scope"] != current and state["reservation"]["phase"] == "reserved":
            state["reservation"] = None
            return park(state, "obsolete-intent")
        return park(state, "launch-pending", "receipt")
    if sample["observed"] == "active" and evidence.get("live_id"):
        if state.get("launch_id") not in (None, evidence["live_id"]):
            return park(state, "identity-drift")
        state["launch_id"] = evidence["live_id"]
        return dict(action="adopt", launch_id=state["launch_id"])
    if sample["observed"] not in ("validated", "lost", "terminal") or evidence.get("ownership") != "clear":
        return park(state, "unresolved")
    policy = state.get("policy")
    if not policy:
        return park(state, "missing-policy")
    if not valid_restart_clock(state, now.boot, now.elapsed):
        return park(state, "ambiguous-clock")
    policy["last"] = now.elapsed
    prior = state["launch_id"]
    if prior != evidence.get("predecessor"):
        return park(state, "identity-drift")
    reason = "initial"
    event = None
    timing = dict(ready_at=now.elapsed)
    if prior:
        if evidence.get("terminal_failure") or evidence.get("completed"):
            return park(state, "terminal-outcome")
        if evidence.get("wait"):
            if not evidence.get("event"):
                return park(state, "awaiting-acceptance", "accepted-event", request=evidence["wait"])
            wait = evidence["wait"]
            if wait["kind"] == "human":
                wait = human_wait(wait.get("requests", [wait]))
                if not wait:
                    return park(state, "ambiguous-request")
            event = digest([current, wait, evidence["event"]])
            if any(item["event"] == event for item in state["wakes"]):
                return park(state, "duplicate-event")
            reason = "continuation"
        elif evidence.get("pass_progress"):
            reason = "progress"
        elif sample["observed"] == "lost" and evidence.get("proven_loss"):
            reason = "replacement"
            timing = replacement(state, now, random)
            if "action" in timing:
                return timing
        else:
            return park(state, "no-authorized-transition")
    elif sample["observed"] != "validated":
        return park(state, "unverified-initial")
    identity = secrets.token_hex(16)
    if reason == "continuation":
        state["wakes"].append(dict(event=event, id=identity, consumed=False, scope=current))
    state["reservation"] = dict(
        id=identity,
        scope=current,
        reason=reason,
        event=event,
        predecessor=prior,
        boot=now.boot,
        created=now.elapsed,
        utc=now.utc,
        phase="reserved",
        **timing,
    )
    return dict(action="reserved", **state["reservation"])


def commit_start(state, control, now):
    intent = state["reservation"]
    if (
        not intent
        or intent["phase"] != "reserved"
        or intent["scope"] != scope(state, control)
        or control.get("stop")
        or control.get("sealed")
        or state["desired"] != "running"
        or now.boot != intent["boot"]
        or not math.isfinite(now.elapsed)
        or state.get("escalation")
        or now.elapsed < intent["ready_at"]
        or now.elapsed < state["policy"]["last"]
    ):
        return None
    state["policy"]["last"] = now.elapsed
    intent.update(
        phase="starting",
        launch_id="native-" + intent["id"],
        started=now.elapsed,
        owner="controller-" + secrets.token_hex(16),
    )
    if intent["reason"] == "replacement":
        state["restarts"].append(
            dict(
                id=intent["id"],
                charged=now.elapsed,
                boot=now.boot,
                deadline=intent["ready_at"],
                jitter=intent["jitter"],
                window=intent["window"],
            )
        )
    return intent.copy()


def reconcile_receipt(state, control, receipt, claim, outcome):
    intent = state.get("reservation")
    if (
        not intent
        or intent["scope"] != scope(state, control)
        or intent["phase"] != "starting"
        or control.get("stop")
        or control.get("sealed")
        or state["desired"] != "running"
    ):
        return False
    launch = intent["launch_id"]
    if (
        not receipt
        or receipt.get("launch_id") != launch
        or not receipt.get("ready")
        or not receipt.get("supervision_capable")
        or not receipt.get("token")
        or receipt.get("control_generation") != control["generation"]
        or receipt.get("run_id") != state["spec"]["run"]
    ):
        return False
    if outcome:
        if receipt.get("outcome") != outcome or receipt.get("phase") != outcome.get("result"):
            return False
    elif not claim or claim.get("owner") != receipt.get("owner") or claim.get("token") != receipt["token"]:
        return False
    for item in state["wakes"]:
        if item["id"] == intent["id"]:
            item["consumed"] = True
    state.update(launch_id=launch, reservation=None, last_intent=intent)
    return True


def reserve(run, sample, evidence, *, read_clock=clock, random=lambda: secrets.randbelow(10001) / 100000):
    with X._controller_lock(run):
        state = require_state(run)
        control = observer_control.control(run)
        if not state or state["spec"]["pins"]["paths"][4] != identity(run.path):
            return dict(action="wait", reason="run-replaced")
        doc = X._controller_doc(run, allow_stopped=True)
        native = doc.get("native") or {}
        if native.get("launch_id") != evidence.get("predecessor"):
            return park(state, "unmatched-predecessor")
        if evidence.get("wait"):
            from . import config, graph_planning
            from . import graph_layout as G

            wait = evidence["wait"]
            outcome = native.get("outcome") or {}
            if wait["kind"] == "foreground":
                if (outcome.get("foreground") or {}).get("attempt") != wait["attempt"]:
                    return park(state, "unmatched-foreground")
            else:
                expected = human_wait(outcome.get("interventions"))
                if (
                    wait["kind"] != "human"
                    or native.get("phase") != "blocked-human"
                    or outcome.get("result") != "blocked-human"
                    or not expected
                    or human_wait(wait.get("requests", [wait])) != expected
                ):
                    return park(state, "unmatched-request")
            pim = G.binding(config.resolve(run.plan.project_root).values)
            with G.open_run_store(pim, run) as store:
                if store.store_identity()["store_id"] != run.meta["store"]["store_uuid"]:
                    return park(state, "store-changed")
                planner = graph_planning.Planner(run, pim, store)
                event = accepted_event(planner, wait)
                evidence = dict(evidence, event=event)
        decision = decide(state, control, sample, evidence, read_clock(), random)
        persist(run.path / "supervision.json", state)
        return decision


class BeforeSpawn(Exception):
    """Only an injected adapter that never invoked spawn may report this outcome."""


def start_reserved(run, rid, intent_id, verify, launcher, *, read_clock=clock):
    """Persist the charge under exclusion, then perform one injected launch outside it.

    A lost response leaves `starting` intact. Only matching evidence can resolve it.
    The launcher must recheck scope and this exact launch ID under its own launch guard.
    """
    path = run.path / "supervision.json"
    with X._controller_lock(run):
        state = require_state(run)
        control = observer_control.control(run)
        if not state or state["id"] != rid:
            return dict(action="wait", reason="reservation-unavailable")
        intent = state.get("reservation")
        if not intent or intent["id"] != intent_id or intent["phase"] != "reserved":
            return dict(action="wait", reason="reservation-unavailable")
        if check_binding(state["spec"], observing=True) != state["spec"]["pins"] or not verify(
            run, intent.copy()
        ):
            return dict(action="wait", reason="unverified")
        ticket = commit_start(state, control, read_clock())
        if not ticket:
            return dict(action="wait", reason="not-due")
        persist(path, state)
    try:
        launcher(ticket)
    except BeforeSpawn:
        with X._controller_lock(run):
            state = require_state(run)
            doc = X._controller_doc(run, allow_stopped=True)
            native = doc.get("native") or {}
            receipt = run.path / "controller" / ticket["launch_id"] / "receipt.json"
            if (
                not state
                or state["id"] != rid
                or state["reservation"] != ticket
                or receipt.exists()
                or native.get("launch_id") != ticket["predecessor"]
                or doc.get("lease")
            ):
                return dict(action="wait", reason="ambiguous-start")
            state["last_intent"] = dict(ticket, phase="failed-before-spawn")
            state["reservation"] = None
            if ticket["reason"] != "replacement":
                state["escalation"] = dict(
                    reason="failed-before-spawn",
                    evidence=[ticket["id"]],
                    required_action="review launch configuration",
                )
            result = park(state, "failed-before-spawn", "new-observation")
            persist(path, state)
            return result
    return dict(action="reconcile", launch_id=ticket["launch_id"])


def reconcile(run, rid):
    with X._controller_lock(run):
        state = state_for(run)
        if not state or state["id"] != rid or not state["reservation"]:
            return False
        doc = X._controller_doc(run, allow_stopped=True)
        native = doc.get("native") or {}
        launch = state["reservation"].get("launch_id")
        if not launch or native.get("launch_id") != launch:
            return False
        receipt = X._read(run.path / "controller" / launch / "receipt.json")
        if (
            not receipt
            or receipt.get("boot") != W.boot()
            or receipt.get("store_uuid") != run.meta["store"]["store_uuid"]
            or identity(run.path) != state["spec"]["pins"]["paths"][4]
        ):
            return False
        if receipt != native or not reconcile_receipt(
            state, observer_control.control(run), receipt, doc.get("lease"), native.get("outcome")
        ):
            return False
        persist(run.path / "supervision.json", state)
        return True


def observation_action(sample, deadline):
    """Opt-in scheduler callback. It records eligibility only, never starting a process."""
    from . import config, graph_planning, observer_shutdown
    from . import graph_layout as G

    binding = sample["binding"]
    cfg = config.resolve(binding["project"])
    run = G.locate(cfg, binding["plan"]).run(binding["run"])
    with X._controller_lock(run):
        state = state_for(run)
        control = observer_control.control(run)
        if not state or state["id"] != sample["registration"] or state["generation"] != sample["generation"]:
            return dict(action="wait", reason="obsolete-sample")
        path = run.path / "supervision.json"

        def idle(reason):
            reply = park(state, reason)
            persist(path, state)
            return reply

        if control.get("stop") or control.get("sealed") or state["desired"] != "running":
            return idle("inhibited")
        spec = state["spec"]
        if check_binding(spec, observing=True) != spec["pins"]:
            return idle("binding-changed")
        doc = X._controller_doc(run)
        native = doc.get("native") or {}
        if doc.get("mode") not in (None, "native") or X._active_prompt(doc):
            return idle("unsupported-transfer")
        live = W.process_state(native["pid"], native["tick"]) if native else "absent"
        if native and (
            native["launch_id"] != state["launch_id"]
            or not native.get("supervision_capable")
            or native["boot"] != W.boot()
            or not matches_generation(state, native, control["generation"], live)
        ):
            return idle("native-drift")
        evidence = dict(verified=True, predecessor=native.get("launch_id"), ownership="clear")
        if live == "live" and native["phase"] == "running" and native.get("ready"):
            evidence.update(live_id=native["launch_id"], ownership="owned")
        else:
            if live not in ("dead", "absent") or doc.get("mode") and not native:
                return idle("unknown-owner")
            owners = observer_shutdown.inspect(run, control["generation"] + 1)
            if owners["live"] or owners["unknown"] or state.get("reservation"):
                return idle("ownership-pending")
            X._reject_live_lease(doc)
            X.guard_dispatch(run, doc)
            pim = G.binding(cfg.values)
            with G.open_run_store(pim, run) as store:
                if store.store_identity()["store_id"] != run.meta["store"]["store_uuid"]:
                    return idle("store-drift")
                planner = graph_planning.Planner(run, pim, store)
                view = X.observe(planner)
                if (
                    view.get("rejected_gates")
                    or view.get("interventions")
                    or view.get("foreground")
                    or (view.get("recovery") or {}).get("decision") == "hold"
                    or any(row["status"] == "open" for row in planner.interventions())
                    or X.recovery.held(run, doc)
                ):
                    return idle("operator-required")
                outcome = native.get("outcome") or {}
                if outcome.get("result") in ("completed", "failed", "cancelled"):
                    return idle("terminal-outcome")
                if outcome.get("foreground"):
                    evidence["wait"] = dict(kind="foreground", attempt=outcome["foreground"]["attempt"])
                elif outcome.get("result") == "blocked-human":
                    wait = human_wait(outcome.get("interventions"))
                    if not wait:
                        return idle("ambiguous-request")
                    evidence["wait"] = wait
                elif native and native["phase"] == "running" and live == "dead":
                    evidence["proven_loss"] = True
                elif native and outcome.get("result") == "in-progress":
                    baseline = (state.get("last_intent") or {}).get("closed_before")
                    closed = sum(bool(row["closed"]) for row in view["graph"].values())
                    evidence["pass_progress"] = baseline is not None and closed > baseline
                evidence["closed_before"] = sum(bool(row["closed"]) for row in view["graph"].values())
        sample = dict(sample, control_generation=control["generation"], deadline=deadline)
        reply = reserve(run, sample, evidence)
        if reply["action"] == "reserved":
            latest = state_for(run)
            if not latest or (latest.get("reservation") or {}).get("id") != reply["id"]:
                return dict(action="wait", reason="reservation-unavailable")
            latest["reservation"]["closed_before"] = evidence["closed_before"]
            persist(path, latest)
        return reply
