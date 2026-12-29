"""A single attempt-bound operator hold. Only guarded execute may inspect live artifacts."""

import contextlib
import hashlib
import json
import os
import re

from . import graph_tools as T
from . import worker_deadline as W
from .errors import MomoError

HOLD = (
    "Preserve edits and investigate worker and tool effects. Keep this run parked for an operator decision."
)
RESTORE = (
    " Preserve edits first. If independently verified bytes can be restored safely, restore them, "
    "verify the same run with graph resume, then explicitly recheck with graph execute."
)
REASONS = {
    "uncertain-tool-effects": ("missing", "tool-submission"),
    "missing-launch": ("missing", "worker-start"),
    "missing-completion": ("missing", "worker-completion.json"),
    "missing-deadline": ("missing", "worker-deadline.json"),
    "missing-result": ("missing", "result.json"),
    "missing-packet": ("missing", "packet.json"),
    "completion-mismatch": ("mismatched", "worker-completion.json"),
    "launch-mismatch": ("mismatched", "worker-deadline.json"),
    "result-mismatch": ("mismatched", "result.json"),
    "packet-mismatch": ("mismatched", "packet.json"),
    "release-unconfirmed": ("missing", "writer-release"),
    "submission-mismatch": ("mismatched", "pending.json"),
    "released-artifact-mismatch": ("mismatched", "released-artifacts"),
    "formatted-artifact-mismatch": ("mismatched", "formatted-artifacts"),
    "recovery-unverified": ("mismatched", "recovery-evidence"),
}


def _binding(run, doc):
    attempt = doc.get("dispatch_attempt")
    if not isinstance(attempt, str) or not re.fullmatch("[0-9a-f]{64}", attempt):
        return None
    pin = (doc.get("worker_starts") or {}).get(attempt) or {}
    if not isinstance(pin, dict):
        pin = {}
    claim = doc.get("dispatch_claim") or {}
    if not isinstance(claim, dict) or claim.get("attempt") != attempt:
        claim = {}
    owner = claim.get("owner") or (doc.get("current") or {}).get("owner")
    if not isinstance(owner, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", owner):
        owner = None
    launch = pin.get("native_launch") or pin.get("agent_launch") or claim.get("launch")
    return dict(
        run=run.run_id,
        store_uuid=run.meta["store"]["store_uuid"],
        owner=owner,
        attempt=attempt,
        launch=launch if isinstance(launch, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", launch) else None,
        binding=hashlib.sha256(T.canonical([pin, claim])).hexdigest(),
    )


def _record(run):
    return run.path / "controller" / "worker-recovery.json"


def _decision(identity, reason):
    state, evidence = REASONS[reason]
    action = HOLD + (
        RESTORE if reason in ("released-artifact-mismatch", "formatted-artifact-mismatch") else ""
    )
    return {
        **identity,
        "decision": "hold",
        "reason": reason,
        "evidence": {state: [evidence]},
        "next_action": action,
    }


def session(run, role):
    path = run.path / "sessions" / f"{role}.json"
    if path.parent.is_symlink():
        return None
    try:
        record = json.loads(W.read_record(path))
        return record if isinstance(record, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


def held(run, doc):
    """Regenerate display text from the allowlist. A receipt never supplies instructions."""
    identity = _binding(run, doc)
    if not identity:
        return None
    path = _record(run)
    if path.parent.is_symlink():
        return _decision(identity, "recovery-unverified")
    try:
        row = json.loads(W.read_record(path, 4096))
        if not isinstance(row, dict) or row != _decision(identity, row["reason"]):
            return _decision(identity, "recovery-unverified")
        return row
    except FileNotFoundError:
        return None
    except (KeyError, TypeError, OSError, ValueError, RecursionError):
        return _decision(identity, "recovery-unverified")


def view(run, doc, progress):
    if not progress:
        return None
    if progress.get("reason") in ("dispatch-running", "surviving-dispatch", "orphan-worker"):
        return {"decision": "wait", **{k: progress[k] for k in ("owner", "attempt", "reason", "next_action")}}
    if decision := held(run, doc):
        return decision
    identity = _binding(run, doc)
    if identity and progress.get("reason") != "completion-awaiting-validation":
        directory = run.path / "attempts" / identity["attempt"]
        if directory.is_symlink() or directory.parent.is_symlink():
            return _decision(identity, "recovery-unverified")
        if progress.get("reason") == "uncertain-tool-effects":
            return _decision(identity, "uncertain-tool-effects")
        if identity["attempt"] not in (doc.get("worker_starts") or {}):
            return _decision(identity, "missing-launch")
        if not os.path.lexists(directory / "worker-completion.json"):
            return _decision(identity, "missing-completion")
    return None


def _validate(pl, doc, directory):
    """Caller holds launch, controller and attempt exclusion, in that order."""
    from . import graph_execute as X

    attempt = directory.name
    starts = doc.get("worker_starts") or {}
    claim = doc.get("dispatch_claim")
    if isinstance(claim, dict) and claim.get("attempt") == attempt and claim.get("tool"):
        return "uncertain-tool-effects"
    if attempt not in starts:
        return "missing-launch"
    try:
        X._bound_packet(pl.run, attempt, doc=doc)
    except MomoError:
        return "packet-mismatch"
    for filename, reason in (
        ("worker-deadline.json", "missing-deadline"),
        ("worker-completion.json", "missing-completion"),
        ("packet.json", "missing-packet"),
        ("result.json", "missing-result"),
    ):
        if not os.path.lexists(directory / filename):
            return reason
    try:
        data = json.loads(W.read_record(directory / "worker-deadline.json"))
    except (OSError, ValueError, RecursionError):
        return "recovery-unverified"
    if not isinstance(data, dict) or not data.get("released"):
        return "release-unconfirmed"
    if (
        W.read_record(directory / "worker-completion.json")
        != json.dumps(W.native_proof(data), sort_keys=True).encode()
    ):
        return "completion-mismatch"
    for filename, key, reason in (
        ("packet.json", "packet_sha256", "packet-mismatch"),
        ("result.json", "terminal_sha256", "result-mismatch"),
    ):
        if hashlib.sha256(W.read_record(directory / filename, 16 * 1024 * 1024)).hexdigest() != data[key]:
            return reason
    pending = directory / "pending.json"
    try:
        clock = W.Deadline(
            pl.run, attempt, directory, contextlib.nullcontext, lambda _: doc, X._write_controller_doc
        )
        if not clock.data or not W.independent(clock.data):
            return "missing-launch"
    except MomoError as exc:
        if exc.detail.get("evidence") == "released-artifact-mismatch":
            return "released-artifact-mismatch"
        return "launch-mismatch"
    if os.path.lexists(pending):
        try:
            record = json.loads(W.read_record(pending, 16 * 1024 * 1024))
        except (OSError, ValueError, RecursionError):
            return "recovery-unverified"
        if not isinstance(record, dict) or record.get("attempt") != attempt:
            return "submission-mismatch"
        X.verify_submission(pl, record)
        if record["kind"] == "complete":
            try:
                X._check_worker_acceptance(pl, record)
            except MomoError as exc:
                if exc.detail.get("evidence") == "formatted-artifact-mismatch":
                    return "formatted-artifact-mismatch"
                raise
    return None


def preflight(pl, doc):
    """Under launch exclusion and controller lock, authorize only verified recovery."""
    from . import graph_execute as X

    run = pl.run
    identity = _binding(run, doc)
    if not identity:
        return None
    attempt = identity["attempt"]
    directory = run.path / "attempts" / attempt
    progress = W.activity(run, doc, False)
    if progress and progress["reason"] in ("dispatch-running", "surviving-dispatch", "orphan-worker"):
        return {
            "result": "in-progress",
            "message": f"inspect attempt {attempt} with graph observe while the writer finishes",
            "reason": progress["reason"],
            "dispatch": progress,
            "recovery": view(run, doc, progress),
            "attempt": attempt,
        }
    marker = _record(run)
    if not progress and not held(run, doc):
        return None
    try:
        if directory.is_symlink() or directory.parent.is_symlink():
            raise ValueError
        with X._exclusive_lock(directory, blocking=False):
            reason = _validate(pl, doc, directory)
    except BlockingIOError:
        return {"result": "in-progress", "reason": "dispatch-running", "attempt": attempt}
    except MomoError as exc:
        if exc.code in ("store-busy", "unknown-write"):
            raise
        reason = "submission-mismatch"
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        reason = "recovery-unverified"
    if not reason:
        if marker.parent.is_symlink():
            reason = "recovery-unverified"
        else:
            marker.unlink(missing_ok=True)
            return None
    decision = _decision(identity, reason)
    if not marker.parent.is_symlink() and held(run, doc) != decision:
        T._write_json(marker, decision)
    return {
        "result": "blocked-human",
        "message": f"inspect attempt {attempt}: recovery on hold",
        "attempt": attempt,
        "reason": reason,
        "recovery": decision,
        "dispatch": {**progress, **decision},
        "interventions": [],
    }
