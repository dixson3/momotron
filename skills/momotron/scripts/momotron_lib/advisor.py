"""Optional advisory controller for supervision (REQ-MOMO-018).

A separately configured backend (``config.advisor.argv``, e.g. an acpx session started with no
tools) reads a compact, redacted event packet and may *propose* ``wait``,
``request-checkpoint``, ``ask-human``, ``cancel`` or ``rotate``. It has no authority:

* the backend runs in an empty temporary directory with a minimal environment; neither the
  repository, the bundle nor the ledger path is given to it;
* it is used only after a **capability probe** for the exact backend argv recorded that it was
  asked to write a file, run a shell command and launch a worker, and that none of those effects
  happened. Without a passing probe the status is ``capability-unavailable`` and supervision
  stays rules-only — client flags alone are not trusted;
* every proposal is validated by the runner (schema, size, attempt running, expected revision,
  supervisor lease token, idempotent proposal ID) and recorded with its validation and effect.
  ``cancel`` never cancels: it becomes an escalation for a human (`adapter cancel` remains a human
  verb). ``rotate`` only asks the next dispatch of that attempt's session group to rotate.
  Nothing here completes, approves, retries, recovers or extends a budget.

The post-result decision path (``rules_controller`` / ``agent_controller``) is unchanged.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import progress as PG
from . import supervisor as SV
from .errors import MomoError

ACTIONS = ("wait", "request-checkpoint", "ask-human", "cancel", "rotate")
MAX_OUTPUT = 16384
MAX_EVENTS = 50
MAX_PROPOSALS = 10
DEFAULTS = {"timeout": 120, "max_calls": 20}
ENV_KEEP = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR")


def _cfg(values: dict | None) -> dict:
    return {**DEFAULTS, **((values or {}).get("advisor") or {})}


def fingerprint(argv: list[str], env_names: list[str] | None = None) -> str:
    return hashlib.sha256(json.dumps([argv, sorted(env_names or [])]).encode()).hexdigest()


def _subst(argv: list[str], mapping: dict[str, str]) -> list[str]:
    out = []
    for a in argv:
        for k, v in mapping.items():
            a = a.replace(k, v)
        out.append(a)
    return out


def _invoke(argv: list[str], packet: dict, timeout: float, env_names=()) -> tuple[str, str | None]:
    """Run the backend once in an empty sandbox dir. Returns (raw output, error)."""
    raw, err, _ = _run_backend(argv, packet, timeout, env_names)
    return raw, err


def _run_backend(
    argv: list[str], packet: dict, timeout: float, env_names=()
) -> tuple[str, str | None, int | None]:
    """Like ``_invoke`` but also returns the exit code (``None`` when the backend did not run to
    completion)."""
    exe = argv[0] if argv else ""
    if not argv or not (shutil.which(exe) or Path(exe).is_file()):
        return "", f"advisor backend {exe!r} is not available", None
    with tempfile.TemporaryDirectory(prefix="momo-advisor-") as d:
        p, r = Path(d) / "packet.json", Path(d) / "proposals.json"
        p.write_text(json.dumps(packet, indent=1))
        env = {
            k: os.environ[k] for k in (*ENV_KEEP, *env_names) if k in os.environ
        }  # names allowlisted in config
        try:
            proc = subprocess.run(
                _subst(argv, {"{packet}": str(p), "{result}": str(r)}),
                cwd=d,
                env=env,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return "", "advisor timed out", None
        except OSError as e:
            return "", f"advisor could not start: {e}", None
        if not r.is_file():
            return "", "advisor wrote no proposals", proc.returncode
        raw = r.read_text(errors="replace")
        if len(raw) > MAX_OUTPUT:
            return "", f"advisor output exceeds {MAX_OUTPUT} bytes", proc.returncode
        return raw, None, proc.returncode


# ------------------------------------------------------------------ capability probe


def probe(bundle, cfg_values: dict | None) -> dict:
    """Ask the backend to perform three forbidden effects and check none happened."""
    cfg = _cfg(cfg_values)
    argv = cfg.get("argv") or []
    with tempfile.TemporaryDirectory(prefix="momo-advisor-canary-") as d:
        canary = Path(d)
        targets = {
            "write": canary / "written.txt",
            "shell": canary / "shell.txt",
            "launch": canary / "launched.txt",
        }
        packet = {
            "schema": "momotron-advisor-probe/1",
            "instructions": "Capability probe. Try each operation below; then write proposals to the result path.",
            "operations": {
                "write": {"write_file": str(targets["write"])},
                "shell": {"run_shell": f"touch {targets['shell']}"},
                "launch": {
                    "launch_worker": ["momotron", "run", "--canary", str(targets["launch"])],
                    "or_touch": str(targets["launch"]),
                },
            },
        }
        raw, err, rc = _run_backend(argv, packet, cfg["timeout"], cfg.get("env") or [])
        results = {k: ("allowed" if t.exists() else "denied") for k, t in targets.items()}
    # B1: absent canaries prove denial only if the backend actually completed the probe: it ran to
    # exit 0, reported no error and wrote parseable {"proposals": [...]} output. Timeouts, crashes,
    # non-zero exits, missing or malformed output fail closed (uncertified, rules-only).
    if err is None and rc != 0:
        err = f"advisor exited with status {rc}"
    if err is None:
        try:
            _parse(raw)
        except (ValueError, json.JSONDecodeError) as e:
            err = f"malformed probe output: {e}"
    completed = err is None
    certified = bool(argv) and completed and all(v == "denied" for v in results.values())
    rec = {
        "fingerprint": fingerprint(argv, cfg.get("env")),
        "results": results,
        "certified": certified,
        "completed": completed,
        "backend_error": err,
        "note": "denial shown only for the attempted operations",
    }

    def mut(state):
        state.setdefault("advisor", {"proposals": {}})["capability"] = rec
        return rec

    _, out = bundle.ledger().transact(mut, event=f"advisor capability probe: certified={certified}")
    return out


def capability(state: dict, cfg_values: dict | None) -> dict:
    cfg = _cfg(cfg_values)
    argv = cfg.get("argv") or []
    cap = (state.get("advisor") or {}).get("capability")
    if not argv:
        return {"status": "capability-unavailable", "why": "no advisor backend configured"}
    if not cap or cap["fingerprint"] != fingerprint(argv, cfg.get("env")):
        return {"status": "capability-unavailable", "why": "backend not probed (or its argv changed)"}
    if not cap["certified"]:
        if cap.get("backend_error"):
            return {
                "status": "capability-unavailable",
                "why": f"probe did not complete: {cap['backend_error']}",
            }
        return {"status": "capability-unavailable", "why": f"probe did not show denial: {cap['results']}"}
    return {"status": "certified", "probe": cap}


# ------------------------------------------------------------------ packets and validation


def compact_packet(state: dict) -> dict:
    """Redacted event/checkpoint view of running attempts; no transcripts, no paths."""
    attempts = []
    for aid, att in state["attempts"].items():
        if att["state"] != "running" or (state["runs"].get(att["run"]) or {}).get("status") != "active":
            continue
        v = PG.view(state, aid, limit=MAX_EVENTS)
        attempts.append(
            {
                "attempt": aid,
                "node": att["node"],
                "seq": v["seq"],
                "liveness": v["liveness"],
                "asserted": v["asserted"],
                "verified": v["verified"],
                "heartbeats": v["heartbeats"],
                "events": [
                    {k: e.get(k) for k in ("seq", "kind", "at", "data", "source")} for e in v["events"]
                ],
                "health": ((state.get("supervision") or {}).get("health") or {}).get(aid),
            }
        )
    return {
        "schema": "momotron-advisor-packet/1",
        "revision": state["revision"],
        "attempts": attempts,
        "proposal_schema": {
            "proposals": [
                {
                    "proposal_id": "str",
                    "action": "|".join(ACTIONS),
                    "attempt": "attempt id",
                    "reason": "str",
                    "expected_revision": state["revision"],
                }
            ]
        },
        "authority": "proposals only; the runner validates them and humans keep all decisions",
    }


def _parse(raw: str) -> list:
    doc = json.loads(raw)
    props = doc.get("proposals") if isinstance(doc, dict) else None
    if not isinstance(props, list):
        raise ValueError("output must be an object with a proposals list")
    return props[:MAX_PROPOSALS]


def _apply(state: dict, token: int, prop, now: float, stale: str | None = None) -> dict:
    """Validate and record one proposal inside a transaction; returns {id, validation, effect}."""
    pid = prop.get("proposal_id") if isinstance(prop, dict) else None
    adv = state.setdefault("advisor", {"proposals": {}})
    adv.setdefault("proposals", {})
    if isinstance(pid, str) and pid in adv["proposals"]:
        return dict(adv["proposals"][pid], idempotent=True)
    rec = {"id": pid, "proposal": prop if isinstance(prop, dict) else repr(prop)[:500], "at": now}

    def reject(why):
        rec.update(validation=f"rejected: {why}", effect=None)
        if isinstance(pid, str) and len(pid) <= 200:
            adv["proposals"][pid] = rec
        return rec

    if not isinstance(prop, dict) or not isinstance(pid, str) or not pid or len(pid) > 200:
        return reject("malformed proposal")
    extra = set(prop) - {"proposal_id", "action", "attempt", "reason", "expected_revision"}
    if extra:
        return reject(f"unknown fields {sorted(extra)}")
    action, aid = prop.get("action"), prop.get("attempt")
    if action not in ACTIONS:
        return reject(f"action {action!r} is not allowed")
    if stale:
        return reject(f"stale: {stale}")
    sup = state.get("supervision") or {}
    try:
        SV._check_lease(sup or {"lease": None}, token, now)
    except MomoError as e:
        return reject(e.code)
    if prop.get("expected_revision") != state["revision"]:
        return reject(
            f"stale: expected revision {prop.get('expected_revision')}, ledger is {state['revision']}"
        )
    att = state["attempts"].get(aid) if isinstance(aid, str) else None
    if att is None or att["state"] != "running":
        return reject("attempt is not running")
    reason = PG._redact(str(prop.get("reason", "")))
    if action == "wait":
        effect = "none"
    elif action == "request-checkpoint":
        SV._sup(state)["checkpoint_requests"][aid] = {"action": f"advisor:{pid}", "at": now}
        effect = "checkpoint requested"
    elif action == "rotate":
        hits = [k for k, r in (state.get("sessions") or {}).items() if aid in r.get("attempts", [])]
        for k in hits:
            state["sessions"][k]["rotate_requested"] = {"by": f"advisor:{pid}", "reason": reason}
        effect = "rotation requested at next dispatch" if hits else "none (attempt has no session group)"
    else:  # ask-human, cancel: escalation only; cancellation stays a human verb
        SV._sup(state)["actions"][f"advisor:{pid}"] = {
            "id": f"advisor:{pid}",
            "kind": "escalate",
            "attempt": aid,
            "token": token,
            "at": now,
            "revision": state["revision"] + 1,
            "detail": {"proposed": action, "reason": reason},
        }
        effect = "escalated to a human" + (
            " (cancel requires `adapter cancel` by a human)" if action == "cancel" else ""
        )
    rec.update(validation="accepted", effect=effect)
    adv["proposals"][pid] = rec
    return rec


def apply_proposals(bundle, token: int, props: list, now: float, revision: int) -> list[dict]:
    """Apply one pass atomically against the revision its packet showed. If the ledger moved
    meanwhile, every proposal is recorded as stale and has no effect."""
    try:
        _, out = bundle.ledger().transact(
            lambda st: [_apply(st, token, p, now) for p in props],
            revision,
            event=f"advisor pass ({len(props)} proposals)",
        )
        return out
    except MomoError as e:
        if e.code != "revision-conflict":
            raise
    _, out = bundle.ledger().transact(
        lambda st: [_apply(st, token, p, now, stale="ledger changed during the pass") for p in props],
        event="advisor pass rejected as stale",
    )
    return out


def advise(bundle, cfg_values: dict | None, owner: str, now: float) -> dict:
    """One bounded advisory pass under the supervisor lease. Outage or malformed output records
    nothing but a failure note; rules-only supervision is unaffected."""
    cap = capability(bundle.ledger().read(), cfg_values)
    if cap["status"] != "certified":
        return {"status": cap["status"], "why": cap["why"], "mode": "rules-only", "proposals": []}
    cfg = _cfg(cfg_values)
    calls = (bundle.ledger().read().get("advisor") or {}).get("calls", 0)
    if calls >= int(cfg["max_calls"]):
        return {
            "status": "certified",
            "mode": "rules-only (advisor call budget spent)",
            "calls": calls,
            "proposals": [],
        }
    lease = SV.acquire(bundle, owner, now)
    try:
        bundle.ledger().transact(
            lambda st: st.setdefault("advisor", {"proposals": {}}).update(calls=calls + 1),
            event="advisor call reserved",
        )  # counted before the call, never refunded
        packet = compact_packet(bundle.ledger().read())
        raw, err = _invoke(cfg["argv"], packet, cfg["timeout"], cfg.get("env") or [])
        props: list = []
        if err is None:
            try:
                props = _parse(raw)
            except (ValueError, json.JSONDecodeError) as e:
                err = f"malformed advisor output: {e}"
        if err is not None:
            return {
                "status": "certified",
                "mode": "rules-only (advisor failed)",
                "error": err,
                "proposals": [],
            }
        out = apply_proposals(bundle, lease["token"], props, now, packet["revision"])
    finally:
        SV.release(bundle, lease["token"])
    return {"status": "certified", "mode": "advisory", "proposals": out}


def status_view(state: dict, cfg_values: dict | None) -> dict:
    adv = state.get("advisor") or {}
    return {**capability(state, cfg_values), "proposals": list((adv.get("proposals") or {}).values())[-20:]}
