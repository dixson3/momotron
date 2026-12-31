"""Command-line interface. Every verb prints one JSON envelope (REQ-MOMO-007.a)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys

from . import __version__, skill_root
from .errors import MomoError

EXIT = {
    "ok": 0,
    "completed": 0,
    "work-ready": 10,
    "blocked-human": 11,
    "in-progress": 12,
    "superseded": 13,
    "needs-takeover": 11,
    "failed": 1,
    "error": 2,
}

COMMANDS: dict[str, tuple] = {}


def command(name: str, help_text: str, configure=None):
    """Register ``fn(args) -> payload``; ``configure(parser)`` adds its arguments."""

    def wrap(fn):
        COMMANDS[name] = (fn, help_text, configure)
        return fn

    return wrap


def emit(payload: dict) -> int:
    result = payload.setdefault("result", "ok")
    print(json.dumps(payload, indent=2, sort_keys=False, default=str))
    return EXIT.get(result, 2)


@command("version", "print the momotron version and skill root")
def cmd_version(args):
    return {"result": "ok", "version": __version__, "skill_root": str(skill_root())}


def _configure_okf(parser):
    parser.add_argument("operation", choices=["setup", "preflight"])


@command("okf", "prepare or check the optional OKF environment", _configure_okf)
def cmd_okf(args):
    from .okf_env import probe

    return probe(setup=args.operation == "setup")


def _register_all() -> None:
    # Import verb modules for their @command side effects.
    from . import (  # noqa: F401
        commands,
        verbs_bundle,
        verbs_graph,
        verbs_pim,
        verbs_plan,
        verbs_run,
        verbs_selftest,
        verbs_service,
    )


def build_parser() -> argparse.ArgumentParser:
    _register_all()
    parser = argparse.ArgumentParser(prog="momotron", description="Portable planning and process execution")
    parser.add_argument("--version", action="version", version=f"momotron {__version__}")
    subs = parser.add_subparsers(dest="command", required=True)
    for name, (fn, help_text, configure) in COMMANDS.items():
        sp = subs.add_parser(name, help=help_text)
        if configure:
            configure(sp)
        sp.set_defaults(_fn=fn)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        payload = args._fn(args)
    except subprocess.TimeoutExpired:
        payload = {
            "result": "error",
            "error": {"code": "adapter-timeout", "message": "adapter operation timed out"},
        }
    except MomoError as e:
        payload = {"result": "error", "error": e.to_json()}
    return emit(payload)


if __name__ == "__main__":
    sys.exit(main())
