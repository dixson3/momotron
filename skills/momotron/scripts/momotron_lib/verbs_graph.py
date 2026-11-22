# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""`momotron graph …`: portable issue-app plan directories and their runs (graph runtime).

Plans live under ``<project>/.momotron/plans/<plan>/``; see ``graph_layout``. These verbs do not
depend on ``backend`` (they are the new runtime's explicit entry points; the cutover item makes
them the default) and resolve the pim binding exactly like ``momotron pim``.
"""

from __future__ import annotations

from pathlib import Path

from .cli import command
from .commands import common, load_config
from .errors import MomoError

ACTIONS = ("binding", "list", "new", "validate", "start", "resume", "rerun", "show")
NEEDS_PLAN = ("new", "validate", "start", "resume", "rerun", "show")


def _args(p):
    common(p)
    p.add_argument("action", choices=ACTIONS)
    p.add_argument("plan", nargs="?", help="plan name under .momotron/plans/, or a plan directory")
    p.add_argument("--run", help="resume/rerun: the run to reopen or rerun (default: the latest)")
    p.add_argument(
        "--revision",
        help="start: `current` (default) or a validated plan digest; rerun: `source` (default, the "
        "source run's pinned plan), `current` or a digest",
    )
    p.add_argument(
        "--guidance",
        action="append",
        default=[],
        metavar="PATH",
        help="start/rerun: snapshot this project guidance file into the run's inputs (repeatable)",
    )
    p.add_argument("--rationale", help="start/rerun: why the --guidance files were selected")
    p.add_argument(
        "--process-dir",
        action="append",
        default=[],
        metavar="ID=DIR",
        help="start/rerun: process directory holding process.edn (default: resolved config)",
    )
    p.add_argument("--template", help="new: start from this plan.edn instead of the bundled example")


def _pairs(items: list[str]) -> dict[str, str]:
    out = {}
    for item in items:
        k, sep, v = item.partition("=")
        if not sep or not k:
            raise MomoError("usage", f"--process-dir expects ID=DIR, got {item!r}")
        out[k] = v
    return out


@command(
    "graph",
    "graph runtime plans in .momotron/plans/: binding, list, new, validate, start, resume, rerun, show",
    _args,
)
def cmd_graph(args):
    from . import graph_layout as G

    cfg = load_config(args)
    root = cfg.project_root
    if args.action in NEEDS_PLAN and not args.plan:
        raise MomoError("usage", f"graph {args.action} needs a plan name or directory")
    if args.action == "list":
        return {"result": "ok", "plans_root": str(G.plans_root(root)), "plans": G.discover(root)}
    if args.action == "new":
        pd = G.create_plan(root, args.plan, Path(args.template) if args.template else None)
        return {"result": "ok", "plan": pd.name, "path": str(pd.path), "plan_file": str(pd.plan_file)}
    if args.action == "show":
        return {"result": "ok", **G.show(G.locate(root, args.plan))}
    pim = G.binding(cfg.values)
    if args.action == "binding":
        return {"result": "ok", **G.binding_report(cfg.values)}
    pd = G.locate(root, args.plan)
    guidance = [(Path(g), args.rationale) for g in args.guidance]
    if args.action == "validate":
        caps = G.require_capabilities(pim)
        v = pd.validate()
        return {
            "result": "ok",
            "plan": pd.name,
            "digest": v.digest,
            "source_sha256": v.source_sha256,
            "revision": str(v.revision),
            "namespace": v.info.get("namespace"),
            "manifest_sha256": caps["manifest_sha256"],
        }
    if args.action == "start":
        out = G.start(
            pd, pim, cfg=cfg, revision=args.revision, guidance=guidance, process_dirs=_pairs(args.process_dir)
        )
    elif args.action == "resume":
        out = G.resume(pd, pim, args.run)
    else:
        out = G.rerun(
            pd,
            pim,
            cfg=cfg,
            source_run=args.run,
            revision=args.revision,
            guidance=guidance,
            process_dirs=_pairs(args.process_dir),
        )
    return {"result": "ok", "plan": pd.name, **out}
