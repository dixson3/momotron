"""Planning lifecycle verbs (REQ-MOMO-014)."""

from __future__ import annotations

import json
from pathlib import Path

from . import bundle as bmod
from . import planning as P
from . import runner as R
from .cli import command
from .commands import common, load_config
from .errors import MomoError
from .verbs_bundle import open_bundle

ACTIONS = ["start", "status", "answer", "authorize", "extend", "revise", "cancel", "adopt"]


def _plan_args(p):
    common(p)
    p.add_argument("action", choices=ACTIONS)
    p.add_argument("bundle", help="plan bundle directory, or a plan id under the plans root")
    p.add_argument("--actor", help="named human operator (required for every mutating action)")
    p.add_argument("--evidence", default="", help="why the human took this action")
    p.add_argument("--title", help="start: title when creating the bundle")
    p.add_argument("--objective", help="start: objective when creating the bundle")
    p.add_argument(
        "--engine", choices=["graph", "yaml"], help="start: override the project's engine for a new plan"
    )
    p.add_argument(
        "--request",
        help="start: the operator's request as literal text, stored verbatim in references/request.md "
        "(never interpreted as a path)",
    )
    p.add_argument("--request-file", help="start: read the operator's request verbatim from this file")
    p.add_argument(
        "--planning-binding",
        action="append",
        default=[],
        metavar="NAME",
        help="start: declare a logical planning binding (in addition to those the workflow uses)",
    )
    p.add_argument(
        "--bind",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="start: bind a declared planning or product binding to a local directory",
    )
    p.add_argument("--root", help="start: plans root override when creating the bundle")
    p.add_argument("--workflow", help="start: planning process id (default: config planning_process)")
    p.add_argument(
        "--revision-workflow", help="start: revision process id (default: config revision_process)"
    )
    p.add_argument(
        "--max-rounds", type=int, help="start: revision-round budget (default: max_revision_rounds)"
    )
    p.add_argument(
        "--param",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="start: planning workflow parameter (JSON value or string)",
    )
    p.add_argument(
        "--authorize-review",
        action="store_true",
        help="start: record standing human authorization for the runner to start candidate reviews",
    )
    p.add_argument("--question", help="answer: question id (e.g. q1)")
    p.add_argument("--text", help="answer: the human answer")
    p.add_argument("--rounds", type=int, default=1, help="extend: additional revision rounds")
    p.add_argument("--revoke", action="store_true", help="authorize: revoke standing review authorization")


def _params(items: list[str]) -> dict:
    out = {}
    for item in items:
        if "=" not in item:
            raise MomoError("param-invalid", f"--param expects name=value, got {item!r}")
        k, v = item.split("=", 1)
        try:
            out[k] = json.loads(v)
        except json.JSONDecodeError:
            out[k] = v
    return out


def _request(args) -> tuple[str | None, list[str]]:
    """``--request`` is always literal text; ``--request-file`` is the only file form.

    Warn when literal text names an existing file.
    """
    if args.request is not None and args.request_file:
        raise MomoError("argument-conflict", "pass either --request or --request-file, not both")
    if args.request_file:
        try:
            with open(args.request_file, encoding="utf-8", newline="") as fh:
                return fh.read(), []
        except (OSError, UnicodeDecodeError) as e:
            raise MomoError("request-file-unreadable", f"cannot read --request-file: {e}") from None
    req = args.request
    warnings = []
    if req:
        try:
            names_file = "\n" not in req and Path(req).is_file()
        except (OSError, ValueError):
            names_file = False
        if names_file:
            warnings.append(
                f"--request is literal text; {req!r} also names an existing file, which was not read "
                "(use --request-file to read a file)"
            )
    return req, warnings


def _open_or_create(args, cfg) -> bmod.Bundle:
    try:
        return open_bundle(args)
    except MomoError as e:
        if e.code != "not-a-bundle" or not args.objective:
            raise
    if "/" in args.bundle:
        raise MomoError("not-a-bundle", f"no plan bundle at {args.bundle}; pass a plan id to create one")
    return bmod.new_bundle(
        cfg,
        args.bundle,
        args.title or args.bundle,
        args.objective,
        Path(args.root).resolve() if args.root else None,
    )


def _exists(cfg, target: str) -> bool:
    from . import engine as E

    try:
        E.resolve_target(cfg, target)
    except MomoError:
        return False
    return True


def _need(args, *names):
    missing = [n for n in names if not getattr(args, n)]
    if missing:
        raise MomoError(
            "argument-missing", f"plan {args.action} requires " + ", ".join(f"--{m}" for m in missing)
        )


@command(
    "plan", "planning lifecycle: start, status, answer, authorize, extend, revise, cancel, adopt", _plan_args
)
def cmd_plan(args):
    cfg = load_config(args)
    a = args.action
    if a == "start":
        from . import engine as E

        _need(args, "actor")
        target = E.resolve_target(cfg, args.bundle)[0] if _exists(cfg, args.bundle) else None
        eng = target or getattr(args, "engine", None) or E.engine_for(cfg)["engine"]
        if eng == "graph":
            return E.graph_plan_start(cfg, args.bundle, args.title, args.objective)
        req, warnings = _request(args)
        b = _open_or_create(args, cfg)
        out = P.start(
            b,
            cfg,
            args.actor,
            args.workflow,
            args.revision_workflow,
            args.max_rounds,
            _params(args.param),
            req,
            args.authorize_review,
            args.evidence or None,
            args.planning_binding,
        )
        if args.bind:
            bmod.record_bindings(b, bmod.parse_bindings(b, args.bind, P.binding_names(b)))
        ctx = R.load(b)
        env = {**R.classify_run(ctx, ctx.current_run()), "result": "ok", "bundle": str(b.path), **out}
        env["planning_bindings"] = P.binding_names(b)
        if warnings:
            env["warnings"] = warnings
        return env
    b = open_bundle(args)
    if a == "status":
        st = b.ledger().read()
        view = P.status_view(b, st)
        if view is None:
            raise MomoError("no-planning", "this bundle has no planning lifecycle; run `momotron plan start`")
        ctx = R.load(b, st)
        return {
            "result": "ok",
            "plan_id": b.id,
            "planning": view,
            "execution": R.classify_run(ctx, ctx.current_run()),
        }
    _need(args, "actor")
    if a == "answer":
        _need(args, "question", "text")
        return {"result": "ok", **P.answer(b, args.question, args.text, args.actor)}
    _need(args, "evidence")
    if a == "authorize":
        return {"result": "ok", **P.authorize(b, args.actor, args.evidence, args.revoke)}
    if a == "extend":
        return {"result": "ok", **P.extend(b, args.actor, args.rounds, args.evidence)}
    if a == "revise":
        return {"result": "ok", **P.revise(b, args.actor, args.evidence)}
    if a == "cancel":
        return {"result": "ok", **P.cancel(b, args.actor, args.evidence)}
    return {"result": "ok", **P.adopt(b, args.actor, args.evidence)}
