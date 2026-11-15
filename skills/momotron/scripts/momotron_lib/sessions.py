"""Adapter session identity and selection acknowledgement (REQ-MOMO-008.e).

Lifecycle identities are distinct and never substituted for one another:

* **bundle** — ``identity.bundle_uid`` (random, created once in the ledger) plus the bundle's
  current location; a copied bundle shares the uid but not the location.
* **run / node / attempt** — ledger identities; one attempt is one dispatch.
* **group** — the unit sharing a session. Under the default ``fresh-per-attempt`` policy the
  group is the attempt itself, so no conversation is carried between attempts.
* **generation** — successive sessions of one group (always 1 under the default policy).
* **acpx session name** — derived here; collision-resistant across bundles, groups, roles and
  attempt IDs that sanitize identically.
* **acpx record / ACP session / native session** — IDs reported by acpx after creation and
  recorded as observed facts; absent when acpx cannot report them, never fabricated.
"""

from __future__ import annotations

import hashlib
import platform
import re
import uuid

from . import ledger as L

POLICY_FRESH = "fresh-per-attempt"
IDENTITY_SCHEMA = "momotron-session-identity/1"


def _slug(s: str, n: int) -> str:
    return (re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-")[:n].strip("-")) or "x"


def ensure_bundle_uid(state: dict) -> str:
    """The bundle's stable identity, created once inside a ledger transaction."""
    ident = state.setdefault("identity", {})
    if not ident.get("bundle_uid"):
        ident["bundle_uid"] = uuid.uuid4().hex
        ident["created_at"] = L.now()
    return ident["bundle_uid"]


def session_identity(
    state: dict,
    att: dict,
    location: str,
    role: str | None = None,
    group: str | None = None,
    generation: int = 1,
    policy: str = POLICY_FRESH,
) -> dict:
    """Identity of the adapter session for one dispatch (call inside a transaction).

    The name hashes the unsanitized bundle uid, location, group, role and generation, so two
    bundles sharing a working directory and node IDs, or attempt IDs that differ only in
    characters a name cannot hold, never share a session. The readable prefix is cosmetic.
    """
    uid = ensure_bundle_uid(state)
    group = group or f"attempt:{att['id']}"
    key = "\0".join([uid, location, group, role or "", str(generation)])
    digest = hashlib.sha256(key.encode()).hexdigest()[:20]
    label = att["node"] if group.startswith("attempt:") else group.split(":", 1)[-1]
    name = f"momo-{_slug(state.get('plan_id') or '', 20)}-{_slug(label, 24)}-{digest}"
    return {
        "schema": IDENTITY_SCHEMA,
        "bundle_uid": uid,
        "plan_id": state.get("plan_id"),
        "location": location,
        "run": att["run"],
        "node": att["node"],
        "attempt": att["id"],
        "group": group,
        "role": role,
        "generation": generation,
        "policy": policy,
        "session_name": name,
        "host": platform.node(),
    }


def _ax(show: dict | None) -> dict:
    ax = show.get("acpx") if isinstance(show, dict) else None
    return ax if isinstance(ax, dict) else {}


def native_view(show: dict | None) -> dict:
    """Bounded projection of ``acpx sessions show --format json`` for receipts (no message
    history, no environment, no credentials; the model list is summarized)."""
    if not isinstance(show, dict):
        return {"available": False}
    ax = _ax(show)
    models = ax.get("available_models") or []
    return {
        "available": True,
        "acpx_record_id": show.get("acpxRecordId"),
        "acp_session_id": show.get("acpSessionId"),
        "agent_session_id": show.get("agentSessionId"),
        "closed": show.get("closed"),
        "current_model_id": ax.get("current_model_id"),
        "model_control": ax.get("model_control"),
        "available_model_count": len(models) if isinstance(models, list) else None,
        "config_option_ids": sorted(str(o["id"]) for o in _options(show)),
        "usage_tokens": usage_tokens(show),  # reported by acpx, else None (unknown)
    }


def _options(show: dict | None) -> list[dict]:
    return [o for o in (_ax(show).get("config_options") or []) if isinstance(o, dict) and o.get("id")]


def _option_values(opt: dict) -> list[str] | None:
    vals = opt.get("options")
    if not isinstance(vals, list):
        return None  # free-form option: any string is advertised as acceptable
    return [str(v["value"]) for v in vals if isinstance(v, dict) and v.get("value") is not None]


def plan_selection(show: dict | None, model: str | None, config: dict | None) -> tuple[list, dict]:
    """Validate requested model/config against what the session advertises.

    Returns ``(sets, problem)``: ``sets`` is a list of ``(option_id, value)`` to apply;
    ``problem`` is empty when valid, else ``{"code", "message"}``. Nothing unknown is ever
    replaced by a default.
    """
    requested = dict(config or {})
    if model is not None:
        requested["__model__"] = model
    if not requested:
        return [], {}
    if not isinstance(show, dict):
        return [], {
            "code": "selection-unverifiable",
            "message": "acpx did not report session capabilities; the requested model/config "
            "cannot be verified, so the session is not prompted",
        }
    opts = {o["id"]: o for o in _options(show)}
    sets = []
    for key, value in requested.items():
        if key == "__model__":
            opt = next((o for o in opts.values() if o.get("category") == "model"), opts.get("model"))
            ax = _ax(show)
            advertised = _option_values(opt) if opt else ax.get("available_models")
            if opt is None:
                return [], {
                    "code": "model-control-unsupported",
                    "message": f"the agent advertises no model selection option "
                    f"(model_control={ax.get('model_control')!r}); refusing to run with its default",
                }
            if advertised is not None and value not in advertised:
                return [], {
                    "code": "model-unadvertised",
                    "message": f"model {value!r} is not among the {len(advertised)} models the agent "
                    "advertises; no fallback to the default model",
                }
            sets.append((opt["id"], value))
            continue
        opt = opts.get(key)
        if opt is None:
            return [], {"code": "config-unadvertised", "message": f"config option {key!r} is not advertised"}
        vals = _option_values(opt)
        if vals is not None and value not in vals:
            return [], {
                "code": "config-value-unadvertised",
                "message": f"value {value!r} is not advertised for config option {key!r}",
            }
        sets.append((key, value))
    return sets, {}


def acknowledged(show: dict | None, sets: list) -> dict[str, dict]:
    """Per-option acknowledgement after applying ``sets``: the agent's reported current value
    must equal the requested one."""
    out = {}
    cur = {o["id"]: o.get("currentValue") for o in _options(show)} if isinstance(show, dict) else {}
    for oid, value in sets:
        effective = cur.get(oid)
        out[oid] = {"requested": value, "effective": effective, "acknowledged": effective == value}
    return out


# ------------------------------------------------- session policies (REQ-MOMO-017)

POLICIES = (POLICY_FRESH, "persistent-group", "bounded-group")


def effective_policy(spec: dict | None, run_kind: str, independent: bool) -> dict:
    """The frozen per-step policy. Review runs and independent reviewers are always fresh."""
    spec = dict(spec or {})
    if run_kind == "review" or independent or not spec:
        return {"policy": POLICY_FRESH}
    return {
        "policy": spec.get("policy", POLICY_FRESH),
        "group": spec.get("group"),
        "max_tasks_per_generation": spec.get("max_tasks_per_generation"),
        "max_context_tokens": spec.get("max_context_tokens"),
    }


def usage_tokens(show: dict | None) -> int | None:
    """Total tokens acpx reports for the session, or ``None`` (unknown) — never estimated."""
    usage = show.get("cumulative_token_usage") if isinstance(show, dict) else None
    if isinstance(usage, dict):
        total = usage.get("total_tokens", usage.get("totalTokens"))
        return total if isinstance(total, int) else None
    return None


def session_key(policy: dict, role: str | None) -> str:
    return f"{policy['group']}\0{role or ''}"


def plan_session(
    state: dict,
    att: dict,
    policy: dict,
    role: str | None,
    digest: str,
    lost: bool = False,
    usage: int | None = None,
) -> dict:
    """Decide fresh / new / reuse / rotate for one dispatch (pure; inside or outside a txn).

    Returns ``{"action", "reason", "key", "generation", "problem"?}``. ``problem`` means the
    attempt must fail before any prompt: another attempt holds the session (serialized), or an
    earlier attempt in the group has an unreconciled ambiguous effect.
    """
    if policy["policy"] == POLICY_FRESH:
        return {"action": "fresh", "reason": "fresh-per-attempt", "generation": 1}
    key = session_key(policy, role)
    rec = (state.get("sessions") or {}).get(key)
    base = {"key": key}
    if rec is None:
        return dict(base, action="new", reason="first task of the group", generation=1)
    for aid in rec["attempts"]:
        other = state["attempts"].get(aid) or {}
        if aid != att["id"] and other.get("state") == "running":
            return dict(
                base,
                action="refuse",
                generation=rec["generation"],
                problem={"code": "session-busy", "message": f"session group is in use by {aid}"},
            )
        if other.get("state") == "interrupted":
            return dict(
                base,
                action="refuse",
                generation=rec["generation"],
                problem={
                    "code": "session-reconcile-required",
                    "message": f"{aid} in this session group has an unknown outcome; "
                    "a human must `recover` it before the session is used again",
                },
            )
    gen = rec["generation"]
    if lost:
        return dict(
            base, action="rotate", reason="session lost or replaced (or bundle relocated)", generation=gen + 1
        )
    if rec.get("rotate_requested"):
        return dict(
            base, action="rotate", reason="advisor requested rotation at a task boundary", generation=gen + 1
        )
    if rec["digest"] != digest:
        return dict(
            base,
            action="rotate",
            reason="definition/candidate changed since this generation",
            generation=gen + 1,
        )
    if policy["policy"] == "bounded-group":
        cap = policy.get("max_tasks_per_generation") or 1
        if rec["tasks"] >= cap:
            return dict(
                base, action="rotate", reason=f"max_tasks_per_generation {cap} reached", generation=gen + 1
            )
        limit = policy.get("max_context_tokens")
        if limit and usage is not None and usage >= limit:
            return dict(
                base, action="rotate", reason=f"context {usage} >= {limit} tokens", generation=gen + 1
            )
    return dict(base, action="reuse", reason="same group, role and definition", generation=gen)


def build_handoff(bundle, state: dict, rec: dict, digest: str, reason: str) -> dict:
    """Runner-built successor checkpoint from the ledger (not from conversation): accepted
    decisions, artifacts with sha256, checks, and the worker's last checkpoint claim. An
    artifact whose hash no longer matches the hash the runner verified earlier fails it."""
    import hashlib
    from pathlib import Path

    items, problems = [], []
    for aid in rec["attempts"]:
        a = state["attempts"].get(aid) or {}
        if a.get("state") != "decided":
            continue
        root = Path(L.attempt_dir(bundle.path, aid)) / "artifacts"
        verified = {}
        for ev in ((state.get("progress") or {}).get(aid) or {}).get("events", []):
            if ev.get("verified"):
                verified[ev["verified"]["artifact"]] = ev["verified"]["sha256"]
        arts = {}
        for f in sorted(p for p in root.rglob("*") if p.is_file()) if root.is_dir() else []:
            rel = f.relative_to(root).as_posix()
            h = hashlib.sha256(f.read_bytes()).hexdigest()
            if rel in verified and verified[rel] != h:
                problems.append(f"{aid}: {rel} changed after the runner verified it")
            arts[rel] = h
        slot = (state.get("progress") or {}).get(aid) or {}
        last_claim = next(
            (
                e["data"]
                for e in reversed(slot.get("events", []))
                if e.get("kind") == "checkpoint" and e.get("source") == "worker"
            ),
            None,
        )
        items.append(
            {
                "attempt": aid,
                "node": a["node"],
                "decision": (a.get("decision") or {}).get("decision"),
                "checks": [{"name": c["name"], "passed": c["passed"]} for c in a.get("checks", [])],
                "artifacts": arts,
                "worker_checkpoint": last_claim,
            }
        )
    return {
        "schema": "momotron-session-handoff/1",
        "predecessor_generation": rec["generation"],
        "reason": reason,
        "definition_digest": digest,
        "previous_digest": rec["digest"],
        "accepted": items,
        "problems": problems,
    }


def commit_session(
    state: dict,
    att: dict,
    plan: dict,
    digest: str,
    handoff_ref: str | None,
    acp_session_id: str | None = None,
) -> None:
    """Record the dispatch in the group's session record (inside the dispatch transaction)."""
    if plan["action"] in ("fresh", "refuse"):
        return
    sessions = state.setdefault("sessions", {})
    rec = sessions.get(plan["key"])
    if plan["action"] in ("new", "rotate") or rec is None:
        prev = rec
        rec = {
            "generation": plan["generation"],
            "tasks": 0,
            "attempts": [],
            "digest": digest,
            "started_by": att["id"],
            "acp_session_id": acp_session_id,
            "predecessor": (
                {"generation": prev["generation"], "reason": plan["reason"], "handoff": handoff_ref}
                if prev
                else None
            ),
            "history": (prev or {}).get("history", [])
            + ([{k: prev[k] for k in ("generation", "tasks", "attempts")}] if prev else []),
        }
        sessions[plan["key"]] = rec
    rec["tasks"] += 1
    rec["attempts"] = rec["attempts"] + [att["id"]]
    if acp_session_id:
        rec["acp_session_id"] = acp_session_id


def note_session(state: dict, plan: dict, name: str, acp_session_id: str | None) -> None:
    """Record the group session's name and ACP session ID after creation (or reuse)."""
    rec = (state.get("sessions") or {}).get(plan.get("key") or "")
    if rec is None:
        return
    rec["session_name"] = name
    if acp_session_id:
        rec["acp_session_id"] = acp_session_id
