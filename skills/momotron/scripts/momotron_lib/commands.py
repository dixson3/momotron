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


def _init_args(p):
    common(p)
    p.add_argument(
        "--engine",
        choices=["graph", "yaml"],
        default="graph",
        help="engine of fresh plans: graph (default; .momotron/plans/<plan>/plan.edn) or yaml (legacy bundles)",
    )


@command("init", "create .momotron/ support files in the project", _init_args)
def cmd_init(args):
    from . import engine as E
    from . import graph_layout as G

    out = cfgmod.init_project(args.project, getattr(args, "engine", "graph"))
    cfg = load_config(args)
    eng = E.engine_for(cfg)
    if eng["engine"] == "yaml":
        cfg.plans_root.mkdir(parents=True, exist_ok=True)
        out["plans_root"] = str(cfg.plans_root)
    else:
        G.plans_root(cfg.project_root).mkdir(parents=True, exist_ok=True)
        out["plans_root"] = str(G.plans_root(cfg.project_root))
    return {"result": "ok", **out, "engine": eng}


def _config_args(p):
    common(p)
    p.add_argument("action", choices=["show"], nargs="?", default="show")


@command("config", "show resolved configuration with provenance", _config_args)
def cmd_config(args):
    return {"result": "ok", **load_config(args).to_json()}
