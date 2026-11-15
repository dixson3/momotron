"""The runner: the only ledger mutator for execution (REQ-MOMO-007).

Phases share one machine. A **review run** executes the frozen review process against the
current candidate digest before approval; the **product run** executes the plan's expanded
graph after a current approval. Workers submit typed results; controllers propose typed
decisions; the runner verifies both before applying them.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import graph as gmod
from . import ledger as L
from .bundle import ROLES_DIR, Bundle, is_builtin_role
from .errors import MomoError

PACKET_SCHEMA = "momotron-packet/1"
RESULT_SCHEMA = {
    "type": "object",
    "required": ["status"],
    "additionalProperties": False,
    "properties": {
        "status": {"enum": ["succeeded", "failed"]},
        "summary": {"type": "string"},
        "outputs": {"type": "object"},
        "artifacts": {"type": "array", "items": {"type": "string"}},
    },
}
DECISIONS = ("accept", "retry", "block", "fail")
NON_HUMAN_ACTORS = {"", "agent", "controller", "worker", "momotron", "runner"}
CHECK_TIMEOUT = 300
SCRIPT_TIMEOUT = 1800
BASE_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT")


# --------------------------------------------------------------------- phases


class Context:
    """A loaded bundle with its graphs and the run that is currently eligible."""

    def __init__(self, bundle: Bundle, state: dict, max_review_cycles: int = 5):
        self.bundle = bundle
        self.state = state
        self.digest = bundle.definition_digest()
        self.max_review_cycles = max_review_cycles
        locked = state.get("locked_digest")
        if locked and locked != self.digest:
            raise MomoError(
                "definition-changed",
                "the definition changed after product execution started; "
                "started executions are immutable — create a successor with `momotron successor`",
                locked=locked,
                current=self.digest,
            )
        self.graphs = _Graphs(self)
        self._workflow_digest: str | None = None

    @property
    def approval(self) -> dict:
        return self.bundle.approval_state(self.state)

    @property
    def planning(self) -> dict | None:
        return self.state.get("planning")

    @property
    def workflow_digest(self) -> str | None:
        if self._workflow_digest is None:
            self._workflow_digest = self.bundle.workflow_digest()
        return self._workflow_digest

    def run_is_current(self, run: dict) -> bool:
        """A run binds the identity it executes: planning runs the frozen workflow digest,
        review and product runs the candidate definition digest."""
        if run["kind"] == "planning":
            return run["digest"] == self.workflow_digest
        return run["digest"] == self.digest

    def active_planning(self) -> dict | None:
        pl = self.planning
        if not pl or pl["status"] != "active" or not pl["rounds"]:
            return None
        run = self.state["runs"].get(pl["rounds"][-1]["run"])
        return run if run and run["status"] == "active" else None

    def approval_gate(self) -> str:
        """Qualified id of the review process's designated product-approval gate."""
        from .bundle import designated_approval_gate

        return "review/" + designated_approval_gate(self.bundle.process(self.bundle.review_pid()))

    def active_review(self) -> dict | None:
        for run in self.state["runs"].values():
            if run["kind"] == "review" and run["status"] in ("active",) and run["digest"] == self.digest:
                return run
        return None

    def product_run(self) -> dict | None:
        run = self.state["runs"].get("product")
        if run and self.approval["state"] == "current" and run["digest"] == self.digest:
            return run
        return None

    def current_run(self) -> dict | None:
        """Precedence: product (after approval) → active review → active planning round."""
        return self.product_run() or self.active_review() or self.active_planning()

    def graph_for(self, run: dict) -> gmod.Graph:
        if run["kind"] == "planning":
            if self.workflow_digest != run["digest"]:
                raise MomoError(
                    "workflow-changed",
                    "the frozen planning workflow (planning/workflow/) changed after planning "
                    "started; an in-flight planning run never adopts a new workflow",
                    expected=run["digest"],
                    current=self.workflow_digest,
                )
            return self.graphs[f"planning:{run['id']}"]
        return self.graphs["review" if run["kind"] == "review" else "product"]


class _Graphs(dict):
    """Graphs built on first use, so a bootstrap bundle with no product closure can still plan."""

    def __init__(self, ctx: Context):
        super().__init__()
        self.ctx = ctx

    def __missing__(self, key: str) -> gmod.Graph:
        b = self.ctx.bundle
        if key == "review":
            g = gmod.build_review_graph(b)
        elif key == "product":
            g = gmod.build_product_graph(b)
        elif key.startswith("planning:"):
            run = self.ctx.state["runs"][key.split(":", 1)[1]]
            g = gmod.build_planning_graph(
                b, run["process"], run["prefix"], (self.ctx.planning or {}).get("params")
            )
        else:
            raise KeyError(key)
        self[key] = g
        return g

    def get(self, key, default=None):  # type: ignore[override]
        try:
            return self[key]
        except (KeyError, MomoError):
            return default


def _supersede_stale_reviews(state: dict, digest: str) -> list[str]:
    out = []
    for run in state["runs"].values():
        if run["kind"] == "review" and run["status"] == "active" and run["digest"] != digest:
            run["status"] = "superseded"
            out.append(run["id"])
    return out


def load(bundle: Bundle, state: dict | None = None, max_review_cycles: int = 5) -> Context:
    return Context(bundle, state if state is not None else bundle.ledger().read(), max_review_cycles)


# ------------------------------------------------------------------- settling


def settle(ctx: Context, run: dict) -> list[str]:
    """Apply derived transitions in topological order: skip unselected paths, auto-complete
    start/end nodes. Mutates ``run`` (call inside a transaction or on a copy)."""
    g = ctx.graph_for(run)
    changed = []
    for nid in g.topo():
        node = run["nodes"][nid]
        if node["state"] != "pending":
            continue
        verdict = gmod.classify(g, nid, run["nodes"])
        if verdict == "skip":
            node["state"] = "skipped"
            changed.append(nid)
        elif verdict == "ready" and g.nodes[nid].kind in ("start", "end"):
            node["state"] = "succeeded"
            changed.append(nid)
    _derive_run_status(ctx, run)
    return changed


def ready_nodes(ctx: Context, run: dict) -> list[gmod.Node]:
    g = ctx.graph_for(run)
    out = []
    for n in g.ordered():
        if run["nodes"][n.id]["state"] == "pending" and gmod.classify(g, n.id, run["nodes"]) == "ready":
            out.append(n)
    return out


def _derive_run_status(ctx: Context, run: dict) -> None:
    if run["status"] not in ("active",):
        return
    g = ctx.graph_for(run)
    states = {n: run["nodes"][n]["state"] for n in g.nodes}
    if all(s in ("succeeded", "skipped") for s in states.values()):
        if run["kind"] == "review":
            # Only the designated approval gate decides the review outcome (REQ-MOMO-014.g):
            # approve + end reached → approved; any other human selection → rejected;
            # never reached (e.g. a revise verdict) → revision-required.
            end_ok = any(g.nodes[n].kind == "end" and s == "succeeded" for n, s in states.items())
            try:
                gid = ctx.approval_gate()
            except MomoError:
                gid = None
            gst = run["nodes"].get(gid, {}) if gid else {}
            if end_ok and gst.get("selection") == "approve" and gst.get("gate"):
                run["status"] = "approved"
            elif gst.get("gate") and gst.get("selection") != "approve":
                run["status"] = "rejected"
            else:
                run["status"] = "revision-required"
        else:
            run["status"] = "completed"
        run["finished_at"] = L.now()


# --------------------------------------------------------------- run summary


def classify_run(ctx: Context, run: dict | None) -> dict:
    """The run's externally visible result state (REQ-MOMO-007.a)."""
    pl = ctx.planning
    if run is None:
        appr = ctx.approval["state"]
        if appr == "current" and ctx.state["runs"].get("product") is None:
            return {"result": "blocked-human", "reason": "approved but no product run; re-approve"}
        msg = (
            "approval is stale: the definition changed; start a fresh review"
            if appr == "stale"
            else "no approved definition; start a review with `momotron review start`"
        )
        out = {"result": "blocked-human", "reason": msg, "phase": "unapproved"}
        reviews = [
            r for r in ctx.state["runs"].values() if r["kind"] == "review" and r["digest"] == ctx.digest
        ]
        if reviews and reviews[-1]["status"] in ("revision-required", "rejected"):
            out.update(
                review_outcome=reviews[-1]["status"],
                run=reviews[-1]["id"],
                reason="the review requested revision: edit the definition, freeze if needed, "
                "then start a new review"
                if reviews[-1]["status"] == "revision-required"
                else "the candidate was rejected at the approval gate; revising requires a human decision",
            )
        if pl and pl["status"] != "active" and appr != "current":
            from .planning import WAIT_REASONS

            out.update(planning_status=pl["status"], reason=WAIT_REASONS.get(pl["status"], msg))
        return out
    g = ctx.graph_for(run)
    view = json.loads(json.dumps(run))
    settle(ctx, view)
    phase = run["kind"]
    if view["status"] == "completed":
        return {"result": "completed", "run": run["id"], "phase": phase}
    if view["status"] in ("approved", "revision-required", "rejected"):
        return {"result": "completed", "run": run["id"], "review_outcome": view["status"], "phase": phase}
    states = {n: view["nodes"][n]["state"] for n in g.nodes}
    running = [n for n, s in states.items() if s in ("running", "awaiting-decision")]
    ready = [n.id for n in ready_nodes(ctx, view)]
    authorized = bool(pl and pl.get("review_authorization"))
    handoff = [n for n in ready if g.nodes[n].builtin == "review-candidate" and not authorized]
    claimable = [n for n in ready if g.nodes[n].kind in ("task", "gateway") and n not in handoff]
    gates = [n for n in ready if g.nodes[n].kind == "gate"]
    blocked = [n for n, s in states.items() if s == "blocked"]
    failed = [n for n, s in states.items() if s in ("failed", "cancelled")]
    base = {
        "run": run["id"],
        "phase": phase,
        "ready": claimable,
        "gates": gates,
        "running": running,
        "blocked": blocked,
        "failed": failed,
    }
    if phase == "planning":
        open_q = [
            {"id": qid, "node": q["node"], "text": q["text"]}
            for qid, q in (pl or {}).get("questions", {}).items()
            if q["status"] == "open" and q["run"] == run["id"]
        ]
        base.update(round=run.get("round"), questions=open_q, review_handoff=handoff)
        if handoff:
            base["reason"] = (
                "the candidate is published and awaits review: a human starts it with "
                "`momotron review start <plan> --actor <name>` or records standing authorization "
                "with `momotron plan authorize`"
            )
        elif open_q:
            base["reason"] = "planning questions await a human answer (`momotron plan answer`)"
    if claimable:
        return {"result": "work-ready", **base}
    if running:
        return {"result": "in-progress", **base}
    if gates or blocked or handoff:
        return {"result": "blocked-human", **base}
    if failed:
        return {"result": "failed", **base}
    return {"result": "blocked-human", **base}


def summary(bundle: Bundle, state: dict) -> dict:
    try:
        ctx = load(bundle, state)
    except MomoError as e:
        return {"error": e.to_json()}
    runs = {
        rid: {
            "kind": r["kind"],
            "status": r["status"],
            "digest": r["digest"][:12],
            "nodes": {
                s: sum(1 for n in r["nodes"].values() if n["state"] == s)
                for s in L.NODE_STATES
                if any(n["state"] == s for n in r["nodes"].values())
            },
        }
        for rid, r in state["runs"].items()
    }
    return {"runs": runs, **classify_run(ctx, ctx.current_run())}


# ------------------------------------------------------------------- packets


def _ancestors(g: gmod.Graph, nid: str) -> list[str]:
    seen: list[str] = []
    stack = [e.src for e in g.preds(nid)]
    while stack:
        x = stack.pop()
        if x in seen:
            continue
        seen.append(x)
        stack.extend(e.src for e in g.preds(x))
    order = {n: i for i, n in enumerate(g.topo())}
    return sorted(seen, key=lambda n: order[n])


def _latest_result(ctx: Context, run: dict, nid: str) -> dict | None:
    for aid in reversed(run["nodes"][nid]["attempts"]):
        att = ctx.state["attempts"][aid]
        if att.get("result") and att["state"] == "decided":
            return {
                "attempt": aid,
                "result": ctx.bundle.ledger().get_blob(att["result"]),
                "artifact_dir": str(L.attempt_dir(ctx.bundle.path, aid) / "artifacts"),
            }
    return None


def role_path(bundle: Bundle, node: gmod.Node) -> Path | None:
    ex = node.executor or {}
    if ex.get("kind") != "agent":
        return None
    role = ex["role"]
    if is_builtin_role(role):
        return bundle.path / node.root / ROLES_DIR / f"{role}.md"
    base = bundle.process_dir(node.process, node.root) if node.process else bundle.path
    p = (base / role).resolve()
    bundle.check_inside(p)
    return p


def working_dir(ctx: Context, node: gmod.Node) -> Path:
    ex = node.executor or {}
    cwd = ex.get("cwd", "bundle")
    if cwd == "bundle":
        return ctx.bundle.path
    if cwd == "process" and node.process:
        return ctx.bundle.process_dir(node.process, node.root)
    bindings = ctx.state.get("bindings") or {}
    if cwd not in bindings:
        raise MomoError(
            "binding-missing", f"node {node.id!r} runs in binding {cwd!r}; supply it with --bind {cwd}=<path>"
        )
    p = Path(bindings[cwd])
    if not p.is_dir():  # recorded on another machine, or moved: never guess a location
        raise MomoError(
            "binding-stale",
            f"binding {cwd!r} was recorded as {p}, which is not a directory here; "
            f"rebind it with --bind {cwd}=<path>",
        )
    return p


def allowed_operations(run: dict, node: gmod.Node) -> list[str]:
    ex = node.executor or {}
    if ex.get("allowed_operations"):
        return ex["allowed_operations"]
    if run["kind"] == "review":
        return ["read-bundle", "write-reviews"]
    if run["kind"] == "planning":
        ops = ["read-bundle", "write-references", "write-reviews", "write-artifacts"]
        return ops + (["write-candidate"] if node.candidate == "stage" else [])
    return ["read-bundle", "write-artifacts", "edit-working-dir"]


def write_scope(packet: dict) -> dict:
    """The exact write permissions of one packet (REQ-MOMO-007.c1).

    ``allowed`` lists the only destinations the worker may write; ``protected`` lists paths that
    stay read-only even when they lie inside an allowed directory (e.g. a working directory that
    contains the bundle). Packet instructions and every adapter's outer prompt render this one
    structure, so they cannot contradict each other.
    """
    b = packet["bundle"]
    ops = packet.get("allowed_operations") or []
    allowed = []
    if packet.get("result_path"):
        allowed.append({"path": packet["result_path"], "what": "result JSON (this attempt)"})
    if packet.get("artifact_dir"):
        allowed.append({"path": packet["artifact_dir"] + "/", "what": "files you produce (this attempt)"})
    if packet.get("candidate_dir"):
        allowed.append(
            {
                "path": packet["candidate_dir"] + "/",
                "what": "staged candidate: edit its plan.yaml and plan-assets/",
            }
        )
    if "write-references" in ops:
        allowed.append({"path": f"{b}/references/", "what": "bundle references"})
    if "write-reviews" in ops:
        allowed.append({"path": f"{b}/reviews/", "what": "bundle reviews"})
    if "edit-working-dir" in ops and packet.get("working_dir") and packet["working_dir"] != b:
        allowed.append({"path": packet["working_dir"] + "/", "what": "working directory (task changes)"})
    protected = [
        f"{b}/plan.yaml",
        f"{b}/plan-assets/",
        f"{b}/processes/",
        f"{b}/planning/",
        f"{b}/execution/state.json",
        f"{b}/execution/blobs/",
        f"{b}/execution/attempts/ (every other attempt, and this attempt's packet.json)",
    ]
    return {"allowed": allowed, "protected": protected}


def permission_text(packet: dict) -> str:
    scope = packet.get("write_scope") or write_scope(packet)
    lines = ["You may write only these destinations:"]
    lines += [f"- {a['path']} — {a['what']}" for a in scope["allowed"]]
    lines.append(
        "These are the only paths under execution/ you may write. Everything below stays read-only, "
        "even where it lies inside an allowed directory:"
    )
    lines += [f"- {p}" for p in scope["protected"]]
    lines.append("Never resolve a human gate or invent operator evidence.")
    return "\n".join(lines)


def _instructions(run: dict, node: gmod.Node) -> str:
    base = (
        "Do only this node. Write the result JSON to result_path; put files in artifact_dir. "
        "Write permissions are exactly those in write_scope (allowed destinations; protected paths "
        "stay read-only), and never resolve a human gate."
    )
    if run["kind"] == "planning":
        base += (
            " To ask the operator something, set outputs.questions to a list of strings: the node then "
            "waits for human answers and re-runs with them in planning.questions."
        )
        if node.candidate == "stage":
            base += (
                " Draft by editing the staged copy in candidate_dir (plan.yaml, plan-assets/); the runner "
                "validates it on submit and publishes it only through the publish-candidate operation."
            )
    return base


def build_packet(ctx: Context, run: dict, node: gmod.Node, aid: str | None) -> dict:
    g = ctx.graph_for(run)
    plan = ctx.bundle.plan()
    rp = role_path(ctx.bundle, node)
    desc = node.description
    if node.description_asset:
        desc = (ctx.bundle.path / node.description_asset).read_text(encoding="utf-8")
    deps = {}
    for a in _ancestors(g, node.id):
        n = g.nodes[a]
        if n.kind in ("start", "end"):
            continue
        st = run["nodes"][a]
        entry: dict[str, Any] = {"state": st["state"]}
        if st.get("selection"):
            entry["selection"] = st["selection"]
        latest = _latest_result(ctx, run, a)
        if latest:
            entry.update(
                outputs=latest["result"]["outputs"],
                summary=latest["result"]["summary"],
                artifacts=latest["result"]["artifacts"],
                artifact_dir=latest["artifact_dir"],
            )
        deps[a] = entry
    adir = L.attempt_dir(ctx.bundle.path, aid) if aid else None
    packet = {
        "schema": PACKET_SCHEMA,
        "plan_id": plan["id"],
        "objective": plan["objective"],
        "definition_digest": ctx.digest,
        "run": run["id"],
        "run_kind": run["kind"],
        "phase": run["kind"],
        "attempt": aid,
        "node": {
            "id": node.id,
            "kind": node.kind,
            "title": node.title,
            "description": desc,
            "params": node.params,
            "inputs": node.inputs,
            "outputs": node.outputs,
            "outcomes": node.outcomes,
            "process": node.process,
            "source": node.source,
        },
        "role": {
            "path": str(rp.relative_to(ctx.bundle.path)) if rp else None,
            "text": rp.read_text(encoding="utf-8") if rp and rp.is_file() else None,
        },
        "bundle": str(ctx.bundle.path),
        "process_dir": str(ctx.bundle.process_dir(node.process, node.root)) if node.process else None,
        "dependency_outputs": deps,
        "working_dir": str(working_dir(ctx, node)) if node.kind == "task" else str(ctx.bundle.path),
        "checks": node.checks,
        "allowed_operations": allowed_operations(run, node),
        "session": (node.executor or {}).get("session"),
        "independent": bool((node.executor or {}).get("independent")),
        "result_path": str(adir / "result.json") if adir else None,
        "artifact_dir": str(adir / "artifacts") if adir else None,
        "result_schema": RESULT_SCHEMA,
        "instructions": _instructions(run, node),
    }
    if ctx.planning:
        from . import planning as P

        packet["planning"] = P.packet_section(ctx, run)
    if run["kind"] == "planning" and node.candidate == "stage":
        packet["candidate_dir"] = str(adir / "candidate") if adir else None
    packet["bindings"] = dict(sorted((ctx.state.get("bindings") or {}).items()))
    packet["write_scope"] = write_scope(packet)
    packet["permissions"] = permission_text(packet)
    return packet


# -------------------------------------------------------------- placeholders


def expand_argv(argv: list[str], ctx: Context, node: gmod.Node, packet: dict) -> list[str]:
    subs = {
        "{python}": sys.executable,
        "{bundle}": str(ctx.bundle.path),
        "{process}": (
            str(ctx.bundle.process_dir(node.process, node.root)) if node.process else str(ctx.bundle.path)
        ),
        "{packet}": str(Path(packet["result_path"]).with_name("packet.json"))
        if packet.get("result_path")
        else "",
        "{result}": packet.get("result_path") or "",
        "{artifacts}": packet.get("artifact_dir") or "",
        "{cwd}": packet.get("working_dir") or "",
    }
    out = []
    for arg in argv:
        for k, v in subs.items():
            arg = arg.replace(k, v)
        while "{param:" in arg:
            start = arg.index("{param:")
            end = arg.index("}", start)
            name = arg[start + 7 : end]
            if name not in node.params:
                raise MomoError("param-invalid", f"{node.id}: argv references unknown parameter {name!r}")
            arg = arg[:start] + str(node.params[name]) + arg[end + 1 :]
        while "{binding:" in arg:
            start = arg.index("{binding:")
            end = arg.index("}", start)
            name = arg[start + 9 : end]
            bindings = ctx.state.get("bindings") or {}
            if name not in bindings:
                raise MomoError("binding-missing", f"{node.id}: argv needs binding {name!r}")
            arg = arg[:start] + bindings[name] + arg[end + 1 :]
        out.append(arg)
    return out


def script_env(allow: list[str], packet: dict) -> dict[str, str]:
    env = {k: os.environ[k] for k in (*BASE_ENV, *allow) if k in os.environ}
    env.update(
        MOMOTRON_PACKET=str(Path(packet["result_path"]).with_name("packet.json")),
        MOMOTRON_RESULT=packet["result_path"],
        MOMOTRON_ARTIFACTS=packet["artifact_dir"],
        MOMOTRON_BUNDLE=packet["bundle"],
    )
    return env


def run_checks(ctx: Context, node: gmod.Node, packet: dict) -> list[dict]:
    out = []
    for i, chk in enumerate(node.checks):
        argv = expand_argv(chk["argv"], ctx, node, packet)
        cwd = packet["working_dir"]
        if chk.get("cwd") == "bundle":
            cwd = str(ctx.bundle.path)
        try:
            p = subprocess.run(
                argv,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=chk.get("timeout", CHECK_TIMEOUT),
                env=script_env([], packet),
            )
            out.append(
                {
                    "name": chk.get("name", f"check-{i + 1}"),
                    "argv": argv,
                    "exit": p.returncode,
                    "passed": p.returncode == 0,
                    "output": (p.stdout + p.stderr)[-2000:],
                }
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            out.append(
                {
                    "name": chk.get("name", f"check-{i + 1}"),
                    "argv": argv,
                    "exit": None,
                    "passed": False,
                    "output": str(e),
                }
            )
    return out


# ------------------------------------------------------------------ mutations


def is_human(actor: str | None) -> bool:
    name = (actor or "").strip()
    return bool(name) and name.lower() not in NON_HUMAN_ACTORS


def _guard_definition_sensitive(state: dict, aid: str, op: str) -> None:
    """Review/product transitions can lead to approval or product effects, so they wait for any
    pending or unreconciled candidate publication. Planning results do not touch the definition."""
    att = state["attempts"].get(aid)
    run = state["runs"].get(att["run"]) if att else None
    if run is None or run["kind"] != "planning":
        L.require_no_publication(state, op)


def _ctx_in_txn(bundle: Bundle, state: dict, cfg_cycles: int) -> Context:
    ctx = Context(bundle, state, cfg_cycles)
    _supersede_stale_reviews(state, ctx.digest)
    return ctx


def post_mutation(ctx: Context, state: dict, run: dict | None = None) -> dict | None:
    """Derived transitions after every runner mutation, inside the same transaction: settle the
    touched run, record a designated-gate approval, then reconcile the planning lifecycle."""
    approval = None
    if run is not None:
        settle(ctx, run)
        approval = _maybe_approve(ctx, state, run)
    if state.get("planning"):
        from . import planning as P

        P.reconcile_in_txn(ctx, state)
    return approval


def open_review(
    ctx: Context, state: dict, actor: str, max_review_cycles: int, extend: bool, via: str | None = None
) -> dict:
    """Create a review run for the current candidate digest (inside a transaction). When a
    planning round is waiting at a review-candidate node, the review is bound to it."""
    bundle = ctx.bundle
    L.require_no_publication(state, "starting a review")
    if ctx.approval["state"] == "current":
        raise MomoError("already-approved", "the current definition is already approved")
    active = ctx.active_review()
    if active is not None:
        raise MomoError("review-active", f"review run {active['id']} is already active")
    n = sum(1 for r in state["runs"].values() if r["kind"] == "review")
    if n >= max_review_cycles and not extend:
        raise MomoError(
            "review-cycles-exhausted",
            f"{n} review runs reached max_review_cycles={max_review_cycles}; a human may pass --extend",
        )
    rid = f"review-{n + 1}"
    g = ctx.graphs["review"]
    run = L.new_run(
        state, rid, "review", ctx.digest, list(g.nodes), bundle.process_digest(bundle.review_pid())
    )
    run["started_by"] = actor
    run["extended"] = bool(extend and n >= max_review_cycles)
    if via:
        run["started_via"] = via
    bound = None
    pl = state.get("planning")
    if pl and pl.get("candidate") and pl["candidate"]["digest"] == ctx.digest:
        run["candidate_revision"] = pl["candidate"]["revision"]
    prun = ctx.active_planning()
    if prun is not None:
        prun = state["runs"][prun["id"]]
        settle(ctx, prun)
        node = next((x for x in ready_nodes(ctx, prun) if x.builtin == "review-candidate"), None)
        if node is not None:
            att = L.claim(state, prun["id"], node.id, f"review:{actor}", "builtin")
            att["receipt"] = {
                "adapter": "builtin",
                "op": "review-candidate",
                "review_run": rid,
                "recorded_at": L.now(),
            }
            run["planning_attempt"] = att["id"]
            bound = att["id"]
    settle(ctx, run)
    return {"run": rid, "bound_attempt": bound}


def start_review(
    bundle: Bundle, actor: str, max_review_cycles: int = 5, extend: bool = False, via: str | None = None
) -> dict:
    if not is_human(actor):
        raise MomoError("human-required", "a review run is started by a named human operator (--actor)")
    # Checked before validation so a mid-publication definition reports the exclusion, not a
    # spurious validation error; re-checked inside the transaction.
    L.require_no_publication(bundle.ledger().read(), "starting a review")
    bundle.require_valid()

    def mut(state):
        L.require_no_publication(state, "starting a review")
        ctx = _ctx_in_txn(bundle, state, max_review_cycles)
        return open_review(ctx, state, actor, max_review_cycles, extend, via)

    _, out = bundle.ledger().transact(
        mut, event=f"review run started by {actor}" + (f" ({via})" if via else "")
    )
    bundle.log(
        f"review run `{out['run']}` started by {actor} for digest {bundle.definition_digest()[:12]}"
        + (f", bound to planning attempt {out['bound_attempt']}" if out["bound_attempt"] else "")
    )
    return out


def _eligible_run(ctx: Context, state: dict) -> dict:
    run = ctx.current_run()
    if run is None:
        if ctx.approval["state"] != "current":
            raise MomoError(
                "not-approved",
                "product work requires a current approval; "
                "only planning and review runs may execute before approval",
            )
        raise MomoError("no-run", "no eligible run")
    return state["runs"][run["id"]]


def claim(
    bundle: Bundle,
    node_id: str | None = None,
    claimant: str = "session",
    adapter: str = "current",
    expected_revision: int | None = None,
    max_review_cycles: int = 5,
) -> dict:
    def mut(state):
        L.require_no_publication(state, "claiming work")
        ctx = _ctx_in_txn(bundle, state, max_review_cycles)
        run = _eligible_run(ctx, state)
        settle(ctx, run)
        g = ctx.graph_for(run)
        ready = [n for n in ready_nodes(ctx, run) if n.kind in ("task", "gateway") and not n.builtin]
        if node_id is not None:
            if node_id not in g.nodes:
                if run["kind"] != "product" and node_id in ctx.graphs.get("product", gmod.Graph("x")).nodes:
                    raise MomoError(
                        "not-approved",
                        f"{node_id} is product work; it cannot run before approval "
                        "(preapproval eligibility, REQ-MOMO-007.f)",
                    )
                raise MomoError("unknown-node", f"no node {node_id!r} in run {run['id']}")
            if g.nodes[node_id].kind == "gate":
                raise MomoError("human-gate", f"{node_id} is a human gate; resolve it with `momotron gate`")
            if g.nodes[node_id].builtin:
                raise MomoError(
                    "runner-owned",
                    f"{node_id} is a runner-owned lifecycle operation "
                    f"({g.nodes[node_id].builtin}); `momotron run` performs it",
                )
            target = next((n for n in ready if n.id == node_id), None)
            if target is None:
                raise MomoError(
                    "not-ready", f"{node_id} is not ready (state {run['nodes'][node_id]['state']})"
                )
        else:
            if not ready:
                raise MomoError("nothing-ready", "no claimable node is ready", **classify_run(ctx, run))
            target = ready[0]
        if run["kind"] == "product" and not state.get("locked_digest"):
            state["locked_digest"] = ctx.digest  # REQ-MOMO-007.g
        att = L.claim(state, run["id"], target.id, claimant, adapter)
        adir = L.attempt_dir(bundle.path, att["id"])
        (adir / "artifacts").mkdir(parents=True, exist_ok=True)
        if run["kind"] == "planning" and target.candidate == "stage":
            from . import planning as P

            P.prepare_stage(ctx, state, att)
        packet = build_packet(ctx, run, target, att["id"])
        L.atomic_write(adir / "packet.json", (json.dumps(packet, indent=1) + "\n").encode())
        att["packet"] = bundle.ledger().put_blob("packets", packet)
        return {
            "attempt": att["id"],
            "node": target.id,
            "kind": target.kind,
            "run": run["id"],
            "phase": run["kind"],
            "packet_path": str(adir / "packet.json"),
            "packet": packet,
        }

    state, out = bundle.ledger().transact(mut, expected_revision, event="claim")
    out["revision"] = state["revision"]
    return out


def submit(bundle: Bundle, aid: str, result: Any, expected_revision: int | None = None, cfg=None) -> dict:
    res = L.validate_result(result)

    def mut(state):
        _guard_definition_sensitive(state, aid, "submitting a result")
        ctx = Context(bundle, state)
        att = L.attempt(state, aid)
        run = state["runs"][att["run"]]
        if run["status"] != "active" or (run["kind"] != "product" and not ctx.run_is_current(run)):
            raise MomoError(
                "stale-run", f"run {run['id']} is {run['status']} or no longer current; result rejected"
            )
        node = ctx.graph_for(run).nodes[att["node"]]
        if node.builtin:
            raise MomoError(
                "runner-owned", f"{node.id} is a runner-owned lifecycle operation; it takes no result"
            )
        L.record_result(state, aid, bundle.ledger().put_blob("results", res))
        packet = bundle.ledger().get_blob(att["packet"])
        att["checks"] = run_checks(ctx, node, packet) if node.checks else []
        from . import progress as PG

        PG.record_verified_checks(state, aid, att["checks"])  # runner-verified, never worker-claimed
        if run["kind"] == "planning":
            from . import planning as P

            P.register_questions(state, att, res)
            if node.candidate == "stage" and res["status"] == "succeeded":
                att["checks"].append(P.validate_stage(ctx, att, cfg))
        return {
            "attempt": aid,
            "status": res["status"],
            "checks": att["checks"],
            "questions": att.get("questions", []),
        }

    state, out = bundle.ledger().transact(mut, expected_revision, event=f"result submitted for {aid}")
    out["revision"] = state["revision"]
    return out


def parse_decision(doc: Any) -> dict:
    if not isinstance(doc, dict):
        raise MomoError("decision-invalid", "decision must be a JSON object")
    extra = set(doc) - {"decision", "reason", "evidence"}
    if extra:
        raise MomoError("decision-invalid", f"unknown decision keys {sorted(extra)}")
    d = doc.get("decision")
    if not isinstance(d, str) or not (d in DECISIONS or (d.startswith("choose:") and len(d) > 7)):
        raise MomoError("decision-invalid", f"decision must be one of {list(DECISIONS)} or choose:<outcome>")
    reason = doc.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise MomoError("decision-invalid", "decision requires a non-empty reason")
    ev = doc.get("evidence", [])
    ev = [ev] if isinstance(ev, str) else ev
    if not isinstance(ev, list) or not all(isinstance(x, str) for x in ev):
        raise MomoError("decision-invalid", "evidence must be a string or list of strings")
    return {"decision": d, "reason": reason, "evidence": ev}


def _open_questions(state: dict, aid: str) -> list[str]:
    pl = state.get("planning") or {}
    return [
        q for q, v in (pl.get("questions") or {}).items() if v["attempt"] == aid and v["status"] == "open"
    ]


def decide(
    bundle: Bundle,
    aid: str,
    decision: Any,
    controller: str = "controller",
    expected_revision: int | None = None,
) -> dict:
    dec = parse_decision(decision)

    def mut(state):
        prior = state["decisions"].get(aid)
        if prior is None:
            _guard_definition_sensitive(state, aid, "deciding an attempt")
        ctx = _ctx_in_txn(bundle, state, 5)
        if prior is not None:
            if prior["decision"] == dec["decision"]:
                return {"attempt": aid, "applied": False, "idempotent": True, "decision": prior}
            raise MomoError("decision-conflict", f"{aid} was already decided as {prior['decision']!r}")
        att = L.attempt(state, aid)
        if att["state"] != "submitted":
            raise MomoError("stale-attempt", f"{aid} is {att['state']}; only submitted attempts are decided")
        run = state["runs"][att["run"]]
        if run["status"] != "active" or not ctx.run_is_current(run):
            raise MomoError("stale-run", f"run {run['id']} is {run['status']} or bound to another digest")
        g = ctx.graph_for(run)
        node = g.nodes[att["node"]]
        nstate = run["nodes"][node.id]
        result = bundle.ledger().get_blob(att["result"])
        d = dec["decision"]
        applied = dict(dec, controller=controller, at=L.now(), revision=state["revision"] + 1)

        if d.startswith("choose:"):
            if node.kind != "gateway":
                raise MomoError(
                    "decision-invalid", f"choose: applies only to gateways; {node.id} is a {node.kind}"
                )
            outcome = d[7:]
            if outcome not in node.outcomes:
                if node.default:
                    applied["fallback_from"] = outcome
                    outcome = node.default
                else:
                    nstate["state"] = "failed"
                    applied["effect"] = f"undeclared outcome {d[7:]!r} and no default: node failed"
                    outcome = None
            if outcome:
                nstate["selection"] = outcome
                nstate["state"] = "succeeded"
                applied["effect"] = f"selected {outcome}"
        elif node.kind == "gateway":
            if d in ("block", "fail"):
                nstate["state"] = "blocked" if d == "block" else "failed"
                applied["effect"] = nstate["state"]
            else:
                raise MomoError(
                    "decision-invalid", f"gateway {node.id} needs choose:<outcome>, block or fail"
                )
        elif d == "accept":
            failed_checks = [c["name"] for c in att.get("checks", []) if not c["passed"]]
            if result["status"] != "succeeded":
                raise MomoError("accept-rejected", "cannot accept: the worker reported failure")
            if failed_checks:
                raise MomoError(
                    "accept-rejected", f"cannot accept: acceptance checks failed: {failed_checks}"
                )
            if _open_questions(state, aid):
                raise MomoError(
                    "accept-rejected",
                    f"cannot accept: questions await a human answer: {_open_questions(state, aid)}",
                )
            nstate["state"] = "succeeded"
            applied["effect"] = "succeeded"
        elif d == "retry":
            if nstate["cycles"] < node.rework:
                nstate["cycles"] += 1
                nstate["state"] = "pending"
                applied["effect"] = f"retry {nstate['cycles']}/{node.rework}"
            else:
                nstate["state"] = "blocked"
                att["exhausted"] = True
                applied["effect"] = "rework budget exhausted: blocked for human recovery"
        elif d == "block":
            nstate["state"] = "blocked"
            applied["effect"] = "blocked"
        elif d == "fail":
            nstate["state"] = "failed"
            applied["effect"] = "failed"
        att["state"] = "decided"
        att["decision"] = applied
        state["decisions"][aid] = applied
        post_mutation(ctx, state, run)
        return {"attempt": aid, "applied": True, "decision": applied}

    state, out = bundle.ledger().transact(mut, expected_revision, event=f"decision for {aid}")
    out["revision"] = state["revision"]
    return out


def _maybe_approve(ctx: Context, state: dict, run: dict) -> dict | None:
    """When a review run is approved at its designated gate, record approval and create the
    product run (REQ-MOMO-007.f2, REQ-MOMO-014.g). Planning runs never record approval."""
    if run["kind"] != "review" or run["status"] != "approved" or run.get("approval_recorded"):
        return None
    L.require_no_publication(state, "recording product approval")
    gid = ctx.approval_gate()
    gate = run["nodes"][gid]["gate"]
    rpid = ctx.bundle.review_pid()
    approval = {
        "at": L.now(),
        "actor": gate["actor"],
        "evidence": gate["evidence"],
        "digest": ctx.digest,
        "review_process": rpid,
        "review_process_digest": ctx.bundle.process_digest(rpid),
        "review_run": run["id"],
        "authority": "designated-gate",
        "gate": gid,
    }
    pl = state.get("planning")
    if pl and pl.get("candidate") and pl["candidate"]["digest"] == ctx.digest:
        approval["candidate_revision"] = pl["candidate"]["revision"]
    state["approvals"].append(approval)
    run["approval_recorded"] = True
    product = state["runs"].get("product")
    if product is not None and any(n["attempts"] for n in product["nodes"].values()):
        raise MomoError("definition-locked", "a product run with attempts already exists")
    state["runs"].pop("product", None)
    L.new_run(state, "product", "product", ctx.digest, list(ctx.graphs["product"].nodes))
    settle(ctx, state["runs"]["product"])
    return approval


def gate(
    bundle: Bundle,
    node_id: str | None,
    outcome: str,
    actor: str,
    evidence: str,
    expected_revision: int | None = None,
) -> dict:
    """Record a human gate decision (REQ-MOMO-007.e). Never reachable from worker/controller output."""
    if not is_human(actor):
        raise MomoError("human-required", "gates are resolved only by a named human actor")
    if not evidence or not evidence.strip():
        raise MomoError("evidence-required", "a gate decision requires --evidence")

    def mut(state):
        L.require_no_publication(state, "resolving a gate")
        ctx = _ctx_in_txn(bundle, state, 5)
        run = ctx.current_run()
        if run is None:
            raise MomoError("no-run", "no eligible run has a pending gate")
        run = state["runs"][run["id"]]
        settle(ctx, run)
        g = ctx.graph_for(run)
        gates = [n for n in ready_nodes(ctx, run) if n.kind == "gate"]
        if node_id is None:
            if len(gates) != 1:
                raise MomoError("gate-ambiguous", f"ready gates: {[n.id for n in gates]}; pass --node")
            target = gates[0]
        else:
            if node_id not in g.nodes or g.nodes[node_id].kind != "gate":
                raise MomoError("not-a-gate", f"{node_id!r} is not a gate in run {run['id']}")
            target = next((n for n in gates if n.id == node_id), None)
            if target is None:
                raise MomoError("not-ready", f"gate {node_id} is not ready")
        if outcome not in target.outcomes:
            raise MomoError("outcome-invalid", f"{target.id} outcomes are {target.outcomes}")
        nstate = run["nodes"][target.id]
        nstate["state"] = "succeeded"
        nstate["selection"] = outcome
        nstate["gate"] = {"actor": actor, "outcome": outcome, "evidence": evidence, "at": L.now()}
        if run["kind"] == "product" and not state.get("locked_digest"):
            state["locked_digest"] = ctx.digest
        approval = post_mutation(ctx, state, run)
        return {
            "run": run["id"],
            "phase": run["kind"],
            "gate": target.id,
            "outcome": outcome,
            "run_status": run["status"],
            "approval": approval,
        }

    state, out = bundle.ledger().transact(
        mut, expected_revision, event=f"gate {node_id or ''} {outcome} by {actor}"
    )
    if out.get("approval"):
        bundle.log(f"approved by {actor} at digest {out['approval']['digest'][:12]} (run {out['run']})")
    out["revision"] = state["revision"]
    return out


def approve(bundle: Bundle, actor: str, evidence: str) -> dict:
    """Approve the current candidate: the human `approve` outcome at the review run's
    designated approval gate. No other gate can grant product approval."""
    ctx = load(bundle)
    run = ctx.active_review()
    if run is None:
        raise MomoError(
            "no-review", "no active review run for the current digest; run `momotron review start`"
        )
    view = json.loads(json.dumps(run))
    settle(ctx, view)
    gid = ctx.approval_gate()
    if not any(n.id == gid for n in ready_nodes(ctx, view)):
        raise MomoError(
            "not-ready",
            f"the review run has not reached its designated approval gate {gid}",
            **classify_run(ctx, run),
        )
    return gate(bundle, gid, "approve", actor, evidence)


def recover(bundle: Bundle, aid: str, action: str, actor: str, evidence: str) -> dict:
    if not is_human(actor):
        raise MomoError("human-required", "recovery is recorded by a named human actor")

    def mut(state):
        blk = L.publication_block(state)
        # Recovering the interrupted publish attempt itself is the human reconciliation
        # that lifts a publication conflict; everything else waits for it.
        if not (blk and blk["kind"] == "conflict" and blk["attempt"] == aid):
            L.require_no_publication(state, "recovering an attempt")
        if blk and blk["kind"] == "conflict" and blk["attempt"] == aid and action == "accept-with-evidence":
            raise MomoError(
                "invalid-recovery",
                "an interrupted publication is reconciled with retry or fail, not accepted",
            )
        ctx = _ctx_in_txn(bundle, state, 5)
        L.recover(state, aid, action, actor, evidence)
        run = state["runs"][state["attempts"][aid]["run"]]
        post_mutation(ctx, state, run)
        return {"attempt": aid, "action": action}

    state, out = bundle.ledger().transact(mut, event=f"recover {aid}: {action} by {actor}")
    out["revision"] = state["revision"]
    return out


def builtin_probe(att: dict) -> str:
    """Resume probe for runner-owned attempts: a review-candidate attempt is live while bound to
    a review run (planning reconciliation finishes it); anything else is unknown."""
    return "running" if (att.get("receipt") or {}).get("review_run") else "unknown"


def resume(bundle: Bundle, probe=None) -> dict:
    load(bundle)  # fail closed on a changed definition before touching anything

    def combined(att):
        if att.get("adapter") == "builtin":
            return builtin_probe(att)
        return probe(att) if probe else "unknown"

    actions = L.resume(bundle.ledger(), combined)
    return {"actions": actions}


def next_packet(bundle: Bundle) -> dict:
    ctx = load(bundle)
    run = ctx.current_run()
    if run is None:
        return classify_run(ctx, None)
    st = classify_run(ctx, run)
    if st["result"] != "work-ready":
        return st
    view = json.loads(json.dumps(run))
    settle(ctx, view)
    node = ctx.graph_for(run).nodes[st["ready"][0]]
    if node.builtin:
        return {
            **st,
            "node": node.id,
            "runner_owned": node.builtin,
            "instructions": "a runner-owned lifecycle operation is next; `momotron run` performs it",
        }
    return {
        "result": "work-ready",
        "phase": run["kind"],
        "node": node.id,
        "packet": build_packet(ctx, view, node, None),
    }


# ------------------------------------------------------------- rules controller


def gateway_route(ctx: Context, run: dict, node: gmod.Node) -> dict:
    """Internal worker for a gateway: propose the route named by direct predecessors."""
    g = ctx.graph_for(run)
    routes = []
    for e in g.preds(node.id):
        latest = _latest_result(ctx, run, e.src)
        if latest and isinstance(latest["result"]["outputs"].get("route"), str):
            routes.append(latest["result"]["outputs"]["route"])
    route = routes[-1] if routes else None
    return {
        "status": "succeeded",
        "summary": f"route proposed by predecessors: {route}",
        "outputs": {"route": route, "candidates": routes},
        "artifacts": [],
    }


def rules_controller(ctx: Context, aid: str) -> dict:
    """Deterministic controller: accept verified success, retry otherwise (runner bounds it)."""
    att = ctx.state["attempts"][aid]
    run = ctx.state["runs"][att["run"]]
    node = ctx.graph_for(run).nodes[att["node"]]
    result = ctx.bundle.ledger().get_blob(att["result"])
    if node.kind == "gateway":
        route = result["outputs"].get("route")
        if route:
            return {"decision": f"choose:{route}", "reason": "route proposed by predecessor results"}
        if node.default:
            return {"decision": f"choose:{node.default}", "reason": "no route proposed; declared default"}
        return {"decision": "fail", "reason": "no route proposed and no default outcome"}
    if _open_questions(ctx.state, aid):
        return {
            "decision": "block",
            "reason": "the worker asked questions that await a human answer",
            "evidence": _open_questions(ctx.state, aid),
        }
    failed = [c["name"] for c in att.get("checks", []) if not c["passed"]]
    if result["status"] == "succeeded" and not failed:
        return {
            "decision": "accept",
            "reason": "worker succeeded and all acceptance checks passed",
            "evidence": [f"{c['name']}: exit {c['exit']}" for c in att.get("checks", [])],
        }
    why = "worker reported failure" if result["status"] != "succeeded" else f"checks failed: {failed}"
    return {"decision": "retry", "reason": why, "evidence": [result.get("summary", "")]}
