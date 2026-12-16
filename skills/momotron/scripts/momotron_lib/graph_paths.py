# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Path tokens used by graph run records."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from . import skill_root

_TOKENS = re.compile(r"\{\{momotron:([a-z]+)\}\}")


def run_bases(plan: Path, run: Path) -> dict[str, Path]:
    return {"run": run, "plan": plan, "project": plan.parents[2], "skill": skill_root(), "home": Path.home()}


def token(name: str) -> str:
    return "{{momotron:" + name + "}}"


def record_path(path: str | Path, bases: Mapping[str, str | Path]) -> str:
    """Replace the longest base of an absolute path, at a component boundary."""
    value = str(path)
    if not Path(value).is_absolute():
        return value
    for name, base in sorted(bases.items(), key=lambda item: -len(str(item[1]))):
        prefix = str(base)
        if value.startswith(prefix + "/") or (
            value == prefix and (name != "home" or len(Path(prefix).parts) > 2)
        ):
            return token(name) + value[len(prefix) :]
    return value


def expand_paths(text: str, bases: Mapping[str, str | Path]) -> str:
    """Expand known tokens in text using the supplied bases."""
    return _TOKENS.sub(lambda m: str(bases[m[1]]) if m[1] in bases else m[0], text)
