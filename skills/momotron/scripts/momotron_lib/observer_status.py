# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Deadline for public observations only."""

import json
import multiprocessing
import os
import select
import time
from datetime import UTC, datetime

from . import graph_layout as G
from .worker_deadline import read_record


def _probe(sender, args, plan, values):
    from .verbs_graph import _planning

    os.setsid()
    try:
        reply = _planning(args, plan, G.binding(values))
    except G.MomoError as exc:
        reply = {"result": "error", "error": exc.to_json()}
    payload = memoryview(json.dumps((time.time(), reply), default=str).encode())
    while payload:
        payload = payload[os.write(sender.fileno(), payload) :]
    sender.close()


def _receive(receiver, deadline):
    # A readable pipe may contain only a prefix if the probe stalls mid-write.
    fd = receiver.fileno()
    os.set_blocking(fd, False)
    data = bytearray()
    while (remaining := deadline - time.monotonic()) > 0:
        if not select.select([fd], [], [], remaining)[0]:
            return None
        chunk = os.read(fd, 65536)
        if not chunk:
            if not data:
                return None
            try:
                sample = json.loads(data)
            except ValueError:
                return None
            return sample if time.monotonic() < deadline else None
        data.extend(chunk)
    return None


def _live(args, plan, values, deadline, *, target=None):
    ctx = multiprocessing.get_context("fork")
    receiver, sender = ctx.Pipe(False)
    process = ctx.Process(target=target or _probe, args=(sender, args, plan, values))
    process.start()
    sender.close()
    try:
        return _receive(receiver, deadline)
    except (ValueError, RecursionError):
        return None
    finally:
        receiver.close()
        process.join(0.015)
        if process.is_alive():
            # This unreaped child is owned by this invocation. Its process group may be shared.
            process.kill()
            process.join(0.08)


def _control(run):
    if not run.meta.get("control_version"):
        return {}
    try:
        doc = json.loads(read_record(run.path / "control.json"))
    except (OSError, ValueError) as exc:
        raise ValueError("unreadable control record") from exc
    expected = {
        "run_id": run.run_id,
        "run_path": str(run.path.resolve()),
        "project": str(run.plan.project_root),
        "plan_name": run.plan.name,
        "plan_digest": run.meta["plan"]["digest"],
        "backend": run.backend,
        "inputs_manifest_sha256": run.meta["inputs_manifest_sha256"],
        **run.meta["store"],
    }
    if not isinstance(doc, dict) or not expected.items() <= doc.items():
        raise ValueError("control identity mismatch")
    if type(doc.get("generation")) is not int or doc["generation"] < 1:
        raise ValueError("invalid generation")
    if G.sha256_file(run.path / "inputs/manifest.json") != doc["inputs_manifest_sha256"]:
        raise ValueError("manifest mismatch")
    return doc


def update_control(run, generation, **changes):
    """Serialize control changes with controller decisions and reject stale writers."""
    from . import graph_execute, ledger

    with graph_execute._controller_lock(run):
        control = _control(run)
        if control.get("generation") != generation:
            raise ValueError("control generation changed")
        if changes.keys() - {"stop", "watched", "fresh_seconds", "gap", "failure"}:
            raise ValueError("invalid control update")
        updated = {**control, **changes, "generation": generation + 1}
        ledger.atomic_write(run.path / "control.json", json.dumps(updated).encode(), durable=True)
        return updated


def _full(reply, control):
    controller = reply.get("controller") or {}
    current = controller.get("current") or {}
    graph = reply.get("graph", {})
    return {
        "heartbeat": controller.get("heartbeat_at"),
        "owner": current.get("owner") or controller.get("owner"),
        "counts": {"total": len(graph), "closed": sum(bool(node["closed"]) for node in graph.values())},
        "phase": controller.get("phase"),
        "attempt": current.get("attempt"),
        "last_progress": control.get("last_progress", {"source": None, "time": None, "evidence": None}),
        "decision": control.get("decision", "unknown"),
        "pending_requests": reply.get("interventions", []),
        "dispatch": reply.get("dispatch"),
        "recovery": reply.get("recovery"),
        "deadlines": control.get("deadlines", {}),
        "next_check": control.get("next_check"),
    }


def _saved(run, control, unknown, reason=None):
    try:
        record = json.loads(read_record(run.path / "snapshot.json", 1024 * 1024))
        if not control or not isinstance(record, dict) or record.get("identity") != control:
            raise ValueError("snapshot identity mismatch")
        sampled = datetime.fromisoformat(record["sample_utc"])
        if sampled.tzinfo != UTC:
            raise ValueError("sample must be UTC")
        age = time.time() - sampled.timestamp()
        if control.get("lease") and "started" in record:
            from .observer_watch import W, _clock

            if control["lease"]["boot"] != W.boot():
                raise ValueError("observer boot changed")
            age = _clock() - record["started"]
        status = record["status"]
        if (
            age < 0
            or not isinstance(status, dict)
            or status.get("result") not in ("ok", "blocked-human")
            or status.get("run_id") != control["run_id"]
            or record.get("success") is not True
        ):
            raise ValueError("invalid sample")
        if hasattr(run, "meta") and _control(run) != control:
            raise ValueError("control changed during read")
        sample = {
            **record["status"],
            "source": "snapshot",
            "sample_utc": record["sample_utc"],
            "age_ms": int(age * 1000),
            "generation": control["generation"],
        }
        if (
            reason is None
            and control.get("watched") is True
            and not control.get("gap")
            and not control.get("failure")
            and age <= float(control.get("fresh_seconds", 0))
        ):
            return {**sample, "freshness": "current"}
        return {
            **unknown,
            "reason": reason or "stale-snapshot",
            "historical": {**sample, "freshness": "historical"},
        }
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return {**unknown, "reason": reason or "snapshot-unavailable"}


def status(args, plan, values):
    deadline = time.monotonic() + 0.76
    selected = args.run or plan.latest_run_id()
    if selected is None:
        raise G.MomoError("no-run", f"{plan.name} has no run yet; start one with `momotron graph start`")
    if args.expect_run is not None and selected != args.expect_run:
        return {
            "result": "superseded",
            "plan": plan.name,
            "expected_run_id": args.expect_run,
            "actual_run_id": selected,
        }
    run = plan.run(selected)
    args.run = selected
    args.expect_run = None
    unknown = {
        "result": "error",
        "run_id": selected,
        "source": "unknown",
        "freshness": "unknown",
        "sample_utc": None,
        "age_ms": None,
        "status": "unknown",
    }
    try:
        control = _control(run)
    except (OSError, ValueError, RecursionError):
        return {**unknown, "reason": "invalid-control"}
    if control.get("stop"):
        return {**unknown, "reason": "stopped"}
    if args.snapshot or control.get("watched"):
        return _saved(run, control, unknown)
    sample = _live(args, plan, values, deadline)
    try:
        latest = _control(run)
    except (OSError, ValueError, RecursionError):
        return {**unknown, "reason": "invalid-control"}
    if latest.get("stop"):
        return {**unknown, "reason": "stopped"}
    if latest != control:
        return {**unknown, "reason": "control-changed"}
    if sample is None:
        return _saved(run, control, unknown, "observation-timeout")
    stamp, reply = sample
    if reply.get("result") == "error":
        return {**unknown, **reply, "reason": "live-error"}
    if not args.compact:
        reply.update(_full(reply, control))
    return {
        **reply,
        "generation": control.get("generation"),
        "source": "live",
        "sample_utc": datetime.fromtimestamp(stamp, UTC).isoformat(),
        "age_ms": max(0, int((time.time() - stamp) * 1000)),
        "freshness": "current",
    }
