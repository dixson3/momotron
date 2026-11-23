"""Structural acceptance check over the displayed views of a bundle (read-only).

For every figure the renderer displays, using the same graph and view functions as render.py:
- each canonical node and edge appears in exactly one view; synthetic IDs are never canonical;
- every declared outcome of every gate/gateway is the name of a displayed flow leaving it
  (directly or through its routing helper);
- a routing helper exists only with >= 2 displayed exits, and a gate with one displayed path
  gets none;
- every BPMN source is non-executable and parses; the overview is flowchart TB.
Usage: uv run python structural_check.py <bundle> [<bundle> ...]   (from the repository root)
"""

import json
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, "skills/momotron/scripts")
from momotron_lib import diagram_sources, diagram_views  # noqa: E402
from momotron_lib import graph as gmod  # noqa: E402
from momotron_lib import render as rmod  # noqa: E402
from momotron_lib.bundle import Bundle  # noqa: E402

BP = "{http://www.omg.org/spec/BPMN/20100524/MODEL}"


def check(path: str) -> dict:
    b = Bundle(path)
    state = b.ledger().read()
    graphs = gmod.build_graph(b) if b.closure() else {"product": gmod.build_product_graph(b)}
    figures = [("product", graphs["product"])]
    figures += [(spec[0], spec[1]) for spec in rmod._planning_figures(b, state)]
    if graphs.get("review") is not None:
        figures.append(("review", graphs["review"]))
    problems, report = [], {"bundle": path, "figures": {}}
    ov = diagram_sources.overview(b.plan()).source
    if not ov.startswith("flowchart TB"):
        problems.append("overview is not flowchart TB")
    for key, g in figures:
        vs = diagram_views.views(g, b, key)
        nodes = sorted(n for v in vs for n in v.projection.nodes.values())
        edges = [e for v in vs for e in v.projection.edges.values()]
        if nodes != sorted(g.nodes):
            problems.append(f"{key}: canonical nodes not partitioned across views")
        if len(edges) != len(g.edges) or not all(any(e is x for x in edges) for e in g.edges):
            problems.append(f"{key}: canonical edges not partitioned across views")
        fig = {"views": [], "gates": []}
        for v in vs:
            p = v.projection
            if set(p.synthetic) & (set(p.nodes) | set(p.edges)):
                problems.append(f"{v.slug}: synthetic ID reused as canonical")
            root = ET.fromstring(p.source)
            proc = root.find(f"{BP}process")
            if proc is None or proc.get("isExecutable") != "false":
                problems.append(f"{v.slug}: BPMN process not isExecutable=false")
            flows = list(root.iter(f"{BP}sequenceFlow"))
            out_by = {}
            for f in flows:
                out_by.setdefault(f.get("sourceRef"), []).append(f.get("name") or "")
            routers = {m["for"]: sid for sid, m in p.synthetic.items() if m.get("role") == "router"}
            for sid in routers.values():
                if len(out_by.get(sid, [])) < 2:
                    problems.append(f"{v.slug}: router {sid} has < 2 displayed exits")
            canon = {nid: mid for mid, nid in p.nodes.items()}
            for nid, mid in canon.items():
                n = g.nodes[nid]
                if n.kind not in ("gate", "gateway"):
                    continue
                exits = out_by.get(mid, []) + out_by.get(routers.get(nid), [])
                shown = [o for o in n.outcomes if any(x == o or x.startswith(o + " ") for x in exits)]
                missing = [o for o in n.outcomes if o not in shown]
                plain = [
                    x for x in exits if x and not any(x == o or x.startswith(o + " ") for o in n.outcomes)
                ]
                fig["gates"].append(
                    {
                        "view": v.slug,
                        "node": nid,
                        "kind": n.kind,
                        "declared": n.outcomes,
                        "exit_labels": exits,
                        "router": nid in routers,
                    }
                )
                # A gate whose single plain edge continues after any decision shows that wording
                # instead of per-outcome labels; that is accepted only when labelled so.
                if missing and not any(x == "after any decision" for x in plain):
                    problems.append(f"{v.slug}: {nid} declared outcomes not displayed: {missing}")
                if n.kind == "gate" and len(exits) < 2 and nid in routers:
                    problems.append(f"{v.slug}: single-path gate {nid} has a routing diamond")
            fig["views"].append(
                {
                    "slug": v.slug,
                    "title": v.title,
                    "parent": v.parent,
                    "depth": v.depth,
                    "instance": v.instance,
                    "entry": v.entry,
                    "exit": v.exit,
                    "flows": len(flows),
                    "synthetic_roles": sorted({m["role"] for m in p.synthetic.values()}),
                }
            )
        report["figures"][key] = fig
    report["problems"] = problems
    return report


if __name__ == "__main__":
    out = [check(p) for p in sys.argv[1:]]
    print(json.dumps(out, indent=1, default=str))
    sys.exit(1 if any(r["problems"] for r in out) else 0)
