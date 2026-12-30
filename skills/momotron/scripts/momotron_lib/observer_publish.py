# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Verified delivery and the portable, final observation of a run."""

import hashlib
import math
import os
import re
import subprocess

from . import graph_execute as X
from . import graph_rewrites as rewrites
from . import graph_secrets as secrets
from . import observer_control as fence
from . import observer_delivery, observer_shutdown, pim_backend
from .errors import MomoError

OBSERVATION = "controller/observer.json"
DIGEST = re.compile(r"[0-9a-f]{64}")


def request(remote, ref, expected_commit, *, workspace, refuse_drift, terminal, allow_secrets):
    if remote is None and ref is None and expected_commit is None:
        return None
    if (
        not remote
        or remote.startswith("-")
        or not ref
        or not ref.startswith("refs/heads/")
        or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", expected_commit or "")
        or not workspace
        or not refuse_drift
        or terminal
        or allow_secrets
    ):
        raise MomoError(
            "usage",
            "verified publish requires --remote, --ref refs/heads/BRANCH, --expected-commit FULL_OID, "
            "--workspace and --refuse-drift, without --terminal or --allow-secrets",
        )
    secrets.refuse_input("publish", ref=ref)
    # A remote may contain a credential or an absolute path. Keep only an identity for retries.
    return dict(
        remote_sha256=hashlib.sha256(remote.encode()).hexdigest(), ref=ref, expected_commit=expected_commit
    )


def _git(workspace, *args):
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    env.update(
        GIT_TERMINAL_PROMPT="0",
        GIT_ASKPASS="false",
        GCM_INTERACTIVE="never",
        GIT_SSH_COMMAND="ssh -oBatchMode=yes",
    )
    pim_backend.discard_read_view()
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=workspace,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise MomoError("git-check-failed", f"git {args[0]} unavailable or timed out") from None
    if proc.returncode:
        raise MomoError("git-check-failed", f"git {args[0]} failed (exit {proc.returncode})")
    return proc.stdout.splitlines()


def verify_remote(workspace, remote, target):
    ref, expected = target["ref"], target["expected_commit"]
    _git(workspace, "check-ref-format", ref)
    if _git(workspace, "rev-parse", "--verify", "HEAD^{commit}") != [expected]:
        raise MomoError("head-mismatch", "workspace HEAD differs from the expected commit")
    rows = _git(workspace, "ls-remote", "--refs", "--exit-code", "--", remote, ref)
    # ls-remote also matches suffixes. Only an exact, unique branch advertisement counts.
    advertised = (line.partition("\t") for line in rows)
    oids = [oid for oid, _, name in advertised if name == ref]
    if oids != [expected]:
        raise MomoError("remote-mismatch", "the requested remote ref does not identify the expected commit")
    return {**target, "remote_oid": oids[0], "verified_commit": expected}


def match(target, stored):
    if target and (not isinstance(stored, dict) or not target.items() <= stored.items()):
        raise MomoError("publication-conflict", "the archived delivery does not match this request")


def _artifacts(workspace, row):
    result, outputs = row.get("result") or {}, row.get("outputs") or {}
    artifacts = result.get("artifacts", {})
    if (
        outputs.get("ok", True) is not True
        or any(c.get("ok") is not True for c in result.get("checks", []))
        or not isinstance(artifacts, dict)
        or ("artifacts" in outputs and set(outputs["artifacts"]) != set(artifacts))
    ):
        raise ValueError("failed check or incomplete artifact declaration")
    for name, digest in artifacts.items():
        if not DIGEST.fullmatch(digest) or not (workspace / name).resolve().is_relative_to(workspace):
            raise ValueError("invalid artifact")
    return sorted(artifacts.values())


def _accepted_check(ctl, row, starts):
    attempt = row["attempt"]
    directory = ctl.run.path / "attempts" / attempt
    pending = rewrites.live_json(ctl.run.path, directory / "pending.json") or {}
    receipt = X._read(directory / "ack.json") or {}
    ack = receipt.get("ack") or {}
    digest = X._accepted_digest(ctl.pl, row)
    if (
        row["status"] != "succeeded"
        or receipt.get("refused")
        or not (pending["attempt"] == ack["attempt"] == attempt)
        or not (pending["kind"] == ack["kind"] == "complete")
        or not (pending["result_sha256"] == ack["result_sha256"] == digest)
        or X.T.Outcome("complete", pending["outputs"], pending["result"]).digest != digest
    ):
        raise ValueError("inconsistent acceptance")
    X.verify_submission(ctl.pl, pending)
    check = dict(attempt=attempt, result_sha256=digest, artifacts=_artifacts(ctl.workspace, row))
    verification = X._read(directory / "verification.json")
    if verification is not None:
        if (
            verification["attempt"] != attempt
            or verification["outcome"] != "passed"
            or verification["deadline"] != starts[attempt]["deadline"]
            or type(verification["checkpoint"]) is not int
            or verification["checkpoint"] < 1
        ):
            raise ValueError("incomplete verification")
        check["checkpoint"] = verification["checkpoint"]
    return check


def accepted_checks(ctl, state):
    """PIM identifies the required attempts, even if a local receipt was removed."""
    doc = X._controller_doc(ctl.run)
    if not state or any(ctl._decision_state(state)) or X.recovery.held(ctl.run, doc):
        raise MomoError("checks-incomplete", "unresolved decision or worker recovery")
    tasks = [row for row in ctl.attempts() if row["occurrence_kind"] == "task"]
    # A successful PIM retry supersedes prior failed attempts for the same step.
    checks, succeeded = [], set()
    for row in reversed(tasks):
        step = row["owner"], row["hook"], row["element"]
        if row["status"] == "failed" and step in succeeded:
            continue
        try:
            checks.append(_accepted_check(ctl, row, doc.get("worker_starts") or {}))
        except (KeyError, TypeError, ValueError, OSError, AttributeError) as exc:
            raise MomoError(
                "checks-incomplete", "missing or inconsistent accepted check", attempt=row["attempt"]
            ) from exc
        succeeded.add(step)
    if not checks:
        raise MomoError("checks-incomplete", "no accepted task checks")
    return checks[::-1]


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _handoffs(run):
    rows = []
    try:
        events = observer_delivery._read(run)["events"]
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as exc:
        raise MomoError("invalid-control", "unreadable observer handoffs") from exc
    for event in events.values():
        attempt = event.get("attempt") if isinstance(event, dict) else None
        if (
            not isinstance(attempt, str)
            or not DIGEST.fullmatch(attempt)
            or type(event.get("generation")) is not int
        ):
            raise MomoError("invalid-control", "invalid observer handoff")
        row = dict(attempt=attempt, generation=event["generation"])
        for field, allowed in (
            ("kind", ("worker", "verification")),
            ("state", ("pending", "claimed", "acknowledged")),
            (
                "evidence",
                (
                    "result.json",
                    "worker-completion.json",
                    "pending.json",
                    "verification.json",
                    "pim-accepted",
                ),
            ),
            ("route", ("controller", "foreground", "deferred")),
            ("disposition", ("settled", "observed-at-boundary")),
        ):
            if event.get(field) in allowed:
                row[field] = event[field]
        rows.append(row)
    return rows


def quiesce(run, state, outcome, checks):
    """Under the controller lock, revoke the timer and take one portable observation."""
    control = fence.control(run) if run.meta.get("control_version") else {}
    watched = control.get("watched") or control.get("lease")
    path = run.path / OBSERVATION
    if checks or watched or path.exists() or (run.path / "handoffs.json").exists():
        generation = control.get("generation", 0)
        progress = control.get("last_progress") or {}
        gap = control.get("last_gap") or {}
        if not isinstance(progress, dict) or not isinstance(gap, dict):
            raise MomoError("invalid-control", "invalid observer progress or gap")
        decision = control.get("decision")
        if decision not in ("working", "checking", "waiting", "suspected_stall", "stopped"):
            decision = "unknown"
        # inspect takes an exclusive generation bound. Include this generation's children.
        groups = observer_shutdown.inspect(run, generation + 1)
        record = {
            "run_id": run.run_id,
            "generation": generation,
            "observed_at": X._now(),
            "outcome": outcome,
            "counts": {"total": len(state), "closed": sum(o["closed"] for o in state.values())},
            "decision": decision,
            "last_progress": {
                "source": progress.get("source")
                if progress.get("source") in ("frontier", "outcome", "artifacts", "checkpoint")
                else None,
                "time": _number(progress.get("time")),
                "evidence": progress.get("evidence")
                if isinstance(progress.get("evidence"), str) and DIGEST.fullmatch(progress["evidence"])
                else None,
            },
            "last_sample": _number(control.get("last_sample")),
            "gap": control.get("gap") is True,
            "gap_start": _number(control.get("gap_start")),
            "last_gap": {k: _number(gap.get(k)) for k in ("start", "end")},
            "handoffs": _handoffs(run),
            "inventory": {
                key: sorted(i if re.fullmatch(r"[0-9a-f]{32}", i) else "unknown" for i in ids)
                for key, ids in groups.items()
            },
            "checks": checks,
        }
        X.T._write_json(path, record)
    if control.pop("lease", None) is not None:
        fence._save(run, control)
    return control


def seal(run, observed):
    """Called under the lease guard at terminal commit. Refuse any intervening reclaim."""
    if not run.meta.get("control_version"):
        return
    current = fence.control(run)
    if observed is not None and observed != current:
        raise MomoError("control-stale", "observer changed during publication")
    current.pop("lease", None)
    current.update(watched=False, sealed=True)
    fence._save(run, current)
