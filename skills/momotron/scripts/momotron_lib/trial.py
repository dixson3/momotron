"""Budgeted live-trial harness (REQ-MOMO-019). This module makes no model calls.

It gives the live evaluator durable, runner-owned bookkeeping in the shape the plan's frozen
``check-evidence.py trial`` mode reads (``state["trial_authorizations"][id]``):

* **activate** copies the operator's approved ``authorize-live`` gate evidence (a JSON object)
  into the ledger once, with ``activated_at`` and a fixed ``deadline``. Re-activation returns the
  same record; a different object under the same ID is refused. Nothing ever resets or refunds.
* **reserve** counts one model prompt *before* it is sent, under the ledger lock, so concurrent
  callers can never exceed the prompt limit. A reservation is never released: an uncertain send
  stays spent. New reservations stop at the prompt limit, the deadline, an attempt's active-time
  limit, or a monetary limit without cost telemetry.
* **segments** record per-attempt ``active``/``suspended`` intervals; human wait is suspended time,
  which still consumes the overall deadline.
* **child decisions**: a worker may only *request* a decision for a child bundle gate; the parent
  attempt is suspended. Only the operator verb (``momotron trial decide --actor <human>``) resolves
  it, with the candidate digest the request named; stale, duplicate-conflicting, non-human and
  timed-out replies are refused. The model worker is given no access to that verb's mutation.
* **manifest** writes ``trial.json`` + ``authorization.json``: prompt count from reservations,
  elapsed time from the stored activation, verdict FAIL on any budget breach, INCONCLUSIVE when
  smoke or any of the six fixture runs is not PASS.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from . import ledger as L
from .errors import MomoError

GATE = "evaluation/authorize-live"
AUTH_SCHEMA = "supervised-live-authorization/1"
POLICIES = ("fresh-per-attempt", "persistent-group", "bounded-group")
CEILING = {"prompts": 24, "seconds": 2700, "attempt_seconds": 600}


def _human(actor: str | None) -> bool:
    from .runner import is_human

    return is_human(actor)


def validate_authorization(doc) -> dict:
    if not isinstance(doc, dict) or doc.get("schema") != AUTH_SCHEMA:
        raise MomoError("trial-authorization-invalid", f"gate evidence must be a {AUTH_SCHEMA} JSON object")
    for k in ("id", "actor", "model_id"):
        if not isinstance(doc.get(k), str) or not doc[k].strip():
            raise MomoError("trial-authorization-invalid", f"authorization lacks {k}")
    fx = doc.get("fixture_ids")
    if not isinstance(fx, list) or len(fx) != 2 or len(set(fx)) != 2:
        raise MomoError("trial-authorization-invalid", "exactly two distinct fixture_ids are required")
    lim = doc.get("limits")
    if not isinstance(lim, dict):
        raise MomoError("trial-authorization-invalid", "authorization lacks limits")
    for k, hi in CEILING.items():
        v = lim.get(k)
        if not isinstance(v, int) or isinstance(v, bool) or not 0 < v <= hi:
            raise MomoError(
                "trial-authorization-invalid", f"limits.{k} must be an integer in 1..{hi} (lower wins)"
            )
    if "cost" in lim and not (isinstance(lim["cost"], (int, float)) and lim["cost"] > 0):
        raise MomoError("trial-authorization-invalid", "limits.cost must be positive when given")
    return doc


def gate_authorization(state: dict, run_id: str) -> dict:
    node = ((state["runs"].get(run_id) or {}).get("nodes") or {}).get(GATE) or {}
    gate = node.get("gate")
    if not gate or gate.get("outcome") != "approve":
        raise MomoError("trial-not-authorized", f"{GATE} has not been approved by an operator")
    try:
        auth = json.loads(gate["evidence"])
    except (TypeError, json.JSONDecodeError):
        raise MomoError("trial-authorization-invalid", "gate evidence is not JSON") from None
    validate_authorization(auth)
    if auth["actor"] != gate["actor"]:
        raise MomoError("trial-authorization-invalid", "authorization actor differs from the gate actor")
    return auth


def _rec(state: dict, auth_id: str) -> dict:
    rec = (state.get("trial_authorizations") or {}).get(auth_id)
    if rec is None:
        raise MomoError("trial-not-activated", f"trial authorization {auth_id!r} is not activated")
    return rec


def activate(bundle, run_id: str, now: float) -> dict:
    def mut(state):
        auth = gate_authorization(state, run_id)
        tas = state.setdefault("trial_authorizations", {})
        cur = tas.get(auth["id"])
        if cur is not None:
            if cur["authorization"] != auth:
                raise MomoError(
                    "trial-authorization-conflict", "a different authorization already uses this id"
                )
            return cur
        rec = {
            "authorization": auth,
            "run": run_id,
            "activated_at": now,
            "deadline": now + auth["limits"]["seconds"],
            "reservations": {},
            "attempts": {},
            "child_decisions": [],
            "pending_child": {},
            "cost_available": False if "cost" in auth["limits"] else None,
            "cost_total": None,
        }
        tas[auth["id"]] = rec
        return rec

    _, out = bundle.ledger().transact(mut, event="trial authorization activated")
    return out


def active_seconds(attempt: dict) -> float:
    return sum(s["end"] - s["start"] for s in attempt.get("segments", []) if s["kind"] == "active")


def reserve(bundle, auth_id: str, reservation_id: str, attempt_id: str, kind: str, now: float) -> dict:
    """Count one prompt before it is sent. Idempotent by reservation ID; never refunded."""

    def mut(state):
        rec = _rec(state, auth_id)
        if reservation_id in rec["reservations"]:
            return dict(rec["reservations"][reservation_id], idempotent=True)
        lim = rec["authorization"]["limits"]
        if len(rec["reservations"]) >= lim["prompts"]:
            raise MomoError("trial-budget-exhausted", f"prompt limit {lim['prompts']} reached")
        if now >= rec["deadline"]:
            raise MomoError("trial-deadline", "the authorization deadline has passed; no new model calls")
        if "cost" in lim and rec.get("cost_available") is not True:
            raise MomoError(
                "trial-cost-telemetry-unavailable", "a monetary limit needs cost telemetry before launch"
            )
        att = rec["attempts"].setdefault(
            attempt_id, {"segments": [], "accounting_complete": False, "reason": "attempt still open"}
        )
        if active_seconds(att) >= lim["attempt_seconds"]:
            raise MomoError(
                "trial-attempt-time", f"{attempt_id} used its {lim['attempt_seconds']} s active time"
            )
        r = {"id": reservation_id, "attempt_id": attempt_id, "kind": kind, "at": now}
        rec["reservations"][reservation_id] = r
        return r

    _, out = bundle.ledger().transact(mut, event=f"trial reservation {reservation_id}")
    return out


def add_segment(bundle, auth_id: str, attempt_id: str, kind: str, start: float, end: float) -> None:
    if kind not in ("active", "suspended") or end < start:
        raise MomoError("trial-segment-invalid", "segment kind must be active|suspended with end >= start")

    def mut(state):
        rec = _rec(state, auth_id)
        att = rec["attempts"].setdefault(
            attempt_id, {"segments": [], "accounting_complete": False, "reason": "attempt still open"}
        )
        prev = att["segments"][-1]["end"] if att["segments"] else rec["activated_at"]
        if start < prev:
            raise MomoError("trial-segment-invalid", "segments must be ordered and non-overlapping")
        att["segments"].append({"kind": kind, "start": start, "end": end})

    bundle.ledger().transact(mut, event=f"trial segment {attempt_id} {kind}")


def complete_attempt(bundle, auth_id: str, attempt_id: str) -> None:
    def mut(state):
        att = _rec(state, auth_id)["attempts"][attempt_id]
        att["accounting_complete"] = True
        att.pop("reason", None)

    bundle.ledger().transact(mut, event=f"trial accounting complete {attempt_id}")


def record_cost(bundle, auth_id: str, total: float | None, reason: str | None = None) -> None:
    def mut(state):
        rec = _rec(state, auth_id)
        if total is None:
            rec.update(cost_available=False, cost_unavailable_reason=reason or "no cost telemetry")
        else:
            rec.update(cost_available=True, cost_total=total)

    bundle.ledger().transact(mut, event="trial cost recorded")


# ------------------------------------------------------------------ child decisions


def request_child_decision(
    bundle,
    auth_id: str,
    request_id: str,
    parent_attempt: str,
    child_bundle: str,
    gate: str,
    packet: str,
    candidate_digest: str,
    requested: str,
    now: float,
    timeout: float = 1800.0,
) -> dict:
    """A worker asks for an operator decision on a child gate; the parent attempt is suspended."""

    def mut(state):
        rec = _rec(state, auth_id)
        if request_id in rec["pending_child"] or any(
            d["request_id"] == request_id for d in rec["child_decisions"]
        ):
            return rec["pending_child"].get(request_id) or {"request_id": request_id, "idempotent": True}
        req = {
            "request_id": request_id,
            "parent_attempt": parent_attempt,
            "child_bundle": child_bundle,
            "gate": gate,
            "packet": packet,
            "candidate_digest": candidate_digest,
            "requested": requested,
            "at": now,
            "expires": now + timeout,
            "status": "pending",
        }
        rec["pending_child"][request_id] = req
        return req

    _, out = bundle.ledger().transact(mut, event=f"trial child decision requested {request_id}")
    return out


def resolve_child_decision(
    bundle,
    auth_id: str,
    request_id: str,
    outcome: str,
    actor: str,
    evidence: str,
    candidate_digest: str,
    now: float,
) -> dict:
    """Operator-only: record the decision; the parent resumes with it."""
    if not _human(actor):
        raise MomoError("human-required", "child gate decisions are recorded by a named human operator")
    if not evidence or not evidence.strip():
        raise MomoError("evidence-required", "a child decision needs --evidence")

    def mut(state):
        rec = _rec(state, auth_id)
        done = next((d for d in rec["child_decisions"] if d["request_id"] == request_id), None)
        if done is not None:
            if done["outcome"] == outcome and done["candidate_digest"] == candidate_digest:
                return dict(done, idempotent=True)
            raise MomoError(
                "trial-decision-conflict", f"{request_id} was already decided {done['outcome']!r}"
            )
        req = rec["pending_child"].get(request_id)
        if req is None:
            raise MomoError("trial-decision-unknown", f"no pending child decision {request_id!r}")
        if now > req["expires"]:
            req["status"] = "timed-out"
            raise MomoError("trial-decision-timeout", f"{request_id} expired; the parent must re-request it")
        if candidate_digest != req["candidate_digest"]:
            raise MomoError(
                "trial-decision-stale", "the reply names a different candidate digest than the request"
            )
        d = {
            "request_id": request_id,
            "parent_attempt": req["parent_attempt"],
            "child_bundle": req["child_bundle"],
            "gate": req["gate"],
            "candidate_digest": candidate_digest,
            "outcome": outcome,
            "actor": actor,
            "evidence": evidence,
            "at": now,
        }
        rec["child_decisions"].append(d)
        del rec["pending_child"][request_id]
        return d

    try:
        _, out = bundle.ledger().transact(mut, event=f"trial child decision {request_id} by {actor}")
    except MomoError as e:
        if e.code == "trial-decision-timeout":  # persist the timeout, then report it
            bundle.ledger().transact(
                lambda s: _rec(s, auth_id)["pending_child"][request_id].update(status="timed-out")
            )
        raise
    return out


# ------------------------------------------------------------------ fixtures and manifest


def tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in Path(root).rglob("*") if p.is_file()):
        h.update(f"{f.relative_to(root).as_posix()}\0{hashlib.sha256(f.read_bytes()).hexdigest()}\n".encode())
    return h.hexdigest()


def prepare_fixture(source: Path, dest: Path) -> dict:
    """Recreate a disposable fixture from immutable inputs; never reuses or resets an existing tree."""
    source, dest = Path(source), Path(dest)
    if dest.exists():
        raise MomoError("trial-fixture-exists", f"{dest} exists; fixtures are recreated in a new directory")
    want = tree_digest(source)
    shutil.copytree(source, dest)
    if tree_digest(dest) != want:
        raise MomoError("trial-fixture-copy", "fixture copy does not match its inputs")
    return {"fixture_input_digest": want, "path": str(dest)}


def not_run(fixture_ids: list[str], reason: str) -> list[dict]:
    return [
        {"policy": p, "runs": [{"fixture_id": f, "status": "NOT_RUN", "reason": reason} for f in fixture_ids]}
        for p in POLICIES
    ]


def write_manifest(
    bundle,
    auth_id: str,
    artifact_dir: Path,
    ended_at: float,
    smoke: dict,
    arms: list[dict],
    checks: list[dict],
    violations: list[str] | None = None,
    summary: str = "",
) -> dict:
    state = bundle.ledger().read()
    rec = _rec(state, auth_id)
    lim = rec["authorization"]["limits"]
    violations = list(violations or [])
    if len(rec["reservations"]) > lim["prompts"]:
        violations.append(f"prompt limit exceeded: {len(rec['reservations'])} > {lim['prompts']}")
    if ended_at > rec["deadline"]:
        violations.append(f"deadline overrun by {ended_at - rec['deadline']:.0f} s")
    for aid, att in rec["attempts"].items():
        if att.get("accounting_complete") and active_seconds(att) > lim["attempt_seconds"]:
            violations.append(f"{aid} active time {active_seconds(att):.0f} s > {lim['attempt_seconds']} s")
    runs = [r for a in arms for r in a["runs"]]
    if violations:
        verdict = "FAIL"
    elif (
        smoke.get("status") == "PASS"
        and len(runs) == 6
        and all(r["status"] == "PASS" for r in runs)
        and all(c["exit_code"] == 0 for c in checks)
    ):
        verdict = "PASS"
    elif any(r["status"] == "FAIL" for r in runs) or smoke.get("status") == "FAIL":
        verdict = "FAIL"
    else:
        verdict = "INCONCLUSIVE"
    artifact_dir = Path(artifact_dir)
    artifact_dir.mkdir(parents=True, exist_ok=True)
    (artifact_dir / "authorization.json").write_text(json.dumps(rec["authorization"], indent=1))
    doc = {
        "schema": "supervised-execution-evidence/2",
        "summary": summary
        or f"trial {auth_id}: {verdict}; illustrative small sample, not proof of improvement",
        "verdict": verdict,
        "checks": checks,
        "authorization": "authorization.json",
        "prompt_count": len(rec["reservations"]),
        "ended_at": ended_at,
        "elapsed_seconds": ended_at - rec["activated_at"],
        "violations": violations,
        "smoke": smoke,
        "arms": arms,
    }
    L.atomic_write(artifact_dir / "trial.json", (json.dumps(doc, indent=1) + "\n").encode())
    return doc


def status_view(state: dict) -> dict:
    out = {}
    for aid, rec in (state.get("trial_authorizations") or {}).items():
        lim = rec["authorization"]["limits"]
        out[aid] = {
            "model_id": rec["authorization"]["model_id"],
            "prompts_reserved": len(rec["reservations"]),
            "prompt_limit": lim["prompts"],
            "deadline": rec["deadline"],
            "pending_child_decisions": [r for r in rec["pending_child"].values() if r["status"] == "pending"],
            "child_decisions": len(rec["child_decisions"]),
        }
    return out
