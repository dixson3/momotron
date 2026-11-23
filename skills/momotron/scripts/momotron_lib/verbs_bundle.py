"""Commands for graph plan definitions, review pages and status."""

from __future__ import annotations

from pathlib import Path

from . import engine as E
from . import graph_layout as G
from .cli import command
from .commands import common, load_config


def plan_arg(p):
    common(p)
    p.add_argument("plan", help="graph plan name or directory")


def _new_args(p):
    common(p)
    p.add_argument("plan_id")
    p.add_argument("--title", help="plan title")
    p.add_argument("--objective", help="plan objective")


@command("new", "create a graph plan", _new_args)
def cmd_new(args):
    return E.graph_new(load_config(args), args.plan_id, args.title, args.objective)


@command("validate", "validate a graph plan", plan_arg)
def cmd_validate(args):
    cfg = load_config(args)
    v = G.locate(cfg.project_root, args.plan).validate()
    return {"result": "ok", "engine": "graph", "digest": v.digest, "revision": str(v.revision)}


def _status_args(p):
    common(p)
    p.add_argument("plan", nargs="?", help="graph plan name or directory; omit to list graph plans")


@command("status", "show a graph plan's status, or list graph plans", _status_args)
def cmd_status(args):
    cfg = load_config(args)
    if not args.plan:
        return {"result": "ok", **E.discover(cfg)}
    return E.graph_status(cfg, G.locate(cfg.project_root, args.plan).path)


def _render_args(p):
    plan_arg(p)
    p.add_argument("--out", help="output path (default: <plan>/plan.html)")


@command("render", "render a self-contained graph plan review page", _render_args)
def cmd_render(args):
    cfg = load_config(args)
    path = G.locate(cfg.project_root, args.plan).path
    return E.graph_render(cfg, path, Path(args.out).resolve() if args.out else None)


def _serve_args(p):
    plan_arg(p)
    p.add_argument("--port", type=int, default=0, help="loopback port (default: random free port)")


@command("serve", "serve the graph plan review page and save comments locally", _serve_args)
def cmd_serve(args):
    import sys
    import time

    from . import serve

    cfg = load_config(args)
    path = G.locate(cfg.project_root, args.plan).path
    srv, _thread = serve.start(path, args.port, render_page=lambda: E.graph_render(cfg, path, None))
    print(f"momotron: serving {srv.html_path} at {srv.url} (Ctrl-C to stop)", file=sys.stderr, flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        srv.shutdown()
    finally:
        srv.server_close()
    return {"result": "ok", "served": str(srv.html_path), "url": srv.url}


def _feedback_args(p):
    common(p)
    p.add_argument("action", choices=["import"])
    p.add_argument("plan", help="graph plan name or directory")


@command("feedback", "snapshot graph plan review comments into reviews/", _feedback_args)
def cmd_feedback(args):
    from . import serve

    path = G.locate(load_config(args).project_root, args.plan).path
    return {"result": "ok", **serve.import_feedback(path)}
