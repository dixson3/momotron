"""Verb registrations. Each verb returns a JSON-serialisable envelope."""

from __future__ import annotations

from . import config as cfgmod
from .cli import command


def common(p):
    p.add_argument("--project", help="project root (default: git top-level, else cwd)")
    p.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="highest-precedence config override (JSON value or string)",
    )


def load_config(args) -> cfgmod.Config:
    return cfgmod.resolve(getattr(args, "project", None), getattr(args, "set", None))


@command("init", "prepare the configured plan collection and .momotron support files", common)
def cmd_init(args):
    from . import engine as E

    cfg = load_config(args)
    return {"result": "ok", **cfgmod.init_project(cfg), "engine": E.engine_for(cfg)}


def _config_args(p):
    common(p)
    p.add_argument("action", choices=["show"], nargs="?", default="show")
    p.epilog = (
        "Optional plan_name_template, for example mplan-{seq}-{hash}-{name}, generates new identifiers. "
        "Use each field once. plan_sequence_width defaults to 3 and is a minimum. "
        "The suffix uses five characters from a-z and 0-9. Requested and generated aliases start with "
        "an ASCII letter and use up to 63 letters, digits, underscores, dots, and hyphens. "
        "Use the returned plan or explicit path for lookup."
    )


@command("config", "show resolved configuration with provenance", _config_args)
def cmd_config(args):
    return {"result": "ok", **load_config(args).to_json()}
