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


@command("init", "create .momotron/ support files in the project", common)
def cmd_init(args):
    out = cfgmod.init_project(args.project)
    cfg = load_config(args)
    cfg.plans_root.mkdir(parents=True, exist_ok=True)
    out["plans_root"] = str(cfg.plans_root)
    return {"result": "ok", **out}


def _config_args(p):
    common(p)
    p.add_argument("action", choices=["show"], nargs="?", default="show")


@command("config", "show resolved configuration with provenance", _config_args)
def cmd_config(args):
    return {"result": "ok", **load_config(args).to_json()}
