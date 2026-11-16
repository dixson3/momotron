"""Native diagram projections of Momotron graphs (MIT, James Dixson, 2026).

These are non-executable documentation models. The ledger and Graph remain the
execution authority; BPMN import is not an execution feature.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from . import graph as G

NS = {
    "bpmn": "http://www.omg.org/spec/BPMN/20100524/MODEL",
    "bpmndi": "http://www.omg.org/spec/BPMN/20100524/DI",
    "dc": "http://www.omg.org/spec/DD/20100524/DC",
    "di": "http://www.omg.org/spec/DD/20100524/DI",
}
for prefix, uri in NS.items():
    ET.register_namespace(prefix, uri)


@dataclass
class Projection:
    kind: str
    source: str
    nodes: dict[str, str]  # renderer model ID -> canonical Momotron node ID
    edges: dict[str, G.Edge]  # renderer model ID -> actual continuation edge of the Graph
    # Renderer model ID -> display-only metadata ({"role": ..., ...}). Synthetic elements
    # (collapsed subprocess shapes, routing helpers, terminal paths, notes) never carry a
    # canonical node identity and never become ledger, detail or comment targets.
    synthetic: dict[str, dict] = field(default_factory=dict)


def _add(parent, prefix, tag, **attrs):
    return ET.SubElement(parent, f"{{{NS[prefix]}}}{tag}", {k: str(v) for k, v in attrs.items()})


def _short(text: str) -> str:
    return text if len(text) <= 70 else text[:67] + "…"


def bpmn(g: G.Graph) -> Projection:
    """Produce actual BPMN 2.0 XML with deterministic DI coordinates.

    Human decisions are user tasks followed by display-only routing gateways when
    they branch. Only canonical graph nodes/edges receive interaction identities.
    """
    root = ET.Element(
        f"{{{NS['bpmn']}}}definitions",
        {"id": "Definitions", "targetNamespace": "https://momotron.local/diagrams"},
    )
    process = _add(root, "bpmn", "process", id="Process", isExecutable="false")
    diagram = _add(root, "bpmndi", "BPMNDiagram", id="Diagram")
    plane = _add(diagram, "bpmndi", "BPMNPlane", id="Plane", bpmnElement="Process")
    layers = g.layers()
    rows: dict[int, int] = {}
    names = {nid: f"N{i}" for i, nid in enumerate(g.topo())}
    elements, boxes, routers = {}, {}, {}

    def shape(ident, kind, title, x, y, width, height):
        elements[ident] = _add(process, "bpmn", kind, id=ident, name=title)
        boxes[ident] = (x, y, width, height)
        attrs = {"isMarkerVisible": "true"} if kind == "exclusiveGateway" else {}
        item = _add(plane, "bpmndi", "BPMNShape", id=ident + "_di", bpmnElement=ident, **attrs)
        _add(item, "dc", "Bounds", x=x, y=y, width=width, height=height)
        if kind.endswith("Event") or kind == "exclusiveGateway":
            label = _add(item, "bpmndi", "BPMNLabel")
            _add(label, "dc", "Bounds", x=x + width / 2 - 65, y=y + height + 5, width=130, height=40)

    for nid in g.topo():
        n, layer = g.nodes[nid], layers[nid]
        row = rows.get(layer, 0)
        rows[layer] = row + 1
        x, y = 35 + layer * 300, 35 + row * 160
        kind = {
            "start": "startEvent",
            "end": "endEvent",
            "gate": "userTask",
            "gateway": "exclusiveGateway",
        }.get(n.kind, "task")
        if n.kind == "task" and (n.executor or {}).get("kind") in ("script", "builtin"):
            kind = "serviceTask"
        w, h = (36, 36) if n.kind in ("start", "end") else (50, 50) if n.kind == "gateway" else (145, 76)
        shape(names[nid], kind, _short(n.title), x, y + (76 - h) / 2, w, h)
        if n.kind == "gate" and g.is_branching(nid):
            routers[nid] = names[nid] + "_route"
            shape(routers[nid], "exclusiveGateway", "", x + 185, y + 13, 50, 50)

    def flow(ident, src, dst, title, lane=None):
        _add(elements[src], "bpmn", "outgoing").text = ident
        _add(elements[dst], "bpmn", "incoming").text = ident
        _add(process, "bpmn", "sequenceFlow", id=ident, sourceRef=src, targetRef=dst, name=title or "")
        x, y, w, h = boxes[src]
        tx, ty, _, th = boxes[dst]
        sx, sy, ey = x + w, y + h / 2, ty + th / 2
        mx = sx + (tx - sx) / 2
        edge = _add(plane, "bpmndi", "BPMNEdge", id=ident + "_di", bpmnElement=ident)
        points = [(sx, sy), (mx, sy), (mx, ey), (tx, ey)]
        if lane is not None:
            # Bypass edges travel below the nodes, never through intervening tasks.
            points = [(sx, sy), (sx + 20, sy), (sx + 20, lane), (tx - 20, lane), (tx - 20, ey), (tx, ey)]
        for px, py in points:
            _add(edge, "di", "waypoint", x=px, y=py)
        if title:
            label = _add(edge, "bpmndi", "BPMNLabel")
            label_y = lane if lane is not None else ey
            label_x = mx if lane is not None or sy == ey else (mx + tx) / 2
            _add(label, "dc", "Bounds", x=label_x - 50, y=label_y - 30, width=100, height=25)

    for nid, router in routers.items():
        flow(names[nid] + "_decision", names[nid], router, "")
    edges = {}
    bypass_y = max((y + h for _, y, _, h in boxes.values()), default=0) + 70
    for i, ed in enumerate(g.edges):
        ident = f"F{i}"
        lane = None
        if layers[ed.dst] > layers[ed.src] + 1:
            lane, bypass_y = bypass_y, bypass_y + 30
        flow(ident, routers.get(ed.src, names[ed.src]), names[ed.dst], ed.outcome, lane)
        edges[ident] = ed
    return Projection("bpmn", ET.tostring(root, encoding="unicode"), {v: k for k, v in names.items()}, edges)


def overview(plan: dict) -> Projection:
    """Mermaid dependency overview; controlled IDs never come from titles."""
    names = {step["id"]: f"N{i}" for i, step in enumerate(plan["steps"])}
    lines = ["flowchart TB"]
    for step in plan["steps"]:
        text = _short(step["title"])
        # Mermaid entity syntax prevents labels becoming directives, HTML or edges.
        label = "".join(c if c.isalnum() or c in " -.,!?()" else f"#{ord(c)};" for c in text)
        shape = f'[["{label}"]]' if step["type"] == "process" else f'["{label}"]'
        lines.append(f"  {names[step['id']]}{shape}")
    for step in plan["steps"]:
        for dependency in step.get("depends_on", []):
            lines.append(f"  {names[dependency]} --> {names[step['id']]}")
    if not names:
        lines.append('  Empty["No product steps yet"]')
    return Projection("mermaid", "\n".join(lines), {v: k for k, v in names.items()}, {})
