"""Hierarchical, top-to-bottom presentation views of Momotron graphs (MIT, James Dixson, 2026).

``graph.py`` expands subprocesses inline because execution needs one flat graph. This
module leaves that graph untouched and derives, for presentation only, the process
instance tree the expansion came from:

* An instance is identified by its canonical node-ID prefix (``planning/scope/``,
  ``research/``), confirmed against node ``source``/``process``/``root`` metadata and the
  frozen process definitions. Repeated uses of one process are distinct instances.
* Every instance gets one bounded BPMN view laid out top to bottom. A parent view shows
  each child instance as a collapsed subprocess shape linked to the child's own view; the
  child view shows the canonical start/end nodes as its entry and completion.
* Every canonical node appears in exactly one view (its own instance), and every canonical
  edge in exactly one view (the lowest instance containing both endpoints).
* Declared gate/gateway outcomes without an executable successor are drawn as display-only
  terminal paths; routing helpers appear only where a gate has several displayed exits.

Nothing produced here is executable or recorded in the ledger. Synthetic elements are
listed in ``Projection.synthetic`` and are never canonical node or edge identities.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from . import graph as G
from .diagram_sources import NS, Projection, _add, _short
from .errors import MomoError

ROOT_TITLES = {"product": "Product plan", "review": "Review", "planning": "Planning"}
REVIEW_CANDIDATE = "review-candidate"  # builtin op that hands a planning candidate to review

# Geometry (BPMN DI units). Layers run top to bottom; siblings sit side by side.
COL = 260  # column pitch
BAND = 80  # tallest shape in a layer
GAP = 70  # vertical space between layers; edge labels live here, never on shapes
MARGIN = 40
SIZES = {"event": (36, 36), "gateway": (50, 50), "activity": (180, 80)}
PLANNING_NOTE = (
    "When this round ends, planning reads the candidate review outcome: approved → planning "
    "is approved; revision requested → another revision round starts only if the revision "
    "budget remains, otherwise planning is revision-exhausted; rejected, or no review → "
    "planning stops for an operator decision."
)
REVIEW_NOTE = (
    "A revision request records the request and ends this review; the review never edits the "
    "plan. When planning started the review, planning decides whether a budgeted revision "
    "round follows."
)


@dataclass
class Instance:
    """One expanded process instance (or the product plan root, prefix ``""``)."""

    prefix: str  # canonical instance ID: the node-ID prefix shared by its members
    process: str | None  # frozen process ID; None for the product plan root
    root: str  # bundle directory holding the frozen process definition
    parent: str | None = None  # parent instance prefix
    local: str | None = None  # subprocess node ID (or plan step ID) inside the parent
    title: str = ""
    members: list[str] = field(default_factory=list)  # canonical nodes directly in this instance
    children: list[str] = field(default_factory=list)  # child prefixes in display order

    def member(self, g: G.Graph, kind: str) -> str | None:
        return next((nid for nid in self.members if g.nodes[nid].kind == kind), None)


@dataclass
class View:
    """One bounded diagram: a process instance with its child instances collapsed."""

    key: str  # stable, unique across figures: figure key, or "figure:instance-path"
    slug: str  # DOM/file-safe: figure key, or "figure--v<n>" in hierarchy order
    figure: str  # figure (graph) key: product, planning, revision, review, ...
    instance: str  # canonical instance prefix
    parent: str | None  # parent view key
    depth: int
    title: str
    process: str | None
    entry: str | None  # canonical start node shown as this view's entry
    exit: str | None  # canonical end node shown as this view's completion
    children: list[str]  # child view keys in display order
    projection: Projection

    def to_json(self) -> dict:
        return {
            "key": self.key,
            "slug": self.slug,
            "figure": self.figure,
            "instance": self.instance,
            "parent": self.parent,
            "depth": self.depth,
            "title": self.title,
            "process": self.process,
            "entry": self.entry,
            "exit": self.exit,
            "children": self.children,
            "nodes": sorted(self.projection.nodes.values()),
            "edges": [e.to_json() for e in self.projection.edges.values()],
            "synthetic": self.projection.synthetic,
        }


class _Docs:
    """Read-only access to frozen definitions; absent bundle means graph metadata only."""

    def __init__(self, bundle):
        self.bundle, self.cache = bundle, {}

    def doc(self, pid: str | None, root: str) -> dict | None:
        if self.bundle is None or pid is None:
            return None
        if (pid, root) not in self.cache:
            try:
                self.cache[(pid, root)] = self.bundle.process(pid, root)
            except MomoError:
                self.cache[(pid, root)] = None
        return self.cache[(pid, root)]

    def step(self, sid: str) -> dict | None:
        if self.bundle is None:
            return None
        try:
            steps = self.bundle.plan().get("steps", [])
        except MomoError:
            return None
        return next((s for s in steps if s.get("id") == sid), None)


def _hierarchy_error(text: str) -> MomoError:
    return MomoError("diagram-hierarchy", text)


def hierarchy(g: G.Graph, bundle=None) -> tuple[str, dict[str, Instance]]:
    """(root prefix, instances by prefix) for ``g``, derived from node provenance."""
    docs = _Docs(bundle)
    inst: dict[str, Instance] = {}
    for n in g.ordered():
        src = n.source or {}
        if "process" in src and "node" in src:
            local = src["node"]
            prefix = n.id[: len(n.id) - len(local)]
            if not n.id.endswith(local) or (prefix and not prefix.endswith("/")):
                raise _hierarchy_error(f"node {n.id!r} does not end with its source node {local!r}")
            if n.process not in (None, src["process"]):
                raise _hierarchy_error(f"node {n.id!r} has inconsistent process provenance")
            process, root = src["process"], n.root
        else:
            prefix, process, root = "", None, "processes"
        item = inst.setdefault(prefix, Instance(prefix, process, root))
        if (item.process, item.root) != (process, root):
            raise _hierarchy_error(f"instance {prefix!r} mixes nodes from different processes")
        item.members.append(n.id)
    for prefix, item in inst.items():
        parents = [q for q in inst if q != prefix and prefix.startswith(q)]
        item.parent = max(parents, key=len, default=None)
    tops = [p for p, item in inst.items() if item.parent is None]
    if g.phase == "product" or len(tops) != 1:
        inst.setdefault("", Instance("", None, "processes"))
        for p in tops:
            if p:
                inst[p].parent = ""
        top = ""
    else:
        top = tops[0]
    first = {p: min((g.nodes[m].order for m in item.members), default=0) for p, item in inst.items()}
    for p in sorted(inst, key=len, reverse=True):  # propagate subtree order upward
        parent = inst[p].parent
        if parent is not None and inst[parent].members == [] and first[parent] == 0:
            first[parent] = first[p]
        elif parent is not None:
            first[parent] = min(first[parent], first[p])
    for p, item in inst.items():
        if item.parent is None:
            continue
        item.local = p[len(item.parent) : -1]
        if not item.local or "/" in item.local:
            raise _hierarchy_error(f"instance {p!r} has no subprocess node in {item.parent!r}")
        inst[item.parent].children.append(p)
    for item in inst.values():
        item.children.sort(key=lambda c: (first[c], c))
        item.title = _title(g, item, inst, docs)
    for item in inst.values():  # repeated untitled uses of one process stay distinguishable
        titles = [inst[c].title for c in item.children]
        for c in item.children:
            if titles.count(inst[c].title) > 1:
                inst[c].title = f"{inst[c].title} ({inst[c].local})"
    return top, inst


def _title(g: G.Graph, item: Instance, inst: dict[str, Instance], docs: _Docs) -> str:
    own = (docs.doc(item.process, item.root) or {}).get("title")
    if item.parent is None:
        return str(own or item.process or ROOT_TITLES.get(g.phase, g.phase.title()))
    parent, local = inst[item.parent], item.local or ""
    if parent.process is None:  # a product plan step expanded from a process
        step = docs.step(local)
        if step is not None:
            if step.get("type") != "process" or step.get("process") != item.process:
                raise _hierarchy_error(f"plan step {item.local!r} does not run process {item.process!r}")
            return str(step.get("title") or own or local)
        return str(own or local)
    pdoc = docs.doc(parent.process, parent.root)
    if pdoc is not None:
        node = next((x for x in pdoc.get("nodes", []) if x.get("id") == item.local), None)
        if node is None or node.get("type") != "subprocess" or node.get("process") != item.process:
            raise _hierarchy_error(
                f"process {parent.process!r} has no subprocess {item.local!r} running {item.process!r}"
            )
        if node.get("title"):
            return str(node["title"])
    return str(own or item.process or local)


# ------------------------------------------------------------------ views


def views(g: G.Graph, bundle=None, figure: str | None = None) -> list[View]:
    """Parent-first list of bounded views for ``g`` (empty for an empty graph)."""
    if not g.nodes:
        return []
    figure = figure or g.phase
    top, inst = hierarchy(g, bundle)
    owner = {nid: p for p, item in inst.items() for nid in item.members}
    ctx = _Context(g, bundle, inst, top, owner)
    out: list[View] = []
    keys = {p: figure if p == top else f"{figure}:{p.rstrip('/')}" for p in inst}

    def walk(p: str, depth: int) -> None:
        item = inst[p]
        slug = figure if p == top else f"{figure}--v{len(out)}"
        out.append(
            View(
                key=keys[p],
                slug=slug,
                figure=figure,
                instance=p,
                parent=keys[item.parent] if item.parent is not None else None,
                depth=depth,
                title=item.title,
                process=item.process,
                entry=item.member(g, "start"),
                exit=item.member(g, "end"),
                children=[keys[c] for c in item.children],
                projection=_view_projection(ctx, item, keys),
            )
        )
        for c in item.children:
            walk(c, depth + 1)

    walk(top, 0)
    return out


def figure_views(figures: list[tuple[str, G.Graph]], bundle=None) -> list[View]:
    """Views for several figures, ordered product first, then the given order."""
    ordered = sorted(figures, key=lambda f: f[0] != "product")
    return [v for key, g in ordered if g is not None for v in views(g, bundle, key)]


class _Context:
    """Graph-wide facts that give exits and outcomes accurate, contextual wording."""

    def __init__(self, g: G.Graph, bundle, inst: dict[str, Instance], top: str, owner: dict[str, str]):
        self.g, self.inst, self.top, self.owner = g, inst, top, owner
        self.reviewers = {nid for nid, n in g.nodes.items() if n.builtin == REVIEW_CANDIDATE}
        self.approval = None
        if g.phase == "review" and bundle is not None and inst[top].process:
            from .bundle import designated_approval_gate

            doc = _Docs(bundle).doc(inst[top].process, inst[top].root)
            try:
                gid = top + designated_approval_gate(doc) if doc else None
            except MomoError:
                gid = None
            self.approval = gid if gid in g.nodes else None
        self.after_approval = _reach(g, self.approval) if self.approval else set()

    def subtree(self, p: str) -> set[str]:
        return {nid for nid, q in self.owner.items() if q.startswith(p)}

    def lift(self, nid: str, view: str) -> str | None:
        p = self.owner[nid]
        if p == view:
            return "n:" + nid
        while p is not None and self.inst[p].parent != view:
            p = self.inst[p].parent
        return None if p is None else "c:" + p

    def terminal_wording(self, n: G.Node, outcome: str, sink: bool = False) -> str:
        if n.kind == "gateway":
            return f"{outcome.capitalize()} — no successor; this path ends"
        verb = "Rejected" if outcome == "reject" else outcome.capitalize()
        if sink:  # the run completes after any decision; the selection stays recorded
            # Kept under diagram_sources._short's 70-character limit so it is never truncated.
            return f"{verb} — run ends, decision recorded; operator action required"
        where = {
            "review": "review ends; " if n.id == self.approval else "",
            "planning": "planning round stops; ",
        }.get(self.g.phase, "")
        return f"{verb} — {where}operator action required"


def _reach(g: G.Graph, start: str) -> set[str]:
    seen, todo = set(), [start]
    while todo:
        for e in g.succs(todo.pop()):
            if e.dst not in seen:
                seen.add(e.dst)
                todo.append(e.dst)
    return seen


def _bpmn_kind(n: G.Node) -> str:
    kind = {"start": "startEvent", "end": "endEvent", "gate": "userTask", "gateway": "exclusiveGateway"}
    if n.kind == "task" and (n.executor or {}).get("kind") in ("script", "builtin"):
        return "serviceTask"
    return kind.get(n.kind, "task")


def _size(kind: str) -> tuple[int, int]:
    if kind.endswith("Event"):
        return SIZES["event"]
    return SIZES["gateway"] if kind.endswith("Gateway") else SIZES["activity"]


def _view_projection(ctx: _Context, item: Instance, keys: dict[str, str]) -> Projection:
    g, p = ctx.g, item.prefix
    is_root = item.parent is None
    parent_title = ctx.inst[item.parent].title if item.parent is not None else ""
    items: dict[str, dict] = {}
    flows: list[dict] = []

    def node_name(n: G.Node) -> str:
        if n.kind == "start":
            return f"Start {item.title}" if is_root else f"Enter {item.title}"
        if n.kind == "end":
            if is_root:
                return f"{item.title} ends"
            if ctx.subtree(p) & ctx.reviewers:
                return f"Review outcome returned to {parent_title}"
            return f"{item.title} complete — return to {parent_title}"
        return n.title

    entries = [(g.nodes[m].order, "n:" + m) for m in item.members]
    entries += [(min(g.nodes[x].order for x in ctx.subtree(c)), "c:" + c) for c in item.children]
    for _, key in sorted(entries):
        if key.startswith("n:"):
            n = g.nodes[key[2:]]
            items[key] = {"kind": _bpmn_kind(n), "name": node_name(n), "node": n.id}
        else:
            child = ctx.inst[key[2:]]
            items[key] = {
                "kind": "subProcess",
                "name": child.title,
                "meta": {"role": "subprocess", "instance": child.prefix, "view": keys[child.prefix]},
            }

    real = []
    for e in g.edges:
        a, b = ctx.lift(e.src, p), ctx.lift(e.dst, p)
        if a is not None and b is not None and a != b:
            real.append((e, a, b))

    exits: dict[str, str] = {}
    completes: dict[str, str] = {}  # sink gate -> outcome drawn into the completion event
    for nid in item.members:
        n = g.nodes[nid]
        if n.kind not in G.BRANCHING:
            continue
        succs = [e for e, _, _ in real if e.src == nid]
        labelled = {e.outcome for e in succs if e.outcome}
        plain = any(not e.outcome for e in succs)
        # A plain gate edge continues after every decision, and a gate without successors
        # ends normally, so only declared outcomes missing from labelled edges terminate.
        missing = [o for o in n.outcomes if o not in labelled] if succs and not plain else []
        # A product gate without dependents completes the run whatever is selected: approve
        # reaches the completion event, every other declared outcome is shown ending there.
        sink = is_root and g.phase == "product" and n.kind == "gate" and not succs and len(n.outcomes) > 1
        if sink:
            missing = [o for o in n.outcomes if o != "approve"]
            if "approve" in n.outcomes:
                completes[nid] = "approve"
        exits[nid] = "n:" + nid
        if n.kind == "gate" and len(succs) + len(missing) + (nid in completes) >= 2:
            router = "r:" + nid
            items[router] = {"kind": "exclusiveGateway", "name": "", "meta": {"role": "router", "for": nid}}
            flows.append({"src": "n:" + nid, "dst": router, "meta": {"role": "route", "for": nid}})
            exits[nid] = router
        for outcome in missing:
            term = f"t:{nid}:{outcome}"
            wording = ctx.terminal_wording(n, outcome, sink)
            items[term] = {
                "kind": "endEvent",
                "name": wording,
                "meta": {"role": "terminal", "for": nid, "outcome": outcome, "label": wording},
            }
            flows.append(
                {
                    "src": exits[nid],
                    "dst": term,
                    "name": outcome,
                    "meta": {"role": "terminal-path", "for": nid, "outcome": outcome},
                }
            )

    end = item.member(g, "end")
    anchor = "n:" + end if is_root and end else None
    note = None
    for e, a, b in real:
        src = g.nodes[e.src]
        name = e.outcome or ""
        if a.startswith("c:"):
            child = ctx.inst[a[2:]]
            reviewed = ctx.subtree(child.prefix) & ctx.reviewers
            name = "Review outcome returned" if reviewed else f"{child.title} complete"
        elif src.kind == "gate" and not e.outcome and len(src.outcomes) > 1:
            name = "after any decision"
        if ctx.approval and anchor is not None and b == anchor:
            if e.src == ctx.approval and e.outcome == "approve":
                name = "approve — review approved"
            elif e.src != ctx.approval and e.src not in ctx.after_approval:
                name = "Revision requested — review ends"
                note = REVIEW_NOTE
        flows.append({"src": exits.get(e.src, a), "dst": b, "name": name, "edge": e})

    if is_root and g.phase == "product":
        sinks = [k for k in items if not items[k].get("meta", {}).get("role") == "terminal"]
        sinks = [k for k in sinks if not any(f["src"] == k for f in flows)]
        if sinks:
            items["x:complete"] = {
                "kind": "endEvent",
                "name": "Implementation complete",
                "meta": {"role": "completion", "label": "Implementation complete"},
            }
            for k in sinks:
                flows.append({"src": k, "dst": "x:complete", "meta": {"role": "completion-path"}})
        for nid, outcome in completes.items():
            if "x:complete" not in items:
                items["x:complete"] = {
                    "kind": "endEvent",
                    "name": "Implementation complete",
                    "meta": {"role": "completion", "label": "Implementation complete"},
                }
            flows.append(
                {
                    "src": exits[nid],
                    "dst": "x:complete",
                    "name": outcome,
                    "meta": {"role": "completion-path", "for": nid, "outcome": outcome},
                }
            )
    if is_root and g.phase == "planning" and ctx.reviewers:
        note = PLANNING_NOTE
    return _emit(item.title, items, flows, note if anchor else None, anchor)


# ----------------------------------------------------------------- layout


def _layers(items: dict[str, dict], flows: list[dict]) -> dict[str, int]:
    preds: dict[str, list[str]] = {k: [] for k in items}
    indeg = dict.fromkeys(items, 0)
    for f in flows:
        preds[f["dst"]].append(f["src"])
        indeg[f["dst"]] += 1
    order = list(items)
    ready = [k for k in order if indeg[k] == 0]
    layer: dict[str, int] = {}
    while ready:
        k = ready.pop(0)
        layer[k] = max((layer[q] + 1 for q in preds[k]), default=0)
        for f in flows:
            if f["src"] == k:
                indeg[f["dst"]] -= 1
                if indeg[f["dst"]] == 0:
                    ready.append(f["dst"])
        ready.sort(key=order.index)
    if len(layer) != len(items):
        raise _hierarchy_error("display graph has a cycle")
    return layer


def _emit(
    title: str, items: dict[str, dict], flows: list[dict], note: str | None, anchor: str | None
) -> Projection:
    layer = _layers(items, flows)
    rows: dict[int, list[str]] = {}
    for k in items:
        rows.setdefault(layer[k], []).append(k)
    width = max(len(r) for r in rows.values())
    preds = {k: [f["src"] for f in flows if f["dst"] == k] for k in items}
    centre: dict[str, float] = {}
    order = list(items)
    for li in sorted(rows):
        row = rows[li]
        known = {k: [centre[q] for q in preds[k] if q in centre] for k in row}
        row.sort(key=lambda k: (sum(known[k]) / len(known[k]) if known[k] else 0, order.index(k)))
        left = MARGIN + (width - len(row)) * COL / 2
        for i, k in enumerate(row):
            centre[k] = left + i * COL + COL / 2
    top = {li: MARGIN + li * (BAND + GAP) for li in rows}

    root = ET.Element(
        f"{{{NS['bpmn']}}}definitions",
        {"id": "Definitions", "targetNamespace": "https://momotron.local/diagrams"},
    )
    process = _add(root, "bpmn", "process", id="Process", isExecutable="false", name=_short(title))
    diagram = _add(root, "bpmndi", "BPMNDiagram", id="Diagram")
    plane = _add(diagram, "bpmndi", "BPMNPlane", id="Plane", bpmnElement="Process")
    ids, boxes, elements = {}, {}, {}
    nodes, synthetic = {}, {}
    counters = {"N": 0, "S": 0, "R": 0, "T": 0, "E": 0}
    prefix = {"n": "N", "c": "S", "r": "R", "t": "T", "x": "E"}
    for k, spec in items.items():
        letter = prefix[k[0]]
        ident = f"{letter}{counters[letter]}"
        counters[letter] += 1
        ids[k] = ident
        w, h = _size(spec["kind"])
        x, y = centre[k] - w / 2, top[layer[k]] + (BAND - h) / 2
        boxes[k] = (x, y, w, h)
        elements[k] = _add(
            process, "bpmn", spec["kind"], id=ident, name=_short(spec["name"]) if spec["name"] else ""
        )
        attrs = {}
        if spec["kind"] == "exclusiveGateway":
            attrs["isMarkerVisible"] = "true"
        if spec["kind"] == "subProcess":
            attrs["isExpanded"] = "false"
        shape = _add(plane, "bpmndi", "BPMNShape", id=ident + "_di", bpmnElement=ident, **attrs)
        _add(shape, "dc", "Bounds", x=x, y=y, width=w, height=h)
        if (spec["kind"].endswith("Event") or spec["kind"].endswith("Gateway")) and spec["name"]:
            # External labels sit to the right so they never cover the vertical flow.
            label = _add(shape, "bpmndi", "BPMNLabel")
            _add(label, "dc", "Bounds", x=x + w + 8, y=y + h / 2 - 20, width=140, height=40)
        if "node" in spec:
            nodes[ident] = spec["node"]
        else:
            synthetic[ident] = dict(spec["meta"], label=spec["meta"].get("label", spec["name"]))

    edges = {}
    right = MARGIN + width * COL + 50
    bypass = 0
    for i, f in enumerate(flows):
        real = f.get("edge")
        ident = f"F{len(edges)}" if real is not None else f"X{i}"
        src, dst = ids[f["src"]], ids[f["dst"]]
        name = f.get("name") or ""
        _add(elements[f["src"]], "bpmn", "outgoing").text = ident
        _add(elements[f["dst"]], "bpmn", "incoming").text = ident
        _add(process, "bpmn", "sequenceFlow", id=ident, sourceRef=src, targetRef=dst, name=_short(name))
        x, y, w, h = boxes[f["src"]]
        tx, ty, tw, _ = boxes[f["dst"]]
        sx, sy, ex = x + w / 2, y + h, tx + tw / 2
        lo, hi = layer[f["src"]], layer[f["dst"]]
        gap_below = top[lo] + BAND
        if hi == lo + 1:
            mid = gap_below + GAP / 2
            points = [(sx, sy), (ex, ty)] if sx == ex else [(sx, sy), (sx, mid), (ex, mid), (ex, ty)]
            label = (ex + 6, gap_below + 6 if sx == ex else mid + 3)
        else:
            # Edges skipping layers run in a lane right of every shape, never through tasks.
            lane = right + bypass * 24
            down, up = gap_below + 15 + (bypass % 3) * 8, top[hi] - 15 - (bypass % 3) * 8
            bypass += 1
            points = [(sx, sy), (sx, down), (lane, down), (lane, up), (ex, up), (ex, ty)]
            label = (lane + 6, (down + up) / 2 - 14)
        edge = _add(plane, "bpmndi", "BPMNEdge", id=ident + "_di", bpmnElement=ident)
        for px, py in points:
            _add(edge, "di", "waypoint", x=px, y=py)
        if name:
            bounds = _add(_add(edge, "bpmndi", "BPMNLabel"), "dc", "Bounds")
            for key, value in zip(("x", "y", "width", "height"), (*label, 150, 28), strict=True):
                bounds.set(key, str(value))
        if real is not None:
            edges[ident] = real
        else:
            synthetic[ident] = dict(f["meta"], label=name)

    if note and anchor:
        x, y, w, h = boxes[anchor]
        ax, ay = x + w / 2 - 130, y + h + 30
        text = _add(process, "bpmn", "textAnnotation", id="A0")
        _add(text, "bpmn", "text").text = note
        _add(process, "bpmn", "association", id="X_note", sourceRef=ids[anchor], targetRef="A0")
        shape = _add(plane, "bpmndi", "BPMNShape", id="A0_di", bpmnElement="A0")
        _add(shape, "dc", "Bounds", x=ax, y=ay, width=260, height=110)
        edge = _add(plane, "bpmndi", "BPMNEdge", id="X_note_di", bpmnElement="X_note")
        for px, py in ((x + w / 2, y + h), (x + w / 2, ay)):
            _add(edge, "di", "waypoint", x=px, y=py)
        synthetic["A0"] = {"role": "note", "label": note}
        synthetic["X_note"] = {"role": "note-link", "label": ""}
    return Projection("bpmn", ET.tostring(root, encoding="unicode"), nodes, edges, synthetic)
