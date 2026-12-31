"""Validation for graph CLI configuration and native workspace parameters."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from pathlib import PureWindowsPath
from typing import Any

from .errors import MomoError
from .plan_names import PLAN_NAME_LIMIT, template_parts, valid_sequence_width

SCHEMA_VERSION = 1


ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")


PARAM_TYPES = {"string": str, "integer": int, "boolean": bool, "list": list, "mapping": dict}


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


def _one_of(*values) -> Validator:
    def check(ctx, path, v):
        if v not in values:
            ctx.fail(path, f"expected one of {list(values)}, got {v!r}")
        return v

    return check


def _map_of(value: Validator, key: Validator = _ident) -> Validator:
    def check(ctx, path, v):
        if not isinstance(v, dict):
            ctx.fail(path, f"expected mapping, got {type(v).__name__}")
        return {key(ctx, f"{path}.{k}", k): value(ctx, f"{path}.{k}", x) for k, x in v.items()}

    return check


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


def _edn_process_ref(ctx, path, value):
    _str(ctx, path, value)
    if "://" in value:
        ctx.fail(path, f"process reference {value!r} is a URL; use a catalog ID or local path")
    return value


def _plans_root(ctx, path, value):
    _str(ctx, path, value)
    parts = value.split("/")
    if (
        not value.strip()
        or value.startswith("/")
        or "\\" in value
        or any(PureWindowsPath(part).drive or part in (".", "..") for part in parts)
        or any(unicodedata.category(char) in ("Cc", "Cs") for char in value)
    ):
        ctx.fail(path, "expected a project-relative directory without dot components or control characters")
    return value


def _plan_name_template(ctx, path, value):
    _str(ctx, path, value)
    try:
        template_parts(value)
    except ValueError as exc:
        ctx.fail(path, str(exc))
    return value


def _plan_sequence_width(ctx, path, value):
    if not valid_sequence_width(value):
        ctx.fail(path, f"expected an integer between 1 and {PLAN_NAME_LIMIT}")
    return value


_config = _record(
    {},
    {
        "schema_version": _const(SCHEMA_VERSION),
        "engine": _const("graph"),
        "plans_root": _plans_root,
        "plan_name_template": _plan_name_template,
        "plan_sequence_width": _plan_sequence_width,
        "backend": _const("pim"),
        "pim": _record({}, {"site": _str, "checkout": _str, "store": _one_of("edn", "ladybug")}),
        "acpx": _record({}, {"agent": _str, "model": _str, "credential_files": _map_of(_str)}),
        "processes": _map_of(_edn_process_ref),
    },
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
