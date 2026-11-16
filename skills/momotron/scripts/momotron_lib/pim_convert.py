"""YAML → PIM EDN conversion for Momotron plans and processes (editor tooling only).

This module only *writes* EDN text. It does not read EDN and does not implement graph or
application semantics: PIM validates, instantiates and executes what this module writes
(``pim_backend``). The field mapping follows the edn-native-pim plan's contracts §M:

* plan → one top-level ``epic`` (alias = plan id) carrying plan metadata; each plan epic →
  ``epic`` contained by it; each step → issue-app ``task``; ``depends_on`` → ``depends-on``
  (blocks dependent → prerequisite); ``epic`` membership → ``contains``.
* process → ``(process ...)`` scope under the ``process`` app; start/end/task/gateway →
  ``start``/``end``/``task``/``exclusive-gateway``; edges → ``sequence-flow`` with
  ``{:outcome ...}``.

Anything the bounded PIM profile cannot represent is returned as a **gap** (a list of
``{"path", "field", "reason"}``); :func:`require_no_gaps` turns gaps into a ``pim-gap`` error,
so nothing is silently dropped. Data-only mappings (fields PIM stores but does not interpret)
are returned as **notes**.
"""

from __future__ import annotations

import math
import re
from typing import Any

from .errors import MomoError

KEYWORD_SAFE = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-.]*$")

# Values that are enumerations in Momotron and keywords in the P0 fixtures (F-01/F-04).
KEYWORD_PATHS_PROCESS = {("kind",), ("executor", "kind")}
NODE_TYPE = {"start": "start", "end": "end", "task": "task", "gateway": "exclusive-gateway"}

PLAN_META_KEYS = (
    "title",
    "objective",
    "review_process",
    "motivation",
    "scope",
    "environment",
    "bindings",
    "inputs",
    "outputs",
    "successor_of",
    "criteria",
)
PLAN_STEP_KEYS = (
    "title",
    "description",
    "description_asset",
    "executor",
    "process",
    "params",
    "inputs",
    "outputs",
    "rework",
    "checks",
    "outcomes",
    "default",
    "attachments",
)
PROCESS_META_KEYS = ("title", "version", "kind", "description", "parameters", "inputs", "outputs")
PROCESS_NODE_KEYS = (
    "title",
    "description",
    "executor",
    "process",
    "params",
    "outcomes",
    "default",
    "rework",
    "checks",
    "outputs",
    "inputs",
)


# ------------------------------------------------------------------------ EDN writer


class Keyword(str):
    """A string to be written as an EDN keyword."""


def edn_string(s: str) -> str:
    out = s.replace("\\", "\\\\").replace('"', '\\"')
    out = out.replace("\n", "\\n").replace("\t", "\\t").replace("\r", "\\r")
    return f'"{out}"'


def edn_key(k: Any) -> str:
    k = str(k)
    return f":{k}" if KEYWORD_SAFE.match(k) else edn_string(k)


def edn(value: Any) -> str:
    """One EDN value. Maps get keyword keys where the key is keyword-safe, else string keys."""
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Keyword):
        return f":{value}"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise MomoError("pim-gap", f"non-finite number {value!r} has no EDN representation")
        return repr(value)
    if isinstance(value, str):
        return edn_string(value)
    if isinstance(value, dict):
        return "{" + " ".join(f"{edn_key(k)} {edn(v)}" for k, v in value.items()) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + " ".join(edn(v) for v in value) + "]"
    raise MomoError("pim-gap", f"value of type {type(value).__name__} has no EDN representation")


def _alias(s: str, where: str) -> str:
    if not re.match(r"^[A-Za-z][A-Za-z0-9_\-]*$", s):
        raise MomoError("pim-gap", f"{where}: id {s!r} is not a valid PIM alias")
    return s


def _props(d: dict, indent: str) -> str:
    if not d:
        return "{}"
    items = [f"{edn_key(k)} {edn(v)}" for k, v in d.items()]
    return "{" + f"\n{indent} ".join(items) + "}"


def _kw_executor(ex: dict) -> dict:
    out = dict(ex)
    if isinstance(out.get("kind"), str):
        out["kind"] = Keyword(out["kind"])
    return out


# --------------------------------------------------------------------- processes


def process_to_edn(doc: dict, namespace: str | None = None) -> tuple[str, list[dict], list[dict]]:
    """Return ``(edn_text, gaps, notes)`` for a validated Momotron process document."""
    pid = _alias(doc["id"], "process")
    ns = namespace or f"{pid}-process"
    gaps: list[dict] = []
    notes: list[dict] = []
    for key in ("approval_gate",):
        if key in doc:
            gaps.append({"path": f"{pid}.{key}", "field": key, "reason": "review approval semantics are outside the bounded profile"})
    if doc.get("kind") in ("review", "planning"):
        gaps.append(
            {"path": f"{pid}.kind", "field": "kind",
             "reason": f"{doc['kind']} process semantics (approval, planning) are outside the bounded profile; kept as data"}
        )
    meta = {}
    for k in PROCESS_META_KEYS:
        if k in doc:
            v = doc[k]
            if k == "kind":
                v = Keyword(v)
            elif k == "parameters":
                v = {pn: {**spec, **({"type": Keyword(spec["type"])} if "type" in spec else {})}
                     for pn, spec in v.items()}
            meta[k] = v
    if "parameters" in doc:
        notes.append({"path": f"{pid}.parameters", "field": "parameters",
                      "note": "data on the process node; Momotron binds params and {param:…} itself"})
    lines = [
        f";; Momotron process {pid!r} (version {doc.get('version', '?')}) converted to PIM EDN.",
        "(pim {:format :pim/document :version 1 :role :definition :id " + edn_string(pid) + "}",
        f"  (namespace {ns} {{:app process}}",
        f"    (process {pid}",
        "      " + _props(meta, "      "),
    ]
    for n in doc.get("nodes", []):
        nid = _alias(n["id"], f"{pid}.nodes")
        t = n.get("type")
        if t not in NODE_TYPE:
            gaps.append(
                {"path": f"{pid}.nodes.{nid}", "field": "type",
                 "reason": f"`{t}` nodes are outside the bounded profile (unsupported_bpmn_construct)"}
            )
            continue
        props = {}
        for k in PROCESS_NODE_KEYS:
            if k not in n:
                continue
            v = n[k]
            if k == "executor":
                v = _kw_executor(v)
                if v.get("kind") == "builtin":
                    gaps.append({"path": f"{pid}.nodes.{nid}.executor", "field": "executor",
                                 "reason": "builtin executor ops are planning-only"})
            elif k == "outcomes":
                v = [Keyword(o) for o in v]
            elif k == "default":
                v = Keyword(v)
            props[k] = v
        for k in ("phase", "candidate"):
            if k in n:
                gaps.append({"path": f"{pid}.nodes.{nid}.{k}", "field": k,
                             "reason": "planning-only feature outside the bounded profile"})
        form = NODE_TYPE[t]
        body = f"({form} {nid}" + (f"\n        {_props(props, '        ')}" if props else "") + ")"
        lines.append("      " + body)
    for i, e in enumerate(doc.get("edges", []), 1):
        extra = f" {{:outcome :{e['outcome']}}}" if e.get("outcome") else ""
        lines.append(f"      (sequence-flow f{i} {e['from']} {e['to']}{extra})")
    lines[-1] += ")))"
    return "\n".join(lines) + "\n", gaps, notes


# ------------------------------------------------------------------------- plans


def plan_to_edn(doc: dict, namespace: str | None = None) -> tuple[str, list[dict], list[dict]]:
    """Return ``(edn_text, gaps, notes)`` for a validated Momotron plan document."""
    pid = _alias(doc["id"], "plan")
    ns = namespace or pid
    gaps: list[dict] = []
    notes: list[dict] = []
    meta = {k: doc[k] for k in PLAN_META_KEYS if k in doc}
    if "review_process" in doc:
        notes.append({"path": f"{pid}.review_process", "field": "review_process",
                      "note": "data only; review/approval semantics stay outside the bounded profile"})
    if "criteria" in doc:
        notes.append({"path": f"{pid}.criteria", "field": "criteria",
                      "note": "verified_by holds step ids as strings; PIM does not resolve them"})
    lines = [
        f";; Momotron plan {pid!r} converted to PIM EDN (issue app).",
        "(pim {:format :pim/document :version 1 :role :definition :id " + edn_string(pid) + "}",
        f"  (namespace {ns} {{:app issue}}",
        f"    (epic {pid}",
        "      " + _props(meta, "      ") + ")",
    ]
    epics = []
    for e in doc.get("epics", []):
        eid = _alias(e["id"], "epics")
        epics.append(eid)
        props = {k: e[k] for k in ("title", "description") if k in e}
        lines.append(f"    (epic {eid} {_props(props, '      ')})")
    members: list[tuple[str, str]] = [(pid, e) for e in epics]
    deps: list[tuple[str, str]] = []
    for s in doc.get("steps", []):
        sid = _alias(s["id"], "steps")
        t = s.get("type", "task")
        if t == "gate":
            gaps.append({"path": f"{pid}.steps.{sid}", "field": "type",
                         "reason": "human approval gate (approve/reject) is outside the bounded profile"})
            continue
        props: dict[str, Any] = {}
        for k in PLAN_STEP_KEYS:
            if k not in s:
                continue
            v = s[k]
            if k == "executor":
                v = _kw_executor(v)
                if v.get("kind") == "builtin":
                    gaps.append({"path": f"{pid}.steps.{sid}.executor", "field": "executor",
                                 "reason": "builtin executor ops are planning-only"})
            props[k] = v
        if t == "process":
            notes.append({"path": f"{pid}.steps.{sid}", "field": "process",
                          "note": "process invocation is data on the step; the PIM backend starts a run"})
        props["status"] = Keyword("open")
        # title first, status second: the order the P0 fixture F-01 uses.
        ordered = {"title": props.pop("title")} if "title" in props else {}
        ordered["status"] = props.pop("status")
        ordered.update(props)
        lines.append(f"    (issue {sid}\n      {_props(ordered, '      ')})")
        members.append((s.get("epic") or pid, sid))
        for d in s.get("depends_on", []):
            deps.append((sid, d))
    for container, member in members:
        lines.append(f"    (contains contains-{member} {container} {member})")
    for dependent, prereq in deps:
        lines.append(f"    (depends-on {dependent}-needs-{prereq} {dependent} {prereq})")
    lines[-1] += "))"
    return "\n".join(lines) + "\n", gaps, notes


def require_no_gaps(gaps: list[dict], what: str) -> None:
    if gaps:
        raise MomoError(
            "pim-gap",
            f"{what} uses {len(gaps)} feature(s) the bounded PIM profile cannot represent",
            gaps=gaps,
        )
