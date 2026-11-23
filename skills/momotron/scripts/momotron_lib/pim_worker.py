# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Task contracts and local checks for EDN workspaces."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import MomoError


@dataclass
class Node:
    id: str
    kind: str  # start | end | task | gateway | gate
    title: str
    description: str = ""
    description_asset: str | None = None
    executor: dict | None = None
    outcomes: list[str] = field(default_factory=list)
    checks: list[dict] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    inputs: list[str] = field(default_factory=list)
    process: str | None = None
    params: dict = field(default_factory=dict)


RESULT_SCHEMA = {
    "type": "object",
    "required": ["status"],
    "additionalProperties": False,
    "properties": {
        "status": {"enum": ["succeeded", "failed"]},
        "summary": {"type": "string"},
        "outputs": {"type": "object"},
        "artifacts": {"type": "array", "items": {"type": "string"}},
    },
}


CHECK_TIMEOUT = 300


SCRIPT_TIMEOUT = 1800


BASE_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT")


def allowed_writes(packet: dict) -> list[dict]:
    allowed = [
        {"path": packet["result_path"], "what": "result JSON (this attempt)"},
        {"path": packet["artifact_dir"] + "/", "what": "files you produce (this attempt)"},
    ]
    operations = packet["allowed_operations"]
    workspace = packet["bundle"]
    for operation, directory in (("write-references", "references"), ("write-reviews", "reviews")):
        if operation in operations:
            allowed.append({"path": f"{workspace}/{directory}/", "what": f"workspace {directory}"})
    if "edit-working-dir" in operations and packet["working_dir"] != workspace:
        allowed.append({"path": packet["working_dir"] + "/", "what": "working directory (task changes)"})
    return allowed


def permission_text(scope: dict) -> str:
    lines = ["You may write only these destinations:"]
    lines.extend(f"- {entry['path']} — {entry['what']}" for entry in scope["allowed"])
    lines.append("These paths must stay read-only:")
    lines.extend(f"- {path}" for path in scope["protected"])
    lines.append("Never resolve a human gate or invent operator evidence.")
    return "\n".join(lines)


def working_dir(ctx: Any, node: Node) -> Path:
    ex = node.executor or {}
    cwd = ex.get("cwd", "bundle")
    if cwd == "bundle":
        return ctx.bundle.path
    if cwd == "process" and node.process:
        return ctx.bundle.process_dir(node.process)
    bindings = ctx.state.get("bindings") or {}
    if cwd not in bindings:
        raise MomoError(
            "binding-missing", f"node {node.id!r} runs in binding {cwd!r}; supply it with --bind {cwd}=<path>"
        )
    p = Path(bindings[cwd])
    if not p.is_dir():  # recorded on another machine, or moved: never guess a location
        raise MomoError(
            "binding-stale",
            f"binding {cwd!r} was recorded as {p}, which is not a directory here; "
            f"rebind it with --bind {cwd}=<path>",
        )
    return p


def expand_argv(argv: list[str], ctx: Any, node: Node, packet: dict) -> list[str]:
    subs = {
        "{python}": sys.executable,
        "{bundle}": str(ctx.bundle.path),
        "{process}": (str(ctx.bundle.process_dir(node.process)) if node.process else str(ctx.bundle.path)),
        "{packet}": str(Path(packet["result_path"]).with_name("packet.json"))
        if packet.get("result_path")
        else "",
        "{result}": packet.get("result_path") or "",
        "{artifacts}": packet.get("artifact_dir") or "",
        "{cwd}": packet.get("working_dir") or "",
    }
    out = []
    for arg in argv:
        for k, v in subs.items():
            arg = arg.replace(k, v)
        while "{param:" in arg:
            start = arg.index("{param:")
            end = arg.index("}", start)
            name = arg[start + 7 : end]
            if name not in node.params:
                raise MomoError("param-invalid", f"{node.id}: argv references unknown parameter {name!r}")
            arg = arg[:start] + str(node.params[name]) + arg[end + 1 :]
        while "{binding:" in arg:
            start = arg.index("{binding:")
            end = arg.index("}", start)
            name = arg[start + 9 : end]
            bindings = ctx.state.get("bindings") or {}
            if name not in bindings:
                raise MomoError("binding-missing", f"{node.id}: argv needs binding {name!r}")
            arg = arg[:start] + bindings[name] + arg[end + 1 :]
        out.append(arg)
    return out


def script_env(allow: list[str], packet: dict) -> dict[str, str]:
    env = {k: os.environ[k] for k in (*BASE_ENV, *allow) if k in os.environ}
    env.update(
        MOMOTRON_PACKET=str(Path(packet["result_path"]).with_name("packet.json")),
        MOMOTRON_RESULT=packet["result_path"],
        MOMOTRON_ARTIFACTS=packet["artifact_dir"],
        MOMOTRON_BUNDLE=packet["bundle"],
    )
    return env


def run_checks(ctx: Any, node: Node, packet: dict) -> list[dict]:
    out = []
    for i, chk in enumerate(node.checks):
        argv = expand_argv(chk["argv"], ctx, node, packet)
        cwd = packet["working_dir"]
        if chk.get("cwd") == "bundle":
            cwd = str(ctx.bundle.path)
        try:
            p = subprocess.run(
                argv,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=chk.get("timeout", CHECK_TIMEOUT),
                env=script_env([], packet),
            )
            out.append(
                {
                    "name": chk.get("name", f"check-{i + 1}"),
                    "argv": argv,
                    "exit": p.returncode,
                    "passed": p.returncode == 0,
                    "output": (p.stdout + p.stderr)[-2000:],
                }
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            out.append(
                {
                    "name": chk.get("name", f"check-{i + 1}"),
                    "argv": argv,
                    "exit": None,
                    "passed": False,
                    "output": str(e),
                }
            )
    return out
