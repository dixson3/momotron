"""Execution verbs (REQ-MOMO-007, REQ-MOMO-008)."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from . import adapters as A
from . import bundle as bmod
from . import progress as PG
from . import runner as R
from .cli import command
from .commands import common, load_config
from .errors import MomoError
from .ledger import now
from .verbs_bundle import bundle_arg, open_bundle
from .yamlio import dump_yaml, load_yaml


def _bindable(p):
    bundle_arg(p)
    p.add_argument(
        "--bind",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="bind a logical project binding to a local path (recorded as an observation)",
    )


def _apply_binds(args, b):
    if getattr(args, "bind", None):
        from . import planning as P

        bmod.record_bindings(b, bmod.parse_bindings(b, args.bind, P.binding_names(b)))


def _cycles(args) -> int:
    return load_config(args).values["max_review_cycles"]


def _read_json_arg(value: str):
    text = sys.stdin.read() if value == "-" else (Path(value).read_text() if Path(value).is_file() else value)
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise MomoError("json-invalid", f"could not parse JSON from {value!r}: {e}") from None


# ------------------------------------------------------------------ review


def _review_args(p):
    common(p)
    p.add_argument("action", choices=["start"])
    p.add_argument("bundle", help="plan bundle directory, or a plan id under the plans root")
    p.add_argument("--actor", required=True)
    p.add_argument("--extend", action="store_true", help="exceed max_review_cycles (human decision)")


@command("review", "start a review run for the current candidate digest", _review_args)
def cmd_review(args):
    b = open_bundle(args)
    return {"result": "ok", **R.start_review(b, args.actor, _cycles(args), args.extend)}


def _approve_args(p):
    bundle_arg(p)
    p.add_argument("--actor", required=True)
    p.add_argument("--evidence", required=True)


@command("approve", "approve the current candidate at the review run's human gate", _approve_args)
def cmd_approve(args):
    return {"result": "ok", **R.approve(open_bundle(args), args.actor, args.evidence)}


# ------------------------------------------------------------- inspection


@command("ready", "report eligible work without claiming it", bundle_arg)
def cmd_ready(args):
    b = open_bundle(args)
    ctx = R.load(b)
    return R.classify_run(ctx, ctx.current_run())


@command("next", "emit the next context packet without claiming", _bindable)
def cmd_next(args):
    b = open_bundle(args)
    _apply_binds(args, b)
    return R.next_packet(b)


# --------------------------------------------------------------- mutation


def _claim_args(p):
    _bindable(p)
    p.add_argument("--node")
    p.add_argument("--claimant", default="session")
    p.add_argument("--expected-revision", type=int)


@command("claim", "atomically start an attempt and write its packet", _claim_args)
def cmd_claim(args):
    b = open_bundle(args)
    _apply_binds(args, b)
    out = R.claim(b, args.node, args.claimant, "current", args.expected_revision)
    out.pop("packet")
    return {"result": "ok", **out}


def _submit_args(p):
    bundle_arg(p)
    p.add_argument("--attempt", required=True)
    p.add_argument(
        "--result", help="result JSON file, inline JSON, or - for stdin (default: the attempt's result.json)"
    )
    p.add_argument("--expected-revision", type=int)


@command("submit", "record a worker result for a running attempt", _submit_args)
def cmd_submit(args):
    b = open_bundle(args)
    if args.result:
        doc = _read_json_arg(args.result)
    else:
        from .ledger import attempt_dir

        path = attempt_dir(b.path, args.attempt) / "result.json"
        if not path.is_file():
            raise MomoError("result-missing", f"no result at {path}")
        doc = json.loads(path.read_text())
    return {"result": "ok", **R.submit(b, args.attempt, doc, args.expected_revision, cfg=load_config(args))}


def _decide_args(p):
    bundle_arg(p)
    p.add_argument("--attempt", required=True)
    p.add_argument("--decision", required=True, help="JSON object, file, or -; or a bare decision word")
    p.add_argument("--reason")
    p.add_argument("--controller", default="controller")
    p.add_argument("--expected-revision", type=int)


@command("decide", "verify and apply a controller decision", _decide_args)
def cmd_decide(args):
    b = open_bundle(args)
    raw = args.decision
    if raw in R.DECISIONS or raw.startswith("choose:"):
        doc = {"decision": raw, "reason": args.reason or ""}
    else:
        doc = _read_json_arg(raw)
    return {"result": "ok", **R.decide(b, args.attempt, doc, args.controller, args.expected_revision)}


def _gate_args(p):
    bundle_arg(p)
    p.add_argument("--node")
    p.add_argument("--outcome", required=True)
    p.add_argument("--actor", required=True)
    p.add_argument("--evidence", required=True)
    p.add_argument("--expected-revision", type=int)


@command("gate", "record a human gate decision", _gate_args)
def cmd_gate(args):
    b = open_bundle(args)
    return {
        "result": "ok",
        **R.gate(b, args.node, args.outcome, args.actor, args.evidence, args.expected_revision),
    }


@command("resume", "reconcile interrupted attempts after a crash or session change", bundle_arg)
def cmd_resume(args):
    from . import engine as E
    from . import planning as P
    from .verbs_bundle import graph_target

    g = graph_target(args)
    if g:
        return E.graph_resume(load_config(args), g[1])
    b = open_bundle(args)
    cfg = load_config(args)
    ads = A.default_adapters(cfg.values, cfg.provenance)
    rec = P.recover_publication(b)
    P.reconcile(b, cfg.values["max_review_cycles"])
    out = R.resume(b, probe=lambda att: ads.get(att.get("adapter"), A.CurrentSession()).probe(att))
    if rec:
        out["publication"] = rec
    ctx = R.load(b)
    return {**R.classify_run(ctx, ctx.current_run()), **out}


def _recover_args(p):
    bundle_arg(p)
    p.add_argument("--attempt", required=True)
    p.add_argument("--action", required=True, choices=["retry", "fail", "accept-with-evidence"])
    p.add_argument("--actor", required=True)
    p.add_argument("--evidence", required=True)


@command("recover", "human reconciliation of an interrupted or blocked attempt", _recover_args)
def cmd_recover(args):
    return {
        "result": "ok",
        **R.recover(open_bundle(args), args.attempt, args.action, args.actor, args.evidence),
    }


def _run_args(p):
    _bindable(p)
    p.add_argument(
        "--adapter",
        choices=["current", "command", "acpx"],
        help="adapter for agent tasks (default: configured default_adapter)",
    )
    p.add_argument("--controller", choices=["rules", "agent"])
    p.add_argument("--max-steps", type=int, default=A.MAX_STEPS)
    p.add_argument("--workspace", help="graph plans: the checkout the controller and worker work in")


@command("run", "coordinate claim/dispatch/submit/decide until blocked or complete", _run_args)
def cmd_run(args):
    from . import engine as E
    from .verbs_bundle import graph_target

    g = graph_target(args)
    if g:  # the graph plan's controller session drives it; wait for its turn
        ws = Path(args.workspace).resolve() if getattr(args, "workspace", None) else None
        return E.graph_run(load_config(args), g[1], ws)
    b = open_bundle(args)
    cfg = load_config(args)
    _apply_binds(args, b)
    ads = A.default_adapters(cfg.values, cfg.provenance)
    controller = None
    if (args.controller or cfg.values["controller"]) == "agent":
        from .adapters_ext import agent_controller

        controller = agent_controller(cfg.values)
    return A.run(
        b,
        args.adapter or cfg.values["default_adapter"],
        controller,
        ads,
        args.max_steps,
        cfg.values["max_review_cycles"],
        cfg=cfg,
    )


# -------------------------------------------------------------- successor


def _successor_args(p):
    bundle_arg(p)
    p.add_argument("new_id")
    p.add_argument("--root", help="directory for the successor (default: beside the original)")
    p.add_argument(
        "--repair",
        action="store_true",
        help="count this successor as a repair of a failed acceptance (at most MAX_REPAIRS)",
    )
    p.add_argument("--rescope-actor", help="human allowing a repair beyond MAX_REPAIRS (explicit re-scope)")
    p.add_argument("--rescope-evidence", help="why the operator re-scoped")


@command("successor", "create an amendment successor bundle with fresh execution state", _successor_args)
def cmd_successor(args):
    old = open_bundle(args)
    return {
        "result": "ok",
        **make_successor(
            old,
            args.new_id,
            Path(args.root) if args.root else None,
            args.repair,
            args.rescope_actor,
            args.rescope_evidence,
        ),
    }


MAX_REPAIRS = 2


def make_successor(
    old: bmod.Bundle,
    new_id: str,
    root: Path | None = None,
    repair: bool = False,
    rescope_actor: str | None = None,
    rescope_evidence: str | None = None,
) -> dict:
    """REQ-MOMO-007.g: new identity, provenance to the prior run, copied definition, fresh state.
    Repair successors are counted along the chain; more than MAX_REPAIRS needs a human re-scope."""
    from .schema import ID_RE

    prior = int((old.plan().get("successor_of") or {}).get("repairs", "0"))
    repairs = prior + (1 if repair else 0)
    if repairs > MAX_REPAIRS and not (R.is_human(rescope_actor) and (rescope_evidence or "").strip()):
        raise MomoError(
            "successor-limit",
            f"{prior} repair successors already; another needs an explicit operator "
            "re-scope (--rescope-actor <human> --rescope-evidence ...)",
            repairs=prior,
        )

    if not ID_RE.match(new_id):
        raise MomoError("invalid-id", f"invalid plan id {new_id!r}")
    state = old.ledger().read()
    dest = (root or old.path.parent) / new_id
    if dest.exists():
        raise MomoError("exists", f"{dest} already exists")
    dest.mkdir(parents=True)
    for member in ("plan-assets", "processes", "references"):
        if (old.path / member).is_dir():
            shutil.copytree(old.path / member, dest / member)
    for member in ("context.md",):
        if (old.path / member).is_file():
            shutil.copy2(old.path / member, dest / member)
    (dest / "reviews").mkdir()
    pred = dest / "references" / "predecessor"
    inherited = None
    if pred.exists():  # a successor of a successor: keep the older chain nested, never overwrite it
        inherited = dest / "references" / ".predecessor-inherited"
        pred.rename(inherited)
    pred.mkdir(parents=True, exist_ok=True)
    if inherited is not None:
        inherited.rename(pred / "predecessor")
    if (old.path / "reviews").is_dir():
        shutil.copytree(old.path / "reviews", pred / "reviews")
    summary = {
        "plan_id": old.id,
        "locked_digest": state.get("locked_digest"),
        "approvals": state["approvals"],
        "runs": {
            k: {
                "kind": v["kind"],
                "status": v["status"],
                "nodes": {n: s["state"] for n, s in v["nodes"].items()},
            }
            for k, v in state["runs"].items()
        },
        "planning": (
            {
                k: (state["planning"] or {}).get(k)
                for k in (
                    "status",
                    "planning_process",
                    "revision_process",
                    "workflow_digest",
                    "rounds",
                    "candidate_history",
                )
            }
            if state.get("planning")
            else None
        ),
        "copied_at": now(),
        "note": "historical evidence only; no result, gate or planning state is reused",
    }
    (pred / "execution-summary.json").write_text(json.dumps(summary, indent=1))
    plan = load_yaml(old.path / "plan.yaml")
    plan["id"] = new_id
    plan["successor_of"] = {
        "plan": old.id,
        "run": "product",
        "digest": state.get("locked_digest") or old.definition_digest(),
        "repairs": str(repairs),
    }
    if repairs > MAX_REPAIRS:
        plan["successor_of"]["rescoped_by"] = str(rescope_actor)
    (dest / "plan.yaml").write_text(dump_yaml(plan), encoding="utf-8")
    new = bmod.Bundle(dest)
    new.log(f"created as successor of `{old.id}`; execution state reset, fresh review and approval required")
    new.write_index()
    old.log(f"successor `{new_id}` created at {dest.name}")
    return {"bundle": str(dest), "plan_id": new_id, "successor_of": plan["successor_of"]}


def _progress_args(p):
    common(p)
    p.add_argument("action", choices=["emit", "show"])
    p.add_argument("bundle", help="plan bundle directory, or a plan id under the plans root")
    p.add_argument("--attempt", required=True)
    p.add_argument("--kind", choices=PG.KINDS, help="emit: event kind")
    p.add_argument("--seq", type=int, help="emit: this attempt's next sequence number (1, 2, ...)")
    p.add_argument("--data", default="{}", help="emit: JSON object of allowlisted fields")
    p.add_argument("--event-id", help="emit: idempotency key")
    p.add_argument("--definition-digest", help="emit: the packet's definition_digest (identity check)")
    p.add_argument("--limit", type=int, default=20, help="show: recent events to include")


@command("progress", "emit or show structured attempt progress (runner-validated)", _progress_args)
def cmd_progress(args):
    b = open_bundle(args)
    if args.action == "show":
        return {"result": "ok", **PG.view(b.ledger().read(), args.attempt, args.limit)}
    if not args.kind:
        raise MomoError("argument-missing", "progress emit requires --kind")
    try:
        data = json.loads(args.data)
    except json.JSONDecodeError as e:
        raise MomoError("progress-invalid", f"--data is not JSON: {e}") from None
    return {
        "result": "ok",
        **PG.emit(b, args.attempt, args.kind, data, args.seq, args.event_id, args.definition_digest),
    }


def _supervise_args(p):
    common(p)
    p.add_argument("action", choices=["run", "stop", "status"])
    p.add_argument("bundle", help="plan bundle directory, or a plan id under the plans root")
    p.add_argument("--owner", help="run: supervisor name (default: generated)")
    p.add_argument("--ticks", type=int, default=1, help="run: observations before returning (foreground)")
    p.add_argument("--interval", type=float, default=30.0, help="run: seconds between ticks")
    p.add_argument(
        "--policy",
        choices=["observe", "act"],
        default="observe",
        help="run: observe records reports only; act also records escalations/checkpoint requests",
    )
    p.add_argument("--quiet-after", type=float, default=300.0)
    p.add_argument("--stall-after", type=float, default=900.0)
    p.add_argument("--attempt-seconds", type=float, help="run: per-attempt time budget to flag")


@command(
    "supervise", "foreground supervision: observe and report attempt health (no daemon)", _supervise_args
)
def cmd_supervise(args):
    from . import supervisor as SV

    b = open_bundle(args)
    if args.action == "status":
        return {"result": "ok", **SV.status_view(b.ledger().read())}
    if args.action == "stop":
        return {"result": "ok", **SV.request_stop(b)}
    if args.ticks < 1:
        raise MomoError("argument-invalid", "--ticks must be at least 1")
    cfg = {
        "quiet_after": args.quiet_after,
        "stall_after": args.stall_after,
        "attempt_seconds": args.attempt_seconds,
    }
    return {
        "result": "ok",
        **SV.supervise(b, args.owner or SV.new_owner(), args.ticks, args.interval, args.policy, cfg),
    }


def _advise_args(p):
    common(p)
    p.add_argument("action", choices=["probe", "run", "status"])
    p.add_argument("bundle", help="plan bundle directory, or a plan id under the plans root")
    p.add_argument("--owner", help="run: supervisor lease owner (default: generated)")


@command("advise", "optional advisory controller: capability probe, one advisory pass, status", _advise_args)
def cmd_advise(args):
    import time

    from . import advisor as AV
    from . import supervisor as SV

    b = open_bundle(args)
    cfg = load_config(args).values
    if args.action == "probe":
        return {"result": "ok", **AV.probe(b, cfg)}
    if args.action == "status":
        return {"result": "ok", **AV.status_view(b.ledger().read(), cfg)}
    return {"result": "ok", **AV.advise(b, cfg, args.owner or SV.new_owner(), time.time())}


def _trial_args(p):
    common(p)
    p.add_argument("action", choices=["activate", "status", "reserve", "request", "decide"])
    p.add_argument("bundle", help="plan bundle directory, or a plan id under the plans root")
    p.add_argument("--run", default="product", help="activate: run holding the authorize-live gate")
    p.add_argument("--authorization", help="trial authorization id")
    p.add_argument("--reservation", help="reserve: reservation id")
    p.add_argument("--attempt", help="reserve/request: attempt id")
    p.add_argument("--kind", default="worker", help="reserve: smoke|worker|controller|retry")
    p.add_argument("--request", help="request/decide: child decision request id")
    p.add_argument("--child-bundle", help="request: child bundle path")
    p.add_argument("--gate", help="request: child gate id")
    p.add_argument("--packet", help="request: child packet id")
    p.add_argument("--candidate-digest", help="request/decide: candidate digest")
    p.add_argument("--outcome", help="request (requested) / decide (decided) outcome")
    p.add_argument("--actor", help="decide: named human operator")
    p.add_argument("--evidence", help="decide: operator evidence")


@command("trial", "live-trial bookkeeping: authorization, prompt reservations, child decisions", _trial_args)
def cmd_trial(args):
    import time

    from . import trial as T

    b = open_bundle(args)
    now = time.time()
    if args.action == "status":
        return {"result": "ok", "trials": T.status_view(b.ledger().read())}
    if args.action == "activate":
        return {"result": "ok", **T.activate(b, args.run, now)}
    if not args.authorization:
        raise MomoError("argument-missing", f"trial {args.action} requires --authorization")
    if args.action == "reserve":
        return {
            "result": "ok",
            **T.reserve(b, args.authorization, args.reservation, args.attempt, args.kind, now),
        }
    if args.action == "request":
        return {
            "result": "ok",
            **T.request_child_decision(
                b,
                args.authorization,
                args.request,
                args.attempt,
                args.child_bundle,
                args.gate,
                args.packet,
                args.candidate_digest,
                args.outcome,
                now,
            ),
        }
    return {
        "result": "ok",
        **T.resolve_child_decision(
            b,
            args.authorization,
            args.request,
            args.outcome,
            args.actor,
            args.evidence,
            args.candidate_digest,
            now,
        ),
    }


def _adapter_args(p):
    common(p)
    p.add_argument("action", choices=["status", "cancel"])
    p.add_argument("bundle", help="plan bundle directory, or a plan id under the plans root")
    p.add_argument("--attempt", required=True)
    p.add_argument("--actor", help="required for cancel")


@command("adapter", "status or cancel a dispatched attempt", _adapter_args)
def cmd_adapter(args):
    b = open_bundle(args)
    from .ledger import attempt

    att = attempt(b.ledger().read(), args.attempt)
    _cfg = load_config(args)
    ads = A.default_adapters(_cfg.values, _cfg.provenance)
    name = (att.get("receipt") or {}).get("adapter") or att.get("adapter") or ""
    ad = ads.get(name)
    if args.action == "status":
        status_fn = getattr(ad, "status", None)
        if status_fn is not None:
            return {"result": "ok", **status_fn(b, att)}
        return {"result": "ok", "attempt": att["id"], "state": att["state"], "receipt": att.get("receipt")}
    if not args.actor or args.actor.strip().lower() in R.NON_HUMAN_ACTORS:
        raise MomoError("human-required", "cancel requires a named human --actor")
    cancel_fn = getattr(ad, "cancel", None)
    if cancel_fn is None:
        raise MomoError("unsupported", f"adapter {name!r} does not support cancel")
    return {"result": "ok", **cancel_fn(b, att, args.actor)}
