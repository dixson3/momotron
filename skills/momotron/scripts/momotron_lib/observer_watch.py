# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Host-local observer timer. Only the parent publishes samples."""

import json
import math
import os
import socket
import time
import uuid
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple

from . import graph_execute as X
from . import graph_layout as G
from . import graph_planning as P
from . import ledger, observer_recipe
from . import worker_deadline as W
from .observer_status import _control, _full, _live


def _clock():
    return time.clock_gettime(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))


def _write(run, name, doc):
    ledger.atomic_write(run.path / name, json.dumps(doc, default=str).encode(), durable=True)


def _register_probe(run, control):
    from .observer_shutdown import intent, spawned

    with X._controller_lock(run):
        if control != _control(run) or control.get("stop") or control.get("sealed"):
            raise ValueError("inactive observation")
        receipt = intent(run.path, control["generation"], "watch-probe", run.run_id)
        spawned(run.path, receipt, os.getpid())


def _verify(sender, args, plan, values):
    """Check the selected run before claiming its timer. Only the lease holder runs the recipe."""
    os.setsid()
    try:
        run = plan.run(args.run)
        _register_probe(run, _control(run))
        pim = G.binding(values)
        G.resume(plan, pim, run.run_id)
        doc = X._controller_doc(run)
        from .observer_control import check_workspace

        check_workspace(run, doc, Path(args.workspace))
        observer_recipe.verify_pins(run)
        os.write(sender.fileno(), b"true")
    except (G.MomoError, OSError, ValueError, KeyError, TypeError):
        return
    finally:
        sender.close()


def _observe(run, pim, workspace):
    # Recheck both identities on the very handle used for observation. A separate
    # resume would reopen the Ladybug owner and spend the probe budget twice.
    with G.open_run_store(pim, run) as store:
        if store.store_identity()["store_id"] != run.meta["store"]["store_uuid"]:
            raise ValueError("store changed")
        if not any(
            m["name"] == G.PLAN_MOUNT and run.meta["plan"]["mount_sha256"] in m["digests"]
            for m in store.graph_mounts()["mounts"]
        ):
            raise ValueError("plan mount changed")
        doc = X._controller_doc(run)
        from .observer_control import check_workspace

        check_workspace(run, doc, Path(workspace))
        planner = P.Planner(run, pim, store)
        status = X.observe(planner)
        status["run_id"] = run.run_id
        status["activity"] = W.activity(run, doc, bool(X._active_prompt(doc)))
        from .observer_classify import evidence
        from .observer_delivery import discover

        status["facts"] = evidence(run, doc, status)
        if "verification" in status["facts"]:
            # Worker deadlines exclude suspend. The observer's gap and silence clock includes it.
            status["facts"]["worker_now"] = time.monotonic()
        status["handoff_events"] = discover(run, doc, planner=planner)
        status["cursor"] = sorted((doc.get("worker_starts") or {}).keys())
    return status


class _Tick(NamedTuple):
    stamp: float
    status: dict


def _probe(sender, args, plan, values, *, control, scratch, started, deadline, supplied=None):
    """One cancellable child owns the fresh read and the entire disposable recipe."""
    os.setsid()
    try:
        run = plan.run(control["run_id"])
        _register_probe(run, control)
        pim = G.binding(values)
        if supplied is None:
            status = _observe(run, pim, args.workspace)
            stamp = time.time()
        else:
            stamp, status = supplied
            if "facts" not in status:
                status["facts"] = {
                    "frontier": sorted(
                        (k, v.get("ready"), v["closed"]) for k, v in status.get("graph", {}).items()
                    )
                }
        observer_recipe.evaluate(
            run, pim, scratch, deadline, control, status, started, getattr(args, "silence_seconds", 300)
        )
        data = memoryview(json.dumps((stamp, status), allow_nan=False, default=str).encode())
        if len(data) > 512 * 1024:
            return
        while data:
            data = data[os.write(sender.fileno(), data) :]
    except (G.MomoError, OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        # Report a value-free error code only. Do not return facts for a second evaluation.
        reason = exc.code if isinstance(exc, G.MomoError) else "invalid-observation"
        os.write(sender.fileno(), json.dumps((time.time(), {"probe_error": reason})).encode())
    finally:
        sender.close()


def _tick(run, control, args, values, started, *, supplied=None):
    deadline = time.monotonic() + args.probe_seconds
    # Parent owns teardown even when the hard deadline kills a hung probe.
    with TemporaryDirectory(prefix="momotron-observe-") as directory:
        target = partial(
            _probe,
            control=control,
            scratch=Path(directory),
            started=started,
            deadline=deadline - min(0.1, args.probe_seconds / 10),
            supplied=supplied,
        )
        sample = _live(args, run.plan, values, deadline, target=target)
    if time.monotonic() >= deadline or sample is None:
        return None
    return _Tick(*sample)


def _claim(run, args, expected=None):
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
        if (
            not control
            or control.get("stop")
            or control.get("sealed")
            or run.plan.latest_run_id() != run.run_id
        ):
            raise G.MomoError("watch-inactive", "run is stopped, sealed, legacy or superseded")
        if lease and (
            lease["host"] != owner["host"] or (lease["boot"] == owner["boot"] and lease["expires"] > _clock())
        ):
            raise G.MomoError("watch-busy", "observer lease held")
        if expected is not None and control != expected:
            raise G.MomoError("watch-inactive", "run control changed during verification")
        if lease and lease["workspace"] != args.workspace:
            raise G.MomoError("watch-workspace", "workspace changed")
        if getattr(args, "_host_timer", False):
            from .observer_shutdown import intent, spawned

            timer = intent(run.path, control["generation"], "watchdog", owner["epoch"])
            spawned(run.path, timer, os.getpid())
        now = _clock()
        owner["expires"] = now + args.tick_seconds + args.probe_seconds + 1
        # Only the observer epoch changes. Keep the active controller authorized.
        takeover = bool(lease or control.get("gap") or "last_sample" in control)
        if takeover:
            control["gap_start"] = control.get("last_sample", control.get("gap_start", now))
        control.update(
            watched=True,
            lease=owner,
            fresh_seconds=args.tick_seconds + args.probe_seconds,
            gap=takeover,
        )
        _write(run, "control.json", control)
        return control


def _current(run, control):
    lease = control.get("lease")
    return (
        control == _control(run)
        and not control.get("stop")
        and not control.get("sealed")
        and run.plan.latest_run_id() == run.run_id
        and isinstance(lease, dict)
        and lease.get("host") == socket.gethostname()
        and lease.get("boot") == W.boot()
        and type(lease.get("expires")) in (int, float)
        and math.isfinite(lease["expires"])
        and lease["expires"] > _clock()
    )


def _reconcile(run, control, args) -> dict | None:
    """Fence an expired tick before reopening the store after a scheduling gap."""
    with X._controller_lock(run):
        if (
            control != _control(run)
            or control.get("stop")
            or control.get("sealed")
            or run.plan.latest_run_id() != run.run_id
        ):
            return None
        now = _clock()
        lease = control["lease"]
        if lease["host"] != socket.gethostname() or lease["boot"] != W.boot():
            return None
        if now < lease["expires"]:
            return control
        if lease["pid"] != os.getpid():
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
    # Direct callers may supply an observation. It must pass the same isolated recipe once.
    if sample is not None and not isinstance(sample, _Tick):
        sample = (
            None
            if getattr(args, "_host_timer", False)
            else _tick(run, control, args, {}, started, supplied=sample)
        )
    with X._controller_lock(run):
        if not _current(run, control):
            return None
        updated: dict = dict(
            control,
            lease={**control["lease"], "expires": _clock() + args.tick_seconds + args.probe_seconds + 1},
            next_check=datetime.fromtimestamp(
                time.time() + max(0, started + args.tick_seconds - _clock()), UTC
            ).isoformat(),
        )
        if sample is None or "recipe" not in sample[1]:
            updated.update(
                failure=True,
                failure_reason=sample.status.get("probe_error", "invalid-observation")
                if sample
                else "probe-unavailable",
                gap=True,
                decision="unknown",
                gap_start=control.get("last_sample", control.get("gap_start", started)),
                work={
                    **control.get("work", {}),
                    "decision": "unknown",
                    "intervention": "foreground inspection required",
                },
            )
        else:
            stamp, status = sample
            if control.get("gap"):
                updated["last_gap"] = {"start": updated.pop("gap_start"), "end": started}
            updated.pop("failure_reason", None)
            previous = set(control.get("cursor", []))
            observed = set(status.pop("cursor", []))
            updated.update(failure=False, gap=False, last_sample=started, cursor=sorted(previous | observed))
            status["new_attempts"] = sorted(observed - previous)
            work = status["work"]
            updated["work"] = work
            updated["decision"] = work["decision"]
            if "last_progress" in work:
                updated["last_progress"] = work["last_progress"]
            from .observer_delivery import publish

            # A suppressed route still records intent. No eligible status means a deferred handoff.
            route = status["recipe"]["route"]
            eligible = status if route in ("controller", "foreground") else {}
            continuations = publish(run, updated, eligible, status.pop("handoff_events", {}))
            if continuations:
                status["continuations"] = continuations
            status.update(_full(status, updated))
            if "last_gap" in updated:
                status["last_gap"] = updated["last_gap"]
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
        or not all(
            math.isfinite(v) and v > 0
            for v in (args.tick_seconds, args.probe_seconds, getattr(args, "silence_seconds", 300))
        )
    ):
        raise G.MomoError("usage", "watch requires --run, --workspace and positive finite intervals")
    args.workspace = str(Path(args.workspace).resolve(strict=True))
    if not Path(args.workspace).is_dir():
        raise G.MomoError("usage", "workspace must be a directory")
    run = plan.run(args.run)
    args._host_timer = True
    expected = _control(run)
    if not expected or expected.get("sealed") or expected.get("stop"):
        raise G.MomoError("watch-inactive", "run is stopped, sealed or legacy")
    if _live(args, plan, values, time.monotonic() + args.probe_seconds, target=_verify) is not True:
        raise G.MomoError(
            "watch-unverified",
            "could not verify pinned store, workspace and observer recipe",
            decision="unknown",
        )
    control = _claim(run, args, expected)
    while control:
        control = _reconcile(run, control, args)
        if not control:
            break
        started = _clock()
        sample = _tick(run, control, args, values, started)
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
