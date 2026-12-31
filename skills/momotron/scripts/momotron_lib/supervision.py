"""Run-local execution gates. Call locked helpers under controller exclusion."""

import hashlib
import json
import platform

from .errors import MomoError


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def read_object(raw: str) -> dict:
    """Reject malformed authority, index or observation records at the boundary."""
    try:
        value = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise ValueError("invalid supervision record") from exc
    if not isinstance(value, dict):
        raise ValueError("expected a supervision record")
    return value


def state_for(run):
    from . import graph_execute as X

    path = run.path / "supervision.json"
    if not path.exists():
        return None
    state = X._read(path)
    if not isinstance(state, dict) or state.get("desired") not in (
        "running",
        "removed",
        "suspended",
        "draining",
        "stopped",
    ):
        raise MomoError("service-fenced", "Invalid supervision authority")
    return state


def require_state(run) -> dict:
    state = state_for(run)
    if not state:
        raise MomoError("service-binding", "Missing supervision state")
    return state


def valid_restart_clock(state, boot, elapsed):
    policy = state.get("policy")
    return bool(
        policy
        and boot
        and policy["boot"] == boot
        and 0 <= policy["last"] <= elapsed < float("inf")
        and all(r["boot"] == boot and 0 <= r["charged"] <= elapsed for r in state["restarts"])
    )


def recent_restarts(state, elapsed):
    """Read the same monotonic charge window for launch policy and inspection."""
    window = state["spec"]["restart_window"]
    return [r for r in state["restarts"] if elapsed - r["charged"] < window]


def invalidate(state, desired):
    state.update(desired=desired, generation=state["generation"] + 1, wakes=[], probes=[])
    reservation = state.get("reservation")
    if reservation and not reservation.get("launch_id") and not reservation.get("pid"):
        state["reservation"] = None


def eligible(state, generation):
    return bool(state and state["desired"] == "running" and state["generation"] == generation)


def complete_drain(run, state):
    from .verbs_service import persist

    attempt = state["drain_attempt"]
    if (run.path / "attempts" / attempt / "ack.json").is_file():
        invalidate(state, "suspended")
        persist(run.path / "supervision.json", state)
        return True
    return False


def require_effect(run, attempt=None):
    state = state_for(run)
    if not state or state["desired"] in ("running", "removed"):
        return
    if state["desired"] == "draining" and not complete_drain(run, state):
        if attempt and attempt == state.get("drain_attempt"):
            return
    raise MomoError("service-parked", "Service suspended or draining")


def worker_scope(state, native, control_generation):
    """Bind a fresh dispatch to the current registration, including an adopted launch."""
    ticket = native.get("service_ticket")
    if not state or state["desired"] == "removed":
        if ticket:
            raise MomoError("service-fenced", "Worker registration lost")
        return None
    approved = (state.get("reservation") or {}).get("launch_id") or state.get("launch_id")
    if not approved or approved != native.get("launch_id"):
        raise MomoError("service-fenced", "Worker launch replaced")
    scope = [state["id"], state["generation"], control_generation]
    if ticket:
        # Resume advances the service generation without replacing a live controller.
        original = ticket["scope"]
        if (
            ticket["launch_id"] != approved
            or original[0] != scope[0]
            or original[1] > scope[1]
            or original[2] != control_generation
        ):
            raise MomoError("service-fenced", "Worker ticket belongs to another registration")
    return scope


def permits_worker(state, attempt, queued, current):
    """Never reuse queued work after resume. Drain may retain just the pinned assignment."""
    if state["desired"] == "running":
        return queued == current
    return (
        state["desired"] == "draining"
        and state.get("drain_attempt") == attempt
        and queued in (current, [current[0], current[1] - 1, current[2]])
    )


def require_claim(run):
    require_effect(run)


def matches_generation(state, native, generation, identity):
    return native.get("control_generation") == generation or (
        identity == "dead"
        and native.get("phase") == "blocked-human"
        and state.get("resumed_wait") == [generation, digest(native)]
    )


def require_resume(run, state):
    """Revalidate an existing registration without adopting a different controller."""
    from . import graph_execute as X
    from .observer_control import control

    doc = X._controller_doc(run)
    native = doc.get("native") or {}
    if native.get("launch_id") != state["launch_id"]:
        raise ValueError("registered controller changed")
    if not native:
        return
    identity = X.process_state(native.get("pid"), native.get("tick"))
    phase = native.get("phase")
    if native.get("host") != platform.node() or identity not in ("live", "dead"):
        raise ValueError("unverified controller on resume")
    fence = control(run)
    generation = fence["generation"]
    if phase == "running" and not native.get("outcome"):
        if matches_generation(state, native, generation, identity):
            return
        raise ValueError("obsolete running controller")
    _require_parked(doc, native, identity)
    if matches_generation(state, native, generation, identity):
        return
    # Explicit stop and control-resume each advance the fence once. Only carry
    # this dead receipt forward, never its former controller's authority.
    shutdown = fence.get("shutdown") or {}
    if (
        state["desired"] != "stopped"
        or phase != "blocked-human"
        or not shutdown.get("complete")
        or shutdown.get("generation") != generation - 1
        or not matches_generation(state, native, generation - 2, identity)
    ):
        raise ValueError("obsolete parked controller")
    state["resumed_wait"] = [generation, digest(native)]


def _require_parked(doc, native, identity):
    if (
        identity != "dead"
        or native.get("phase") not in ("blocked-human", "in-progress")
        or (native.get("outcome") or {}).get("result") != native["phase"]
        or native.get("host") != platform.node()
        or not native.get("ready")
        or not native.get("supervision_capable")
        or doc.get("lease")
    ):
        raise ValueError("unverified parked controller")


def require_cleanup(run, state):
    """Verify controller and child ownership under the controller lock before release."""
    from . import graph_execute as X
    from . import observer_control, observer_shutdown

    doc = X._controller_doc(run, allow_stopped=True)
    X._reject_live_lease(doc)

    native = doc.get("native") or {}
    if native.get("launch_id") != state["launch_id"]:
        raise ValueError("registered controller changed")
    if native:
        receipt = X._read(run.path / "controller" / native["launch_id"] / "receipt.json")
        if (
            receipt != native
            or native["phase"] not in ("completed", "failed", "cancelled", "blocked-human", "in-progress")
            or native.get("outcome", {}).get("result") != native["phase"]
            or native["boot"] != X.boot()
            or X._alive(native["pid"])
        ):
            raise ValueError("unresolved native controller")
        if native["phase"] in ("blocked-human", "in-progress"):
            _require_parked(doc, native, X.process_state(native.get("pid"), native.get("tick")))
            X.guard_dispatch(run, doc)
    # Shutdown inventory takes an exclusive upper bound. Include current launches.
    owners = observer_shutdown.inspect(run, observer_control.control(run)["generation"] + 1)
    if state["reservation"] or owners["live"] or owners["unknown"] or X._active_prompt(doc):
        raise ValueError("unresolved ownership")


def fence_stop(run):
    from .verbs_service import persist

    state = state_for(run)
    if state and state["desired"] not in ("removed", "stopped"):
        invalidate(state, "stopped")
        persist(run.path / "supervision.json", state)


def park(controller):
    import time

    from . import graph_execute as X

    while True:
        with X._controller_lock(controller.run):
            doc = X._controller_doc(controller.run)
            controller._require_lease(doc, time.time())
            state = state_for(controller.run)
            if not state or state["desired"] in ("running", "removed"):
                return
            if state["desired"] == "draining" and not complete_drain(controller.run, state):
                return
        time.sleep(0.2)
