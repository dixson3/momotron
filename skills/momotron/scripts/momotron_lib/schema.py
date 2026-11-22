"""Strict structural validation of plan, process and config documents (REQ-MOMO-003.d).

Validation is hand-written (no jsonschema dependency). Every failure names the source file
and the key path. Graph-level rules (reachability, cycles, joins) live in ``graph.py``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from .errors import MomoError

SCHEMA_VERSION = 1
ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
NODE_TYPES = ("start", "end", "task", "subprocess", "gateway", "gate")
STEP_TYPES = ("task", "process", "gate")
PARAM_TYPES = {"string": str, "integer": int, "boolean": bool, "list": list, "mapping": dict}
MAX_REWORK = 20
PROCESS_KINDS = ("general", "review", "planning")
BUILTIN_OPS = ("publish-candidate", "review-candidate")
PHASES = ("planning", "review", "product")


class Ctx:
    def __init__(self, source: str):
        self.source = source

    def fail(self, path: str, msg: str):
        raise MomoError("schema-invalid", f"{self.source}: {path or '<root>'}: {msg}", path=path)


Validator = Callable[[Ctx, str, Any], Any]


def _str(ctx, path, v):
    if not isinstance(v, str):
        ctx.fail(path, f"expected string, got {type(v).__name__}")
    return v


def _int(ctx, path, v):
    if not isinstance(v, int) or isinstance(v, bool):
        ctx.fail(path, f"expected integer, got {type(v).__name__}")
    return v


def _bool(ctx, path, v):
    if not isinstance(v, bool):
        ctx.fail(path, f"expected boolean, got {type(v).__name__}")
    return v


def _ident(ctx, path, v):
    _str(ctx, path, v)
    if not ID_RE.match(v):
        ctx.fail(path, f"invalid identifier {v!r} (letters, digits, _ . -; must start with a letter)")
    return v


def _const(value) -> Validator:
    def check(ctx, path, v):
        if v != value:
            ctx.fail(path, f"expected {value!r}, got {v!r}")
        return v

    return check


def _enum(*values) -> Validator:
    def check(ctx, path, v):
        if v not in values:
            ctx.fail(path, f"expected one of {list(values)}, got {v!r}")
        return v

    return check


def _list(item: Validator) -> Validator:
    def check(ctx, path, v):
        if not isinstance(v, list):
            ctx.fail(path, f"expected list, got {type(v).__name__}")
        return [item(ctx, f"{path}[{i}]", x) for i, x in enumerate(v)]

    return check


def _map_of(value: Validator, key: Validator = _ident) -> Validator:
    def check(ctx, path, v):
        if not isinstance(v, dict):
            ctx.fail(path, f"expected mapping, got {type(v).__name__}")
        return {key(ctx, f"{path}.{k}", k): value(ctx, f"{path}.{k}", x) for k, x in v.items()}

    return check


def _any(ctx, path, v):
    return v


def _record(required: dict[str, Validator], optional: dict[str, Validator] | None = None) -> Validator:
    optional = optional or {}

    def check(ctx, path, v):
        if not isinstance(v, dict):
            ctx.fail(path, f"expected mapping, got {type(v).__name__}")
        for k in v:
            if k not in required and k not in optional:
                ctx.fail(f"{path}.{k}".lstrip("."), "unknown key")
        out = {}
        for k, fn in required.items():
            if k not in v:
                ctx.fail(f"{path}.{k}".lstrip("."), "required key missing")
            out[k] = fn(ctx, f"{path}.{k}".lstrip("."), v[k])
        for k, fn in optional.items():
            if k in v:
                out[k] = fn(ctx, f"{path}.{k}".lstrip("."), v[k])
        return out

    return check


def _range(lo: int, hi: int) -> Validator:
    def check(ctx, path, v):
        _int(ctx, path, v)
        if not lo <= v <= hi:
            ctx.fail(path, f"must be between {lo} and {hi}")
        return v

    return check


def _relpath(ctx, path, v):
    """Bundle-relative path: no absolute paths, no parent traversal, no URLs."""
    _str(ctx, path, v)
    if v.startswith("/") or "\\" in v or "://" in v or any(p == ".." for p in v.split("/")):
        ctx.fail(path, f"path {v!r} must be bundle-relative without '..'")
    return v


_argv = _list(_str)
_check = _record({"argv": _argv}, {"cwd": _str, "timeout": _range(1, 86400), "name": _str})
_rework = _record({}, {"max_cycles": _range(1, MAX_REWORK)})
_executor_agent = _record(
    {"kind": _const("agent"), "role": _str},
    {
        "allowed_operations": _list(_str),
        "adapter": _enum("current", "command", "acpx"),
        "timeout": _range(1, 86400),
        "cwd": _str,
        "session": _record(
            {"policy": _enum("fresh-per-attempt", "persistent-group", "bounded-group")},
            {
                "group": _ident,
                "max_tasks_per_generation": _range(1, 1000),
                "max_context_tokens": _range(1, 10**9),
            },
        ),
        "independent": _bool,
    },
)
_executor_script = _record(
    {"kind": _const("script"), "argv": _argv},
    {"cwd": _str, "env": _list(_str), "timeout": _range(1, 86400)},
)
# Runner-owned lifecycle operations; valid only in planning-phase graphs (REQ-MOMO-014).
_executor_builtin = _record({"kind": _const("builtin"), "op": _enum(*BUILTIN_OPS)})
_EXECUTORS = {"agent": _executor_agent, "script": _executor_script, "builtin": _executor_builtin}


def _executor(ctx, path, v):
    if not isinstance(v, dict) or v.get("kind") not in _EXECUTORS:
        ctx.fail(path + ".kind", "executor kind must be 'agent', 'script' or 'builtin'")
    out = _EXECUTORS[v["kind"]](ctx, path, v)
    sess = out.get("session") if v["kind"] == "agent" else None
    if sess and sess["policy"] != "fresh-per-attempt":  # REQ-MOMO-017.a
        if out.get("independent"):
            ctx.fail(path + ".session", "an independent reviewer always runs in a fresh session")
        if not sess.get("group"):
            ctx.fail(path + ".session.group", f"policy {sess['policy']} needs a group")
        if sess["policy"] == "bounded-group" and not sess.get("max_tasks_per_generation"):
            ctx.fail(
                path + ".session.max_tasks_per_generation",
                "bounded-group needs a finite max_tasks_per_generation (usage may be unknown)",
            )
    return out


# ---------------------------------------------------------------- processes

_param = _record({"type": _enum(*PARAM_TYPES)}, {"required": _bool, "default": _any, "description": _str})

_node = _record(
    {"id": _ident, "type": _enum(*NODE_TYPES)},
    {
        "title": _str,
        "description": _str,
        "executor": _executor,
        "process": _ident,
        "params": _map_of(_any),
        "outcomes": _list(_ident),
        "default": _ident,
        "rework": _rework,
        "checks": _list(_check),
        "outputs": _list(_str),
        "inputs": _list(_str),
        "phase": _enum(*PHASES),
        "candidate": _enum("stage"),
    },
)
_edge = _record({"from": _ident, "to": _ident}, {"outcome": _ident})

_process = _record(
    {
        "schema_version": _const(SCHEMA_VERSION),
        "id": _ident,
        "type": _const("Process"),
        "okf_spec": _const("MOMOTRON-PROCESS"),
        "version": _str,
        "title": _str,
        "nodes": _list(_node),
        "edges": _list(_edge),
    },
    {
        "description": _str,
        "kind": _enum(*PROCESS_KINDS),
        "parameters": _map_of(_param),
        "inputs": _list(_str),
        "outputs": _list(_str),
        "approval_gate": _ident,
    },
)


def _node_semantics(ctx: Ctx, nodes: list[dict], where: str) -> None:
    for i, n in enumerate(nodes):
        p = f"{where}[{i}]"
        t = n["type"]
        if t == "task" and "executor" not in n:
            ctx.fail(p, "task node requires an executor")
        if t != "task" and "executor" in n:
            ctx.fail(p + ".executor", f"{t} node cannot have an executor")
        if t == "subprocess" and "process" not in n:
            ctx.fail(p, "subprocess node requires 'process'")
        if t in ("gateway", "gate"):
            outs = n.get("outcomes") or (["approve", "reject"] if t == "gate" else None)
            if not outs:
                ctx.fail(p, "gateway requires a finite non-empty 'outcomes' list")
            if len(set(outs)) != len(outs):
                ctx.fail(p + ".outcomes", "duplicate outcome")
            if "default" in n and n["default"] not in outs:
                ctx.fail(p + ".default", "default must be one of outcomes")
        elif "outcomes" in n or "default" in n:
            ctx.fail(p, f"{t} node cannot declare outcomes")
        if "rework" in n and t != "task":
            ctx.fail(p + ".rework", "rework applies only to task nodes")
        if "candidate" in n and (t != "task" or (n.get("executor") or {}).get("kind") != "agent"):
            ctx.fail(p + ".candidate", "candidate staging applies only to agent task nodes")


def validate_process(doc: Any, source: str) -> dict:
    ctx = Ctx(source)
    out = _process(ctx, "", doc)
    _node_semantics(ctx, out["nodes"], "nodes")
    if "approval_gate" in out:
        gate = next((n for n in out["nodes"] if n["id"] == out["approval_gate"]), None)
        if gate is None or gate["type"] != "gate":
            ctx.fail("approval_gate", f"{out['approval_gate']!r} is not a gate node of this process")
        if "approve" not in (gate.get("outcomes") or ["approve", "reject"]):
            ctx.fail("approval_gate", "the designated approval gate must declare an 'approve' outcome")
        if out.get("kind") == "planning":
            ctx.fail("approval_gate", "planning processes cannot designate product approval")
    return out


# --------------------------------------------------------------------- plans

_step = _record(
    {"id": _ident, "title": _str, "type": _enum(*STEP_TYPES)},
    {
        "epic": _ident,
        "description": _str,
        "description_asset": _relpath,
        "executor": _executor,
        "process": _ident,
        "params": _map_of(_any),
        "depends_on": _list(_ident),
        "inputs": _list(_str),
        "outputs": _list(_str),
        "checks": _list(_check),
        "rework": _rework,
        "outcomes": _list(_ident),
        "default": _ident,
        "attachments": _list(_relpath),
    },
)

_plan = _record(
    {
        "schema_version": _const(SCHEMA_VERSION),
        "id": _ident,
        "type": _const("Plan"),
        "okf_spec": _const("MOMOTRON-PLAN"),
        "title": _str,
        "objective": _str,
        "steps": _list(_step),
    },
    {
        "motivation": _str,
        "review_process": _ident,
        "scope": _record({}, {"include": _list(_str), "exclude": _list(_str)}),
        "environment": _record({}, {"tools": _list(_str), "assumptions": _list(_str)}),
        "bindings": _map_of(_record({}, {"description": _str})),
        "epics": _list(_record({"id": _ident, "title": _str}, {"description": _str})),
        "criteria": _list(_record({"id": _ident, "text": _str}, {"verified_by": _list(_ident)})),
        "inputs": _list(_str),
        "outputs": _list(_str),
        "successor_of": _map_of(_str, _str),
    },
)


def validate_plan(doc: Any, source: str) -> dict:
    ctx = Ctx(source)
    out = _plan(ctx, "", doc)
    epics = {e["id"] for e in out.get("epics", [])}
    seen: set[str] = set()
    for i, s in enumerate(out["steps"]):
        p = f"steps[{i}]"
        if s["id"] in seen:
            ctx.fail(p + ".id", f"duplicate step id {s['id']!r}")
        seen.add(s["id"])
        if "epic" in s and s["epic"] not in epics:
            ctx.fail(p + ".epic", f"unknown epic {s['epic']!r}")
        if s["type"] == "task" and "executor" not in s:
            ctx.fail(p, "task step requires an executor")
        if s["type"] == "process" and "process" not in s:
            ctx.fail(p, "process step requires 'process'")
        if s["type"] != "task" and ("executor" in s or "rework" in s):
            ctx.fail(p, f"{s['type']} step cannot have executor/rework")
        if s["type"] != "gate" and ("outcomes" in s or "default" in s):
            ctx.fail(p, "only gate steps declare outcomes")
        if "description" in s and "description_asset" in s:
            ctx.fail(p, "use description or description_asset, not both")
    for i, s in enumerate(out["steps"]):
        for d in s.get("depends_on", []):
            if d not in seen:
                ctx.fail(f"steps[{i}].depends_on", f"unknown step {d!r}")
    for i, c in enumerate(out.get("criteria", [])):
        for v in c.get("verified_by", []):
            if v not in seen:
                ctx.fail(f"criteria[{i}].verified_by", f"unknown step {v!r}")
    return out


# -------------------------------------------------------------------- config


def _process_ref(ctx, path, v):
    if isinstance(v, str):
        if "://" in v:
            ctx.fail(
                path, f"process reference {v!r} is a URL; only catalog IDs and local paths are supported"
            )
        return v
    if isinstance(v, dict):
        return validate_process(v, f"{ctx.source}:{path}")
    ctx.fail(path, "process reference must be a catalog ID, a local path, or an inline definition")


_config = _record(
    {},
    {
        "schema_version": _const(SCHEMA_VERSION),
        "plans_root": _str,
        "review_process": _ident,
        "default_adapter": _enum("current", "command", "acpx"),
        "controller": _enum("rules", "agent"),
        "command_adapter": _record({"argv": _argv}, {"timeout": _range(1, 86400)}),
        "advisor": _record(
            {"argv": _argv}, {"timeout": _range(1, 3600), "max_calls": _range(1, 1000), "env": _list(_str)}
        ),
        "acpx": _record(
            {},
            {
                "agent": _str,
                "timeout": _range(1, 86400),
                "permission": _enum("approve-all", "approve-reads", "deny-all"),
                "model": _str,
                "config": _map_of(_str, _str),
            },
        ),
        "processes": _map_of(_process_ref),
        "max_review_cycles": _range(1, 50),
        "planning_process": _ident,
        "revision_process": _ident,
        "max_revision_rounds": _range(0, 20),
        # Optional PIM EDN backend (edn-native-pim P7): "yaml" (default) or "pim".
        "backend": _enum("yaml", "pim"),
        # Engine of fresh plans (cutover): "graph" (.momotron/plans/<plan>/plan.edn) or "yaml".
        "engine": _enum("graph", "yaml"),
        "pim": _record({}, {"site": _str, "checkout": _str}),
    },
)

CONFIG_KEYS = (
    "schema_version",
    "plans_root",
    "review_process",
    "default_adapter",
    "controller",
    "command_adapter",
    "advisor",
    "acpx",
    "processes",
    "max_review_cycles",
    "planning_process",
    "revision_process",
    "max_revision_rounds",
    "backend",
    "engine",
    "pim",
)


def validate_config(doc: Any, source: str) -> dict:
    return _config(Ctx(source), "", doc)


def check_params(declared: dict, given: dict, source: str) -> dict:
    """Typed parameter binding for a process instance (REQ-MOMO-005.f)."""
    ctx = Ctx(source)
    out = {}
    for k in given:
        if k not in declared:
            ctx.fail(f"params.{k}", "unknown parameter")
    for k, spec in declared.items():
        if k in given:
            v = given[k]
        elif "default" in spec:
            v = spec["default"]
        elif spec.get("required"):
            ctx.fail(f"params.{k}", "required parameter missing")
        else:
            continue
        py = PARAM_TYPES[spec["type"]]
        if not isinstance(v, py) or (py is int and isinstance(v, bool)):
            ctx.fail(f"params.{k}", f"expected {spec['type']}, got {type(v).__name__}")
        out[k] = v
    return out


def json_schema_exports() -> dict[str, dict]:
    """Coarse JSON Schema documents for editors (validation authority stays in this module)."""

    def obj(props, required=()):
        return {
            "type": "object",
            "additionalProperties": False,
            "properties": props,
            "required": list(required),
        }

    node_props = {
        k: {}
        for k in (
            "id",
            "type",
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
            "phase",
            "candidate",
        )
    }
    node_props["type"] = {"enum": list(NODE_TYPES)}
    node_props["phase"] = {"enum": list(PHASES)}
    node_props["candidate"] = {"enum": ["stage"]}
    node_props["executor"] = {
        "oneOf": [
            {"type": "object", "required": ["kind", "role"], "properties": {"kind": {"const": "agent"}}},
            {"type": "object", "required": ["kind", "argv"], "properties": {"kind": {"const": "script"}}},
            {
                "type": "object",
                "required": ["kind", "op"],
                "additionalProperties": False,
                "properties": {"kind": {"const": "builtin"}, "op": {"enum": list(BUILTIN_OPS)}},
            },
        ]
    }
    return {
        "process.schema.json": obj(
            {
                "schema_version": {"const": 1},
                "id": {"type": "string"},
                "type": {"const": "Process"},
                "okf_spec": {"const": "MOMOTRON-PROCESS"},
                "version": {"type": "string"},
                "title": {"type": "string"},
                "description": {"type": "string"},
                "kind": {"enum": list(PROCESS_KINDS)},
                "parameters": {"type": "object"},
                "inputs": {"type": "array"},
                "outputs": {"type": "array"},
                "approval_gate": {"type": "string"},
                "nodes": {"type": "array", "items": obj(node_props, ["id", "type"])},
                "edges": {"type": "array"},
            },
            ["schema_version", "id", "type", "okf_spec", "version", "title", "nodes", "edges"],
        ),
        "plan.schema.json": obj(
            {
                k: {}
                for k in (
                    "schema_version",
                    "id",
                    "type",
                    "okf_spec",
                    "title",
                    "objective",
                    "steps",
                    "motivation",
                    "review_process",
                    "scope",
                    "environment",
                    "bindings",
                    "epics",
                    "criteria",
                    "inputs",
                    "outputs",
                    "successor_of",
                )
            },
            ["schema_version", "id", "type", "okf_spec", "title", "objective", "steps"],
        ),
        "config.schema.json": obj({k: {} for k in CONFIG_KEYS}),
        "progress-event.schema.json": {
            "type": "object",
            "additionalProperties": False,
            "description": "data of `momotron progress emit` (REQ-MOMO-015); validated by progress.py",
            "properties": {
                "message": {"type": "string", "maxLength": 500},
                "name": {"type": "string", "maxLength": 500},
                "artifact": {"type": "string", "description": "path inside the attempt artifact_dir"},
                "log": {"type": "string"},
                "argv": {"type": "array", "items": {"type": "string"}, "maxItems": 32},
                "exit_code": {"type": "integer"},
                "passed": {"type": "boolean", "description": "a worker claim, never verification"},
            },
        },
    }
