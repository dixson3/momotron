"""Private discovery cache and isolated foreground observation loop."""

import hashlib
import json
import multiprocessing
import os
import signal
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path

from . import worker_deadline as W


def initialize(db):
    db.execute("CREATE TABLE IF NOT EXISTS samples(id TEXT PRIMARY KEY, epoch INTEGER, body TEXT)")


def publish(db, rid, epoch, sample):
    db.execute("UPDATE samples SET body=? WHERE id=? AND epoch=?", (json.dumps(sample), rid, epoch))


def reset(db, rid, state, spec):
    body = dict(
        desired=state["desired"],
        generation=state["generation"],
        observed="unknown",
        reason="awaiting observation",
        binding=dict(project=spec["project"], plan=spec["plan"], run=spec["run"]),
        budget=spec["restart_limit"],
        next_action="observe",
        fresh=False,
    )
    db.execute(
        "INSERT INTO samples VALUES (?,1,?) ON CONFLICT(id) DO UPDATE SET epoch=epoch+1,body=excluded.body",
        (rid, json.dumps(body)),
    )


def inspect_cached(db, rid):
    row = db.execute(
        "SELECT body FROM samples JOIN registry USING(id) WHERE id=? AND status='active'", (rid,)
    ).fetchone()
    if not row:
        raise ValueError("unknown registration")
    sample = json.loads(row[0])
    age = time.monotonic() - sample["sampled"] if "sampled" in sample else None
    sample["age"] = age
    if age is None or sample.get("boot") != W.boot() or not 0 <= age <= sample["ttl"]:
        sample.update(observed="unknown", fresh=False, next_action="observe")
    return {**sample, "result": "ok", "id": rid, "status": "active"}


def fingerprint(run):
    paths = [run.path / name for name in ("control.json", "controller.json", "supervision.json", "attempts")]
    doc = json.loads(paths[1].read_text()) if paths[1].exists() else {}
    attempt = doc.get("dispatch_attempt")
    if attempt and Path(attempt).name == attempt and attempt not in (".", ".."):
        directory = run.path / "attempts" / attempt
        paths.append(directory)
        paths.extend(
            directory / name for name in ("result.json", "pending.json", "ack.json", "verification.json")
        )
    for name in ("answers", "foreground", "responses", "decisions", "interventions"):
        paths.append(run.path / name)
    native = doc.get("native") or {}
    if native.get("pid"):
        paths.append(Path("/proc") / str(native["pid"]))
    return [(s.st_ino, s.st_mtime_ns) if path.exists() and (s := path.stat()) else None for path in paths]


def classify_sample(sample, status, native, now):
    """Keep controller and dispatch liveness separate from progress and heartbeat."""
    activity = status.get("activity") or {}
    verification = status["facts"].get("verification") or {}
    worker = activity.get("worker")
    sample.update(
        worker=worker,
        worker_deadline=activity.get("deadline_at"),
        verification_deadline=verification.get("deadline"),
    )
    if native:
        if native.get("boot") != W.boot():
            raise ValueError("controller boot mismatch")
        identity = W.process_state(native.get("pid"), native.get("tick"))
        if identity == "unknown":
            raise ValueError("unverified controller")
        if identity == "dead":
            if worker == "unknown":
                raise ValueError("unverified worker")
            return "surviving-dispatch" if worker == "live" else "lost"
    if (
        status.get("hold")
        or (status.get("recovery") or {}).get("decision") == "hold"
        or activity.get("reason") == "uncertain-tool-effects"
    ):
        return "hold"
    for key, label in [("interventions", "human-wait"), ("foreground", "foreground-wait")]:
        event = status.get(key)
        if event:
            if isinstance(event, list):
                event = event[0]
            if isinstance(event, dict):
                sample["decision_id"] = event.get("id") or event.get("request_id")
                sample["decision_generation"] = event.get("generation")
            return label
    if (
        verification.get("identity") == "live"
        and verification.get("outcome") == "running"
        and time.monotonic() < verification["deadline"]
    ):
        return "quiet-verification"
    if native and now - sample["last_progress"] >= 300:
        return "suspected-stall"
    return "active" if native else "validated"


def observe(rid, spec, previous, deadline):
    from . import (
        graph_layout as G,
        config,
        observer_watch,
        observer_control,
        observer_classify,
        graph_execute as X,
    )
    from .verbs_service import check_binding
    from .supervision import state_for

    cfg = config.resolve(Path(spec["project"]))
    run = G.locate(cfg, spec["plan"]).run(spec["run"])
    state = state_for(run)
    if not state or state["id"] != rid or state["spec"] != spec:
        raise ValueError("authority changed")
    initial = fingerprint(run)
    hint = hashlib.sha256(json.dumps(initial).encode()).hexdigest()
    if (
        previous.get("hint") == hint
        and previous.get("fresh")
        and previous.get("boot") == W.boot()
        and 0 <= time.monotonic() - previous["sampled"] < spec["poll"]
    ):
        return {"unchanged": True}
    doc = X._controller_doc(run, allow_stopped=True)
    native = doc.get("native") or {}
    now = time.monotonic()
    sample = dict(
        desired=state["desired"],
        generation=state["generation"],
        fresh=True,
        owner=native.get("pid"),
        phase=native.get("phase"),
        attempt=doc.get("dispatch_attempt"),
        heartbeat=doc.get("heartbeat"),
        lease_expiry=(doc.get("lease") or {}).get("expires"),
        next_action="observe",
        budget=spec["restart_limit"] - len(state["restarts"]),
        deadline=deadline,
    )
    if observer_control.control(run).get("stop"):
        sample["observed"] = "stopped"
    elif run.plan.latest_run_id() != spec["run"]:
        sample["observed"] = "superseded"
    else:
        pins = check_binding(spec, observing=True)
        if pins != spec["pins"]:
            raise ValueError("binding changed")
        status = observer_watch._observe(run, G.binding(cfg.values), spec["workspace"])
        if not doc.get("mode") and not doc.get("dispatch_attempt"):
            sample["first_launch"] = True
        facts = status["facts"]
        if facts.get("identity") == "unknown":
            raise ValueError("ambiguous facts")
        progress = hashlib.sha256(
            json.dumps(
                {key: facts.get(key) for key in ("frontier", "outcome", "artifacts", "verification")},
                sort_keys=True,
            ).encode()
        ).hexdigest()
        changed = previous.get("evidence") != progress
        last = now if changed else previous.get("last_progress", now)
        classification = observer_classify.classify(previous.get("classification", {}), facts, now)
        sample.update(
            evidence=progress,
            last_progress=last,
            classification=classification,
            writer=native.get("tick"),
            observed="active" if native else "validated",
        )
        sample["observed"] = classify_sample(sample, status, native, now)
        if native.get("phase") in ("completed", "failed", "cancelled"):
            sample["observed"] = "terminal"
    if initial != fingerprint(run) or time.monotonic() >= deadline:
        raise ValueError("changed during observation")
    sample["reason"] = sample["observed"]
    sample["observer_pid"] = os.getpid()
    sample["observer_start"] = W.process_identity(os.getpid())
    sample["hint"] = hint
    return sample


def inert(sample, deadline):
    return None


def evaluate(probe, action, rid, spec, prev, deadline):
    if action is not inert:
        from .service_launch import perform, isolate_probe

        if action is perform:
            isolate_probe(spec)
    sample = probe(rid, spec, prev, deadline)
    if sample.get("fresh") and time.monotonic() < deadline:
        # Provide identity and the original generation to the callback. It must
        # recheck run authority under exclusion before committing an effect.
        sample.update(registration=rid, binding=prev["binding"], boot=W.boot())
        action(sample.copy(), deadline)
    return sample


def bounded(fn, args, seconds):
    from .errors import MomoError

    if not 0 < seconds < float("inf"):
        raise MomoError("service-binding", "Invalid observation budget")
    deadline = time.monotonic() + seconds
    child, pipe = start(fn, (args,))
    try:
        if pipe.poll(max(0, deadline - time.monotonic())):
            reply = pipe.recv()
            if "result" in reply and time.monotonic() < deadline:
                return reply
        raise MomoError("service-binding", "Observation unavailable or timed out")
    finally:
        reap(child, pipe)


def _child(sender, fn, args):
    try:
        os.setsid()
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        sender.send(fn(*args))
    except Exception as exc:
        sender.send(dict(observed="unknown", fresh=False, reason=type(exc).__name__))
    finally:
        sender.close()


def start(fn, args):
    ctx = multiprocessing.get_context("fork")
    receiver, sender = ctx.Pipe(False)
    child = ctx.Process(target=_child, args=(sender, fn, args))
    child.start()
    sender.close()
    return child, receiver


def reap(child, receiver):
    receiver.close()
    child.join(0.01)
    if child.is_alive():
        try:
            if os.getpgid(child.pid) == child.pid:
                os.killpg(child.pid, signal.SIGKILL)
            else:
                child.kill()
        except ProcessLookupError:
            pass
        child.join(0.4)
    return child.exitcode is not None


def serve(db, *, once=False, capacity=4, probe=observe, action=inert, stopping=lambda: False):
    import threading

    stop = threading.Event()
    handlers = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            handlers[sig] = signal.signal(sig, lambda *_: stop.set())
    queue = deque()
    active = {}
    due = {}
    controllers = {}
    unknown = []
    joined = []
    try:
        while not stopping() and not stop.is_set():
            now = time.monotonic()
            rows = db.execute(
                "SELECT id,spec,epoch,body FROM registry JOIN samples USING(id) WHERE status='active'"
            ).fetchall()
            entries = {rid: (json.loads(spec), epoch, json.loads(body)) for rid, spec, epoch, body in rows}
            for rid, (_, epoch, _) in entries.items():
                if (
                    rid not in active
                    and rid not in queue
                    and (rid not in due or due[rid][0] != epoch or now >= due[rid][1])
                ):
                    queue.append(rid)
            for rid in list(queue):
                if len(active) >= capacity:
                    break
                if rid not in entries:
                    queue.remove(rid)
                    continue
                spec, epoch, prev = entries[rid]
                if any(job[0] == spec["project"] for job in active.values()):
                    continue
                queue.remove(rid)
                deadline = time.monotonic() + spec["probe"]
                child, pipe = start(evaluate, (probe, action, rid, spec, prev, deadline))
                active[rid] = spec["project"], epoch, deadline, child, pipe
            for rid, (_, epoch, deadline, child, pipe) in list(active.items()):
                if (
                    child.is_alive()
                    and not pipe.poll()
                    and time.monotonic() < deadline
                    and rid in entries
                    and entries[rid][1] == epoch
                ):
                    continue
                sample = dict(observed="unknown", fresh=False, reason="deadline")
                if time.monotonic() < deadline and pipe.poll():
                    try:
                        sample = pipe.recv()
                    except EOFError:
                        sample["reason"] = "probe exited"
                if reap(child, pipe):
                    joined[:] = (joined + [child.pid])[-capacity:]
                else:
                    unknown.append(child.pid)
                del active[rid]
                if rid not in entries or entries[rid][1] != epoch:
                    continue
                spec, _, prev = entries[rid]
                now = time.monotonic()
                interval = min(spec["poll"], 0.75)
                due[rid] = epoch, float("inf") if once else now + interval
                if sample.get("unchanged"):
                    continue
                sample.update(
                    sampled=now,
                    boot=W.boot(),
                    utc=datetime.now(UTC).isoformat(),
                    ttl=spec["poll"] + spec["probe"],
                    next_probe=now + interval,
                    binding=prev["binding"],
                    next_action="observe",
                )
                sample.setdefault("generation", prev["generation"])
                sample.setdefault("desired", prev["desired"])
                publish(db, rid, epoch, sample)
                controllers.pop(rid, None)
                if sample.get("fresh") and sample.get("observed") == "active" and sample.get("owner"):
                    controllers[rid] = (sample["owner"], sample.get("writer"))
            if once and not queue and not active:
                break
            time.sleep(0.03)
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        for _, _, _, child, pipe in active.values():
            (joined if reap(child, pipe) else unknown).append(child.pid)
    detached = {}
    for rid, (pid, tick) in controllers.items():
        identity = W.process_state(pid, tick)
        if identity == "live":
            detached[rid] = pid
        elif identity == "unknown":
            unknown.append(pid)
    return dict(result="error" if unknown else "ok", joined=joined, unknown=unknown, detached=detached)
