"""`momotron pim …`: the optional PIM EDN backend (edn-native-pim P7).

Every action except ``binding`` and ``convert`` needs ``backend: "pim"`` (project/user config or
``--set backend=pim``) and the ``pim`` Python binding (see docs/pim-backend.md). The default
YAML verbs are unaffected by this module.
"""

from __future__ import annotations

import json
from pathlib import Path

from .cli import command
from .commands import common, load_config
from .errors import MomoError

ACTIONS = (
    "binding",
    "convert",
    "validate",
    "init",
    "ready",
    "next",
    "submit",
    "run",
    "status",
    "freeze",
    "provenance",
    "takeover",
)


def _args(p):
    common(p)
    p.add_argument("action", choices=ACTIONS)
    p.add_argument(
        "target",
        nargs="?",
        help="binding: a PIM checkout (omit to report the configured binding); convert/validate: a "
        "file; init: a plan .edn; others: a PIM workspace",
    )
    p.add_argument("--out", help="convert: output .edn; init: workspace directory")
    p.add_argument(
        "--process-dir",
        action="append",
        default=[],
        metavar="ID=DIR",
        help="init: process directory holding process.edn (default: resolved config)",
    )
    p.add_argument(
        "--bind", action="append", default=[], metavar="NAME=PATH", help="init: executor cwd binding"
    )
    p.add_argument("--attempt", help="submit: attempt id from `pim next`")
    p.add_argument("--result", help="submit: result file (default: the packet's result_path)")
    p.add_argument(
        "--claimant",
        default=None,
        help="who claims work. Default: MOMOTRON_CLAIMANT, else for `run` a claimant unique "
        "to the process and for next/submit/takeover the workspace's saved session "
        "claimant (.momotron-claimant). Concurrent workers must use distinct values.",
    )
    p.add_argument(
        "--as-holder",
        action="store_true",
        help="submit: submit as the claimant the attempt was handed to (reported in the reply)",
    )
    p.add_argument("--step", help="takeover: the plan step to move")
    p.add_argument("--from", dest="from_", metavar="OLD", help="takeover: the crashed holder")
    p.add_argument("--expected-frontier", help="takeover: refuse unless the plan is still at this frontier")
    p.add_argument("--build", action="store_true", help="binding: build the wheel even if one is unpacked")


def _pairs(items: list[str], flag: str) -> dict[str, str]:
    out = {}
    for item in items:
        k, sep, v = item.partition("=")
        if not sep or not k:
            raise MomoError("usage", f"{flag} expects NAME=VALUE, got {item!r}")
        out[k] = v
    return out


def _convert(args) -> dict:
    from . import pim_convert as C
    from .schema import validate_plan, validate_process
    from .yamlio import load_yaml

    src = Path(args.target)
    raw = load_yaml(src)
    if isinstance(raw, dict) and raw.get("type") == "Process":
        text, gaps, notes = C.process_to_edn(validate_process(raw, str(src)))
    else:
        text, gaps, notes = C.plan_to_edn(validate_plan(raw, str(src)))
    C.require_no_gaps(gaps, str(src))
    out = Path(args.out) if args.out else src.with_suffix(".edn")
    out.write_text(text, encoding="utf-8")
    return {"result": "ok", "out": str(out), "notes": notes}


def _binding(args) -> dict:
    """Locate, or build from a local PIM checkout, the `pim` binding (nothing is published)."""
    from . import pim_backend as PB

    if not args.target:
        # No checkout: report the binding the normal resolution finds (MOMOTRON_PIM_SITE, config
        # pim.site — e.g. an installed release — importable pim, config pim.checkout).
        cfg = load_config(args)
        PB.binding(cfg_values=cfg.values)
        site = PB.binding_site(cfg_values=cfg.values)
        return {"result": "ok", "site": str(site) if site else None, "built": False, **PB.binding_info()}
    checkout = Path(args.target).expanduser().resolve()
    site = PB.binding_site(checkout)
    built = False
    if args.build or site is None or not (site / "pim").is_dir():
        site = PB.build_binding(checkout)
        built = True
    PB.binding(site)
    return {
        "result": "ok",
        "site": str(site),
        "built": built,
        **PB.binding_info(),
        "use": f"export MOMOTRON_PIM_SITE={site}  # or config pim.site / pim.checkout",
    }


@command(
    "pim",
    "optional PIM EDN backend: binding, convert, validate, init, ready, next, submit, run, status, freeze, provenance",
    _args,
)
def cmd_pim(args):
    if args.action != "binding" and not args.target:
        raise MomoError("usage", f"pim {args.action} needs a target")
    if args.action == "convert":
        return _convert(args)
    if args.action == "binding":
        return _binding(args)
    cfg = load_config(args)
    if cfg.values.get("backend") != "pim":
        raise MomoError(
            "backend-disabled",
            'the PIM backend is off; set `backend: "pim"` in config or pass --set backend=pim',
            backend=cfg.values.get("backend"),
        )
    from . import pim_backend as PB

    PB.binding(cfg_values=cfg.values)
    if args.action == "validate":
        return {"result": "ok", **PB.validate(Path(args.target))}
    if args.action == "init":
        if not args.out:
            raise MomoError("usage", "pim init needs --out WORKSPACE")
        ws = PB.Workspace.create(
            Path(args.target),
            Path(args.out),
            cfg=cfg,
            process_dirs=_pairs(args.process_dir, "--process-dir"),
            bindings=_pairs(args.bind, "--bind"),
        )
        return {"result": "ok", "workspace": str(ws.path), "ready": ws.ready_steps(), **ws.meta}
    ws = PB.Workspace(Path(args.target))
    # `pim run` is one long-lived worker: a claimant unique to this process. Every other action
    # belongs to a CLI session spanning invocations: --claimant, MOMOTRON_CLAIMANT, or the
    # workspace's saved session claimant.
    if args.action == "run":
        claimant, source = ws.process_claimant(args.claimant)
    else:
        claimant, source = ws.session_claimant(args.claimant)
    try:
        out = _workspace_action(ws, args, claimant)
    except MomoError as e:  # error replies name the effective claimant too
        e.detail.setdefault("claimant", claimant)
        e.detail.setdefault("claimant_source", source)
        raise
    out.update(claimant=out.get("claimant", claimant), claimant_source=source)
    return out


def _workspace_action(ws, args, claimant: str) -> dict:
    if args.action == "ready":
        return {"result": "ok", "ready": ws.ready_steps()}
    if args.action == "status":
        return ws.status()
    if args.action == "provenance":
        return {"result": "ok", "provenance": ws.provenance()}
    if args.action == "freeze":
        return {"result": "ok", "frozen": ws.freeze()}
    if args.action == "next":
        return ws.next_work(claimant)
    if args.action == "run":
        return ws.run(claimant=claimant)
    if args.action == "submit":
        if not args.attempt:
            raise MomoError("usage", "pim submit needs --attempt")
        path = Path(args.result) if args.result else ws.attempt_dir(args.attempt) / "result.json"
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise MomoError("result-invalid", f"cannot read result {path}: {e}") from None
        if not args.as_holder:
            return ws.submit(args.attempt, result, claimant)
        # Explicit, operator-chosen exception: submit as the claimant PIM records for the attempt
        # (never the worker-editable packet.json).
        holder = ws.attempt_holder(args.attempt)
        if not holder:
            raise MomoError("unknown-attempt", f"no holder recorded in PIM for {args.attempt!r}")
        out = ws.submit(args.attempt, result, holder)
        out.update(
            claimant=holder,
            as_holder=True,
            warning=f"AS-HOLDER: submitted as the attempt's holder {holder!r}, not as this session "
            f"({claimant!r})",
        )
        return out
    if args.action == "takeover":
        if not args.step or not args.from_:
            raise MomoError("usage", "pim takeover needs --step STEP --from OLD [--claimant NEW]")
        return ws.takeover(args.step, args.from_, claimant, expected_frontier=args.expected_frontier)
    raise MomoError("usage", f"unknown action {args.action!r}")  # pragma: no cover
