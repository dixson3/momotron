"""Build-time native diagrams with offline cache and stable interactive SVG IDs.

MIT, Copyright (c) 2026 James Dixson. Renderer setup is explicit; rendering never
fetches dependencies or executes any bundle-provided command.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

from . import graph as G
from .diagram_sources import Projection
from .errors import MomoError
from .ledger import atomic_write

SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)
SETUP_HINT = "Run `momotron diagrams setup` on this build machine, then retry render."
SAFE_TAGS = {
    "svg",
    "g",
    "defs",
    "style",
    "path",
    "rect",
    "text",
    "tspan",
    "circle",
    "polygon",
    "polyline",
    "line",
    "ellipse",
    "marker",
    "title",
    "desc",
    "clipPath",
    "mask",
    "pattern",
    "linearGradient",
    "radialGradient",
    "stop",
    "use",
    "filter",
    "feDropShadow",
    "feGaussianBlur",
    "feOffset",
    "feFlood",
    "feComposite",
    "feMerge",
    "feMergeNode",
    "feColorMatrix",
    "feBlend",
}


def _backend():
    from . import diagram_backend

    return diagram_backend


def status() -> dict:
    path = _backend()._cache() / "renderer.json"
    if not path.is_file():
        return {"ready": False, "message": SETUP_HINT}
    try:
        selection = json.loads(path.read_text())
    except (ValueError, OSError) as exc:
        return {"ready": False, "message": f"Unreadable renderer selection: {exc}. {SETUP_HINT}"}
    return {"ready": True, "selection": selection, "cache": str(path.parent)}


def setup(browser: str = "auto") -> dict:
    backend = Path(_backend().__file__).resolve()
    try:
        proc = subprocess.run(
            ["uv", "run", "--quiet", str(backend), "setup", "--browser", browser],
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MomoError("diagram-setup-failed", str(exc)) from exc
    if proc.returncode:
        raise MomoError("diagram-setup-failed", (proc.stderr or proc.stdout)[-4000:])
    return {**status(), "message": proc.stdout.strip()}


def _safe_svg(raw: str) -> ET.Element:
    if "<!DOCTYPE" in raw.upper() or "<!ENTITY" in raw.upper():
        raise MomoError("diagram-unsafe-svg", "SVG declarations are not allowed")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise MomoError("diagram-invalid-svg", str(exc)) from exc
    if root.tag != f"{{{SVG_NS}}}svg":
        raise MomoError("diagram-invalid-svg", "renderer did not return an SVG root")
    for node in root.iter():
        if not node.tag.startswith(f"{{{SVG_NS}}}") or node.tag.rsplit("}", 1)[-1] not in SAFE_TAGS:
            raise MomoError("diagram-unsafe-svg", "unsupported element in renderer SVG")
        for attr, value in node.attrib.items():
            local = attr.rsplit("}", 1)[-1].lower()
            if local.startswith("on") or local in ("src", "srcset"):
                raise MomoError("diagram-unsafe-svg", "active SVG attributes are not allowed")
            if local == "href" and not value.startswith("#"):
                raise MomoError("diagram-unsafe-svg", "external SVG references are not allowed")
            if re.search(r"url\(\s*['\"]?(?!#)[^\s'\"]", value, re.I):
                raise MomoError("diagram-unsafe-svg", "external SVG resources are not allowed")
        if node.tag == f"{{{SVG_NS}}}style":
            css = node.text or ""
            if "@import" in css.lower() or re.search(r"url\(\s*['\"]?(?!#)[^\s'\"]", css, re.I):
                raise MomoError("diagram-unsafe-svg", "external SVG styles are not allowed")
    return root


def render_many(projections: list[Projection]) -> list[str]:
    """Cache raw SVG by source and renderer selection; status annotations stay fresh."""
    if not projections:
        return []
    backend = _backend()
    manifest = backend._cache() / "renderer.json"
    if not manifest.is_file():
        raise MomoError("diagram-setup-required", SETUP_HINT)
    identity = manifest.read_bytes() + Path(backend.__file__).read_bytes()
    cache = backend._cache() / "svg"
    output: list[str | None] = [None] * len(projections)
    pending, paths, indices = [], [], []
    for i, projection in enumerate(projections):
        digest = hashlib.sha256(identity + projection.kind.encode() + projection.source.encode()).hexdigest()
        path = cache / (digest + ".svg")
        if path.is_file():
            raw = path.read_text()
            _safe_svg(raw)
            output[i] = raw
        else:
            pending.append({"kind": projection.kind, "source": projection.source})
            paths.append(path)
            indices.append(i)
    if pending:
        try:
            proc = subprocess.run(
                [
                    "uv",
                    "run",
                    "--offline",
                    "--quiet",
                    str(Path(backend.__file__).resolve()),
                    "render",
                    "--batch",
                    "-",
                    "-o",
                    "-",
                ],
                input=json.dumps(pending),
                capture_output=True,
                text=True,
                timeout=max(60, len(pending) * 45),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise MomoError("diagram-render-failed", f"{exc}. {SETUP_HINT}") from exc
        if proc.returncode:
            raise MomoError("diagram-render-failed", f"{(proc.stderr or proc.stdout)[-3000:]} {SETUP_HINT}")
        try:
            rendered = json.loads(proc.stdout)
        except ValueError as exc:
            raise MomoError("diagram-render-failed", "renderer returned invalid JSON") from exc
        if (
            not isinstance(rendered, list)
            or len(rendered) != len(pending)
            or not all(isinstance(s, str) for s in rendered)
        ):
            raise MomoError("diagram-render-failed", "renderer returned an incomplete SVG batch")
        for i, path, raw in zip(indices, paths, rendered, strict=True):
            _safe_svg(raw)
            atomic_write(path, raw.encode())
            output[i] = raw
    return [str(item) for item in output]


def _decode_mermaid_text(root: ET.Element) -> None:
    """Decode DSL entities even when Mermaid wraps one across adjacent tspans."""
    for text in root.iter(f"{{{SVG_NS}}}text"):
        slots, offset = [], 0
        for element in text.iter():
            if element.text:
                slots.append((element, offset, offset + len(element.text)))
                offset += len(element.text)
        content = "".join(element.text or "" for element, _, _ in slots)
        matches = list(re.finditer(r"&(?:#(?:[0-9]+|x[0-9a-fA-F]+)|[A-Za-z]+);", content))
        for match in reversed(matches):
            decoded = html.unescape(match[0])
            for element, start, end in slots:
                if match.start() < end and match.end() > start:
                    lo, hi = max(0, match.start() - start), min(end - start, match.end() - start)
                    value = element.text or ""
                    insert = decoded if start <= match.start() < end else ""
                    element.text = value[:lo] + insert + value[hi:]


SYNTHETIC_FLOWS = {"route", "terminal-path", "completion-path", "note-link"}


def synthetic_flow_status(meta: dict, states: dict[str, dict]) -> str:
    """Display state of a synthetic flow, derived from the recorded state of the gate it explains."""
    nid = meta.get("for")
    st = (states.get(nid) or {}) if nid else {}
    if st.get("state") == "skipped":
        return "inactive"
    if st.get("state") != "succeeded":
        return "pending"
    if meta.get("outcome") is None:
        return "active"
    return "active" if st.get("selection") == meta["outcome"] else "inactive"


def interactive_svg(
    raw: str,
    projection: Projection,
    graph_id: str,
    nodes: dict[str, dict],
    states: dict[str, dict],
    graph: G.Graph | None = None,
    *,
    subviews: dict[str, dict] | None = None,
    figure: str | None = None,
    label: str | None = None,
) -> str:
    """Map version-tested native SVG identities to Momotron's canonical records.

    ``graph_id`` namespaces renderer IDs (one per displayed view). Canonical nodes keep the
    ``node-<id>`` DOM ID because each appears in exactly one view. Synthetic (display-only)
    elements are annotated with ``data-synthetic`` and never receive canonical identities;
    ``subviews`` maps a collapsed subprocess shape to ``{slug, title, state}`` so it can open
    the child view."""
    subviews = subviews or {}
    root = _safe_svg(raw)
    if projection.kind == "mermaid":
        # Text remains text: XML serialization escapes decoded characters safely.
        _decode_mermaid_text(root)
    root_id = f"svg-{graph_id}"
    idmap = {el.attrib["id"]: f"momo-{graph_id}-{el.attrib['id']}" for el in root.iter() if "id" in el.attrib}
    if root.get("id"):
        idmap[root.attrib["id"]] = root_id
    found, found_edges = set(), set()
    for el in root.iter():
        old_id = el.get("id", "")
        semantic = el.get("data-element-id", "")
        if projection.kind == "mermaid" and "node" in el.get("class", "").split():
            match = re.search(r"(?:^|-)flowchart-(N\d+)-\d+$", old_id)
            semantic = match.group(1) if match else ""
        if semantic in projection.nodes:
            nid = projection.nodes[semantic]
            if nid in found:
                raise MomoError("diagram-id-mismatch", f"duplicate diagram node {nid}")
            found.add(nid)
            detail = nodes[nid]
            kind = detail.get("graph_kind", "task")
            state = (states.get(nid) or {}).get("state", "pending")
            dom_id = ("overview-node-" if graph_id == "overview" else "node-") + nid
            if old_id:
                idmap[old_id] = dom_id
            attrs = dict(el.attrib)
            el.attrib.clear()
            el.attrib.update(
                {
                    "id": dom_id,
                    "class": f"node kind-{kind} state-{state}",
                    "data-node-id": nid,
                    "role": "button",
                    "tabindex": "0",
                    "aria-label": f"{detail['kind']}: {detail['title']}, {state}",
                }
            )
            el.attrib.update({k: v for k, v in attrs.items() if k not in el.attrib})
        elif projection.kind == "bpmn" and semantic in projection.edges:
            ed = projection.edges[semantic]
            found_edges.add(semantic)
            state = G.edge_status(graph, ed, states) if graph is not None and states else "pending"
            attrs = dict(el.attrib)
            el.attrib.clear()
            el.attrib.update({"class": f"edge edge-{state}", "data-from": ed.src, "data-to": ed.dst})
            if ed.outcome:
                el.set("data-outcome", ed.outcome)
            el.attrib.update({k: v for k, v in attrs.items() if k not in el.attrib})
        elif semantic in projection.synthetic:
            meta = projection.synthetic[semantic]
            role = str(meta.get("role", ""))
            attrs = dict(el.attrib)
            own = attrs.get("class", "")
            new = {"data-synthetic": role, "data-display-only": "true"}
            if role in SYNTHETIC_FLOWS:
                new["class"] = f"flow-synthetic edge-{synthetic_flow_status(meta, states)} {own}".strip()
            else:
                new["class"] = f"synthetic synthetic-{role} {own}".strip()
            sub = subviews.get(semantic) if role == "subprocess" else None
            if sub:
                new.update(
                    {
                        "class": f"synthetic synthetic-subprocess state-{sub['state']} {own}".strip(),
                        "data-view-link": sub["slug"],
                        "role": "button",
                        "tabindex": "0",
                        "aria-controls": f"view-{sub['slug']}",
                        "aria-label": f"Subprocess: {sub['title']}, {sub['state']}. Open its view",
                    }
                )
            el.attrib.clear()
            el.attrib.update(new)
            el.attrib.update({k: v for k, v in attrs.items() if k not in el.attrib})
        elif semantic.endswith("_label") and semantic[:-6] in projection.nodes:
            el.set("data-node-link", projection.nodes[semantic[:-6]])
        elif semantic.endswith("_label") and semantic[:-6] in projection.synthetic:
            el.set("data-synthetic", str(projection.synthetic[semantic[:-6]].get("role", "")))
            el.set("data-display-only", "true")
    if found != set(projection.nodes.values()) or found_edges != set(projection.edges):
        raise MomoError(
            "diagram-id-mismatch",
            "renderer SVG does not match the canonical graph; rerun setup with tested versions",
        )
    # Namespace every renderer ID and reference, including CSS selectors and markers.
    for el in root.iter():
        if el.get("id") in idmap:
            el.set("id", idmap[el.attrib["id"]])
        for attr, value in list(el.attrib.items()):
            if attr != "id":
                value = re.sub(r"#([A-Za-z_][\w.-]*)", lambda m: "#" + idmap.get(m[1], m[1]), value)
                if attr in ("aria-labelledby", "aria-describedby"):
                    value = " ".join(idmap.get(x, x) for x in value.split())
                el.set(attr, value)
        if el.tag == f"{{{SVG_NS}}}style" and el.text:
            el.text = re.sub(r"#([A-Za-z_][\w.-]*)", lambda m: "#" + idmap.get(m[1], m[1]), el.text)
    root.set("id", root_id)
    root.set("class", "overview" if graph_id == "overview" else "process")
    root.set("data-renderer", projection.kind)
    if figure:
        root.set("data-figure", figure)
    root.set("role", "group")
    root.set("aria-label", label or f"{graph_id} graph")
    return ET.tostring(root, encoding="unicode")
