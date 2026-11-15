"""Runner-owned structured progress (REQ-MOMO-015).

Workers never write the ledger: they call ``momotron progress emit``, which validates the event
and records it inside one ledger transaction under ``state["progress"][attempt]``. Three clocks
are kept apart and never inferred from each other:

* **liveness** — any accepted event (heartbeats included) proves only that something reported;
* **assertions** — milestone / check-result / question / blocker / checkpoint claims by the
  worker, recorded as claims, never as facts;
* **verified** — advanced only by the runner: an artifact it hashed inside the attempt's
  ``artifact_dir``, or acceptance checks it ran itself at ``submit``.

Events never change the definition digest, a node state, a decision or an approval.

Ordering: each attempt has a sequence starting at 1. ``seq == last + 1`` is appended; a
repeated ``seq`` with the same content (or a repeated ``event_id``) is an idempotent no-op;
a repeated ``seq`` with different content is ``progress-stale``; ``seq > last + 1`` is
``progress-gap`` (reordered or lost emission, never silently accepted). Concurrent emitters are
serialized by the ledger lock, so exactly one wins each sequence number.

Retention: at most ``KEEP`` events stay inline; older ones move to an immutable blob whose path
is kept in ``archives`` (the audit link), so views stay bounded and nothing is lost.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from . import ledger as L
from .errors import MomoError

KINDS = ("heartbeat", "milestone", "check-result", "question", "blocker", "checkpoint")
FIELDS = {
    "message": str,
    "name": str,
    "artifact": str,
    "log": str,
    "argv": list,
    "exit_code": int,
    "passed": bool,
}
MAX_STR = 500
MAX_PAYLOAD = 4096
MAX_ARGV = 32
KEEP = 200
SECRET = re.compile(
    r"(?i)(bearer\s+\S+|\b(sk|pk|rk)-[A-Za-z0-9_-]{8,}|AKIA[0-9A-Z]{16}|"
    r"\b[A-Za-z_]*(token|secret|password|api[_-]?key)\s*[=:]\s*\S+)"
)


def _redact(value: Any) -> Any:
    if isinstance(value, str):
        return SECRET.sub("[redacted]", value)[:MAX_STR]
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


def validate_payload(kind: str, payload: Any) -> dict:
    if kind not in KINDS:
        raise MomoError("progress-invalid", f"unknown event kind {kind!r}; expected one of {list(KINDS)}")
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise MomoError("progress-invalid", "event data must be a JSON object")
    extra = sorted(set(payload) - set(FIELDS))
    if extra:
        raise MomoError(
            "progress-invalid", f"event fields {extra} are not allowed (allowed: {sorted(FIELDS)})"
        )
    for k, v in payload.items():
        want = FIELDS[k]
        if want is int and isinstance(v, bool) or not isinstance(v, want):
            raise MomoError("progress-invalid", f"event field {k!r} must be {want.__name__}")
        if k == "argv" and (len(v) > MAX_ARGV or not all(isinstance(a, str) for a in v)):
            raise MomoError("progress-invalid", f"argv must be at most {MAX_ARGV} strings")
    if len(json.dumps(payload)) > MAX_PAYLOAD:
        raise MomoError("progress-invalid", f"event data exceeds {MAX_PAYLOAD} bytes")
    return {k: _redact(v) for k, v in payload.items()}


def _slot(state: dict, aid: str) -> dict:
    return state.setdefault("progress", {}).setdefault(
        aid,
        {
            "seq": 0,
            "events": [],
            "event_ids": [],
            "archives": [],
            "heartbeats": 0,
            "liveness": None,
            "asserted": None,
            "verified": None,
        },
    )


def _fingerprint(kind: str, data: dict) -> str:
    return hashlib.sha256(json.dumps([kind, data], sort_keys=True).encode()).hexdigest()


def _verify_artifact(bundle, aid: str, rel: str) -> dict:
    """Hash an artifact that must lie inside this attempt's artifact_dir."""
    root = (L.attempt_dir(bundle.path, aid) / "artifacts").resolve()
    path = (root / rel).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise MomoError(
            "progress-invalid", f"artifact {rel!r} is not a file inside the attempt's artifact_dir"
        )
    return {"artifact": rel, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def emit(
    bundle,
    aid: str,
    kind: str,
    payload: Any = None,
    seq: int | None = None,
    event_id: str | None = None,
    definition_digest: str | None = None,
) -> dict:
    """Record one worker-reported event for a running attempt (see module docstring)."""
    data = validate_payload(kind, payload)
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        raise MomoError("progress-invalid", "--seq must be a positive integer")
    fp = _fingerprint(kind, data)
    # Artifact verification reads files, so do it before taking the ledger lock.
    proof = _verify_artifact(bundle, aid, data["artifact"]) if data.get("artifact") else None

    def mut(state):
        att = L.attempt(state, aid)
        run = state["runs"][att["run"]]
        if att["state"] != "running" or run["status"] != "active":
            raise MomoError(
                "progress-stale-attempt",
                f"{aid} is {att['state']} (run {run['status']}); progress is accepted only from a running attempt",
            )
        if definition_digest is not None and definition_digest != run["digest"]:
            raise MomoError(
                "progress-wrong-identity", "the event names a different definition/workflow digest"
            )
        slot = _slot(state, aid)
        if event_id and event_id in slot["event_ids"]:
            return {"attempt": aid, "seq": slot["seq"], "duplicate": True}
        if seq <= slot["seq"]:
            prior = next((e for e in slot["events"] if e["seq"] == seq), None)
            if prior is not None and prior["fingerprint"] == fp:
                return {"attempt": aid, "seq": slot["seq"], "duplicate": True}
            raise MomoError(
                "progress-stale",
                f"sequence {seq} was already used (last is {slot['seq']}); events are not rewritten",
            )
        if seq != slot["seq"] + 1:
            raise MomoError("progress-gap", f"expected sequence {slot['seq'] + 1}, got {seq}")
        at = L.now()
        slot["seq"] = seq
        slot["liveness"] = {"at": at, "seq": seq, "kind": kind}
        if event_id:
            slot["event_ids"] = (slot["event_ids"] + [event_id])[-KEEP:]
        if kind == "heartbeat":
            slot["heartbeats"] += 1  # counted, not stored: heartbeats alone are not progress
            return {"attempt": aid, "seq": seq, "recorded": "heartbeat"}
        ev = {"seq": seq, "kind": kind, "at": at, "data": data, "fingerprint": fp, "source": "worker"}
        if event_id:
            ev["event_id"] = event_id
        slot["events"].append(ev)
        slot["asserted"] = {"at": at, "seq": seq, "kind": kind, "name": data.get("name")}
        if proof:
            ev["verified"] = proof
            slot["verified"] = {"at": at, "seq": seq, "by": "artifact", **proof}
        if len(slot["events"]) > KEEP:
            old, slot["events"] = slot["events"][: KEEP // 2], slot["events"][KEEP // 2 :]
            ref = bundle.ledger().put_blob("progress", {"attempt": aid, "events": old})
            slot["archives"].append({"blob": ref, "first_seq": old[0]["seq"], "last_seq": old[-1]["seq"]})
        return {"attempt": aid, "seq": seq, "recorded": kind, "verified": bool(proof)}

    _, out = bundle.ledger().transact(mut, event=f"progress {kind} for {aid}")
    write_projection(bundle, aid)
    return out


def record_verified_checks(state: dict, aid: str, checks: list[dict]) -> None:
    """Called by the runner inside ``submit``: checks it ran itself are verified evidence."""
    if not checks:
        return
    slot = _slot(state, aid)
    at = L.now()
    summary = [{"name": c["name"], "passed": c["passed"], "exit": c.get("exit")} for c in checks]
    slot["events"].append(
        {"seq": None, "kind": "check-result", "at": at, "source": "runner", "data": {"checks": summary}}
    )
    if all(c["passed"] for c in checks):
        slot["verified"] = {"at": at, "by": "runner-checks", "checks": [c["name"] for c in checks]}


def view(state: dict, aid: str, limit: int = 20) -> dict:
    slot = (state.get("progress") or {}).get(aid)
    att = state["attempts"].get(aid)
    if att is None:
        raise MomoError("unknown-attempt", f"no attempt {aid!r}")
    # a supervisor's pending checkpoint request (REQ-MOMO-016): advertised here, never an interrupt
    req = ((state.get("supervision") or {}).get("checkpoint_requests") or {}).get(aid)
    if slot is None:
        return {
            "attempt": aid,
            "state": att["state"],
            "seq": 0,
            "liveness": None,
            "asserted": None,
            "verified": None,
            "heartbeats": 0,
            "events": [],
            "archives": [],
            "checkpoint_requested": req,
        }
    return {
        "checkpoint_requested": req,
        "attempt": aid,
        "state": att["state"],
        "seq": slot["seq"],
        "liveness": slot["liveness"],
        "asserted": slot["asserted"],
        "verified": slot["verified"],
        "heartbeats": slot["heartbeats"],
        "events": [
            {k: v for k, v in e.items() if k != "fingerprint"}
            for e in (slot["events"][-limit:] if limit > 0 else [])
        ],
        "events_inline": len(slot["events"]),
        "archives": slot["archives"],
    }


def write_projection(bundle, aid: str) -> None:
    """Non-authoritative ``progress.json`` beside the packet, rebuilt from the ledger; a crash
    between the transaction and this write loses only the projection, never the record."""
    v = view(bundle.ledger().read(), aid, limit=50)
    path = Path(L.attempt_dir(bundle.path, aid)) / "progress.json"
    L.atomic_write(path, (json.dumps(v, indent=1) + "\n").encode())
