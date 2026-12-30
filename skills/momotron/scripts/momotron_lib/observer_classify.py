# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Attempt-local pytest evidence and deterministic work classification."""

import hashlib
import json
import os
import runpy
import sys
import time
from pathlib import Path

from . import ledger, skill_root
from . import worker_deadline as W


def _record(path):
    try:
        record = json.loads(W.read_record(path))
    except (ValueError, OSError) as exc:
        raise ValueError("unreadable observation evidence") from exc
    if not isinstance(record, dict):
        raise ValueError("invalid observation evidence")
    return record


def _register(directory, pin, record):
    """A dedicated CLI verifier opts in to cancellation by its own run."""
    from . import graph_execute as X
    from . import observer_shutdown as owned

    root = directory.parents[1]
    with X._exclusive_lock(root):
        current = _record(root / "control.json")
        if (
            directory.parent.name != "attempts"
            or pin.get("run") != root.name
            or current["run_id"] != root.name
            or current["run_path"] != str(root)
            or current["store_uuid"] != pin.get("store_uuid")
            or current.get("stop")
            or current.get("sealed")
            or current["generation"] != pin.get("control_generation")
            or pin != _record(directory / "worker-deadline.json")
            or pin.get("released")
            or pin.get("exit") is not None
            or pin["deadline"] <= time.monotonic()
            or W.process_state(pin.get("adapter_pid"), pin.get("adapter_tick")) != "live"
            or os.path.lexists(directory / "verification.json")
        ):
            raise ValueError("verification needs a live, unused worker attempt")
        entry = owned.intent(root, current["generation"], "verification", directory.name)
        owned.spawned(root, entry, os.getpid())
        record["launch"] = entry["launch"]
        ledger.atomic_write(directory / "verification.json", json.dumps(record).encode(), durable=True)


def verify(directory, tests, *, standalone=False):
    """Run with python -m momotron_lib.observer_classify ATTEMPT_DIR TEST..."""
    import pytest

    pin = _record(directory / "worker-deadline.json")
    if directory.name != pin["attempt"] or pin["boot"] != W.boot() or pin["deadline"] <= time.monotonic():
        raise ValueError("inactive attempt")
    record: dict = dict(
        attempt=pin["attempt"],
        boot=pin["boot"],
        pid=os.getpid(),
        tick=W._process_start(os.getpid())[0],
        start=time.monotonic(),
        deadline=pin["deadline"],
        test=None,
        checkpoint=0,
        outcome="running",
    )

    def save():
        ledger.atomic_write(directory / "verification.json", json.dumps(record).encode(), durable=True)

    class Checkpoints:
        def pytest_runtest_logstart(self, nodeid, location):
            record.update(test=nodeid[:512], checkpoint=record["checkpoint"] + 1)
            save()

        def pytest_runtest_logreport(self, report):
            if report.when == "call" or report.failed:
                record.update(checkpoint=record["checkpoint"] + 1, last_outcome=report.outcome)
                save()

    if standalone:
        _register(directory, pin, record)
    else:
        save()
    try:
        code = pytest.main(tests, plugins=[Checkpoints()])
        record["outcome"] = "passed" if code == 0 else "failed"
        return code
    finally:
        if record["outcome"] == "running":
            record["outcome"] = "stopped"
        save()


def _settled(run, starts):
    """Recover attempts that started and finished between samples from durable receipts."""
    outcomes = []
    artifacts = []
    for key in sorted(starts):
        if len(key) != 64 or any(char not in "0123456789abcdef" for char in key):
            continue
        directory = run.path / "attempts" / key
        if directory.parent.is_symlink() or directory.is_symlink() or not (directory / "ack.json").exists():
            continue
        pending = _record(directory / "pending.json")
        ack = _record(directory / "ack.json")
        if pending["attempt"] != key or ack["kind"] != pending["kind"]:
            raise ValueError("ambiguous outcome")
        outcomes.append([key, pending["kind"]])
        declared = (pending.get("outputs") or {}).get("artifacts") or []
        digests = (pending.get("result") or {}).get("artifacts") or {}
        for name in sorted(declared):
            digest = digests[name]
            if (
                not isinstance(digest, str)
                or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)
            ):
                raise ValueError("invalid artifact digest")
            if digest != hashlib.sha256(b"").hexdigest():
                artifacts.append([key, digest])
    return outcomes, sorted(artifacts)


def evidence(run, doc, status):
    graph = status.get("graph", {})
    facts: dict = {"frontier": sorted((key, item["ready"], item["closed"]) for key, item in graph.items())}
    try:
        facts["outcome"], facts["artifacts"] = _settled(run, doc.get("worker_starts") or {})
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"identity": "unknown"}
    attempt = status.get("activity", {}).get("attempt")
    if not attempt or attempt not in (doc.get("worker_starts") or {}):
        return facts
    directory = run.path / "attempts" / attempt
    if directory.is_symlink() or directory.parent.is_symlink():
        return facts
    if (directory / "ack.json").exists():
        return facts
    try:
        try:
            raw = W.read_record(directory / "verification.json", 4096)
        except FileNotFoundError:
            # Only activity() can establish a released worker from its completion proof.
            if status["activity"].get("worker") in ("live", "released"):
                return facts
            raise
        test = json.loads(raw)
        pin = doc["worker_starts"][attempt]
        if (
            test["attempt"] != attempt
            or test["boot"] != W.boot()
            or test["deadline"] != pin["deadline"]
            or not pin["start"] <= test["start"] <= time.monotonic()
            or type(test["checkpoint"]) is not int
            or test["checkpoint"] < 0
            or test["outcome"] not in ("running", "failed", "stopped", "passed")
        ):
            raise ValueError("invalid verification")
        test["identity"] = W.process_state(test["pid"], test["tick"])
        if "launch" in test:
            from .observer_shutdown import inventory

            receipt = inventory(run, pin["control_generation"])[test["launch"]]
            if (
                receipt.get("run") != run.run_id
                or receipt.get("role") != "verification"
                or receipt.get("turn") != attempt
                or receipt.get("generation") != pin["control_generation"]
                or receipt.get("pid") != test["pid"]
                or receipt.get("tick") != test["tick"]
                or receipt.get("boot") != test["boot"]
                or receipt.get("phase") != "spawned"
            ):
                raise ValueError("verification receipt mismatch")
        elif test["identity"] == "live" and os.getpgid(test["pid"]) != pin["pgid"]:
            raise ValueError("unowned test")
        if test["identity"] == "dead" and test["outcome"] == "running":
            test["outcome"] = "stopped"
        facts["verification"] = test
    except (OSError, ValueError, KeyError, TypeError):
        facts["identity"] = "unknown"
    return facts


# Direct callers and the pinned classify step use the same standalone implementation.
def classify(previous, facts, now, silence=300, checks=3) -> dict:
    rules = runpy.run_path(str(skill_root() / "tools/scripts/plan_observer.py"))
    return rules["classify"](previous, facts, now, silence, checks)


if __name__ == "__main__":
    sys.exit(verify(Path(sys.argv[1]).resolve(strict=True), sys.argv[2:], standalone=True))
