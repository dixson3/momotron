"""Execution entry points for graph plans."""

from __future__ import annotations

from pathlib import Path

from . import engine as E
from . import graph_layout as G
from .cli import command
from .commands import load_config
from .verbs_bundle import plan_arg


@command("resume", "resume the latest graph plan run", plan_arg)
def cmd_resume(args):
    cfg = load_config(args)
    return E.graph_resume(cfg, G.locate(cfg, args.plan))


def _run_args(p):
    from .graph_execute import budget_args

    budget_args(p)
    plan_arg(p)
    p.add_argument("--require-linked-worktree", action="store_true")
    p.add_argument("--workspace", help="checkout the controller and worker work in")


@command("run", "advance the graph until completion or a wait (native by default)", _run_args)
def cmd_run(args):
    cfg = load_config(args)
    ws = Path(args.workspace) if args.workspace else None
    return E.graph_run(
        cfg,
        G.locate(cfg, args.plan),
        ws,
        args.timeout,
        args.controller_timeout,
        args.wait_timeout,
        args.controller,
        args.require_linked_worktree,
    )
