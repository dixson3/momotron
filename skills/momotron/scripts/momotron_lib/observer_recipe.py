# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Execute one pinned observer process entirely outside the observed PIM store."""

import json
import os
import selectors
import subprocess
import sys
import time
from pathlib import Path

from . import graph_layout as G
from . import graph_secrets
from . import graph_tools as T
from . import observer_delivery as delivery
from .worker_deadline import read_record

PROCESS = "plan-observer"
LIMIT = 65536
STEPS = (("observe", "observation"), ("classify", "classification"), ("decide", "recommendation"))
DECISIONS = {"working", "checking", "waiting", "suspected_stall", "unknown"}
ROUTES = {"controller", "foreground", "deferred", "inspect", "none"}


def _verified(path, digest):
    data = read_record(path, LIMIT)
    if T.sha256_bytes(data) != digest:
        raise ValueError("observer pin mismatch")
    return data


def verify_pins(run):
    try:
        raw = read_record(run.inputs_dir / "manifest.json")
        if T.sha256_bytes(raw) != run.meta["inputs_manifest_sha256"]:
            raise ValueError("observer manifest mismatch")
        manifest = json.loads(raw)
        entry = manifest["processes"][PROCESS]
        source = Path("processes") / PROCESS / "process.edn"
        digest = entry["files"]["process.edn"]
        data = _verified(run.inputs_dir / source, digest)
        _verified(G.GRAPH_DIR / source, digest)
        tools = manifest["bundled_tools"]
        script = "scripts/plan_observer.py"
        expected = tools["tools"]["observer-observe"]["script_sha256"]
        for stage, _ in STEPS:
            pin = tools["tools"][f"observer-{stage}"]
            if pin["script"] != script or pin["mode"] != "read-only" or pin["script_sha256"] != expected:
                raise ValueError("unexpected observer tool pin")
        for root in (T.REGISTRY_DIR, run.inputs_dir / "tools"):
            _verified(root / T.REGISTRY_FILE, tools["registry_sha256"])
            _verified(root / script, expected)
        return data
    except (KeyError, TypeError, OSError, ValueError) as exc:
        raise G.MomoError("observer-pin-mismatch", "missing or changed observer pin") from exc


def command(workspace, call, argv):
    # Execute a private copy of exactly the bytes checked, even if the pin changes after resolution.
    script = workspace / "probe.py"
    script.write_bytes(_verified(call.script, call.script_sha256))
    return [sys.executable, "-I", "-B", "-S", str(script), *argv]


def read_output(proc, limits, deadline):
    """Limit both streams while reading. Dispatcher kills and reaps on any exception."""
    end = min(deadline, time.monotonic() + limits["timeout"])
    cap = min(LIMIT, limits["max_output_bytes"])
    out, err = bytearray(), bytearray()
    with selectors.DefaultSelector() as streams:
        streams.register(proc.stdout, selectors.EVENT_READ, out)
        streams.register(proc.stderr, selectors.EVENT_READ, err)
        while streams.get_map():
            remaining = end - time.monotonic()
            if remaining <= 0 or not (ready := streams.select(remaining)):
                raise subprocess.TimeoutExpired(proc.args, limits["timeout"])
            for key, _ in ready:
                chunk = os.read(key.fd, cap + 1 - len(key.data))
                if not chunk:
                    streams.unregister(key.fd)
                key.data.extend(chunk)
                if len(key.data) > cap:
                    raise ValueError("oversized observer output")
    proc.wait(timeout=max(0, end - time.monotonic()))
    return bytes(out), bytes(err)


def _project(record, keys):
    return {key: record[key] for key in keys if key in record}


def _sample(control, status, now, silence):
    """Pass only work signals and routing flags. Keep requests, sessions and receipts out of tools."""
    facts = _project(
        status.get("facts", {}),
        ("identity", "frontier", "artifacts", "outcome", "verification", "worker_now"),
    )
    previous = _project(
        control.get("work", {}),
        ("started", "seen", "checks", "checkpoint", "last_progress", "intervention", "verification"),
    )
    if control.get("failure"):
        previous.pop("intervention", None)
    if "last_progress" in previous:
        previous["last_progress"] = _project(previous["last_progress"], ("source", "time", "evidence"))
    if "seen" in previous:
        previous["seen"] = _project(previous["seen"], ("frontier", "outcome", "artifacts", "checkpoint"))
    if "frontier" in facts:
        facts["frontier"] = [list(row) for row in facts["frontier"]]
    for record in (facts, previous):
        if "verification" in record:
            record["verification"] = _project(
                record["verification"],
                ("attempt", "test", "identity", "start", "deadline", "outcome", "checkpoint", "last_outcome"),
            )
    controller = status.get("controller") or {}
    sample = dict(
        previous=previous,
        facts=facts,
        now=now,
        silence=silence,
        pending=any(
            event["generation"] == control["generation"]
            for event in status.get("handoff_events", {}).values()
        ),
        blocked=bool(delivery._blocked(status) or controller.get("phase") in ("completed", "failed")),
        running=controller.get("state") == "running",
    )
    clean, findings = graph_secrets.scan_value(sample)
    if findings:
        raise ValueError("unsafe observation facts")
    return clean


def _write(workspace, name, data):
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > LIMIT:
        raise ValueError("oversized observation")
    (workspace / f"{name}.json").write_bytes(raw)


class _ProbeDispatcher(T.Dispatcher):
    def attempt_dir(self, attempt: str) -> Path:
        return self.workspace / "attempts" / attempt

    def mount(self):
        entry = self.manifest["processes"][PROCESS]
        path = self.workspace / "process.edn"
        path.write_bytes(verify_pins(self.run))
        mounted = self.store.graph_mount({"file": str(path), "as": PROCESS})
        if mounted["sha256"] != entry["mount_sha256"] or mounted["namespace"] != entry["namespace"]:
            raise ValueError("observer mount mismatch")
        return self.start_process(PROCESS)

    def advance(self, process, name):
        rows = self.actionable(process)
        if len(rows) != 1 or rows[0]["element"] != f"{PROCESS}#probe/{name}":
            raise ValueError("unexpected observer process step")
        step = self.resolve(process, rows[0])
        call = step.call
        if not call or call.tool != f"observer-{name}" or call.spec["mode"] != "read-only" or step.checks:
            raise ValueError("invalid observer executor")
        attempt = self.claim(process, step.occurrence)["attempt"]
        dispatch = self.execute
        outcome = dispatch(step, attempt)
        if outcome.kind != "complete" or not outcome.outputs or outcome.evidence["redactions"]:
            raise G.MomoError(f"observer-{name}-failed", "missing or invalid observer tool result")
        self.submit(step, attempt, outcome)
        return outcome.outputs, outcome.digest


def evaluate(run, pim, scratch, deadline, control, status, now, silence):
    """The target provides pins and the stop fence only. Every occurrence and ack is disposable."""
    sample = _sample(control, status, now, silence)
    _write(scratch, "sample", sample)
    with G.open_store(pim, None, scratch / "store", create=True, backend="edn", cwd=scratch) as store:
        dispatcher = _ProbeDispatcher(run, pim, store, workspace=scratch, claimant="plan-observer")
        dispatcher.observer_deadline = deadline
        dispatcher.observer_control = control
        if dispatcher.control_generation != control["generation"]:
            raise ValueError("stale observation")
        process = dispatcher.mount()
        digests = {}
        results = {}
        for name, output in STEPS:
            if time.monotonic() >= deadline:
                raise TimeoutError("observer deadline expired")
            values, digests[name] = dispatcher.advance(process, name)
            results[output] = values[output]
            _write(scratch, output, values[output])
        if dispatcher.show(process)["status"] != "completed" or time.monotonic() >= deadline:
            raise ValueError("incomplete observation")
    work = results["classification"]["work"]
    decision = results["recommendation"]
    if (
        set(decision) != {"decision", "route"}
        or decision["decision"] != work["decision"]
        or decision["decision"] not in DECISIONS
        or decision["route"] not in ROUTES
        or (
            decision["route"] in {"controller", "foreground"}
            and (
                decision["route"] != results["observation"]["target"]
                or sample["blocked"]
                or not sample["pending"]
                or (decision["route"] == "controller") != sample["running"]
                or work.get("intervention")
                or work["decision"] in {"unknown", "waiting", "suspected_stall"}
            )
        )
    ):
        raise ValueError("invalid observation decision")
    status.pop("facts", None)
    status.update(work=work, recipe={**decision, "steps": digests})
