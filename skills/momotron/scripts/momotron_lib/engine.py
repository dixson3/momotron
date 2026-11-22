# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Which engine owns a plan (momotron-graph-runtime: ``cutover``).

Fresh plans use the **graph** runtime: ``<project>/.momotron/plans/<plan>/plan.edn`` with one pim
store per run (``graph_layout``). The **yaml** engine (bundles under ``plans_root``) stays the
explicit legacy path, so existing bundles resume in place with their own engine:

* a project whose config sets ``engine`` uses it;
* otherwise a project whose project or user config pins ``plans_root`` (the old ``momotron init``
  wrote ``{"plans_root": "Momotron"}``), or whose plans root already holds a YAML bundle, is
  legacy (``yaml``);
* otherwise ``graph``.

A target named on the command line is resolved by what is on disk, never by the default: a
directory (or a plan id under the plans root) holding ``plan.yaml`` is a YAML bundle; one holding
``plan.edn`` (or a plan under ``.momotron/plans/``) is a graph plan.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import config as cfgmod
from . import graph_layout as G
from .errors import MomoError

ENGINES = ("graph", "yaml")


def _yaml_bundles(cfg: cfgmod.Config) -> list[Path]:
    root = cfg.plans_root
    return sorted(p.parent for p in root.glob("*/plan.yaml")) if root.is_dir() else []


def engine_for(cfg: cfgmod.Config) -> dict:
    """The engine of fresh plans in this project, and why."""
    if cfg.provenance.get("engine", "builtin") != "builtin" and cfg.values.get("engine"):
        return {"engine": cfg.values["engine"], "reason": f"config engine ({cfg.provenance['engine']})"}
    if cfg.provenance.get("plans_root", "builtin") != "builtin":
        return {"engine": "yaml", "reason": f"config pins plans_root ({cfg.provenance['plans_root']})"}
    if _yaml_bundles(cfg):
        return {"engine": "yaml", "reason": f"{cfg.plans_root} holds YAML bundles"}
    return {"engine": "graph", "reason": "default"}


def resolve_target(cfg: cfgmod.Config, target: str) -> tuple[str, Path]:
    """(engine, directory) of a named plan: a YAML bundle or a graph plan directory."""
    p = Path(target)
    for cand in (p, cfg.plans_root / target):
        if (cand / "plan.yaml").is_file():
            return "yaml", cand
    for cand in (p, G.plans_root(cfg.project_root) / target):
        if (cand / G.PLAN_FILE).is_file():
            return "graph", cand
    raise MomoError(
        "not-a-plan",
        f"no plan at {target}: neither a YAML bundle ({cfg.plans_root}) nor a graph plan "
        f"({G.plans_root(cfg.project_root)})",
    )


def discover(cfg: cfgmod.Config) -> dict:
    """Every plan of the project with the engine that owns it."""
    plans: list[dict[str, Any]] = []
    for b in _yaml_bundles(cfg):
        state = b / "execution" / "state.json"
        status = None
        if state.is_file():
            try:
                runs = json.loads(state.read_text(encoding="utf-8")).get("runs") or {}
                status = sorted(
                    {str(r["status"]) for r in runs.values() if isinstance(r, dict) and r.get("status")}
                )
            except ValueError:
                status = ["unreadable"]
        plans.append({"plan": b.name, "engine": "yaml", "path": str(b), "legacy": True, "runs": status})
    for g in G.discover(cfg.project_root):
        plans.append({**g, "engine": "graph", "legacy": False})
    return {
        "default": engine_for(cfg),
        "plans_root": str(cfg.plans_root),
        "graph_root": str(G.plans_root(cfg.project_root)),
        "plans": plans,
    }


def controller_problem(run: G.Run) -> dict | None:
    """A run created before the controller role was pinned cannot be executed by the controller
    session; report it with the rerun hint instead of failing later."""
    mf = json.loads((run.inputs_dir / "manifest.json").read_text(encoding="utf-8"))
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

    with G.open_store(pim, run.plan, run.store_dir) as store:
        return fn(P.Planner(run, pim, store))


def graph_new(cfg: cfgmod.Config, name: str, title: str | None, objective: str | None) -> dict:
    pd = G.create_plan(cfg.project_root, name)
    if title or objective:  # carried as a comment for the foreground's first draft
        text = pd.plan_file.read_text(encoding="utf-8")
        head = "".join(f"; {k}: {v}\n" for k, v in (("title", title), ("objective", objective)) if v)
        pd.plan_file.write_text(head + text, encoding="utf-8")
    return {
        "result": "ok",
        "engine": "graph",
        "plan": pd.name,
        "path": str(pd.path),
        "plan_file": str(pd.plan_file),
        "next": f"edit {pd.plan_file}, then `momotron plan start {pd.name} --actor <you>`",
    }


def graph_plan_start(cfg: cfgmod.Config, name: str, title: str | None, objective: str | None) -> dict:
    """The normal planning entry for a graph plan: create the plan if needed, start its first
    run (validated revision, store, pinned inputs) if needed, then hand out the next planning
    packet (``plan-next``)."""
    root = G.plans_root(cfg.project_root)
    if not ((root / name / G.PLAN_FILE).is_file() or (Path(name) / G.PLAN_FILE).is_file()):
        graph_new(cfg, name, title, objective)
    pd = G.locate(cfg.project_root, name)
    pim = _pim(cfg)
    started = None
    if pd.latest_run_id() is None:
        started = G.start(pd, pim, cfg=cfg)["run_id"]
    run = pd.run()
    out = _planner_view(pim, run, lambda pl: pl.next())
    return {**out, "engine": "graph", "plan": pd.name, "run_id": run.run_id, "started": started}


def graph_status(cfg: cfgmod.Config, plan_dir: Path) -> dict:
    from . import graph_execute as X

    pd = G.PlanDir(plan_dir)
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


def graph_resume(cfg: cfgmod.Config, plan_dir: Path) -> dict:
    pd = G.PlanDir(plan_dir)
    out = {"result": "ok", "engine": "graph", **G.resume(pd, _pim(cfg))}
    problem = controller_problem(pd.run(out["run_id"]))
    if problem:
        out.update(problem=problem, executable=False)
    return out


def graph_run(cfg: cfgmod.Config, plan_dir: Path, workspace: Path | None, timeout: int = 1800) -> dict:
    """The normal execution entry: prompt the run's controller session and wait for its turn."""
    from . import graph_execute as X

    pd = G.PlanDir(plan_dir)
    run = pd.run()
    problem = controller_problem(run)
    if problem:
        raise MomoError(problem["code"], problem["message"], hint=problem["hint"])
    pim = _pim(cfg)
    ws = workspace or cfg.project_root
    sessions = X.Sessions(run, agent=(cfg.values.get("acpx") or {}).get("agent", "claude"), cwd=ws)
    return _planner_view(
        pim, run, lambda pl: X.launch_controller(pl, sessions, ws, timeout=timeout, wait=True)
    )


def graph_render(cfg: cfgmod.Config, plan_dir: Path, out: Path | None) -> dict:
    """A self-contained HTML view of a graph plan's current revision (nodes, edges, runs)."""
    import html
    import tempfile

    pd = G.PlanDir(plan_dir)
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
    rows = "\n".join(
        f"<tr><td>{html.escape(n['alias'])}</td><td>{html.escape(n['kind'])}</td>"
        f"<td>{html.escape(str(n['props'].get('title', '')))}</td>"
        f"<td>{html.escape(str(n['props'].get('acceptance', '')))}</td></tr>"
        for n in nodes
    )
    edges = "\n".join(
        f"<li>{html.escape(str(e.get('type')))}: {html.escape(str(e.get('from')))} &rarr; {html.escape(str(e.get('to')))}</li>"
        for e in shown.get("edges") or []
    )
    runs = "\n".join(f"<li>{html.escape(r['run_id'])} ({html.escape(r['status'])})</li>" for r in pd.runs())
    doc = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{html.escape(pd.name)}</title></head><body>"
        f"<h1>{html.escape(pd.name)}</h1><p>revision <code>{v.digest}</code> (graph engine)</p>"
        "<table border='1'><tr><th>alias</th><th>kind</th><th>title</th><th>acceptance</th></tr>"
        f"{rows}</table><h2>Edges</h2><ul>{edges}</ul><h2>Runs</h2><ul>{runs}</ul></body></html>\n"
    )
    dest = out or pd.path / "plan.html"
    dest.write_text(doc, encoding="utf-8")
    return {"result": "ok", "engine": "graph", "html": str(dest), "digest": v.digest, "nodes": len(nodes)}


def convert(cfg: cfgmod.Config, bundle: Path, name: str | None = None) -> dict:
    """Convert a YAML bundle's plan to a graph plan under ``.momotron/plans/<name>/`` with a loss
    report (``conversion.json``: unsupported features as gaps, data-only fields as notes). The
    original bundle is never changed."""
    from . import pim_convert as C
    from . import schema as SC
    from .yamlio import load_yaml

    src = Path(bundle) / "plan.yaml"
    if not src.is_file():
        raise MomoError("not-a-bundle", f"no plan.yaml in {bundle}")
    before = G.sha256_file(src)
    doc = SC.validate_plan(load_yaml(src), str(src))
    text, gaps, notes = C.plan_to_edn(doc, namespace="work")
    target = name or doc["id"]
    root = G.plans_root(cfg.project_root)
    if (root / target).exists():
        raise MomoError("plan-exists", f"{root / target} already exists")
    pd = G.create_plan(cfg.project_root, target)
    pd.plan_file.write_text(text, encoding="utf-8")
    report = {
        "schema": "momotron-conversion/1",
        "source": str(src.resolve()),
        "source_sha256": before,
        "plan_file": str(pd.plan_file),
        "unsupported": gaps,
        "notes": notes,
    }
    try:
        report["validated"] = {"digest": pd.validate().digest}
    except MomoError as e:
        report["validated"] = {"error": e.code, "message": e.message}
    (pd.path / "conversion.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    if G.sha256_file(src) != before:  # pragma: no cover - conversion only reads the source
        raise MomoError("conversion-changed-source", f"{src} changed during conversion")
    return {"result": "ok" if "digest" in report["validated"] else "failed", **report}
