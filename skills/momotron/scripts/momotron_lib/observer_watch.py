# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Host-local observer timer. Only the parent publishes samples."""

import json
import math
import os
import socket
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from . import graph_execute as X
from . import graph_layout as G
from . import graph_planning as P
from . import ledger
from . import worker_deadline as W
from .observer_status import _control, _full, _live


def _clock():
    return time.clock_gettime(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))


def _write(run, name, doc):
    ledger.atomic_write(run.path / name, json.dumps(doc, default=str).encode(), durable=True)


def _probe(sender, args, plan, values):
    os.setsid()
    run = plan.run(args.run)
    from .observer_control import capture_generation
    from .observer_shutdown import intent, spawned

    with X._controller_lock(run):
        generation = capture_generation(run)
        receipt = intent(run.path, generation, "watch-probe", args.run)
        spawned(run.path, receipt, os.getpid())
    pim = G.binding(values)
    G.resume(plan, pim, args.run)
    with G.open_run_store(pim, run) as store:
        if store.store_identity()["store_id"] != run.meta["store"]["store_uuid"]:
            raise ValueError("store changed")
        doc = X._controller_doc(run)
        if doc.get("workspace") and Path(doc["workspace"]).resolve() != Path(args.workspace):
            raise ValueError("workspace mismatch")
        planner = P.Planner(run, pim, store)
        status = X.observe(planner)
        status["run_id"] = run.run_id
        status["activity"] = W.activity(run, doc, bool(X._active_prompt(doc)))
        from .observer_classify import evidence
        from .observer_delivery import discover

        status["facts"] = evidence(run, doc, status)
        status["handoff_events"] = discover(run, doc, planner=planner)
        status["cursor"] = sorted((doc.get("worker_starts") or {}).keys())
    data = memoryview(json.dumps((time.time(), status), default=str).encode())
    while data:
        data = data[os.write(sender.fileno(), data) :]
    sender.close()


def _claim(run, args):
    owner = dict(
        epoch=uuid.uuid4().hex,
        host=socket.gethostname(),
        boot=W.boot(),
        pid=os.getpid(),
        start=W._process_start(os.getpid())[0],
        workspace=args.workspace,
    )
    with X._controller_lock(run):
        control = _control(run)
        lease = control.get("lease") or {}
        if not control or control.get("stop") or run.plan.latest_run_id() != run.run_id:
            raise G.MomoError("watch-inactive", "run is stopped, legacy or superseded")
        if lease and (
            lease["host"] != owner["host"] or (lease["boot"] == owner["boot"] and lease["expires"] > _clock())
        ):
            raise G.MomoError("watch-busy", "observer lease held")
        if lease and lease["workspace"] != args.workspace:
            raise G.MomoError("watch-workspace", "workspace changed")
        if getattr(args, "_host_timer", False):
            from .observer_shutdown import intent, spawned

            timer = intent(run.path, control["generation"], "watchdog", owner["epoch"])
            spawned(run.path, timer, os.getpid())
        owner["expires"] = _clock() + args.tick_seconds + args.probe_seconds + 1
        control.update(
            watched=True,
            lease=owner,
            fresh_seconds=args.tick_seconds + args.probe_seconds,
            # Only the observer epoch changes. Keep the active controller authorized.
            gap=True,
        )
        _write(run, "control.json", control)
        return control


def _current(run, control):
    return (
        control == _control(run)
        and not control.get("stop")
        and run.plan.latest_run_id() == run.run_id
        and control["lease"]["expires"] > _clock()
    )


def _reconcile(run, control, args) -> dict | None:
    """Fence an expired tick before reopening the store after a scheduling gap."""
    with X._controller_lock(run):
        if control != _control(run) or control.get("stop") or run.plan.latest_run_id() != run.run_id:
            return None
        now = _clock()
        lease = control["lease"]
        if now < lease["expires"]:
            return control
        if lease["pid"] != os.getpid() or lease["boot"] != W.boot():
            return None
        renewed = dict(
            lease, epoch=uuid.uuid4().hex, expires=now + args.tick_seconds + args.probe_seconds + 1
        )
        updated = dict(
            control,
            lease=renewed,
            gap=True,
            gap_start=control.get("last_sample", lease["expires"]),
            decision="unknown",
        )
        _write(run, "control.json", updated)
        return updated


def _publish(run, control, sample, args, started):
    with X._controller_lock(run):
        if not _current(run, control):
            return None
        updated: dict = dict(
            control,
            lease={**control["lease"], "expires": _clock() + args.tick_seconds + args.probe_seconds + 1},
        )
        if sample is None:
            updated.update(
                failure=True,
                gap=True,
                decision="unknown",
                gap_start=control.get("last_sample", started),
                work={
                    **control.get("work", {}),
                    "decision": "unknown",
                    "intervention": "foreground inspection required",
                },
            )
        else:
            stamp, status = sample
            if control.get("gap"):
                updated["last_gap"] = {"start": control.get("gap_start"), "end": started}
            if updated.get("decision") == "unknown":
                updated.pop("decision")
            previous = set(control.get("cursor", []))
            observed = set(status.pop("cursor", []))
            updated.update(failure=False, gap=False, last_sample=started, cursor=sorted(previous | observed))
            status["new_attempts"] = sorted(observed - previous)
            from .observer_classify import classify

            work = classify(
                control.get("work", {}),
                status.pop("facts", {}),
                started,
                getattr(args, "silence_seconds", 300),
            )
            updated["work"] = work
            updated["decision"] = work["decision"]
            if "last_progress" in work:
                updated["last_progress"] = work["last_progress"]
            status["work"] = work
            from .observer_delivery import publish

            continuations = publish(run, updated, status, status.pop("handoff_events", {}))
            if continuations:
                status["continuations"] = continuations
            status.update(_full(status, updated))
            record = dict(
                identity=updated,
                sample_utc=datetime.fromtimestamp(stamp, UTC).isoformat(),
                success=True,
                status=status,
                cursor=updated["cursor"],
                started=started,
            )
            _write(run, "snapshot.json", record)
        _write(run, "control.json", updated)
        return updated


def watch(args, plan, values):
    if (
        not args.run
        or not args.workspace
        or not all(math.isfinite(v) and v > 0 for v in (args.tick_seconds, args.probe_seconds))
    ):
        raise G.MomoError("usage", "watch requires --run, --workspace and positive finite intervals")
    args.workspace = str(Path(args.workspace).resolve(strict=True))
    if not Path(args.workspace).is_dir():
        raise G.MomoError("usage", "workspace must be a directory")
    run = plan.run(args.run)
    initial = _live(args, plan, values, time.monotonic() + args.probe_seconds, target=_probe)
    if initial is None:
        raise G.MomoError("watch-unverified", "could not verify pinned store and workspace")
    args._host_timer = True
    control = _claim(run, args)
    while control:
        control = _reconcile(run, control, args)
        if not control:
            break
        started = _clock()
        sample = _live(args, plan, values, time.monotonic() + args.probe_seconds, target=_probe)
        prior = control
        control = _publish(run, control, sample, args, started)
        if not control:
            control = _reconcile(run, prior, args)
            continue
        graph = sample[1].get("graph", {}) if sample else {}
        if sample and (
            sample[1].get("controller", {}).get("phase") in ("completed", "failed")
            or (graph and all(node["closed"] for node in graph.values()))
        ):
            break
        until = started + args.tick_seconds
        while _clock() < until and _current(run, control):
            time.sleep(min(0.25, max(0, until - _clock())))
    return {"result": "ok", "run_id": run.run_id}
