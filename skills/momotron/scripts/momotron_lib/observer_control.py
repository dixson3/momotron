# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Durable run fence and explicit, quiescent generation transition."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from . import graph_layout as G
from . import ledger
from .observer_status import _control


def control(run):
    try:
        doc = _control(run)
        if not doc or ("stop" in doc and type(doc["stop"]) is not bool):
            raise ValueError("invalid stop state")
        return doc
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise G.MomoError("invalid-control", "cannot verify required run control") from exc


def capture_generation(run, *, read_only=False):
    if not run.meta.get("control_version"):
        return 0
    doc = control(run)
    if doc.get("stop") and not read_only:
        raise G.MomoError("run-stopped", "run is fenced by hard stop")
    return doc["generation"]


def check_generation(run, expected):
    if capture_generation(run) != expected:
        raise G.MomoError("control-stale", "queued work belongs to a previous control generation")


def require_active(run):
    if run.meta.get("control_version") and control(run).get("stop"):
        raise G.MomoError("run-stopped", "run is fenced by hard stop")


def _save(run, doc):
    ledger.atomic_write(run.path / "control.json", json.dumps(doc).encode(), durable=True)


def _reply(run, doc):
    return {"result": "ok", "run_id": run.run_id, "generation": doc["generation"], "stopped": doc["stop"]}


def stop(run):
    from . import graph_execute as X

    with X._controller_lock(run):
        doc = control(run)
        if not doc.get("stop"):
            if doc.get("lease"):
                doc["workspace"] = doc["lease"]["workspace"]
            for key in ("lease", "wake", "wakes", "reservations", "turn", "controller_lease"):
                doc.pop(key, None)
            doc.update(
                stop=True,
                watched=False,
                generation=doc["generation"] + 1,
                stopped_at=datetime.now(UTC).isoformat(),
                decision="stopped",
            )
            _save(run, doc)
        # Revoke just this run's authorization. The detached poller removes the
        # private grant on observing the durable stop, even if this caller exits.
        controller = X._controller_doc(run, allow_stopped=True)
        if controller.get("turn"):
            controller.update(turn=None, turn_revoked_at=doc["stopped_at"])
            X._write_controller_doc(run, controller)
    from .observer_shutdown import cleanup, reconcile_lease

    inventory = cleanup(run, doc["generation"])
    with X._controller_lock(run):
        latest = control(run)
        if latest.get("stop") and latest["generation"] == doc["generation"]:
            reconcile_lease(run, inventory)
            latest["shutdown"] = inventory
            _save(run, latest)
    return {**_reply(run, doc), "shutdown": inventory, "result": "ok" if inventory["complete"] else "error"}


def _finished_review(directory):
    """Only completed foreground validation has no execution writer to reconcile."""
    from .worker_deadline import _read_mapping

    try:
        if directory.is_symlink() or {p.name for p in directory.iterdir()} - {
            "packet.json", "result.json", "ack.json", "attempt.json", "prompt.md", "stderr-1.txt", "stdout-1.txt"
        }:
            return False
        packet = _read_mapping(directory / "packet.json")
        record = _read_mapping(directory / "attempt.json")
        ack = _read_mapping(directory / "ack.json")["ack"]
        return (
            ((packet["kind"] == "agent" and packet["pid"] == "plan-validation"
              and packet["element"] in ("plan-validation#round/review", "plan-validation#round/red-team"))
             or (packet["kind"] == "tool" and packet["element"] == "plan-validation#round/check"))
            and packet["element"] == record["element"] == ack["element"]
            and directory.name == packet["attempt"] == record["attempt"] == ack["attempt"]
            and record["kind"] == ack["kind"] == "complete"
            and record["result_sha256"] == ack["result_sha256"]
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _empty(run, workspace):
    from . import graph_execute as X
    from . import graph_record as archive
    from .observer_shutdown import inspect

    fence = control(run)
    inventory = inspect(run, fence["generation"])
    if inventory["live"] or inventory["unknown"]:
        raise G.MomoError("resume-refused", "unresolved owned process inventory")
    doc = X._controller_doc(run, allow_stopped=True)
    if run.plan.latest_run_id() != run.run_id or os.path.lexists(run.path / archive.RESULT_FILE):
        raise G.MomoError("resume-refused", "superseded or sealed run")
    pinned = control(run).get("workspace") or (control(run).get("lease") or {}).get("workspace")
    if pinned and Path(pinned).resolve(strict=True) != workspace:
        raise G.MomoError("resume-refused", "control workspace mismatch")
    if doc.get("workspace") and Path(doc["workspace"]).resolve(strict=True) != workspace:
        raise G.MomoError("resume-refused", "workspace mismatch")
    if (
        any(
            doc.get(k)
            for k in (
                "lease",
                "native",
                "prompt",
                "turn",
                "dispatch_attempt",
                "dispatch_claim",
                "worker_starts",
                "current",
                "launch",
                "recovery",
            )
        )
        or doc.get("phase") in ("completed", "failed", "closed")
        or X.recovery.held(run, doc)
        or (run.path / "attempts").is_symlink()
        or any(not _finished_review(path) for path in (run.path / "attempts").iterdir())
    ):
        raise G.MomoError("resume-refused", "cannot prove empty execution inventory")
    return doc


def resume(run, values, generation, workspace):
    from . import graph_execute as X
    from . import graph_planning as P

    try:
        root = Path(workspace).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise G.MomoError("resume-refused", "cannot resolve workspace") from exc
    if not root.is_dir() or root != Path(workspace).absolute():
        raise G.MomoError("resume-refused", "canonical workspace required")
    with X._controller_lock(run):
        doc = control(run)
        if not doc.get("stop") or doc["generation"] != generation:
            raise G.MomoError("resume-refused", "stale generation or active run")
        before = _empty(run, root)
    pim = G.binding(values)
    G.resume(run.plan, pim, run.run_id)
    with G.open_run_store(pim, run) as store:
        if store.store_identity()["store_id"] != run.meta["store"]["store_uuid"]:
            raise G.MomoError("resume-refused", "store identity changed")
        graph = X.observe(P.Planner(run, pim, store))["graph"]
        if not graph or all(node["closed"] for node in graph.values()):
            raise G.MomoError("resume-refused", "terminal or unknown frontier")
    with X._controller_lock(run):
        reopened = run.plan.run(run.run_id)
        if (
            reopened.meta != run.meta
            or control(reopened) != doc
            or _empty(reopened, root) != before
            or Path(workspace).resolve(strict=True) != root
        ):
            raise G.MomoError("resume-refused", "control or inventory changed")
        doc.update(stop=False, generation=generation + 1, decision="unknown", gap=True, workspace=str(root))
        _save(run, doc)
    return _reply(run, doc)
