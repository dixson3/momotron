# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Graph planning and execution entry points."""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

from . import config as cfgmod
from . import graph_layout as G
from .errors import MomoError


def engine_for(cfg: cfgmod.Config) -> dict:
    """The engine of fresh plans in this project, and why."""
    source = cfg.provenance.get("engine", "builtin")
    return {"engine": "graph", "reason": "default" if source == "builtin" else f"config engine ({source})"}


def discover(cfg: cfgmod.Config) -> dict:
    root = str(cfg.plans_root)
    return {
        "default": engine_for(cfg),
        "plans_root": root,
        "graph_root": root,
        "plans": [{**plan, "engine": "graph"} for plan in G.discover(cfg)],
    }


def controller_problem(run: G.Run) -> dict | None:
    """A run created before the controller role was pinned cannot be executed by the controller
    session; report it with the rerun hint instead of failing later."""
    path = run.inputs_dir / "manifest.json"
    try:
        mf = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MomoError("manifest-invalid", f"cannot read {path}: {exc}") from None
    if not isinstance(mf, dict) or not isinstance(mf.get("processes", {}), dict):
        raise MomoError("manifest-invalid", f"invalid process manifest at {path}")
    if "plan-controller" in (mf.get("processes") or {}):
        return None
    return {
        "code": "process-not-pinned",
        "message": f"run {run.run_id} predates the pinned controller role (plan-controller); it cannot be "
        "executed by a controller session",
        "hint": f"momotron graph rerun {run.plan.name} --run {run.run_id}",
    }


# ------------------------------------------------------- graph handlers of normal verbs


def _pim(cfg: cfgmod.Config) -> Any:
    pim = G.binding(cfg.values)
    G.require_capabilities(pim)
    return pim


def _planner_view(pim: Any, run: G.Run, fn) -> Any:
    from . import graph_planning as P

    with G.open_run_store(pim, run) as store:
        return fn(P.Planner(run, pim, store))


def _plan_source(pd: G.PlanDir) -> dict[str, str]:
    return {"plan": pd.name, "path": str(pd.path), "plan_file": str(pd.plan_file)}


def graph_new(
    cfg: cfgmod.Config,
    name: str,
    title: str | None = None,
    objective: str | None = None,
    *,
    template: Path | None = None,
) -> dict:
    pd = G.create_plan(cfg, name, template, title=title, objective=objective)
    start = shlex.join(["momotron", "plan", "start", str(pd.path), "--project", str(pd.project_root)])
    return {
        "result": "ok",
        "engine": "graph",
        **_plan_source(pd),
        "next": f"edit {pd.plan_file}, then `{start} --actor <you>`",
    }


def graph_plan_start(cfg: cfgmod.Config, name: str, title: str | None, objective: str | None) -> dict:
    """The normal planning entry for a graph plan: create the plan if needed, start its first
    run (validated revision, store, pinned inputs) if needed, then hand out the next planning
    packet (``plan-next``)."""
    try:
        pd = G.locate(cfg, name)
    except MomoError as e:
        if e.code != "plan-not-found" or not G.is_plan_identifier(name):
            raise
        pd = G.create_plan(cfg, name, title=title, objective=objective)
    pim = _pim(cfg)
    started = None
    if pd.latest_run_id() is None:
        started = G.start(pd, pim, cfg=cfg)["run_id"]
    run = pd.run()
    out = _planner_view(pim, run, lambda pl: pl.next())
    out = {**out, "engine": "graph", **_plan_source(pd), "run_id": run.run_id, "started": started}
    if out["result"] == "work-ready":
        submit = shlex.join(
            [
                "momotron",
                "graph",
                "plan-submit",
                str(pd.path),
                "--project",
                str(pd.project_root),
                "--run",
                run.run_id,
                "--attempt",
                out["attempt"],
            ]
        )
        out["next"] = f"write the packet result, then `{submit}`"
    return with_gitignore_warning(cfg, out, run.path)


def with_gitignore_warning(cfg: cfgmod.Config, out: dict, run_dir: str | Path | None = None) -> dict:
    """Report stale ignore rules or exposed local run state."""
    warning = cfgmod.gitignore_warning(cfg, run_dir)
    return {**out, "warnings": [*(out.get("warnings") or []), warning]} if warning else out


def graph_status(cfg: cfgmod.Config, pd: G.PlanDir) -> dict:
    from . import graph_execute as X

    out: dict[str, Any] = {"result": "ok", "engine": "graph", **G.show(pd)}
    if pd.latest_run_id() is None:
        out["next"] = f"momotron plan start {pd.name} --actor <you>"
        return out
    run = pd.run()
    problem = controller_problem(run)
    if problem:
        out["problem"] = problem
    pim = _pim(cfg)
    out["observe"] = _planner_view(pim, run, X.observe)
    out["validated"] = _planner_view(pim, run, lambda pl: pl.validated_subject())
    return out


def graph_resume(cfg: cfgmod.Config, pd: G.PlanDir) -> dict:
    out = {"result": "ok", "engine": "graph", **G.resume(pd, _pim(cfg))}
    problem = controller_problem(pd.run(out["run_id"]))
    if problem:
        out.update(problem=problem, executable=False)
    return out


def graph_run(
    cfg: cfgmod.Config,
    pd: G.PlanDir,
    workspace: Path | None,
    timeout=None,
    controller_timeout=None,
    wait_timeout=None,
    controller=None,
    require_linked_worktree=False,
) -> dict:
    """The normal execution entry: wait for the pinned controller to finish or pause."""
    from . import graph_execute as X

    run = pd.run()
    from .worktree import verify

    verify(run, workspace or cfg.project_root)
    problem = controller_problem(run)
    if problem:
        raise MomoError(problem["code"], problem["message"], hint=problem["hint"])
    pim = _pim(cfg)
    ws = workspace or cfg.project_root
    sessions = X.Sessions(run, agent=(cfg.values.get("acpx") or {}).get("agent", "claude"), cwd=ws)
    return _planner_view(
        pim,
        run,
        lambda pl: X.launch_controller(
            pl,
            sessions,
            ws,
            require_linked_worktree=require_linked_worktree,
            timeout=timeout,
            wait=True,
            controller_timeout=controller_timeout,
            wait_timeout=wait_timeout,
            controller=controller,
        ),
    )


def graph_render(cfg: cfgmod.Config, pd: G.PlanDir, out: Path | None) -> dict:
    """A self-contained review page of a graph plan's current revision."""
    import tempfile

    from . import render as review

    pim = _pim(cfg)
    v = pd.validate()
    with tempfile.TemporaryDirectory() as td:
        inst = Path(td) / "plan.inst.edn"
        pim.doc_instantiate(str(v.revision), str(inst))
        shown = pim.doc_show(str(inst))
        nodes = [
            {**n, "props": pim.doc_show(str(inst), n["alias"])["node"].get("props") or {}}
            for n in shown["nodes"]
        ]
    details = {"plan": {"id": "plan", "title": pd.name, "kind": "Plan"}}
    rows = []
    for node in nodes:
        alias, kind, props = node["alias"], node["kind"], node["props"]
        title = str(props.get("title", ""))
        acceptance = str(props.get("acceptance", ""))
        target = f"node/{alias}" if alias == "plan" else alias
        details[target] = {"id": target, "title": title or alias, "kind": kind, "description": acceptance}
        rows.append(
            f'<tr><td><button type="button" id="node-{review.e(target)}" '
            f'data-node-id="{review.e(target)}">{review.e(alias)}</button></td><td>{review.e(kind)}</td>'
            f"<td>{review.e(title)}</td><td>{review.e(acceptance)}</td></tr>"
        )
    edges = "\n".join(
        f"<li>{review.e(e.get('type'))}: {review.e(e.get('from'))} &rarr; {review.e(e.get('to'))}</li>"
        for e in shown.get("edges") or []
    )
    runs = "\n".join(f"<li>{review.e(r['run_id'])} ({review.e(r['status'])})</li>" for r in pd.runs())
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="momotron-revision" content="{review.e(v.digest)}">
<title>{review.e(pd.name)}</title>{review.review_styles()}</head><body>
<header><h1>{review.e(pd.name)}</h1><p>Revision <code>{review.e(v.digest)}</code> (graph engine)</p>
{review.review_notice(pd.name)}</header>
<main>
<section id="summary" aria-label="Plan graph">
<table><thead><tr><th>Alias</th><th>Kind</th><th>Title</th><th>Acceptance</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table><h2>Edges</h2><ul>{edges}</ul><h2>Runs</h2><ul>{runs}</ul>
</section>
{review.review_panel()}
</main>
{review.review_scripts({"nodes": details})}
</body></html>
"""
    published = review.publish_page(out or pd.review_dir / "plan.html", doc)
    return {"result": "ok", "engine": "graph", **published, "digest": v.digest, "nodes": len(nodes)}
