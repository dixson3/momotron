"""Execution graph: process expansion, validation and selected-path semantics (REQ-MOMO-005).

Three graph kinds are built from a bundle:

* **planning** — a frozen planning workflow process (``planning/workflow/``) expanded under
  ``planning/`` (initial round) or ``revision/`` (revision rounds);
* **review** — the frozen review process expanded under the prefix ``review/``;
* **product** — the plan's steps, with each ``process`` step expanded in place under
  ``<step>/`` (subprocesses recursively under ``<step>/<node>/``).

Both are DAGs. Edges carry an optional ``outcome``; an edge leaving a branching node
(gateway, or a gate with outcome edges) is active only when its outcome was selected.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from .errors import MomoError
from .schema import check_params

BRANCHING = ("gateway", "gate")
PARAM_REF = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")


@dataclass
class Node:
    id: str
    kind: str  # start | end | task | gateway | gate
    title: str
    order: int
    phase: str
    description: str = ""
    description_asset: str | None = None
    executor: dict | None = None
    outcomes: list[str] = field(default_factory=list)
    default: str | None = None
    rework: int = 1
    checks: list[dict] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    inputs: list[str] = field(default_factory=list)
    process: str | None = None  # frozen process id supplying assets, None for plan steps
    params: dict = field(default_factory=dict)
    source: dict = field(default_factory=dict)
    root: str = "processes"  # bundle directory holding the frozen process (and its _roles/)
    candidate: str | None = None  # "stage": the node stages a candidate definition

    @property
    def builtin(self) -> str | None:
        ex = self.executor or {}
        return ex.get("op") if ex.get("kind") == "builtin" else None

    def to_json(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [], {}, "")}


@dataclass
class Edge:
    src: str
    dst: str
    outcome: str | None = None

    def to_json(self) -> dict:
        d = {"from": self.src, "to": self.dst}
        if self.outcome:
            d["outcome"] = self.outcome
        return d


class Graph:
    def __init__(self, phase: str):
        self.phase = phase
        self.nodes: dict[str, Node] = {}
        self.edges: list[Edge] = []

    def add(self, node: Node) -> None:
        if node.id in self.nodes:
            raise MomoError("graph-invalid", f"duplicate node id {node.id!r}")
        self.nodes[node.id] = node

    def preds(self, nid: str) -> list[Edge]:
        return [e for e in self.edges if e.dst == nid]

    def succs(self, nid: str) -> list[Edge]:
        return [e for e in self.edges if e.src == nid]

    def ordered(self) -> list[Node]:
        return sorted(self.nodes.values(), key=lambda n: (n.order, n.id))

    def is_branching(self, nid: str) -> bool:
        n = self.nodes[nid]
        return n.kind == "gateway" or (n.kind == "gate" and any(e.outcome for e in self.succs(nid)))

    def topo(self) -> list[str]:
        indeg = {n: 0 for n in self.nodes}
        for e in self.edges:
            indeg[e.dst] += 1
        ready = sorted((n for n, d in indeg.items() if d == 0), key=lambda x: (self.nodes[x].order, x))
        out = []
        while ready:
            n = ready.pop(0)
            out.append(n)
            for e in self.succs(n):
                indeg[e.dst] -= 1
                if indeg[e.dst] == 0:
                    ready.append(e.dst)
                    ready.sort(key=lambda x: (self.nodes[x].order, x))
        if len(out) != len(self.nodes):
            cyc = sorted(n for n, d in indeg.items() if d > 0)
            raise MomoError(
                "graph-cycle",
                f"{self.phase} graph has a cycle through {cyc}; use bounded rework instead of back-edges",
            )
        return out

    def layers(self) -> dict[str, int]:
        """Longest-path layering used by the renderer."""
        layer: dict[str, int] = {}
        for n in self.topo():
            layer[n] = max([layer[e.src] + 1 for e in self.preds(n)], default=0)
        return layer

    def to_json(self) -> dict:
        return {
            "phase": self.phase,
            "nodes": [n.to_json() for n in self.ordered()],
            "edges": [e.to_json() for e in self.edges],
        }


# ----------------------------------------------------------------- validation


def _reach(adj: dict[str, list[str]], starts) -> set[str]:
    seen, stack = set(), list(starts)
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        stack.extend(adj.get(n, []))
    return seen


def validate_process_topology(doc: dict, where: str) -> None:
    """Per-process structural rules before expansion."""
    ids = [n["id"] for n in doc["nodes"]]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise MomoError("graph-invalid", f"{where}: duplicate node ids {sorted(dup)}")
    kinds = {n["id"]: n["type"] for n in doc["nodes"]}
    starts = [i for i, k in kinds.items() if k == "start"]
    ends = [i for i, k in kinds.items() if k == "end"]
    if len(starts) != 1 or len(ends) != 1:
        raise MomoError("graph-invalid", f"{where}: a process needs exactly one start and one end node")
    fwd: dict[str, list[str]] = defaultdict(list)
    back: dict[str, list[str]] = defaultdict(list)
    for e in doc["edges"]:
        for end_ in ("from", "to"):
            if e[end_] not in kinds:
                raise MomoError(
                    "graph-invalid",
                    f"{where}: edge {e['from']}->{e['to']} references unknown node {e[end_]!r}",
                )
        if kinds[e["to"]] == "start":
            raise MomoError("graph-invalid", f"{where}: edge into start node")
        if kinds[e["from"]] == "end":
            raise MomoError("graph-invalid", f"{where}: edge out of end node")
        fwd[e["from"]].append(e["to"])
        back[e["to"]].append(e["from"])
    unreachable = set(ids) - _reach(fwd, starts)
    if unreachable:
        raise MomoError("graph-invalid", f"{where}: nodes unreachable from start: {sorted(unreachable)}")
    dead = set(ids) - _reach(back, ends)
    if dead:
        raise MomoError("graph-invalid", f"{where}: nodes that cannot reach end: {sorted(dead)}")


def validate_graph(g: Graph) -> None:
    for e in g.edges:
        for x in (e.src, e.dst):
            if x not in g.nodes:
                raise MomoError("graph-invalid", f"{g.phase}: edge references unknown node {x!r}")
    g.topo()  # cycle check
    for nid, n in g.nodes.items():
        out = g.succs(nid)
        if n.kind == "gateway":
            for e in out:
                if e.outcome is None:
                    raise MomoError(
                        "graph-invalid", f"{g.phase}: gateway {nid!r} edge to {e.dst!r} has no outcome"
                    )
            if not out:
                raise MomoError("graph-invalid", f"{g.phase}: gateway {nid!r} has no outgoing edges")
        elif n.kind == "gate":
            labelled = [e for e in out if e.outcome]
            if labelled and len(labelled) != len(out):
                raise MomoError("graph-invalid", f"{g.phase}: gate {nid!r} mixes outcome and plain edges")
        else:
            for e in out:
                if e.outcome:
                    raise MomoError(
                        "graph-invalid", f"{g.phase}: non-branching node {nid!r} edge declares an outcome"
                    )
        for e in out:
            if e.outcome and e.outcome not in n.outcomes:
                raise MomoError(
                    "graph-invalid", f"{g.phase}: {nid!r} edge outcome {e.outcome!r} is not declared"
                )
        if g.phase == "review" and n.executor and n.executor.get("kind") == "script":
            if n.executor.get("cwd", "bundle") != "bundle":
                raise MomoError(
                    "graph-invalid", f"review node {nid!r}: review-phase scripts must use cwd: bundle"
                )
        if g.phase != "planning" and (n.builtin or n.candidate):
            raise MomoError(
                "graph-invalid",
                f"{g.phase}: node {nid!r} uses a planning-only lifecycle operation "
                "(builtin executor or candidate staging)",
            )
    if g.phase == "planning":
        _check_planning_contract(g)
    _check_mixed_joins(g)


def _ancestor_set(g: Graph, nid: str) -> set[str]:
    seen: set[str] = set()
    stack = [e.src for e in g.preds(nid)]
    while stack:
        x = stack.pop()
        if x not in seen:
            seen.add(x)
            stack.extend(e.src for e in g.preds(x))
    return seen


def _check_planning_contract(g: Graph) -> None:
    """Typed lifecycle composition (REQ-MOMO-014.d): every publish follows a staging node and
    every candidate review follows a publish, on every path."""
    checks = {
        "publish-candidate": lambda m: m.candidate == "stage",
        "review-candidate": lambda m: m.builtin == "publish-candidate",
    }
    for nid, n in g.nodes.items():
        if n.builtin is None or n.builtin not in checks:
            continue
        need = checks[n.builtin]
        if not any(need(g.nodes[a]) for a in _ancestor_set(g, nid)):
            want = (
                "a candidate-staging node" if n.builtin == "publish-candidate" else "a publish-candidate node"
            )
            raise MomoError("graph-invalid", f"planning: {n.builtin} node {nid!r} must follow {want}")


def staging_source(g: Graph, nid: str) -> str | None:
    """The nearest candidate-staging ancestor of a publish node."""
    order = {n: i for i, n in enumerate(g.topo())}
    cands = [a for a in _ancestor_set(g, nid) if g.nodes[a].candidate == "stage"]
    return max(cands, key=lambda a: order[a]) if cands else None


def _check_mixed_joins(g: Graph) -> None:
    fwd: dict[str, list[str]] = defaultdict(list)
    for e in g.edges:
        fwd[e.src].append(e.dst)
    for gid in g.nodes:
        if not g.is_branching(gid):
            continue
        by_outcome: dict[str | None, set[str]] = defaultdict(set)
        for e in g.succs(gid):
            by_outcome[e.outcome].add(e.dst)
        regions = {o: _reach(fwd, starts) for o, starts in by_outcome.items()}
        union = set().union(*regions.values())
        for nid in union:
            member = {o for o, r in regions.items() if nid in r}
            if len(member) == len(regions):
                continue  # common successor of every armed outcome
            for e in g.preds(nid):
                if e.src == gid:
                    continue
                if e.src not in union:
                    raise MomoError(
                        "ambiguous-join",
                        f"{g.phase}: {nid!r} is conditional on gateway {gid!r} but also depends on "
                        f"{e.src!r}, which lies outside its branches",
                    )


# ------------------------------------------------------------------ building


def _bind_params(raw: dict, parent: dict, where: str) -> dict:
    out = {}
    for k, v in raw.items():
        m = PARAM_REF.match(v) if isinstance(v, str) else None
        if m:
            if m.group(1) not in parent:
                raise MomoError(
                    "param-invalid", f"{where}: parameter {k!r} references unknown ${{{m.group(1)}}}"
                )
            v = parent[m.group(1)]
        out[k] = v
    return out


class _Builder:
    def __init__(self, bundle, root: str = "processes"):
        self.bundle = bundle
        self.root = root
        self.order = 0
        self.docs: dict[str, dict] = {}

    def doc(self, pid: str) -> dict:
        if pid not in self.docs:
            d = self.bundle.process(pid, self.root)
            validate_process_topology(d, f"process {pid!r}")
            self.docs[pid] = d
        return self.docs[pid]

    def next_order(self) -> int:
        self.order += 1
        return self.order

    def expand(
        self, g: Graph, pid: str, prefix: str, params: dict, phase: str, stack: tuple[str, ...]
    ) -> tuple[str, str]:
        """Expand process ``pid`` into ``g``; returns (entry node id, exit node id)."""
        if pid in stack:
            raise MomoError("recursive-subprocess", f"recursive subprocess: {' -> '.join(stack + (pid,))}")
        doc = self.doc(pid)
        bound = check_params(doc.get("parameters") or {}, params, f"process {pid!r} at {prefix or '/'}")
        entry_exit: dict[str, tuple[str, str]] = {}
        for n in doc["nodes"]:
            qid = f"{prefix}{n['id']}"
            if n["type"] == "subprocess":
                sub_params = _bind_params(n.get("params") or {}, bound, f"{pid}.{n['id']}")
                entry_exit[n["id"]] = self.expand(
                    g, n["process"], qid + "/", sub_params, phase, stack + (pid,)
                )
                continue
            node = Node(
                id=qid,
                kind=n["type"],
                title=n.get("title", n["id"]),
                order=self.next_order(),
                phase=phase,
                description=n.get("description", ""),
                executor=n.get("executor"),
                outcomes=list(n.get("outcomes") or (["approve", "reject"] if n["type"] == "gate" else [])),
                default=n.get("default"),
                rework=(n.get("rework") or {}).get("max_cycles", 1),
                checks=n.get("checks", []),
                outputs=n.get("outputs", []),
                inputs=n.get("inputs", []),
                process=pid,
                params=bound,
                source={"process": pid, "node": n["id"]},
                root=self.root,
                candidate=n.get("candidate"),
            )
            g.add(node)
            entry_exit[n["id"]] = (qid, qid)
        for e in doc["edges"]:
            g.edges.append(Edge(entry_exit[e["from"]][1], entry_exit[e["to"]][0], e.get("outcome")))
        start = next(n["id"] for n in doc["nodes"] if n["type"] == "start")
        end = next(n["id"] for n in doc["nodes"] if n["type"] == "end")
        return entry_exit[start][0], entry_exit[end][1]


def build_review_graph(bundle) -> Graph:
    closure = bundle.closure()
    if not closure:
        raise MomoError("not-frozen", "bundle is not frozen; run `momotron freeze`")
    b = _Builder(bundle)
    g = Graph("review")
    b.expand(g, closure["review_process"], "review/", {}, "review", ())
    validate_graph(g)
    return g


def build_planning_graph(bundle, pid: str, prefix: str, params: dict | None = None) -> Graph:
    """A planning-workflow process from planning/workflow/ (REQ-MOMO-014)."""
    from .bundle import WORKFLOW_ROOT

    if bundle.workflow_closure() is None:
        raise MomoError("no-planning", "no frozen planning workflow; run `momotron plan start`")
    b = _Builder(bundle, WORKFLOW_ROOT)
    g = Graph("planning")
    declared = b.doc(pid).get("parameters") or {}
    b.expand(g, pid, prefix, {k: v for k, v in (params or {}).items() if k in declared}, "planning", ())
    validate_graph(g)
    return g


def build_product_graph(bundle) -> Graph:
    plan = bundle.plan()
    b = _Builder(bundle)
    g = Graph("product")
    ends: dict[str, tuple[str, str]] = {}
    for s in plan["steps"]:
        if s["type"] == "process":
            ends[s["id"]] = b.expand(g, s["process"], s["id"] + "/", s.get("params") or {}, "product", ())
            continue
        node = Node(
            id=s["id"],
            kind=s["type"],
            title=s["title"],
            order=b.next_order(),
            phase="product",
            description=s.get("description", ""),
            description_asset=s.get("description_asset"),
            executor=s.get("executor"),
            outcomes=list(s.get("outcomes") or (["approve", "reject"] if s["type"] == "gate" else [])),
            default=s.get("default"),
            rework=(s.get("rework") or {}).get("max_cycles", 1),
            checks=s.get("checks", []),
            outputs=s.get("outputs", []),
            inputs=s.get("inputs", []),
            source={"step": s["id"]},
        )
        g.add(node)
        ends[s["id"]] = (s["id"], s["id"])
    for s in plan["steps"]:
        for d in s.get("depends_on", []):
            g.edges.append(Edge(ends[d][1], ends[s["id"]][0]))
    validate_graph(g)
    return g


def build_graph(bundle) -> dict[str, Graph]:
    return {"review": build_review_graph(bundle), "product": build_product_graph(bundle)}


# ------------------------------------------------------ selected-path semantics

TERMINAL = ("succeeded", "failed", "cancelled", "skipped")


def edge_status(g: Graph, e: Edge, nodes_state: dict[str, dict]) -> str:
    """'active' | 'inactive' | 'pending' | 'broken' for one edge given node states."""
    st = nodes_state.get(e.src, {}).get("state", "pending")
    if st == "skipped":
        return "inactive"
    if st in ("failed", "cancelled", "blocked"):
        return "broken"
    if st != "succeeded":
        return "pending"
    if g.is_branching(e.src) and e.outcome is not None:
        return "active" if nodes_state[e.src].get("selection") == e.outcome else "inactive"
    return "active"


def classify(g: Graph, nid: str, nodes_state: dict[str, dict]) -> str:
    """Derived readiness of a pending node: 'ready' | 'skip' | 'waiting' | 'blocked'."""
    statuses = [edge_status(g, e, nodes_state) for e in g.preds(nid)]
    if not statuses:
        return "ready"
    if "broken" in statuses:
        return "blocked"
    if "pending" in statuses:
        return "waiting"
    if all(s == "inactive" for s in statuses):
        return "skip"
    return "ready"


def asdict(g: Graph) -> dict[str, Any]:
    return g.to_json()
