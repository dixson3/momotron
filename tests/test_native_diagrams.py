"""Native diagram identity, security, offline delivery and interactive regressions."""

import json
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

import pytest
from helpers import make_bundle, make_project, plan_doc
from momotron_lib import bundle as B
from momotron_lib import diagram_backend, diagram_sources, diagrams, render
from momotron_lib import graph as G
from momotron_lib.errors import MomoError

pytestmark = pytest.mark.req("REQ-MOMO-009")


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    project = make_project(tmp_path, monkeypatch)
    plan = plan_doc(
        steps=[
            {
                "id": "first",
                "title": 'click here: <img src=x onerror="alert(1)">',
                "type": "task",
                "executor": {"kind": "agent", "role": "worker"},
            },
            {
                "id": "research",
                "title": "Research",
                "type": "process",
                "process": "research",
                "params": {"question": "why?"},
                "depends_on": ["first"],
            },
        ]
    )
    bundle, config = make_bundle(project, plan)
    B.freeze(bundle, config)
    return bundle


def test_human_gate_has_user_task_and_display_only_routing():
    graph = G.Graph("review")
    graph.add(G.Node("scope/decision", "gate", "Approve?", 0, "review", outcomes=["yes", "no"]))
    graph.add(G.Node("scope/end", "end", "End", 1, "review"))
    graph.edges.append(G.Edge("scope/decision", "scope/end", "yes"))
    projection = diagram_sources.bpmn(graph)
    root = ET.fromstring(projection.source)
    ns = diagram_sources.NS
    assert len(root.findall(".//bpmn:userTask", ns)) == 1
    assert len(root.findall(".//bpmn:exclusiveGateway", ns)) == 1
    assert set(projection.nodes.values()) == set(graph.nodes)
    assert list(projection.edges.values()) == graph.edges
    process = root.find("bpmn:process", ns)
    assert process is not None and process.get("isExecutable") == "false"


@pytest.mark.parametrize(
    "payload",
    [
        "<script>alert(1)</script>",
        '<image href="https://example.org/image.png"/>',
        '<g onclick="alert(1)"/>',
        "<foreignObject/>",
        '<style>@import "https://example.org/x";</style>',
        '<path style="fill:url(https://example.org/x)"/>',
    ],
)
def test_inline_svg_rejects_active_and_external_content(payload):
    with pytest.raises(MomoError, match="SVG"):
        diagrams._safe_svg(f'<svg xmlns="http://www.w3.org/2000/svg">{payload}</svg>')


def test_missing_setup_does_not_replace_existing_review(bundle, tmp_path, monkeypatch):
    path = bundle.path / "plan.html"
    existing = '<script type="application/json" id="momotron-comments">{"revision":2,"comments":[]}</script>'
    path.write_text(existing)
    monkeypatch.setattr(diagram_backend, "_cache", lambda: tmp_path / "not-provisioned")
    with pytest.raises(MomoError, match="diagrams setup"):
        render.render(bundle)
    assert path.read_text() == existing


def test_malformed_comments_report_error_without_overwrite(bundle):
    target = bundle.path / "plan.html"
    content = '<script type="application/json" id="momotron-comments">{broken</script>'
    target.write_text(content)
    with pytest.raises(MomoError, match="not valid JSON"):
        render.render(bundle)
    assert target.read_text() == content


def test_bypass_flow_avoids_intervening_task():
    graph = G.Graph("product")
    for index, name in enumerate(("a", "b", "c")):
        graph.add(G.Node(name, "task", name, index, "product"))
    graph.edges.extend([G.Edge("a", "b"), G.Edge("b", "c"), G.Edge("a", "c")])
    projection = diagram_sources.bpmn(graph)
    root = ET.fromstring(projection.source)
    ns = diagram_sources.NS
    node_id = next(key for key, value in projection.nodes.items() if value == "b")
    edge_id = next(key for key, value in projection.edges.items() if value == G.Edge("a", "c"))
    bounds = root.find(f".//bpmndi:BPMNShape[@bpmnElement='{node_id}']/dc:Bounds", ns)
    edge = root.find(f".//bpmndi:BPMNEdge[@bpmnElement='{edge_id}']", ns)
    assert bounds is not None and edge is not None
    x, y, w, h = (float(bounds.attrib[key]) for key in ("x", "y", "width", "height"))
    points = [(float(p.attrib["x"]), float(p.attrib["y"])) for p in edge.findall("di:waypoint", ns)]
    for (ax, ay), (bx, by) in zip(points, points[1:], strict=False):
        horizontal_hit = ay == by and y < ay < y + h and max(ax, bx) > x and min(ax, bx) < x + w
        vertical_hit = ax == bx and x < ax < x + w and max(ay, by) > y and min(ay, by) < y + h
        assert not (horizontal_hit or vertical_hit)


def test_bpmn_label_text_is_not_an_external_attribute():
    graph = G.Graph("product")
    graph.add(G.Node("s", "task", '<img src=x onerror="x">', 0, "product"))
    source = diagram_sources.bpmn(graph)
    diagram_backend._validate([{"kind": "bpmn", "source": source.source}])


class Ids(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids, self.fragments = [], []

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key == "id":
                self.ids.append(value)
            if value:
                self.fragments.extend(re.findall(r"url\(#([^)]+)\)", value))


def test_renderer_ids_are_unique_and_marker_references_survive(bundle):
    html = render.render_html(bundle)
    parser = Ids()
    parser.feed(html)
    assert len(parser.ids) == len(set(parser.ids))
    assert parser.fragments and set(parser.fragments) <= set(parser.ids)
    assert 'data-renderer="mermaid"' in html and 'data-renderer="bpmn"' in html
    assert "Powered by bpmn.io" in html


def test_cached_geometry_accepts_fresh_status_without_backend_call(bundle, monkeypatch):
    graph = G.build_graph(bundle)["product"]
    projection = diagram_sources.bpmn(graph)
    raw = diagrams.render_many([projection])[0]
    monkeypatch.setattr(
        diagrams.subprocess, "run", lambda *a, **kw: pytest.fail("cached SVG launched backend")
    )
    assert diagrams.render_many([projection]) == [raw]
    details = {
        n.id: {"title": n.title, "kind": render.KIND_LABEL[n.kind], "graph_kind": n.kind}
        for n in graph.ordered()
    }
    output = diagrams.interactive_svg(
        raw, projection, "product", details, {"first": {"state": "succeeded"}}, graph
    )
    assert 'id="node-first" class="node kind-task state-succeeded"' in output


@pytest.mark.slow
def test_native_nodes_keyboard_download_and_offline_page(bundle, browser):
    render.render(bundle)
    page = browser.new_page()
    requests = []
    page.route(re.compile(r"https?://"), lambda route: (requests.append(route.request.url), route.abort()))
    page.goto((bundle.path / "plan.html").as_uri())
    assert "&#" not in page.locator("svg.overview").text_content()
    colors = page.evaluate("""() => {
      const node = document.getElementById('node-review/approve');
      node.classList.add('state-succeeded');
      return {
        shape: getComputedStyle(node.querySelector('.djs-visual > :first-child')).fill,
        hit: getComputedStyle(node.querySelector('.djs-hit')).fill
      };
    }""")
    assert colors == {"shape": "rgb(230, 245, 236)", "hit": "none"}
    page.focus('[id="overview-node-research"]')
    page.keyboard.press("Enter")
    assert page.text_content("#details-body h3") == "Research"
    assert "Process" in page.text_content("#details-body")
    page.click('[id="overview-node-first"]')
    assert '<img src=x onerror="alert(1)">' in page.text_content("#details-body h3")
    assert page.locator("#details-body img").count() == 0
    page.click('[id="node-review/approve"]')
    page.focus('[id="node-review/approve"]')
    page.keyboard.press("Space")
    assert "Human gate" in page.text_content("#details-body")
    with page.expect_download() as pending:
        page.click('[data-diagram-source="product"]')
    download = pending.value
    assert download.suggested_filename == "product.bpmn"
    root = ET.parse(download.path()).getroot()
    assert root.find("bpmn:process", diagram_sources.NS) is not None
    data = json.loads(page.locator("#momotron-graph").text_content())
    assert data["diagram_sources"]["overview"]["kind"] == "mermaid"
    assert not requests
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.close()
