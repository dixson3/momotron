# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""`momotron graph …`: portable issue-app plan directories and their runs (graph runtime).

Plans live in the project’s configured plan collection; see ``graph_layout``. These verbs do not
depend on ``backend`` (they are the new runtime's explicit entry points; the cutover item makes
them the default) and resolve the pim binding exactly like ``momotron pim``.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

from . import pim_backend as PB
from .cli import command
from .commands import common, load_config
from .errors import MomoError

PLANNING = (
    "plan-next",
    "plan-submit",
    "plan-revise",
    "plan-status",
    "interventions",
    "answer",
    "research",
    "research-read",
    "experiment",
    "provenance",
    "policy-resolve",
    "policy-why",
    "policy-seal",
    "mount",
    "execute",
    "observe",
    "okf-context",
    "worker-reply",
    "sessions",
    "controller-step",
    "dispatch",
    "close",
    "publish",
)
ARCHIVE = ("inspect", "verify", "restore", "sanitize")
EXECUTION = (
    "publish",
    "mount",
    "execute",
    "observe",
    "okf-context",
    "worker-reply",
    "sessions",
    "controller-step",
    "dispatch",
    "close",
)
LAYOUT = ("new", "validate", "start", "resume", "rerun", "rebuild", "show")
ACTIONS = (
    "worktree-check",
    "binding",
    "list",
    "watch",
    "stop",
    "control-resume",
    *LAYOUT,
    *PLANNING,
    *ARCHIVE,
)
NEEDS_PLAN = ("watch", "stop", "control-resume", *LAYOUT, *PLANNING, *ARCHIVE)


def _args(p):
    common(p)
    p.add_argument("--require-linked-worktree", action="store_true")
    p.add_argument("action", choices=ACTIONS)
    p.add_argument(
        "plan",
        nargs="?",
        help="identifier in plans_root or explicit plan directory; new takes a requested alias, "
        "archive verbs also accept a run directory",
    )
    p.add_argument("--run", help="select the run to act on (default: the latest)")
    p.add_argument("--hard", action="store_true", help="stop: fence the selected run")
    p.add_argument("--control-generation", type=int, help="control-resume: stopped generation")
    p.add_argument("--silence-seconds", type=float, default=300, help="watch: work silence threshold")
    p.add_argument("--tick-seconds", type=float, default=30, help="watch: sampling interval")
    p.add_argument("--probe-seconds", type=float, default=5, help="watch: probe timeout")
    p.add_argument("--snapshot", action="store_true", help="observe: read only saved status")
    p.add_argument("--compact", action="store_true", help="observe: return compact progress")
    p.add_argument("--expect-run", metavar="ID", help="observe: require the latest ready run to be ID")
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
        help="start/rerun: snapshot guidance (relative paths use the project root, repeatable)",
    )
    p.add_argument("--rationale", help="start/rerun: why the --guidance files were selected")
    p.add_argument(
        "--process-dir",
        action="append",
        default=[],
        metavar="ID=DIR",
        help="start/rerun: process directory holding process.edn (default: resolved config)",
    )
    p.add_argument("--template", help="new: EDN content file (directory names use plan_name_template)")
    p.add_argument("--attempt", help="plan-submit or research-read: active packet attempt id")
    p.add_argument("--member", help="research-read: exact bundle-relative Markdown path")
    p.add_argument("--result", help="plan-submit: the result JSON file (default: the packet's result_path)")
    p.add_argument(
        "--dispositions",
        help='plan-revise: JSON file {finding-id: "fixed"|"rejected"|"deferred" or {disposition, note}}',
    )
    p.add_argument("--source", help="plan-revise: the edited definition (default: plan.edn)")
    p.add_argument("--request", help="answer: the intervention request id")
    p.add_argument("--generation", type=int, help="answer: the request's generation")
    p.add_argument("--action-choice", "--choice", dest="choice", help="answer: extend or stop")
    p.add_argument("--actor", help="answer: the human operator answering")
    p.add_argument("--note", help="answer: a note recorded with the answer")
    p.add_argument("--question", help="research/experiment: the question")
    p.add_argument("--okf-root", help="research: workspace-relative bundle directory (use .okf when present)")
    p.add_argument("--okf-validation", choices=("optional", "required"))
    p.add_argument("--okf-strict", action="store_true")
    p.add_argument("--okf-now", help="research: RFC3339 evaluation instant")
    p.add_argument("--input", help="experiment: the input file measured in the bounded workspace")
    p.add_argument("--name", help="research/experiment: distinguishes several runs for one revision")
    p.add_argument("--policy", help="policy-resolve: the policy file (default: .momotron/policy.json)")
    p.add_argument("--resolution", type=int, help="policy-seal: the resolution to seal (default: latest)")
    p.add_argument(
        "--workspace", help="execute: the target checkout tools and the worker work in (default: project)"
    )
    p.add_argument("--max-steps", type=int, default=500, help="controller-step: bound on automatic steps")
    p.add_argument("--acpx-agent", default="claude", help="execute/sessions: the acpx agent of the sessions")
    from .graph_execute import budget_args

    budget_args(p)
    p.add_argument("--launch-prompt-id")
    p.add_argument("--controller-fd", type=int, help="private controller turn descriptor")
    p.add_argument("--owner", help="close: the plan owner (issue or epic alias) to close")
    p.add_argument("--model", help="execute/sessions: the model the acpx sessions use")
    p.add_argument(
        "--terminal", choices=["exception"], help="publish: record an unfinished run as a terminal exception"
    )
    p.add_argument("--reason", help="publish: why the run ends (with --terminal exception)")
    p.add_argument(
        "--allow-secrets",
        action="store_true",
        help="publish: record despite credential findings (operator decision)",
    )
    p.add_argument(
        "--refuse-drift",
        action="store_true",
        help="publish: fail when a declared artifact changed in the workspace since it was accepted",
    )
    p.add_argument("--remote", help="publish: Git remote to verify directly")
    p.add_argument("--ref", help="publish: full remote branch ref (refs/heads/BRANCH)")
    p.add_argument("--expected-commit", help="publish: full commit ID required at HEAD and the remote ref")
    p.add_argument("--dest", help="restore or sanitize: destination directory")
    p.add_argument("--values-file", help="sanitize: a UTF-8 file containing one literal per line")
    p.add_argument("--against", help="verify: source archive to compare with a sanitized copy")
    p.add_argument(
        "--wait",
        action="store_true",
        help="execute: wait for completion or a decision (detached by default)",
    )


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
    "graph runtime plans: binding, list, new, validate, start, resume, rerun, rebuild, show",
    _args,
)
@PB.read_scope()
def cmd_graph(args):
    if args.require_linked_worktree and args.action != "execute":
        raise MomoError("usage", "--require-linked-worktree requires execute")
    if args.action == "worktree-check":
        from .worktree import probe

        if not args.workspace:
            raise MomoError("usage", "worktree-check requires --workspace")
        return {"result": "ok", **probe(args.workspace)}
    if args.wait_timeout is not None and (args.action != "execute" or not args.wait):
        raise MomoError("usage", "--wait-timeout requires execute --wait")
    from . import graph_layout as G

    if args.action != "publish" and any(v is not None for v in (args.remote, args.ref, args.expected_commit)):
        raise MomoError("usage", "--remote, --ref and --expected-commit require graph publish")
    if args.member is not None and args.action != "research-read":
        raise MomoError("usage", "--member requires research-read")
    if args.action != "research" and (
        args.okf_root is not None
        or args.okf_validation is not None
        or args.okf_strict
        or args.okf_now is not None
    ):
        raise MomoError("usage", "OKF options require graph research")
    if args.action != "observe" and (args.snapshot or args.compact or args.expect_run is not None):
        raise MomoError("usage", "--compact and --expect-run require graph observe")
    if args.expect_run is not None and args.run is not None:
        raise MomoError("usage", "--expect-run cannot be combined with --run")
    cfg = load_config(args)
    if args.action in NEEDS_PLAN and not args.plan:
        raise MomoError("usage", f"graph {args.action} needs a plan name or directory")
    if args.action == "list":
        return {"result": "ok", "plans_root": str(cfg.plans_root), "plans": G.discover(cfg)}
    if args.action == "new":
        from . import engine as E

        return E.graph_new(cfg, args.plan, template=Path(args.template) if args.template else None)
    if args.action == "show":
        return {"result": "ok", **G.show(G.locate(cfg, args.plan))}
    if (
        args.hard
        and args.action != "stop"
        or args.control_generation is not None
        and args.action != "control-resume"
    ):
        raise MomoError("usage", "control flags require the corresponding control action")
    if args.action in ("stop", "control-resume"):
        from . import observer_control

        if not args.run:
            raise MomoError("usage", "explicit --run required")
        run = G.locate(cfg, args.plan).run(args.run)
        if args.action == "stop" and args.hard:
            return observer_control.stop(run)
        if args.action == "control-resume" and args.control_generation and args.workspace:
            return observer_control.resume(run, cfg.values, args.control_generation, args.workspace)
        raise MomoError(
            "usage", "stop requires --hard and control-resume requires --control-generation and --workspace"
        )
    if args.action == "watch":
        from .observer_watch import watch

        return watch(args, G.locate(cfg, args.plan), cfg.values)
    if args.action == "observe":
        from .observer_status import status

        return status(args, G.locate(cfg, args.plan), cfg.values)
    pim = G.binding(cfg.values)
    if args.action == "binding":
        return {"result": "ok", **G.binding_report(cfg.values)}
    if args.action in ARCHIVE:
        return _archive(args, cfg, pim)
    pd = G.locate(cfg, args.plan)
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
    if args.action in PLANNING:
        return _planning(args, pd, pim)
    if args.action == "start":
        out = G.start(
            pd, pim, cfg=cfg, revision=args.revision, guidance=guidance, process_dirs=_pairs(args.process_dir)
        )
    elif args.action == "resume":
        out = G.resume(pd, pim, args.run, args.workspace)
    elif args.action == "rebuild":
        from . import graph_execute as X

        run = pd.run(args.run)
        with X.launch_guard(run), X._controller_lock(run):
            doc = X._controller_doc(run)
            X._reject_owner(run, doc)
            X.guard_dispatch(run, doc)
            out = G.rebuild_store(pd, pim, run.run_id)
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
    if args.action in ("start", "rerun"):  # a new run directory: its store should be ignored by Git
        from . import engine as E

        out = E.with_gitignore_warning(cfg, out, out.get("run_dir"))
    return {"result": "ok", "plan": pd.name, **out}


def _read_json(path: str | Path, what: str, *, run: Path | None = None) -> Any:
    try:
        if run is not None and Path(path).is_file():
            from . import graph_rewrites as rewrites

            return rewrites.live_json(run, Path(path))
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise MomoError("usage", f"cannot read {what} {path}: {e}") from None


def _planning(args, pd, pim) -> dict:
    """The foreground planning loop on a run's store (the latest run unless --run)."""
    from . import graph_execute as X
    from . import graph_layout as G
    from . import graph_planning as P
    from . import graph_record as R
    from . import graph_secrets as secrets
    from .observer_control import capture_generation, check_generation

    selected = args.run
    if args.action == "observe" and args.expect_run is not None:
        selected = pd.latest_run_id()
        if selected is None:
            raise MomoError("no-run", f"{pd.name} has no run yet; start one with `momotron graph start`")
        if selected != args.expect_run:
            return {
                "result": "superseded",
                "plan": pd.name,
                "expected_run_id": args.expect_run,
                "actual_run_id": selected,
            }
    run = pd.run(selected)
    reads = {
        "observe",
        "plan-status",
        "interventions",
        "research-read",
        "provenance",
        "policy-why",
        "okf-context",
    }
    replay = args.action == "worker-reply" and (run.path / R.RESULT_FILE).is_file()
    if replay:
        reads.add("worker-reply")
    # Recorder rechecks the generation under launch exclusion, including sealed retries.
    deferred = args.action in reads or args.action == "publish"
    if args.action == "execute":
        from .worktree import verify

        verify(run, args.workspace or pd.project_root)
    generation = capture_generation(run, read_only=deferred)
    caps = G.require_capabilities(pim)
    reserved = {"execute", "dispatch", "controller-step", "close", "worker-reply", "publish"}
    guard = (
        contextlib.nullcontext()
        if args.action in reads | reserved
        else X.manual_guard(run, answer=args.action == "answer")
    )
    audit = contextlib.nullcontext() if args.action in reads else X.denials.capture(run, args.action)
    with audit, G.open_run_store(pim, run) as store, guard:
        if not deferred:
            check_generation(run, generation)
        if args.action == "observe" and store.store_identity()["store_id"] != run.meta["store"]["store_uuid"]:
            raise MomoError("store-identity-mismatch", "live store identity differs from the recorded run")
        pl = P.Planner(run, pim, store)
        pl.control_generation = generation
        if args.workspace:
            pl.research_workspace = Path(args.workspace).resolve()
        a = args.action
        if a == "plan-next":
            out = {**pl.next(), **secrets.report(run.path)}
        elif a == "plan-submit":
            if not args.attempt:
                raise MomoError("usage", "plan-submit needs --attempt")
            path = args.result or (run.path / "attempts" / args.attempt / "result.json")
            out = {
                **pl.submit(args.attempt, _read_json(path, "result")),
                **secrets.report(run.path, args.attempt),
            }
        elif a == "plan-revise":
            disp = _read_json(args.dispositions, "dispositions") if args.dispositions else {}
            out = pl.revise(disp, Path(args.source) if args.source else None)
        elif a == "plan-status":
            out = pl.status()
        elif a == "interventions":
            out = {"result": "ok", "interventions": pl.interventions()}
        elif a == "answer":
            if not (args.request and args.generation is not None and args.choice and args.actor):
                raise MomoError("usage", "answer needs --request, --generation, --choice and --actor")
            out = pl.answer(args.request, args.generation, args.choice, args.actor, args.note)
        elif a == "research-read":
            if not args.attempt or not args.member:
                raise MomoError("usage", "research-read needs --attempt and --member")
            out = pl.research_read(args.attempt, args.member)
        elif a == "research":
            if not args.question:
                raise MomoError("usage", "research needs --question")
            out = pl.research(
                args.question,
                args.name,
                okf_root=args.okf_root,
                okf_validation=args.okf_validation,
                okf_strict=args.okf_strict,
                okf_now=args.okf_now,
                workspace=Path(args.workspace) if args.workspace else None,
            )
        elif a == "experiment":
            if not (args.question and args.input):
                raise MomoError("usage", "experiment needs --question and --input FILE")
            out = pl.experiment(args.question, Path(args.input).read_text(encoding="utf-8"), args.name)
        elif a.startswith("policy-"):
            from . import graph_policy as Y

            pol = Y.Policy(pl)
            if a == "policy-resolve":
                out = pol.resolve(Path(args.policy) if args.policy else None)
            elif a == "policy-why":
                out = pol.why()
            else:
                out = pol.seal(args.resolution)
        elif a in EXECUTION:
            out = _execution(args, pd, run, pl, replay=replay)
        else:
            out = pl.provenance()
    out.setdefault("result", "ok")
    return {**out, "plan": pd.name, "run_id": run.run_id, "manifest_sha256": caps["manifest_sha256"]}


def _execution(args, pd, run, pl, *, replay=False) -> dict:
    """Execution verbs: the controller loop, the observer, worker replies, revision mounts."""
    from . import graph_execute as X
    from . import graph_policy as Y

    a = args.action
    if a == "mount":
        return Y.Policy(pl).mount_revision()
    if a == "observe":
        return X.observe(pl, compact=args.compact)
    if a == "publish":
        from . import graph_record as R

        ws = Path(args.workspace) if args.workspace else None
        return R.Recorder(pl, ws).publish(
            terminal=args.terminal,
            reason=args.reason,
            refuse_drift=args.refuse_drift,
            allow_secrets=args.allow_secrets,
            remote=args.remote,
            ref=args.ref,
            expected_commit=args.expected_commit,
        )
    if a == "okf-context":
        if not args.workspace or not args.attempt:
            raise MomoError("usage", "okf-context needs --workspace and --attempt")
        return X.Q.context(pl, args.attempt, args.workspace)
    if a == "worker-reply":
        if not args.attempt:
            raise MomoError("attempt-missing", "worker-reply needs --attempt")
        path = args.result or (run.path / "attempts" / args.attempt / "result.json")
        if X.Q.is_attempt(pl, X._require_attempt(args.attempt)):
            reply = X.Q.read_reply(path)
        else:
            reply = _read_json(path, "result", run=run.path if not args.result else None)
        if replay:
            X._safe_attempt(run, args.attempt)
            return {"result": "ok", **X._published_worker_reply(pl, args.attempt, reply)}
        return {"result": "ok", **X.submit_worker_reply(pl, args.attempt, reply)}
    workspace = Path(args.workspace) if args.workspace else pd.project_root
    pl.sync_workspace = args.workspace or workspace
    sessions = X.Sessions(run, agent=args.acpx_agent, cwd=workspace, model=args.model)
    if a == "sessions":
        return {"result": "ok", "sessions": {r: sessions.ensure(r) for r in X.ROLES}}
    if a == "execute":
        return X.launch_controller(
            pl,
            sessions,
            workspace,
            timeout=args.timeout,
            wait=args.wait,
            controller_timeout=args.controller_timeout,
            wait_timeout=args.wait_timeout,
            controller=args.controller,
            require_linked_worktree=args.require_linked_worktree,
        )
    # the controller agent's verbs: one bounded step each, under the controller lease
    proof = X.read_turn_proof(args.controller_fd)
    ctl = X.Controller(
        pl,
        workspace,
        X.AcpxWorker(sessions, args.timeout) if a == "dispatch" else None,
        owner=sessions.name(X.CONTROLLER),
        sessions=sessions,
    )
    ctl.request = (args, proof)
    if a == "controller-step":
        return ctl.controller_step(args.max_steps)
    if a == "dispatch":
        if not args.attempt:
            raise MomoError("attempt-missing", "dispatch needs --attempt")
        return ctl.dispatch(args.attempt, args.launch_prompt_id)
    if not args.owner:
        raise MomoError("usage", "close needs --owner")
    return ctl.close_owner(args.owner)


def _archive(args, cfg, pim) -> dict:
    """Offline archive verbs on a run directory (or a plan with --run): no live store is opened."""
    from . import graph_layout as G
    from . import graph_record as R
    from . import graph_sanitize as S

    G.require_capabilities(pim)
    target = Path(args.plan).expanduser()
    if not G.is_plan_identifier(args.plan) and (
        (target / G.RUN_FILE).is_file() or (target / S.MANIFEST).is_file()
    ):
        run_dir = target.resolve()
    else:
        pd = G.locate(cfg, args.plan)
        run_dir = pd.run(args.run).path
    if args.against and args.action != "verify":
        raise MomoError("usage", "--against applies to graph verify")
    if args.action == "sanitize":
        if not args.dest or not args.values_file:
            raise MomoError("usage", "graph sanitize needs --dest and --values-file")
        return S.sanitize(run_dir, Path(args.dest), Path(args.values_file), pim)
    if args.action == "verify":
        against = Path(args.against) if args.against else None
        if R.is_sanitized_archive(run_dir):
            rep = S.verify(run_dir, against)
        elif against is not None:
            raise MomoError("usage", "--against compares a sanitized copy with its published source")
        else:
            rep = R.verify(run_dir, offline_pim=pim)
        out = {"result": rep["result"], "run_dir": str(run_dir), "problems": rep["problems"]}
        if rep["problems"]:
            raise MomoError(
                "archive-invalid",
                "archive verification failed: "
                + ", ".join(f"{p['dsn']} ({p['problem']})" for p in rep["problems"]),
                problems=rep["problems"],
            )
        if rep.get("sanitized"):
            return {**out, **rep}
        trace = rep["trace"] or {}
        rewritten = [
            h["evidence"]
            for epic in trace.get("epics", [])
            for h in epic["hooks"]
            if (h.get("evidence") or {}).get("rewritten")
        ]
        return {**out, "rewritten": rewritten}
    if args.action == "inspect":
        return R.inspect(run_dir, pim)
    if R.is_sanitized_archive(run_dir):
        raise MomoError("sanitized-archive", "a sanitized archive cannot be restored")
    return R.restore(run_dir, Path(args.dest) if args.dest else R.scratch_dir(), pim)
