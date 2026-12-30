# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Pure observer steps. All clocks and prior state come from the finite input."""

import hashlib
import json
import sys
from pathlib import Path


def observe(sample):
    # Only a fresh, unblocked observation can suggest a continuation.
    target = "none"
    if sample["pending"]:
        target = "controller" if sample["running"] else "foreground"
        if sample["blocked"]:
            target = "deferred"
    return {
        "target": target,
        "facts": sample["facts"],
        "previous": sample["previous"],
        "now": sample["now"],
        "silence": sample["silence"],
    }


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
    elif state.get("verification", {}).get("outcome") == "running":
        # An acknowledged or replaced attempt no longer supplies live verification evidence.
        state.pop("verification")
        state.pop("checkpoint", None)
    if facts.get("identity") == "unknown" or (
        test and (test["identity"] == "unknown" or facts.get("worker_now", now) >= test["deadline"])
    ):
        return dict(state, decision="unknown", intervention="foreground inspection required")
    signals = {key: facts[key] for key in ("frontier", "outcome", "artifacts") if facts.get(key)}
    if test and test["identity"] == "live" and test["checkpoint"] > state.get("checkpoint", 0):
        state["checkpoint"] = test["checkpoint"]
        signals["checkpoint"] = [test["attempt"], test["checkpoint"]]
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


def decide(classification):
    work = classification["work"]
    target = classification["target"]
    if work.get("intervention") or work["decision"] in ("unknown", "suspected_stall"):
        target = "inspect"
    elif work["decision"] == "waiting" or (work.get("verification") or {}).get("outcome") == "running":
        target = "deferred"
    return {"decision": work["decision"], "route": target}


def main(stage, source):
    with Path(source).open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("oversized observation")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise SystemExit("invalid observation") from None
    if stage == "observe":
        result = {"observation": observe(data)}
    elif stage == "classify":
        work = classify(data["previous"], data["facts"], data["now"], data["silence"])
        result = {"classification": {"target": data["target"], "work": work}}
    elif stage == "decide":
        result = {"recommendation": decide(data)}
    else:
        raise ValueError("unknown observation step")
    print(json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False))


if __name__ == "__main__":
    main(*sys.argv[1:])
