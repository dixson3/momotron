# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Durable run fence and explicit, quiescent generation transition."""

import json
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path

from . import graph_layout as G
from . import ledger
from .observer_status import _control

_publisher = ContextVar("publishing_run", default=None)


@contextmanager
def publication(run):
    """Only the publisher holding launch exclusion may finish or retry a sealed commit."""
    from . import graph_execute as X

    with X.launch_guard(run):
        token = _publisher.set(run)
        try:
            yield
        finally:
            _publisher.reset(token)


def control(run):
    try:
        doc = _control(run)
        if not doc or any(type(doc.get(key, False)) is not bool for key in ("stop", "sealed")):
            raise ValueError("invalid control state")
        return doc
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise G.MomoError("invalid-control", "cannot verify required run control") from exc


def _require_unsealed(doc):
    if doc.get("sealed"):
        raise G.MomoError("run-sealed", "run is sealed for publication")


def capture_generation(run, *, read_only=False):
    if not run.meta.get("control_version"):
        return 0
    doc = control(run)
    if not read_only:
        if doc.get("stop"):
            raise G.MomoError("run-stopped", "run is fenced by hard stop")
        if _publisher.get() is not run:
            _require_unsealed(doc)
    return doc["generation"]


def check_generation(run, expected):
    if capture_generation(run) != expected:
        raise G.MomoError("control-stale", "queued work belongs to a previous control generation")


def require_active(run):
    capture_generation(run)


def _save(run, doc):
    ledger.atomic_write(run.path / "control.json", json.dumps(doc).encode(), durable=True)


def _reply(run, doc):
    return {"result": "ok", "run_id": run.run_id, "generation": doc["generation"], "stopped": doc["stop"]}


def stop(run, *, hard=True, validate=None):
    from . import graph_execute as X

    with X._controller_lock(run):
        doc = control(run)
        _require_unsealed(doc)
        from .supervision import fence_stop

        if validate:
            validate()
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
        fence_stop(run)
        # Revoke just this run's authorization. The detached poller removes the
        # private grant on observing the durable stop, even if this caller exits.
        controller = X._controller_doc(run, allow_stopped=True)
        if controller.get("turn"):
            controller.update(turn=None, turn_revoked_at=doc["stopped_at"])
            X._write_controller_doc(run, controller)
    from .observer_shutdown import cleanup, reconcile_lease

    inventory = cleanup(run, doc["generation"]) if hard else cleanup(run, doc["generation"], hard=False)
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
            "packet.json",
            "result.json",
            "ack.json",
            "attempt.json",
            "prompt.md",
            "stderr-1.txt",
            "stdout-1.txt",
        }:
            return False
        packet = _read_mapping(directory / "packet.json")
        record = _read_mapping(directory / "attempt.json")
        ack = _read_mapping(directory / "ack.json")["ack"]
        return (
            (
                (
                    packet["kind"] == "agent"
                    and packet["pid"] == "plan-validation"
                    and packet["element"]
                    in ("plan-validation#round/review", "plan-validation#round/red-team")
                )
                or (packet["kind"] == "tool" and packet["element"] == "plan-validation#round/check")
            )
            and packet["element"] == record["element"] == ack["element"]
            and directory.name == packet["attempt"] == record["attempt"] == ack["attempt"]
            and record["kind"] == ack["kind"] == "complete"
            and record["result_sha256"] == ack["result_sha256"]
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _receipts(run, doc):
    """Bind each completed execution attempt to its on-disk acknowledgement."""
    from .worker_deadline import _read_mapping

    pending = {}
    try:
        for folder in (run.path / "attempts").iterdir():
            if _finished_review(folder):
                continue
            if folder.is_symlink():
                raise ValueError
            row = _read_mapping(folder / "pending.json", 16 * 1024 * 1024)
            ack = _read_mapping(folder / "ack.json")["ack"]
            if (
                row["attempt"] != folder.name
                or row["process_run"] != ack["run"]
                or any(
                    row[k] != ack[k] for k in ("attempt", "kind", "result_sha256", "occurrence", "element")
                )
            ):
                raise ValueError
            pending[folder.name] = row
        for key in ("worker_starts", "issued_packets", "accepted_submissions"):
            if not set(doc.get(key) or {}).issubset(pending):
                raise ValueError
    except (ValueError, OSError, TypeError, KeyError, RecursionError) as exc:
        raise G.MomoError("resume-refused", "unresolved attempt inventory") from exc
    return pending


def _prompt_workspace(run, doc):
    from .worker_deadline import _read_mapping

    prompt = doc["prompt"]
    identity = prompt["prompt_id"]
    if not re.fullmatch(r"prompt-[0-9]{3,}", identity) or (doc.get("prompts") or [identity])[-1] != identity:
        raise ValueError("invalid prompt")
    # Derive the path from the run. A receipt cannot redirect us to a different packet.
    path = G.state_path(run.path, Path("controller") / identity / "packet.json", file=True)
    if prompt["packet"] != str(path):
        raise ValueError("unexpected prompt packet")
    packet = _read_mapping(path, 16 * 1024 * 1024)
    if packet["run_id"] != run.run_id or packet["prompt_id"] != identity:
        raise ValueError("unrelated prompt packet")
    return packet["workspace"]


def check_workspace(run, doc, workspace: Path) -> None:
    """Check the canonical directory against each available launch and session binding."""
    from . import graph_execute as X
    from .worker_deadline import _read_mapping

    def require(value):
        if value != str(workspace):
            raise ValueError("workspace mismatch")

    try:
        if (
            not isinstance(workspace, Path)
            or not workspace.is_dir()
            or workspace.resolve(strict=True) != workspace
        ):
            raise ValueError("invalid workspace")
        if not isinstance(doc, dict) or doc.get("mode") not in (None, "native", "agent"):
            raise ValueError("invalid controller")
        if "workspace" in doc:
            require(doc["workspace"])
        if doc.get("mode") == "native" or "native" in doc:
            require(doc["native"]["workspace"])
        if doc.get("mode") == "agent" or "prompt" in doc or doc.get("prompts"):
            require(_prompt_workspace(run, doc))
        elif "native" not in doc and any((run.path / "controller").glob("*/receipt.json")):
            raise ValueError("missing launch binding")
        for role in X.ROLES:
            path = G.state_path(run.path, Path("sessions") / f"{role}.json", file=True)
            if path.exists():
                require(_read_mapping(path)["cwd"])
    except (G.MomoError, OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        raise G.MomoError("workspace-mismatch", "cannot verify the launch or session workspace") from exc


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
    pinned = fence.get("workspace") or (fence.get("lease") or {}).get("workspace")
    if pinned is not None and pinned != str(workspace):
        raise G.MomoError("resume-refused", "control workspace mismatch")
    try:
        check_workspace(run, doc, workspace)
    except G.MomoError as exc:
        raise G.MomoError("resume-refused", exc.message) from exc
    if (
        any(
            doc.get(k)
            for k in (
                "lease",
                "turn",
                "launch",
                "recovery",
            )
        )
        or doc.get("phase") in ("completed", "failed", "closed")
        or X.recovery.held(run, doc)
        or (run.path / "attempts").is_symlink()
        or (doc.get("native") and doc["native"].get("phase") != "blocked-human")
        or (doc.get("prompt") and doc["prompt"].get("exit") is None)
        or (doc.get("current") and doc.get("phase") != "blocked-human")
        or not fence.get("shutdown", {}).get("complete")
    ):
        raise G.MomoError("resume-refused", "cannot prove empty execution inventory")
    pending = _receipts(run, doc)
    # Completed tools can leave the last claim in controller.json. Require
    # that both references identify accepted submissions before resuming.
    for attempt in (doc.get("dispatch_attempt"), (doc.get("dispatch_claim") or {}).get("attempt")):
        if attempt is not None and attempt not in pending:
            raise G.MomoError("resume-refused", "unresolved dispatch claim")
    return doc, pending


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
        _require_unsealed(doc)
        if not doc.get("stop") or doc["generation"] != generation:
            raise G.MomoError("resume-refused", "stale generation or active run")
        from .worktree import verify

        verify(run, root)
        before = _empty(run, root)
    pim = G.binding(values)
    G.resume(run.plan, pim, run.run_id)
    with G.open_run_store(pim, run) as store:
        if store.store_identity()["store_id"] != run.meta["store"]["store_uuid"]:
            raise G.MomoError("resume-refused", "store identity changed")
        from .observer_delivery import _accepted

        planner = P.Planner(run, pim, store)
        for row in before[1].values():
            if not _accepted(planner, row, stopped=True):
                raise G.MomoError("resume-refused", "PIM does not confirm settled attempt")
        graph = X.observe(planner)["graph"]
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
        verify(reopened, root)
        doc.update(stop=False, generation=generation + 1, decision="unknown", gap=True, workspace=str(root))
        _save(run, doc)
    return _reply(run, doc)
