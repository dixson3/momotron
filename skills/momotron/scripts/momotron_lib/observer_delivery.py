# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Run-local continuation hints. No launch, dispatch, lease or graph authority."""

import json
import time
from datetime import UTC, datetime

from . import ledger
from . import worker_deadline as W
from .observer_status import _control


def _read(run):
    try:
        journal = json.loads(W.read_record(run.path / "handoffs.json", 4194304))
    except FileNotFoundError:
        return {"run": run.run_id, "events": {}}
    if journal["run"] != run.run_id or not isinstance(journal["events"], dict):
        raise ValueError("invalid handoff journal")
    return journal


def _save(run, journal):
    ledger.atomic_write(
        run.path / "handoffs.json", json.dumps(journal, sort_keys=True).encode(), durable=True
    )


def _utc():
    return datetime.now(UTC).isoformat()


def _accepted(pl, pending, *, stopped=False):
    from . import graph_execute as X

    if pl is None:
        return False
    X.verify_submission(pl, pending, stopped=stopped)
    proc = X.T.ProcRun(pending["pid"], pending["process_run"], pending["namespace"])
    occurrence = pl._disp(pending["claimant"]).occurrence(proc, pending["occurrence"])
    accepted = next((item for item in occurrence["attempts"] if item["attempt"] == pending["attempt"]), {})
    digest = X._accepted_digest(pl, accepted)
    return bool(digest and digest == pending["result_sha256"])


def discover(run, doc, hints=(), *, planner=None):
    """Rebuild from pinned attempts. Stream order only affects scan priority."""
    starts = doc.get("worker_starts") or {}
    priority = {hint for hint in hints if isinstance(hint, str) and hint in starts}
    events = {}
    for attempt in sorted(starts, key=lambda key: (key not in priority, key)):
        if len(attempt) != 64 or any(c not in "0123456789abcdef" for c in attempt):
            continue
        directory = run.path / "attempts" / attempt
        if directory.is_symlink() or directory.parent.is_symlink():
            continue
        pin = starts[attempt]
        generation = pin.get("control_generation", 1)
        for name, kind in [
            ("result.json", "worker"),
            ("worker-completion.json", "worker"),
            ("pending.json", "worker"),
            ("verification.json", "verification"),
            ("ack.json", "worker"),
        ]:
            try:
                record = json.loads(W.read_record(directory / name, 1048576))
            except (OSError, ValueError, RecursionError):
                continue
            if not isinstance(record, dict) or record.get("attempt", attempt) != attempt:
                continue
            if name == "worker-completion.json" and (
                record.get("run") != run.run_id
                or record.get("attempt") != attempt
                or not record.get("terminal_sha256")
            ):
                continue
            if name == "verification.json" and (
                record.get("outcome") not in ("passed", "failed", "stopped")
                or record.get("attempt") != attempt
                or not pin.get("deadline")
                or record.get("deadline") != pin.get("deadline")
            ):
                continue
            if name == "result.json" and record.get("status") not in ("succeeded", "failed"):
                continue
            if name in ("pending.json", "ack.json"):
                try:
                    pending = json.loads(W.read_record(directory / "pending.json"))
                except (OSError, ValueError, RecursionError):
                    continue
                if (
                    not isinstance(pending, dict)
                    or pending.get("attempt") != attempt
                    or pending.get("control_generation", 1) != generation
                ):
                    continue
                if _accepted(planner, pending):
                    name = "pim-accepted"
                elif name == "ack.json":
                    continue
            key = f"{generation}:{attempt}:{kind}"
            events[key] = dict(attempt=attempt, generation=generation, kind=kind, evidence=name)
    return events


def _blocked(status):
    graph = status.get("graph") or {}
    activity = status.get("activity") or {}
    work = status.get("work") or {}
    return (
        status.get("result") != "ok"
        or not graph
        or all(node.get("closed") for node in graph.values())
        or status.get("interventions")
        or (status.get("recovery") or {}).get("decision") == "hold"
        or work.get("decision") == "waiting"
        or activity.get("worker") == "live"
        or activity.get("waiter") == "live"
        or (work.get("verification") or {}).get("outcome") == "running"
    )


def publish(run, control, status, events):
    """Under controller exclusion, persist intent before the caller advances its cursor."""
    journal = _read(run)
    rows = journal["events"]
    generation = control["generation"]
    if control.get("stop"):
        return []
    from . import graph_execute as X

    doc = X._controller_doc(run)
    receipts = doc.get("observer_wakes") or {}
    for key in rows.keys() & receipts.keys():
        if rows[key]["state"] != "acknowledged":
            rows[key].update(state="acknowledged", **receipts[key])
    for key, event in events.items():
        if event["generation"] != generation:
            continue
        row = rows.setdefault(key, dict(event, intent_at=_utc(), state="pending"))
        if event["evidence"] == "pim-accepted" and row["state"] != "acknowledged":
            row.update(state="acknowledged", disposition="settled", acknowledged_at=_utc())
    for key, row in rows.items():
        if row["generation"] != generation or row["state"] == "acknowledged":
            continue
        if (
            key in events
            and not _blocked(status)
            and not X.recovery.held(run, doc)
            and run.plan.latest_run_id() == run.run_id
        ):
            row["route"] = (
                "controller" if status.get("controller", {}).get("state") == "running" else "foreground"
            )
        else:
            row["route"] = "deferred"
    if rows:
        _save(run, journal)
    return [
        {"key": key, "route": row["route"]}
        for key, row in rows.items()
        if row["generation"] == generation and row["state"] != "acknowledged" and row["route"] != "deferred"
    ]


def verification_gate(pl, doc) -> dict | None:
    """Reconcile a pinned verification without ever starting the test or extending its budget."""
    from .observer_classify import evidence

    run = pl.run
    if not run.meta.get("control_version") or not _control(run).get("watched"):
        return None
    starts = doc.get("worker_starts") or {}
    for attempt, pin in starts.items():
        if len(attempt) != 64 or any(c not in "0123456789abcdef" for c in attempt):
            continue
        directory = run.path / "attempts" / attempt
        if not (directory / "verification.json").exists() or (directory / "ack.json").exists():
            continue
        facts = evidence(run, doc, {"graph": {}, "activity": {"attempt": attempt}})
        test = facts.get("verification") or {}
        operation = f"{pin.get('control_generation', 1)}:{attempt}:verification"
        info = dict(
            attempt=attempt,
            operation=operation,
            deadline=pin.get("deadline"),
            checkpoint=test.get("checkpoint"),
            test=test.get("test"),
            outcome=test.get("outcome"),
        )
        if (
            test.get("identity") == "live"
            and test.get("outcome") == "running"
            and time.monotonic() < pin["deadline"]
        ):
            return dict(result="in-progress", reason="verification-running", verification=info)
        if test.get("identity") in ("live", "dead") and test.get("outcome") in ("passed", "failed"):
            # Only the normal writer's independently proven result can authorize settlement.
            # The same attempt cannot earn a second effect from another notification.
            if (directory / "pending.json").is_file() or (directory / "worker-completion.json").is_file():
                continue
        return dict(
            result="blocked-human",
            reason="verification-needs-inspection",
            verification=info,
            interventions=[
                dict(
                    reason="verification-needs-inspection",
                    operation=operation,
                    next_action="inspect original verification before rework",
                )
            ],
        )
    return None


def boundary(controller):
    """Claim only at an already authorized controller boundary, never from a timer."""
    from . import graph_execute as X
    from .observer_watch import _current

    run = controller.run
    if not (run.path / "handoffs.json").exists():
        return []
    # A finished journal is common on every subsequent controller step.
    if not any(
        row.get("generation") == controller.control_generation and row.get("state") != "acknowledged"
        for row in _read(run)["events"].values()
    ):
        return []
    # Reopen graph state at the authorized boundary. No store read under stop exclusion.
    status = X.observe(controller.pl)
    sampled = X._controller_doc(run)
    events = discover(run, sampled, planner=controller.pl)
    with controller._lease_guard():
        control = _control(run)
        if (
            not control.get("watched")
            or control.get("failure")
            or control.get("gap")
            or control.get("generation") != controller.control_generation
        ):
            return []
        journal = _read(run)
        doc = X._controller_doc(run)
        if sampled.get("worker_starts") != doc.get("worker_starts") or sampled.get("current") != doc.get(
            "current"
        ):
            return []
        status["activity"] = W.activity(run, doc, bool(X._active_prompt(doc)))
        status["work"] = control.get("work") or {}
        # Recheck the observer lease under the controller guard before any claim or acknowledgement.
        if _blocked(status) or X.recovery.held(run, doc) or not _current(run, control):
            return []
        receipt = doc.setdefault("observer_wakes", {})
        claimed = []
        for key, row in journal["events"].items():
            if row["generation"] != controller.control_generation or row["state"] == "acknowledged":
                continue
            if key in receipt:
                row.update(state="acknowledged", **receipt[key])
                continue
            if key not in events or row.get("route") not in ("controller", "foreground"):
                continue
            if events[key]["evidence"] == "pim-accepted":
                row.update(state="acknowledged", disposition="settled", acknowledged_at=_utc())
                continue
            row.update(state="claimed", token=controller.token)
            claimed.append(key)
        if claimed:
            _save(run, journal)
            for key in claimed:
                receipt[key] = dict(disposition="observed-at-boundary", acknowledged_at=_utc())
            X._write_controller_doc(run, doc)
            for key in claimed:
                journal["events"][key].update(state="acknowledged", **receipt[key])
        _save(run, journal)
        return claimed
