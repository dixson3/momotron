"""Bundle verbs: new, validate, status, freeze (REQ-MOMO-004)."""

from __future__ import annotations

from pathlib import Path

from . import bundle as bmod
from .cli import command
from .commands import common, load_config
from .errors import MomoError


def bundle_arg(p):
    common(p)
    p.add_argument("bundle", help="plan bundle directory, or a plan id under the plans root")


def open_bundle(args) -> bmod.Bundle:
    p = Path(args.bundle)
    if (p / "plan.yaml").is_file():
        return bmod.Bundle(p)
    cand = load_config(args).plans_root / args.bundle
    if (cand / "plan.yaml").is_file():
        return bmod.Bundle(cand)
    raise MomoError("not-a-bundle", f"no plan bundle at {p} or {cand}")


def _new_args(p):
    common(p)
    p.add_argument("plan_id")
    p.add_argument("--title", required=True)
    p.add_argument("--objective", required=True)
    p.add_argument("--root", help="plans root override (default: configured plans_root)")


@command("new", "create a plan bundle", _new_args)
def cmd_new(args):
    cfg = load_config(args)
    b = bmod.new_bundle(
        cfg, args.plan_id, args.title, args.objective, Path(args.root).resolve() if args.root else None
    )
    return {"result": "ok", "bundle": str(b.path), "plan_id": args.plan_id}


@command("validate", "validate a bundle (schema, closure digests, graph)", bundle_arg)
def cmd_validate(args):
    v = open_bundle(args).validate()
    return {"result": "ok" if v["valid"] else "failed", **v}


@command("freeze", "snapshot referenced processes into the bundle", bundle_arg)
def cmd_freeze(args):
    b = open_bundle(args)
    out = bmod.freeze(b, load_config(args))
    v = b.validate()
    if not v["valid"]:
        return {"result": "failed", **out, **v}
    return {"result": "ok", **out}


@command("status", "show definition digest, approval and execution status", bundle_arg)
def cmd_status(args):
    b = open_bundle(args)
    plan = b.plan()
    state = b.ledger().read()
    out = {
        "result": "ok",
        "plan_id": plan["id"],
        "title": plan["title"],
        "bundle": str(b.path),
        "frozen": b.closure() is not None,
        "digest": b.definition_digest(),
        "approval": b.approval_state(state),
        "revision": state["revision"],
        "locked_digest": state.get("locked_digest"),
    }
    from . import planning, runner

    out["planning"] = planning.status_view(b, state)
    out["execution"] = runner.summary(b, state)
    out["supervision"] = supervision_view(state)
    return out


def supervision_view(state: dict, now: float | None = None) -> dict:
    """Evidence for running attempts with its source and age (REQ-MOMO-019.d)."""
    import time

    from . import progress as PG
    from . import supervisor as SV
    from . import trial as T

    t_now: float = time.time() if now is None else now
    attempts = {}
    for aid, att in state["attempts"].items():
        if att["state"] not in ("running", "interrupted"):
            continue
        v = PG.view(state, aid, limit=0)
        r = att.get("receipt") or {}

        def age(mark):
            at = SV._epoch(mark["at"]) if mark else None
            return None if at is None else round(t_now - at, 1)

        attempts[aid] = {
            "state": att["state"],
            "liveness": {
                "source": "worker events",
                "age_seconds": age(v["liveness"]),
                "heartbeats": v["heartbeats"],
            },
            "asserted": {
                "source": "worker claims (not verified)",
                "age_seconds": age(v["asserted"]),
                "last": v["asserted"],
            },
            "verified": {
                "source": "runner (hashed artifact or acceptance checks)",
                "age_seconds": age(v["verified"]),
                "last": v["verified"],
            },
            "health": ((state.get("supervision") or {}).get("health") or {}).get(aid),
            "session": {
                k: (r.get("identity") or {}).get(k) for k in ("session_name", "policy", "group", "generation")
            }
            if r.get("identity")
            else None,
            "usage": {"available": False, "reason": "acpx did not report usage"}
            if not (r.get("native") or {}).get("usage_tokens")
            else {"available": True, "tokens": r["native"]["usage_tokens"]},
        }
    sup = SV.status_view(state)
    return {"attempts": attempts, "lease": sup["lease"], "trials": T.status_view(state)}


def _diagrams_args(p):
    p.add_argument("action", choices=["setup", "status"])
    p.add_argument("--browser", choices=["auto", "chrome", "chromium"], default="auto")


@command("diagrams", "set up or inspect the build-time Mermaid/BPMN renderer", _diagrams_args)
def cmd_diagrams(args):
    from . import diagrams

    return {"result": "ok", **(diagrams.setup(args.browser) if args.action == "setup" else diagrams.status())}


def _render_args(p):
    bundle_arg(p)
    p.add_argument("--out", help="output path (default: <bundle>/plan.html)")


@command("render", "render a self-contained plan.html with clickable process diagrams", _render_args)
def cmd_render(args):
    from . import render

    b = open_bundle(args)
    return {"result": "ok", **render.render(b, Path(args.out).resolve() if args.out else None)}


def _serve_args(p):
    bundle_arg(p)
    p.add_argument("--port", type=int, default=0, help="loopback port (default: random free port)")


@command("serve", "serve plan.html on 127.0.0.1 so each comment Save is written to disk", _serve_args)
def cmd_serve(args):
    import sys
    import time

    from . import serve

    b = open_bundle(args)
    srv, _thread = serve.start(b, args.port)
    print(f"momotron: serving {srv.html_path} at {srv.url} (Ctrl-C to stop)", file=sys.stderr, flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        srv.shutdown()
    return {"result": "ok", "served": str(srv.html_path), "url": srv.url}


def _feedback_args(p):
    common(p)
    p.add_argument("action", choices=["import"])
    p.add_argument("bundle", help="plan bundle directory, or a plan id under the plans root")


@command("feedback", "snapshot plan.html comments into reviews/ (never edits plan.yaml)", _feedback_args)
def cmd_feedback(args):
    from . import serve

    return {"result": "ok", **serve.import_feedback(open_bundle(args))}
