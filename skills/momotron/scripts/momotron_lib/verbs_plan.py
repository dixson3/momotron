"""Planning lifecycle entry points for graph plans."""

from __future__ import annotations

from . import engine as E
from . import graph_layout as G
from .cli import command
from .commands import common, load_config
from .errors import MomoError


def _plan_args(p):
    common(p)
    p.add_argument("action", choices=["start", "status"])
    p.add_argument(
        "plan", help="identifier in plans_root or explicit directory; a missing bare alias may create a plan"
    )
    p.add_argument("--actor", help="named human operator (required for start)")
    p.add_argument("--title", help="start: title when creating the plan")
    p.add_argument("--objective", help="start: objective when creating the plan")


@command("plan", "start graph planning or show planning status", _plan_args)
def cmd_plan(args):
    cfg = load_config(args)
    if args.action == "start":
        if not args.actor:
            raise MomoError("argument-missing", "plan start requires --actor")
        return E.graph_plan_start(cfg, args.plan, args.title, args.objective)
    return E.graph_status(cfg, G.locate(cfg, args.plan))
