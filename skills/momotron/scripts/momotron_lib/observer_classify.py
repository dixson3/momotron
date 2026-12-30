# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Attempt-local pytest evidence and deterministic work classification."""

import hashlib
import json
import os
import sys
import time
from pathlib import Path

from . import ledger
from . import worker_deadline as W


def _record(path):
    try:
        record = json.loads(W.read_record(path))
    except (ValueError, OSError) as exc:
        raise ValueError("unreadable observation evidence") from exc
    if not isinstance(record, dict):
        raise ValueError("invalid observation evidence")
    return record


def verify(directory, tests):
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
        test = json.loads(W.read_record(directory / "verification.json", 4096))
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
        if test["identity"] == "live" and os.getpgid(test["pid"]) != pin["pgid"]:
            raise ValueError("unowned test")
        if test["identity"] == "dead" and test["outcome"] == "running":
            test["outcome"] = "stopped"
        facts["verification"] = test
    except FileNotFoundError:
        if status["activity"].get("worker") != "live":
            facts["identity"] = "unknown"
    except (OSError, ValueError, KeyError, TypeError):
        facts["identity"] = "unknown"
    return facts


def classify(previous, facts, now, silence=300, checks=3) -> dict:
    state = dict(previous)
    state.pop("reason", None)
    state.pop("deadline", None)
    test = facts.get("verification")
    if test:
        prior = previous.get("verification", {})
        if prior.get("attempt") != test["attempt"]:
            state["checkpoint"] = 0
        elif prior.get("deadline") != test["deadline"] or test["checkpoint"] < prior["checkpoint"]:
            return dict(state, decision="unknown", intervention="foreground inspection required")
        state["verification"] = dict(test)
    if facts.get("identity") == "unknown" or (
        test and (test["identity"] == "unknown" or now >= test["deadline"])
    ):
        return dict(state, decision="unknown", intervention="foreground inspection required")
    signals = {key: facts[key] for key in ("frontier", "outcome", "artifacts") if facts.get(key)}
    if test and test["identity"] == "live" and test["checkpoint"] > state.get("checkpoint", 0):
        state["checkpoint"] = test["checkpoint"]
        signals["checkpoint"] = test["checkpoint"]
    seen = dict(previous.get("seen", {}))
    for key, value in signals.items():
        digest = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
        if seen.get(key) != digest:
            seen[key] = digest
            state.update(last_progress=dict(source=key, time=now, evidence=digest), checks=0)
            state.pop("intervention", None)
    state["seen"] = seen
    state.setdefault("started", now)
    last = state.get("last_progress", {}).get("time", state["started"])
    if now - last < silence:
        return dict(state, decision="working" if seen else "unknown")
    count = state.get("checks", 0) + 1
    state.update(checks=count, decision="checking")
    if test and test["identity"] == "live" and test["outcome"] == "running" and count < checks:
        state.update(decision="waiting", reason=test["test"], deadline=test["deadline"])
    elif count >= checks:
        state.update(decision="suspected_stall", intervention="foreground inspection required")
    return state


if __name__ == "__main__":
    sys.exit(verify(Path(sys.argv[1]).resolve(strict=True), sys.argv[2:]))
