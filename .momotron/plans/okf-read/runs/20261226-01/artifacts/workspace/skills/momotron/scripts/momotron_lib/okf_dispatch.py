"""Shared sealed execution for registry calls and research."""

from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from . import okf, okf_pins, okf_protocol
from .errors import MomoError
from .okf_boundary import snapshot

TOOLS = {"okf-scan": "consume", "okf-validate": "generate"}


def check(inputs, tools, tid):
    from .graph_tools import REGISTRY_FILE, sha256_file

    pins = okf_pins.verify(inputs.parent, required=True)
    registry = inputs / "tools" / REGISTRY_FILE
    adapter = inputs / "tools" / "okf_adapter.py"
    if (
        registry.parent.is_symlink()
        or registry.is_symlink()
        or adapter.is_symlink()
        or not registry.is_file()
        or not adapter.is_file()
        or sha256_file(registry) != tools["registry_sha256"]
        or sha256_file(adapter) != pins["files"]["adapter/okf_adapter.py"]
    ):
        raise MomoError("tool-digest-mismatch", "Pinned OKF registry or adapter changed")
    return pins["capabilities"][TOOLS[tid]]


def validate_args(args):
    parts = args["root"].split("/")
    if any(part in ("", ".", "..", ".momotron") or "\\" in part or "\0" in part for part in parts):
        raise ValueError("invalid-root")
    if datetime.fromisoformat(args["now"]).utcoffset() != timedelta(0):
        raise ValueError("invalid-time")


def run_pinned(inputs, tools, workspace, call):
    selection = check(inputs, tools, call.tool)
    capability = TOOLS[call.tool]
    provider = okf_pins.provider(inputs.parent, capability)
    pins = tools["okf"]
    metadata = dict(
        provider=selection,
        hashes=pins["files"],
        spec_sha256=tools["tools"][call.tool]["spec_sha256"],
        registry_sha256=tools["registry_sha256"],
        revision=pins["revision"],
        pyyaml=pins["pyyaml"],
    )
    with (
        TemporaryDirectory() as directory,
        snapshot(workspace, call.args["root"], timeout=call.limits["timeout"]) as tree,
    ):
        adapter = Path(directory) / "okf_adapter.py"
        for name in ("okf_adapter.py", "okf_adapter.py.lock"):
            digest = pins["files"]["adapter/" + name]
            (adapter.parent / name).write_bytes(okf._verified(inputs, "okf/adapter/" + name, digest))
        result = okf_protocol.run(
            call.tool.removeprefix("okf-"),
            tree,
            call.args["now"],
            strict=call.args.get("strict", False),
            provider=provider,
            timeout=call.limits["timeout"],
            adapter=adapter,
            limit=call.limits["max_output_bytes"],
        )
        result.evidence.update(metadata, membership=tree.digest, members=[asdict(m) for m in tree.members])
        return result
