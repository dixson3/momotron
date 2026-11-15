"""Deterministic foreground supervision (REQ-MOMO-016).

The supervisor observes; it never claims, dispatches, cancels, retries, decides or approves.
It runs in the foreground (`momotron supervise run`) for a bounded number of ticks, holds an
ownership lease with a monotonically increasing fencing token, and records at most these
actions, each with an idempotent action ID, the expected ledger revision and the lease token:

* ``report``             — a health classification change (always allowed);
* ``request-checkpoint`` — a pending request the worker sees in ``progress show`` (an
  advertised mechanism, not an interrupt: a queued request never stops a running turn);
* ``escalate``           — ask a human (stall, budget exhausted, blocked work).

Only the ``act`` policy records ``request-checkpoint``/``escalate``; the default ``observe``
policy records reports only. Cancellation and recovery stay with the human verbs
(`adapter cancel`, `recover`); an ambiguous effect is never retried here.

Health per attempt (``healthy``/``quiet``/``stalled``/``blocked``/``unknown``):

* ``blocked`` — interrupted attempt, blocked node or open human question;
* ``unknown`` — no progress telemetry at all (a live process alone is not progress), or the
  clock moved backwards / jumped beyond ``max_gap`` since the previous tick;
* otherwise from the time since the last asserted or verified event: ``healthy`` up to
  ``quiet_after``, ``quiet`` up to ``stall_after``, then ``stalled`` — but only while liveness
  (heartbeats or other events) shows the worker reporting; with no liveness since the last
  progress it is ``unknown`` (missing telemetry is not proof of a stall).
"""

from __future__ import annotations

import datetime as _dt
import time
import uuid
from collections.abc import Callable

from .errors import MomoError

HEALTH = ("healthy", "quiet", "stalled", "blocked", "unknown")
ACTIONS = ("report", "request-checkpoint", "escalate")
POLICIES = ("observe", "act")
DEFAULTS = {
    "quiet_after": 300.0,
    "stall_after": 900.0,
    "lease_ttl": 60.0,
    "max_gap": 600.0,
    "attempt_seconds": None,
}
KEEP_REPORTS = 100


def _epoch(stamp: str | None) -> float | None:
    if not stamp:
        return None
    return _dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def _sup(state: dict) -> dict:
    return state.setdefault(
        "supervision",
        {
            "lease": None,
            "token": 0,
            "stop_requested": False,
            "actions": {},
            "reports": [],
            "last_tick": None,
            "health": {},
            "checkpoint_requests": {},
        },
    )


# ------------------------------------------------------------------ lease / fencing


def acquire(bundle, owner: str, now: float, ttl: float = DEFAULTS["lease_ttl"]) -> dict:
    """Take the lease when it is free, expired or already ours; every new holder gets a higher
    fencing token, so actions from a previous (dead or partitioned) owner are rejected."""
    if not owner or not owner.strip():
        raise MomoError("argument-missing", "a supervisor needs an --owner name")

    def mut(state):
        sup = _sup(state)
        lease = sup["lease"]
        if lease and lease["owner"] != owner and lease["expires"] > now:
            raise MomoError(
                "supervisor-busy",
                f"supervision is leased to {lease['owner']} until {lease['expires']}",
                owner=lease["owner"],
            )
        if lease and lease["owner"] == owner and lease["expires"] > now:
            lease["expires"] = now + ttl
            return dict(lease)
        sup["token"] += 1
        sup["lease"] = {"owner": owner, "token": sup["token"], "acquired": now, "expires": now + ttl}
        return dict(sup["lease"])

    _, out = bundle.ledger().transact(mut, event=f"supervision lease for {owner}")
    return out


def _check_lease(sup: dict, token: int, now: float) -> None:
    lease = sup["lease"]
    if not lease or lease["token"] != token:
        raise MomoError("supervisor-fenced", f"lease token {token} is no longer current")
    if lease["expires"] <= now:
        raise MomoError("supervisor-fenced", f"lease token {token} has expired")


def release(bundle, token: int) -> None:
    def mut(state):
        sup = _sup(state)
        if sup["lease"] and sup["lease"]["token"] == token:
            sup["lease"] = None

    bundle.ledger().transact(mut, event="supervision lease released")


def request_stop(bundle) -> dict:
    def mut(state):
        _sup(state)["stop_requested"] = True
        return {"stop_requested": True}

    _, out = bundle.ledger().transact(mut, event="supervision stop requested")
    return out


# -------------------------------------------------------------------- observation


def classify(state: dict, aid: str, now: float, cfg: dict, prev_tick: float | None) -> dict:
    att = state["attempts"][aid]
    run = state["runs"][att["run"]]
    node = run["nodes"][att["node"]]
    out = {"attempt": aid, "node": att["node"], "state": att["state"]}
    open_q = [
        q
        for q, v in ((state.get("planning") or {}).get("questions") or {}).items()
        if v["attempt"] == aid and v["status"] == "open"
    ]
    if att["state"] == "interrupted" or node["state"] == "blocked" or open_q:
        return dict(out, health="blocked", why="interrupted, blocked or awaiting a human answer")
    if prev_tick is not None and (now < prev_tick or now - prev_tick > cfg["max_gap"]):
        return dict(out, health="unknown", why="clock moved backwards or jumped; re-baselining")
    slot = (state.get("progress") or {}).get(aid) or {}
    marks = [_epoch((slot.get(k) or {}).get("at")) for k in ("asserted", "verified")]
    marks = [m for m in marks if m is not None]
    started = _epoch(att.get("claimed_at") or (att.get("receipt") or {}).get("recorded_at"))
    budget = cfg.get("attempt_seconds")
    if budget and started is not None and now - started > budget:
        out["budget_exhausted"] = True
    if not marks:
        return dict(
            out, health="unknown", why="no progress telemetry (process liveness alone is not progress)"
        )
    last = max(marks)
    idle = now - last
    out["idle_seconds"] = round(idle, 3)
    if idle <= cfg["quiet_after"]:
        return dict(out, health="healthy", why="recent asserted or verified progress")
    if idle <= cfg["stall_after"]:
        return dict(out, health="quiet", why="no new progress yet; within the stall budget")
    alive = _epoch((slot.get("liveness") or {}).get("at"))
    if alive is None or alive <= last:
        return dict(out, health="unknown", why="no progress and no liveness since; telemetry missing")
    return dict(out, health="stalled", why="reporting liveness without progress beyond the stall budget")


def observe(state: dict, now: float, cfg: dict) -> list[dict]:
    prev = (state.get("supervision") or {}).get("last_tick")
    out = []
    for aid, att in state["attempts"].items():
        run = state["runs"].get(att["run"]) or {}
        if run.get("status") != "active":
            continue
        if att["state"] in ("running", "interrupted"):
            out.append(classify(state, aid, now, cfg, prev))
    return out


# -------------------------------------------------------------------------- actions


def apply_action(
    bundle,
    token: int,
    action_id: str,
    kind: str,
    attempt: str | None,
    now: float,
    expected_revision: int | None = None,
    detail: dict | None = None,
) -> dict:
    """Record one fenced, idempotent supervisor action. Re-applying an action ID returns the
    first record unchanged; a stale token or ledger revision is rejected."""
    if kind not in ACTIONS:
        raise MomoError("supervisor-action-invalid", f"unknown action {kind!r}; allowed: {list(ACTIONS)}")

    def mut(state):
        sup = _sup(state)
        if action_id in sup["actions"]:
            return dict(sup["actions"][action_id], idempotent=True)
        _check_lease(sup, token, now)
        rec = {
            "id": action_id,
            "kind": kind,
            "attempt": attempt,
            "token": token,
            "at": now,
            "revision": state["revision"] + 1,
            "detail": detail or {},
        }
        if kind == "request-checkpoint":
            if not attempt or state["attempts"].get(attempt, {}).get("state") != "running":
                raise MomoError(
                    "supervisor-action-invalid", "a checkpoint is requested only from a running attempt"
                )
            sup["checkpoint_requests"][attempt] = {"action": action_id, "at": now}
        sup["actions"][action_id] = rec
        return rec

    _, out = bundle.ledger().transact(mut, expected_revision, event=f"supervisor {kind} {action_id}")
    return out


def tick(bundle, token: int, now: float, cfg: dict, policy: str = "observe") -> dict:
    """One observation. Records reports only for changed health; under ``act`` also records
    escalations/checkpoint requests, each with a deterministic action ID (idempotent)."""
    state = bundle.ledger().read()
    rev = state["revision"]
    sup = state.get("supervision") or {}
    _check_lease(sup or {"lease": None}, token, now)
    results = observe(state, now, cfg)
    actions = []
    known = sup.get("health") or {}

    def mut(st):
        s = _sup(st)
        _check_lease(s, token, now)
        changed = []
        for r in results:
            if known.get(r["attempt"]) != r["health"]:
                s["health"][r["attempt"]] = r["health"]
                changed.append(r)
        if changed:
            s["reports"] = (s["reports"] + [{"at": now, "token": token, "results": changed}])[-KEEP_REPORTS:]
        s["last_tick"] = now
        return changed

    # a concurrent ledger change between read and write makes this tick's view stale: retry next tick
    try:
        _, changed = bundle.ledger().transact(mut, rev, event="supervision tick", skip_if_unchanged=False)
    except MomoError as e:
        if e.code == "revision-conflict":
            return {"results": results, "changed": [], "actions": [], "stale": True}
        raise
    if policy == "act":
        for r in changed:
            aid, h = r["attempt"], r["health"]
            if h in ("stalled", "blocked") or r.get("budget_exhausted"):
                kind = "escalate"
            elif h == "quiet":
                kind = "request-checkpoint"
            else:
                continue
            action_id = f"{kind}:{aid}:{h}:{token}"
            try:
                actions.append(apply_action(bundle, token, action_id, kind, aid, now, detail=r))
            except MomoError as e:
                actions.append({"id": action_id, "rejected": e.code})
    return {"results": results, "changed": changed, "actions": actions}


def supervise(
    bundle,
    owner: str,
    ticks: int,
    interval: float = 30.0,
    policy: str = "observe",
    cfg: dict | None = None,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """Bounded foreground loop. Stops on ``request_stop``, lease loss or after ``ticks``."""
    if policy not in POLICIES:
        raise MomoError("argument-invalid", f"policy must be one of {list(POLICIES)}")
    cfg = {**DEFAULTS, **(cfg or {})}
    lease = acquire(bundle, owner, clock(), cfg["lease_ttl"])
    token, last, done, why = lease["token"], None, 0, "ticks"
    try:
        for i in range(ticks):
            now = clock()
            if (bundle.ledger().read().get("supervision") or {}).get("stop_requested"):
                why = "stop requested"  # consumed: the next `supervise run` resumes
                bundle.ledger().transact(
                    lambda st: _sup(st).update(stop_requested=False), event="supervision stopped on request"
                )
                break
            try:
                acquire(bundle, owner, now, cfg["lease_ttl"])  # renew; fails if taken over
                last = tick(bundle, token, now, cfg, policy)
            except MomoError as e:
                if e.code in ("supervisor-busy", "supervisor-fenced"):
                    why = f"lease lost ({e.code})"
                    break
                raise
            done += 1
            if i + 1 < ticks:
                sleep(interval)
    finally:
        release(bundle, token)
    return {"owner": owner, "token": token, "ticks": done, "stopped": why, "last": last}


def status_view(state: dict) -> dict:
    sup = state.get("supervision") or {}
    return {
        "lease": sup.get("lease"),
        "token": sup.get("token", 0),
        "health": sup.get("health", {}),
        "stop_requested": sup.get("stop_requested", False),
        "reports": (sup.get("reports") or [])[-10:],
        "actions": list((sup.get("actions") or {}).values())[-20:],
        "checkpoint_requests": sup.get("checkpoint_requests", {}),
    }


def new_owner() -> str:
    return f"supervisor-{uuid.uuid4().hex[:8]}"
