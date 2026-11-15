"""Authoritative execution ledger: ``execution/state.json`` (REQ-MOMO-006).

One mutable store per bundle. Every mutation:

1. takes an exclusive ``fcntl.flock`` on ``execution/.lock``;
2. re-reads the current state;
3. checks the caller's expected revision, if supplied (``revision-conflict`` otherwise);
4. applies the mutation and increments ``revision``;
5. writes a temp file, fsyncs it, ``os.replace``s it over ``state.json`` and fsyncs the
   directory.

Packets and results are immutable, content-addressed blobs under ``execution/blobs/``.
"""

from __future__ import annotations

import contextlib
import copy
import datetime as _dt
import fcntl
import hashlib
import json
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .errors import MomoError

STATE_VERSION = 2
SUPPORTED_VERSIONS = (1, 2)  # 1 = pre-planning ledgers, upgraded in memory on read (REQ-MOMO-006.g)


def now() -> str:
    return _dt.datetime.now(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def initial_state(plan_id: str) -> dict:
    return {
        "schema_version": STATE_VERSION,
        "revision": 0,
        "plan_id": plan_id,
        "locked_digest": None,
        "planning": None,
        "approvals": [],
        "runs": {},
        "attempts": {},
        "decisions": {},
        "observations": [],
        "events": [],
    }


def _fsync_dir(path: Path) -> None:
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic_write(path: Path, data: bytes) -> None:
    """Temp file + fsync + os.replace + parent fsync (REQ-MOMO-006.b)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _fsync_dir(path.parent)


def _check_inside(bundle: Path, path: Path) -> None:
    root = bundle.resolve()
    target = path.resolve()
    if target != root and root not in target.parents:
        raise MomoError("path-escape", f"{path} resolves outside the bundle", path=str(path))


class Ledger:
    def __init__(self, bundle: Path, plan_id: str):
        self.bundle = Path(bundle)
        self.plan_id = plan_id
        self.dir = self.bundle / "execution"
        self.path = self.dir / "state.json"
        self.lock_path = self.dir / ".lock"

    # ------------------------------------------------------------ reading
    def _guard(self) -> None:
        """Reject execution paths that are symlinks escaping the bundle (REQ-MOMO-006.f)."""
        for p in (self.dir, self.path, self.lock_path):
            if p.is_symlink() or p.exists():
                _check_inside(self.bundle, p)

    def read(self) -> dict:
        self._guard()
        if not self.path.exists():
            return initial_state(self.plan_id)
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise MomoError("ledger-corrupt", f"{self.path}: {e}") from None
        if state.get("schema_version") not in SUPPORTED_VERSIONS:
            raise MomoError(
                "ledger-version",
                f"{self.path}: unsupported schema_version "
                f"{state.get('schema_version')!r} (supported: {list(SUPPORTED_VERSIONS)})",
            )
        if state.get("plan_id") != self.plan_id:
            raise MomoError("ledger-foreign", f"{self.path} belongs to plan {state.get('plan_id')!r}")
        return upgrade(state)

    @property
    def revision(self) -> int:
        return self.read()["revision"]

    # ------------------------------------------------------------ writing
    @contextlib.contextmanager
    def locked(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        self._guard()
        fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    @contextlib.contextmanager
    def publication_locked(self):
        """Outer lock serializing candidate publication, publication recovery and freeze.

        Lock order (REQ-MOMO-014.c): ``execution/.publish.lock`` is always taken *before* the
        ledger lock (``execution/.lock``) and never while holding it. Exclusion of
        definition-sensitive transitions does not depend on this lock: it is carried by the
        durable publication intent, which every such transition checks inside its own ledger
        transaction (:func:`require_no_publication`).
        """
        self.dir.mkdir(parents=True, exist_ok=True)
        self._guard()
        fd = os.open(self.dir / ".publish.lock", os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def transact(
        self,
        mutate: Callable[[dict], Any],
        expected_revision: int | None = None,
        event: str | None = None,
        skip_if_unchanged: bool = False,
    ) -> tuple[dict, Any]:
        """Apply ``mutate(state)`` atomically. Returns (new_state, mutate's return value).

        If ``mutate`` raises, nothing is written. With ``skip_if_unchanged`` a mutation that
        changes nothing writes nothing and does not advance the revision.
        """
        with self.locked():
            state = self.read()
            if expected_revision is not None and state["revision"] != expected_revision:
                raise MomoError(
                    "revision-conflict",
                    f"expected revision {expected_revision}, ledger is at {state['revision']}",
                    expected=expected_revision,
                    actual=state["revision"],
                )
            work = copy.deepcopy(state)
            value = mutate(work)
            if skip_if_unchanged and work == state:
                return state, value
            if state.get("migrated_from") and not any(
                ev.get("event", "").startswith("ledger upgraded") for ev in work["events"]
            ):
                work["events"].append(
                    {
                        "at": now(),
                        "revision": state["revision"] + 1,
                        "event": f"ledger upgraded from schema {state['migrated_from']} "
                        f"to {STATE_VERSION}; prior approvals unchanged",
                    }
                )
            work["revision"] = state["revision"] + 1
            if event:
                work["events"].append({"at": now(), "revision": work["revision"], "event": event})
            atomic_write(self.path, (json.dumps(work, indent=1, sort_keys=True) + "\n").encode())
            return work, value

    # -------------------------------------------------------------- blobs
    def put_blob(self, kind: str, payload: Any) -> str:
        """Store an immutable JSON blob; returns its bundle-relative path."""
        data = (json.dumps(payload, indent=1, sort_keys=True) + "\n").encode()
        digest = hashlib.sha256(data).hexdigest()
        rel = Path("execution") / "blobs" / kind / f"{digest}.json"
        path = self.bundle / rel
        if not path.exists():
            atomic_write(path, data)
        _check_inside(self.bundle, path)
        return rel.as_posix()

    def get_blob(self, rel: str) -> Any:
        path = self.bundle / rel
        _check_inside(self.bundle, path)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != Path(rel).stem:
            raise MomoError("blob-tampered", f"{rel} does not match its content digest")
        return json.loads(data)


def upgrade(state: dict) -> dict:
    """Explicit, lossless schema upgrade. Version 1 ledgers predate planning: they gain an
    empty ``planning`` slot; approvals, runs and attempts are kept byte-for-byte (never
    reinterpreted). ``migrated_from`` records the original version."""
    if state.get("schema_version") == 1:
        state = dict(state, schema_version=STATE_VERSION, planning=None, migrated_from=1)
    state.setdefault("planning", None)
    return state


# ------------------------------------------------------------ state machine
#
# Pure functions over a state dict, always called inside ``Ledger.transact`` so that the lock,
# revision check and atomic write cover them. They raise MomoError to abort the transaction.

NODE_STATES = (
    "pending",
    "running",
    "awaiting-decision",
    "succeeded",
    "failed",
    "blocked",
    "cancelled",
    "skipped",
)
ATTEMPT_STATES = ("running", "submitted", "decided", "interrupted", "abandoned")


def attempt_id(run_id: str, node_id: str, n: int) -> str:
    return f"{run_id}:{node_id}#{n}"


def new_run(
    state: dict, run_id: str, kind: str, digest: str, node_ids: list[str], process_digest: str | None = None
) -> dict:
    if run_id in state["runs"]:
        raise MomoError("run-exists", f"run {run_id!r} already exists")
    run = {
        "id": run_id,
        "kind": kind,
        "digest": digest,
        "process_digest": process_digest,
        "status": "active",
        "created_at": now(),
        "nodes": {n: {"state": "pending", "attempts": [], "cycles": 0} for n in node_ids},
    }
    state["runs"][run_id] = run
    return run


def node_of(state: dict, run_id: str, node_id: str) -> dict:
    try:
        return state["runs"][run_id]["nodes"][node_id]
    except KeyError:
        raise MomoError("unknown-node", f"run {run_id!r} has no node {node_id!r}") from None


def claim(state: dict, run_id: str, node_id: str, claimant: str, adapter: str) -> dict:
    """Persist a new running attempt for a pending node (REQ-MOMO-006.d)."""
    node = node_of(state, run_id, node_id)
    if node["state"] != "pending":
        raise MomoError("not-claimable", f"{node_id} is {node['state']}, not pending", state=node["state"])
    n = len(node["attempts"]) + 1
    aid = attempt_id(run_id, node_id, n)
    att = {
        "id": aid,
        "run": run_id,
        "node": node_id,
        "n": n,
        "state": "running",
        "claimant": claimant,
        "adapter": adapter,
        "claimed_at": now(),
        "packet": None,
        "receipt": None,
        "result": None,
        "decision": None,
    }
    state["attempts"][aid] = att
    node["attempts"].append(aid)
    node["state"] = "running"
    return att


def attempt(state: dict, aid: str) -> dict:
    try:
        return state["attempts"][aid]
    except KeyError:
        raise MomoError("unknown-attempt", f"no attempt {aid!r}") from None


def set_receipt(state: dict, aid: str, receipt: dict) -> None:
    att = attempt(state, aid)
    if att["state"] != "running":
        raise MomoError("stale-attempt", f"{aid} is {att['state']}; cannot record a dispatch receipt")
    att["receipt"] = dict(receipt, recorded_at=now())


def record_result(state: dict, aid: str, result_ref: str) -> None:
    att = attempt(state, aid)
    if att["state"] != "running":
        raise MomoError("stale-attempt", f"{aid} is {att['state']}; result rejected without progress")
    att["result"] = result_ref
    att["state"] = "submitted"
    node_of(state, att["run"], att["node"])["state"] = "awaiting-decision"


def interrupt(state: dict, aid: str, reason: str) -> None:
    """A running attempt whose outcome is unknown: block the node, never auto-retry (REQ-MOMO-006.e)."""
    att = attempt(state, aid)
    att["state"] = "interrupted"
    att["interrupted"] = {"at": now(), "reason": reason}
    node_of(state, att["run"], att["node"])["state"] = "blocked"


def recover(state: dict, aid: str, action: str, actor: str, evidence: str) -> None:
    """Human reconciliation of an interrupted attempt: retry | fail | accept-with-evidence."""
    att = attempt(state, aid)
    exhausted = att.get("exhausted") and node_of(state, att["run"], att["node"])["state"] == "blocked"
    blocked_by_decision = (
        att["state"] == "decided" and node_of(state, att["run"], att["node"])["state"] == "blocked"
    )
    if att["state"] != "interrupted" and not (exhausted or blocked_by_decision):
        raise MomoError(
            "not-interrupted", f"{aid} is {att['state']}; only interrupted or blocked attempts are recovered"
        )
    if (exhausted or blocked_by_decision) and action == "accept-with-evidence":
        raise MomoError("invalid-recovery", "a blocked decision can be retried or failed, not accepted")
    if not actor or not evidence:
        raise MomoError("evidence-required", "recovery requires --actor and --evidence")
    if action not in ("retry", "fail", "accept-with-evidence"):
        raise MomoError("invalid-recovery", f"unknown recovery action {action!r}")
    node = node_of(state, att["run"], att["node"])
    att["recovery"] = {"action": action, "actor": actor, "evidence": evidence, "at": now()}
    att["state"] = "decided" if action == "accept-with-evidence" else "abandoned"
    node["state"] = {"retry": "pending", "fail": "failed", "accept-with-evidence": "succeeded"}[action]


def publication_block(state: dict) -> dict | None:
    """The publication exclusion in force, if any.

    ``pending``: a prepared candidate publication may be changing definition files.
    ``conflict``: an interrupted publication left a definition that needs human reconciliation;
    it stays in force until a human recovers the interrupted publish attempt.
    """
    pl = state.get("planning") or {}
    pub = pl.get("publication")
    if pub:
        return {"kind": "pending", "attempt": pub.get("attempt"), "dir": pub.get("dir")}
    for c in reversed(pl.get("publication_conflicts") or []):
        att = state["attempts"].get(c.get("attempt") or "")
        if att is not None and att["state"] == "interrupted":
            return {"kind": "conflict", "attempt": att["id"], "dir": c.get("dir"), "reason": c.get("reason")}
    return None


def require_no_publication(state: dict, op: str, allow_conflict: bool = False) -> None:
    """Refuse a definition-sensitive transition while a publication is pending or unreconciled.

    Call inside the transition's own ledger transaction so the check and the mutation are
    atomic with respect to the publication intent.
    """
    blk = publication_block(state)
    if blk is None or (blk["kind"] == "conflict" and allow_conflict):
        return
    if blk["kind"] == "pending":
        raise MomoError(
            "publish-pending",
            f"{op} is refused while candidate publication {blk['attempt']} is in progress; "
            "if it was interrupted, run `momotron resume`",
            attempt=blk["attempt"],
        )
    raise MomoError(
        "publication-conflict",
        f"{op} is refused: interrupted publication {blk['attempt']} needs human reconciliation "
        f"(restore the definition from the preserved {blk.get('dir') or 'publication'}/old copy, then "
        f"`momotron recover --attempt {blk['attempt']} --action retry|fail`)",
        attempt=blk["attempt"],
    )


def running_attempts(state: dict) -> list[dict]:
    return [a for a in state["attempts"].values() if a["state"] == "running"]


def projection_log(state: dict) -> str:
    """Reconstruct the audit view from the ledger (a projection, never authority)."""
    lines = ["# Execution log", "", "Projection of execution/state.json; newest first.", ""]
    for ev in reversed(state.get("events", [])):
        lines.append(f"- {ev['at']} r{ev['revision']} {ev['event']}")
    return "\n".join(lines) + "\n"


def attempt_dir(bundle: Path, aid: str) -> Path:
    """execution/attempts/<safe id>/ holds packet.json, result.json and artifacts/."""
    safe = aid.replace("/", "~").replace(":", "@")
    return Path(bundle) / "execution" / "attempts" / safe


RESULT_KEYS = {"status", "summary", "outputs", "artifacts"}


def validate_result(doc: Any) -> dict:
    """Typed worker result (REQ-MOMO-007.c)."""
    if not isinstance(doc, dict):
        raise MomoError("result-invalid", "result must be a JSON object")
    extra = set(doc) - RESULT_KEYS
    if extra:
        raise MomoError("result-invalid", f"unknown result keys {sorted(extra)}")
    if doc.get("status") not in ("succeeded", "failed"):
        raise MomoError("result-invalid", "result.status must be 'succeeded' or 'failed'")
    if not isinstance(doc.get("summary", ""), str):
        raise MomoError("result-invalid", "result.summary must be a string")
    if not isinstance(doc.get("outputs", {}), dict):
        raise MomoError("result-invalid", "result.outputs must be an object")
    arts = doc.get("artifacts", [])
    if not isinstance(arts, list) or not all(isinstance(a, str) for a in arts):
        raise MomoError("result-invalid", "result.artifacts must be a list of strings")
    return {
        "status": doc["status"],
        "summary": doc.get("summary", ""),
        "outputs": doc.get("outputs", {}),
        "artifacts": arts,
    }


def read_result_file(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        return validate_result(json.loads(path.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, MomoError):
        return None


def resume(ledger: Ledger, probe: Callable[[dict], str] | None = None) -> list[dict]:
    """Reconcile running attempts after a crash or session change (REQ-MOMO-006.e).

    For each running attempt: a valid result file proves a terminal outcome and is recorded;
    ``probe(att) == "running"`` (a live background job) leaves it running; anything else is
    interrupted and blocks its node until a human ``recover``.
    """
    actions: list[dict] = []

    def mut(state):
        for att in running_attempts(state):
            res = read_result_file(attempt_dir(ledger.bundle, att["id"]) / "result.json")
            if res is not None:
                ref = ledger.put_blob("results", res)
                record_result(state, att["id"], ref)
                actions.append({"attempt": att["id"], "action": "result-recovered"})
                continue
            live = probe(att) if probe else "unknown"
            if live == "running":
                actions.append({"attempt": att["id"], "action": "still-running"})
                continue
            reason = "no result and no live dispatch after interruption"
            if att.get("receipt") is None:
                reason = "ambiguous dispatch: claimed but no dispatch receipt recorded"
            interrupt(state, att["id"], reason)
            actions.append({"attempt": att["id"], "action": "interrupted", "reason": reason})
        return actions

    if running_attempts(ledger.read()):
        ledger.transact(mut, event="resume reconciliation")
    return actions
