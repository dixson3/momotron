"""momotron: portable planning bundles with durable process execution."""

import sys
from pathlib import Path

__version__ = "0.1.0"


def skill_root() -> Path:
    """Directory holding SKILL.md, agents/, processes/, templates/, assets/.

    Resolved from this module's own location only (REQ-MOMO-002.a): inside a source or
    installed skill tree it is two levels up; inside a wheel the data is force-included
    under ``_skill/`` next to this file.
    """
    here = Path(__file__).resolve().parent
    packaged = here / "_skill"
    if (packaged / "SKILL.md").is_file():
        return packaged
    return here.parent.parent


def entry_argv(python: str | None = None) -> list[str]:
    """Invoke this tree's skill script or, for a wheel, its package entry point."""
    interpreter = python or sys.executable
    root = skill_root()
    if root == Path(__file__).resolve().parent / "_skill":
        return [interpreter, "-m", "momotron_lib"]
    return [interpreter, str(root / "scripts" / "momotron.py")]


def child_argv(module: str, function: str, *args: str) -> list[str]:
    """Resolve the same interpreter and import root as this installation's public entry."""
    entry = entry_argv()
    root = Path(__file__).resolve().parent.parent if entry[1] == "-m" else Path(entry[1]).parent
    bootstrap = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        f"from momotron_lib.{module} import {function}; {function}(*sys.argv[2:])"
    )
    return [entry[0], "-c", bootstrap, str(root), *args]
