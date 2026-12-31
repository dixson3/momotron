"""Run-local execution gates. Call locked helpers under controller exclusion."""

from .errors import MomoError


def state_for(run):
    from . import graph_execute as X

    path = run.path / "supervision.json"
    if not path.exists():
        return None
    state = X._read(path)
    if not state or state.get("desired") not in ("running", "removed", "suspended", "draining", "stopped"):
        raise MomoError("service-fenced", "Invalid supervision authority")
    return state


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


def require_claim(run):
    require_effect(run)


def require_cleanup(run, state):
    """Verify controller and child ownership under the controller lock before release."""
    from . import graph_execute as X, observer_control, observer_shutdown

    doc = X._controller_doc(run, allow_stopped=True)
    X._reject_live_lease(doc)

    native = doc.get("native") or {}
    if native:
        receipt = X._read(run.path / "controller" / native["launch_id"] / "receipt.json")
        if (
            receipt != native
            or native["launch_id"] != state["launch_id"]
            or native["phase"] not in ("completed", "failed", "cancelled")
            or native.get("outcome", {}).get("result") != native["phase"]
            or native["boot"] != X.boot()
            or X._alive(native["pid"])
        ):
            raise ValueError("unresolved native controller")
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
