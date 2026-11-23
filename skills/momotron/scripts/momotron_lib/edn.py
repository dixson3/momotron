# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Serialize values used in native EDN process invocations."""

from __future__ import annotations

import math
import re
from typing import Any

from .errors import MomoError

KEYWORD_SAFE = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-.]*$")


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
