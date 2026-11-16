"""Native diagram identity, security, offline delivery and interactive regressions."""

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

import pytest
from helpers import make_bundle, make_project, plan_doc, process_doc
from momotron_lib import bundle as B
from momotron_lib import diagram_backend, diagram_sources, diagram_views, diagrams, render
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
    assert not (wide := _overflow(page)), wide
    page.close()


# ------------------------------------------------- hierarchical vertical views

LEAF = process_doc("leaf")
OUTER = process_doc(
    "outer",
    nodes=[
        {"id": "start", "type": "start"},
        {"id": "a", "type": "subprocess", "process": "leaf", "title": "First pass"},
        {"id": "b", "type": "subprocess", "process": "leaf"},
        {"id": "c", "type": "subprocess", "process": "leaf"},
        {"id": "end", "type": "end"},
    ],
    edges=[
        {"from": "start", "to": "a"},
        {"from": "a", "to": "b"},
        {"from": "b", "to": "c"},
        {"from": "c", "to": "end"},
    ],
)
VERDICT_REVIEW = process_doc(
    "verdict-review",
    nodes=[
        {"id": "start", "type": "start"},
        {"id": "check", "type": "task", "executor": {"kind": "agent", "role": "conformance-reviewer"}},
        {"id": "verdict", "type": "gateway", "outcomes": ["pass", "revise"]},
        {"id": "revise", "type": "task", "executor": {"kind": "agent", "role": "conformance-reviewer"}},
        {"id": "approval", "type": "gate", "outcomes": ["approve", "reject"]},
        {"id": "end", "type": "end"},
    ],
    edges=[
        {"from": "start", "to": "check"},
        {"from": "check", "to": "verdict"},
        {"from": "verdict", "to": "approval", "outcome": "pass"},
        {"from": "verdict", "to": "revise", "outcome": "revise"},
        {"from": "approval", "to": "end", "outcome": "approve"},
        {"from": "revise", "to": "end"},
    ],
    kind="review",
)


def _names(projection) -> dict[str, str]:
    """BPMN element ID -> name for every flow element of a view."""
    process = _find(projection.source, "bpmn:process")
    return {str(el.get("id")): el.get("name") or "" for el in process if el.get("id")}


def _find(source: str, path: str) -> ET.Element:
    found = ET.fromstring(source).find(path, diagram_sources.NS)
    assert found is not None, path
    return found


def _num(el: ET.Element, attr: str) -> float:
    return float(el.get(attr) or 0)


def _extent(projection) -> tuple[float, float]:
    bounds = ET.fromstring(projection.source).iter(f"{{{diagram_sources.NS['dc']}}}Bounds")
    pairs = [(_num(b, "x") + _num(b, "width"), _num(b, "y") + _num(b, "height")) for b in bounds]
    return max(w for w, _ in pairs), max(h for _, h in pairs)


def _assert_partition(graph, views):
    """Every canonical node and edge appears in exactly one view; synthetic IDs never do."""
    nodes = [nid for v in views for nid in v.projection.nodes.values()]
    assert sorted(nodes) == sorted(graph.nodes)
    edges = [e for v in views for e in v.projection.edges.values()]
    assert len(edges) == len(graph.edges) and all(any(e is x for x in edges) for e in graph.edges)
    for v in views:
        assert not set(v.projection.synthetic) & set(v.projection.nodes)
        assert not set(v.projection.synthetic) & set(v.projection.edges)
        assert all("node" not in meta for meta in v.projection.synthetic.values())


@pytest.fixture
def nested(tmp_path, monkeypatch):
    project = make_project(tmp_path, monkeypatch, processes=[(LEAF, None), (OUTER, None)])
    plan = plan_doc(
        steps=[
            {"id": "one", "title": "Outer one", "type": "process", "process": "outer"},
            {"id": "two", "title": "Outer two", "type": "process", "process": "outer", "depends_on": ["one"]},
            {"id": "ship", "title": "Ship it?", "type": "gate", "depends_on": ["two"]},
        ]
    )
    bundle, config = make_bundle(project, plan)
    B.freeze(bundle, config)
    return bundle


def test_overview_is_top_to_bottom(bundle):
    assert diagram_sources.overview(bundle.plan()).source.startswith("flowchart TB\n")


def test_nested_and_repeated_instances_get_distinct_bounded_views(nested):
    graph = G.build_product_graph(nested)
    views = diagram_views.views(graph, nested)
    by_key = {v.key: v for v in views}
    assert list(by_key) == [
        "product",
        "product:one",
        "product:one/a",
        "product:one/b",
        "product:one/c",
        "product:two",
        "product:two/a",
        "product:two/b",
        "product:two/c",
    ]
    _assert_partition(graph, views)
    # Repeated untitled uses of one process are distinct instances with distinguishable titles.
    assert [by_key[k].title for k in by_key["product:one"].children] == ["First pass", "leaf (b)", "leaf (c)"]
    assert by_key["product:two/b"].parent == "product:two"
    assert by_key["product:one/b"].instance == "one/b/" and by_key["product:two/b"].instance == "two/b/"
    # Child views own their canonical entry and completion.
    leaf = by_key["product:two/c"]
    assert (leaf.entry, leaf.exit) == ("two/c/start", "two/c/end")
    names = _names(leaf.projection)
    ids = {nid: ident for ident, nid in leaf.projection.nodes.items()}
    assert names[ids["two/c/end"]] == "leaf (c) complete — return to Outer two"
    assert names[ids["two/c/start"]] == "Enter leaf (c)"
    # Parents collapse children into linked subprocess shapes with contextual exit labels.
    root = by_key["product"].projection
    shapes = {meta["view"] for meta in root.synthetic.values() if meta["role"] == "subprocess"}
    assert shapes == {"product:one", "product:two"}
    assert "Outer one complete" in _names(root).values()
    assert not any(nid.startswith("one/a/") for nid in by_key["product:one"].projection.nodes.values())
    assert _find(root.source, ".//bpmn:subProcess").get("name") == "Outer one"
    for v in views:
        assert _find(v.projection.source, "bpmn:process").get("isExecutable") == "false"
    ordered = diagram_views.figure_views(
        [("review", G.build_review_graph(nested)), ("product", graph)], nested
    )
    assert ordered[0].key == "product" and ordered[-1].figure == "review"


def test_vertical_views_stay_narrow(nested):
    for v in diagram_views.views(G.build_product_graph(nested), nested):
        width, height = _extent(v.projection)
        assert width < 900, (v.key, width)
        if len(v.projection.nodes) + len(v.projection.synthetic) > 3:
            assert height > width, (v.key, width, height)


def test_terminal_product_gate_shows_every_outcome(nested):
    root = diagram_views.views(G.build_product_graph(nested), nested)[0].projection
    roles = {meta["role"]: (ident, meta) for ident, meta in root.synthetic.items()}
    _, terminal = roles["terminal"]
    assert terminal["outcome"] == "reject" and terminal["for"] == "ship"
    assert terminal["label"].startswith("Rejected — run ends")
    assert "Implementation complete" not in terminal["label"]
    _, router = roles["router"]
    assert router["for"] == "ship"
    paths = {meta["outcome"] for meta in root.synthetic.values() if meta.get("outcome")}
    assert paths == {"approve", "reject"}


def _gate_graph(*edges, outcomes=("approve", "reject")):
    graph = G.Graph("review")
    graph.add(G.Node("review/start", "start", "Start", 0, "review"))
    graph.add(G.Node("review/gate", "gate", "Decide", 1, "review", outcomes=list(outcomes)))
    graph.add(G.Node("review/end", "end", "End", 2, "review"))
    graph.edges.append(G.Edge("review/start", "review/gate"))
    graph.edges.extend(G.Edge("review/gate", "review/end", o) for o in edges)
    return graph


def _roles(projection) -> list[str]:
    return sorted(meta["role"] for meta in projection.synthetic.values())


def test_gate_with_missing_outcome_gets_router_and_terminal():
    graph = _gate_graph("approve")
    assert graph.is_branching("review/gate")
    projection = diagram_views.views(graph)[0].projection
    assert _roles(projection) == ["route", "router", "terminal", "terminal-path"]
    terminal = next(m for m in projection.synthetic.values() if m["role"] == "terminal")
    assert terminal["label"] == "Rejected — operator action required"
    assert list(projection.edges.values()) == graph.edges


def test_single_path_decisions_get_no_diamond():
    plain = diagram_views.views(_gate_graph(None))[0].projection
    assert plain.synthetic == {}
    assert "after any decision" in _names(plain).values()
    assert not ET.fromstring(plain.source).findall(".//bpmn:exclusiveGateway", diagram_sources.NS)
    only = diagram_views.views(_gate_graph("approve", outcomes=("approve",)))[0].projection
    assert only.synthetic == {}
    assert not ET.fromstring(only.source).findall(".//bpmn:exclusiveGateway", diagram_sources.NS)


def test_routing_is_from_displayed_paths_not_is_branching():
    both = diagram_views.views(_gate_graph("approve", "reject"))[0].projection
    assert _roles(both) == ["route", "router"]
    assert {e.outcome for e in both.edges.values()} == {None, "approve", "reject"}


def test_standalone_review_revision_ends_the_review(tmp_path, monkeypatch):
    project = make_project(tmp_path, monkeypatch, review=VERDICT_REVIEW)
    bundle, config = make_bundle(project, plan_doc())
    B.freeze(bundle, config)
    graph = G.build_review_graph(bundle)
    (view,) = diagram_views.views(graph, bundle)
    _assert_partition(graph, [view])
    names = set(_names(view.projection).values())
    assert {"Revision requested — review ends", "approve — review approved"} <= names
    note = next(m for m in view.projection.synthetic.values() if m["role"] == "note")
    assert note["label"] == diagram_views.REVIEW_NOTE
    assert "never edits the plan" in note["label"]
    terminal = next(m for m in view.projection.synthetic.values() if m["role"] == "terminal")
    assert terminal["label"] == "Rejected — review ends; operator action required"


def test_default_planning_workflow_views_explain_budgeted_revision(tmp_path, monkeypatch):
    from momotron_lib import config as cfgmod
    from momotron_lib import planning as P

    project = make_project(tmp_path, monkeypatch)
    config = cfgmod.resolve(project)
    bundle = B.new_bundle(config, "p1", "A plan", "Build the thing")
    P.start(bundle, config, "alice")
    state = json.loads((bundle.path / "execution/state.json").read_text())
    figures = [(key, graph) for key, graph, *_ in render._planning_figures(bundle, state)]
    assert [key for key, _ in figures] == ["planning", "revision"]
    views = diagram_views.figure_views(figures, bundle)
    planning = [v for v in views if v.figure == "planning"]
    _assert_partition(dict(figures)["planning"], planning)
    root = planning[0]
    assert [c.split(":", 1)[1] for c in root.children] == [
        "planning/scope",
        "planning/investigate",
        "planning/draft",
        "planning/review",
    ]
    note = next(m for m in root.projection.synthetic.values() if m["role"] == "note")
    assert "only if the revision budget remains" in note["label"]
    assert "revision-exhausted" in note["label"]
    assert "Review outcome returned" in _names(root.projection).values()
    scope = next(v for v in planning if v.instance == "planning/scope/")
    terminal = next(m for m in scope.projection.synthetic.values() if m["role"] == "terminal")
    assert terminal["for"] == "planning/scope/scope-approval"
    assert terminal["label"] == "Rejected — planning round stops; operator action required"
    for v in views:
        assert _extent(v.projection)[0] < 900, v.key
    assert len({v.slug for v in views}) == len(views)


# ------------------------------------------------- browser: hierarchical views

SHOTS = Path(__file__).resolve().parent.parent / "test-artifacts" / "render-views"


def _snapshot(bundle) -> dict[str, str]:
    """Hashes of every bundle input; rendering may write only plan.html and index.md."""
    return {
        str(p.relative_to(bundle.path)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(bundle.path.rglob("*"))
        if p.is_file() and p.name not in ("plan.html", "index.md")
    }


def _open(browser, bundle, width=1440):
    page = browser.new_page(viewport={"width": width, "height": 900})
    requests: list[str] = []
    page.route(re.compile(r"https?://"), lambda route: (requests.append(route.request.url), route.abort()))
    page.goto((bundle.path / "plan.html").as_uri())
    return page, requests


def _view_slug(page, key: str) -> str:
    return page.evaluate(
        "k => JSON.parse(document.getElementById('momotron-graph').textContent)"
        ".views.find(v => v.key === k).slug",
        key,
    )


def _overflow(page) -> list[str]:
    """Elements whose right edge passes the viewport (empty when the page fits)."""
    return page.evaluate(
        """() => document.documentElement.scrollWidth <= innerWidth ? [] :
        [...document.querySelectorAll('body *')]
          .filter(e => e.getBoundingClientRect().right > innerWidth + 1)
          .slice(0, 12)
          .map(e => e.tagName + '#' + e.id + '.' + (e.getAttribute('class') || '') + ' '
               + Math.round(e.getBoundingClientRect().right))"""
    )


@pytest.mark.slow
def test_browser_nested_repeated_views_outcomes_and_panels(nested, browser):
    from helpers import approve_plan, drive, ok_worker
    from momotron_lib import runner as R

    approve_plan(nested)
    out = drive(nested, ok_worker)
    assert out["result"] == "blocked-human", out
    R.gate(nested, "ship", "reject", "tester", "fixture decision in a temporary project")
    before = _snapshot(nested)
    render.render(nested)
    assert _snapshot(nested) == before  # definitions, approval and ledger bytes untouched
    SHOTS.mkdir(parents=True, exist_ok=True)
    page, requests = _open(browser, nested)
    data = json.loads(page.locator("#momotron-graph").text_content())

    # Product first: overview and product workflow precede planning/review detail.
    order = page.evaluate(
        "() => [...document.querySelectorAll('#graph-overview, #graph-product, #process-detail')].map(e => e.id)"
    )
    assert order == ["graph-overview", "graph-product", "process-detail"]
    assert (
        page.evaluate("document.querySelector('#graph-overview svg').getAttribute('data-renderer')")
        == "mermaid"
    )
    # Nine product views (root, two outer instances, six leaf instances), all children collapsed.
    product_views = [v for v in data["views"] if v["figure"] == "product"]
    assert len(product_views) == 9
    assert page.locator("#graph-product details.view-child[open]").count() == 0
    assert page.locator("#view-nav a[data-view-link]").count() == len(data["views"])
    # Synthetic helpers are never canonical node, detail or comment targets.
    for v in data["views"]:
        assert not set(v["synthetic"]) & set(data["nodes"])
    assert page.locator("[data-synthetic][data-node-id]").count() == 0

    # Outcomes and selected path: ship rejected -> display-only terminal path active.
    root = page.locator("#view-product > .scroll > svg")
    text = root.text_content()
    assert "Rejected — run ends" in text and "Implementation complete" in text
    assert root.locator('[data-synthetic="terminal-path"].edge-active').count() == 1
    assert root.locator('[data-synthetic="completion-path"].edge-inactive').count() >= 1
    assert "state-awaiting-decision" not in (page.get_attribute('[id="node-ship"]', "class") or "")
    page.click('[id="node-ship"]')
    assert "reject by tester" in page.text_content("#details-body")
    # A display-only terminal does not intercept clicks or change the selection.
    terminal = root.locator('[data-synthetic="terminal"]').first
    assert terminal.evaluate("e => getComputedStyle(e).pointerEvents") == "none"
    assert page.text_content("#details-body h3") == "Ship it?"
    page.screenshot(path=str(SHOTS / "nested-1440-collapsed.png"), full_page=True)

    # Mouse: open "Outer one" from its collapsed shape; status overlay on the shape.
    one, two = _view_slug(page, "product:one"), _view_slug(page, "product:two")
    shape = root.locator(f'[data-view-link="{one}"]')
    assert "state-succeeded" in (shape.get_attribute("class") or "")
    shape.click()
    assert page.evaluate(f"document.getElementById('view-{one}').open")
    assert page.evaluate("document.activeElement.tagName") == "SUMMARY"
    # Keyboard: open the repeated "leaf (b)" instance inside Outer one.
    one_b, two_b = _view_slug(page, "product:one/b"), _view_slug(page, "product:two/b")
    page.focus(f'#view-{one} > .scroll [data-view-link="{one_b}"]')
    focus = page.evaluate(
        "() => getComputedStyle(document.activeElement.querySelector('.djs-visual > :first-child')).strokeWidth"
    )
    assert focus == "3px"  # focus is visible on the subprocess shape
    page.keyboard.press("Enter")
    assert page.is_visible('[id="node-one/b/work"]')
    assert not page.is_visible('[id="node-two/b/work"]')  # distinct instance, still collapsed
    page.focus('[id="node-one/b/work"]')
    page.keyboard.press("Enter")
    assert page.text_content("#details-body dd") == "one/b/work"
    assert "selected" in (page.get_attribute('[id="node-one/b/work"]', "class") or "")
    end = page.locator(f"#view-{one_b} > .scroll > svg").text_content()
    assert "Enter leaf (b)" in end and "leaf (b) complete — return to Outer one" in end
    page.locator(f"#view-{one_b}").screenshot(path=str(SHOTS / "nested-leaf-b-panel.png"))
    # Navigation reveals a nested view in another branch, opening every ancestor panel.
    page.click(f'#view-nav a[data-view-link="{two_b}"]')
    assert page.evaluate(
        f"document.getElementById('view-{two}').open && document.getElementById('view-{two_b}').open"
    )
    assert page.is_visible('[id="node-two/b/work"]')

    # Native source download for one child view.
    with page.expect_download() as pending:
        page.click(f'#view-{one_b} [data-diagram-source="{one_b}"]')
    download = pending.value
    assert download.suggested_filename == f"{one_b}.bpmn"
    process = ET.parse(download.path()).getroot().find("bpmn:process", diagram_sources.NS)
    assert process is not None and process.get("isExecutable") == "false"

    # Readability: no 4000px strip; views fit the column at desktop width.
    widths = page.evaluate(
        "() => [...document.querySelectorAll('#graph-product svg.process')].map(s => s.viewBox.baseVal.width)"
    )
    assert widths and max(widths) < 900, widths
    assert not (wide := _overflow(page)), wide
    page.screenshot(path=str(SHOTS / "nested-1440-expanded.png"), full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    assert not (wide := _overflow(page)), wide
    page.screenshot(path=str(SHOTS / "nested-390.png"), full_page=True)
    assert not requests
    page.close()


@pytest.mark.slow
def test_browser_default_planning_workflow_and_comments(tmp_path, monkeypatch, browser):
    from momotron_lib import config as cfgmod
    from momotron_lib import planning as P

    project = make_project(tmp_path, monkeypatch)
    config = cfgmod.resolve(project)
    bundle = B.new_bundle(config, "p1", "A plan", "Build the thing")
    P.start(bundle, config, "alice")
    render.render(bundle)
    text = (bundle.path / "plan.html").read_text()
    doc = {
        "revision": 1,
        "comments": [
            {"id": "c1", "target": "planning/scope/scope-approval", "author": "ann", "text": "check scope"},
            {"id": "c2", "target": "S0", "author": "bob", "text": "synthetic is not a target"},
        ],
    }
    (bundle.path / "plan.html").write_text(render.replace_comments(text, doc))
    before = _snapshot(bundle)
    out = render.render(bundle)
    assert _snapshot(bundle) == before
    assert out["comments"] == 2 and out["orphaned"] == 1
    SHOTS.mkdir(parents=True, exist_ok=True)
    page, requests = _open(browser, bundle)

    # Planning detail is secondary: below the product section, under its own heading.
    order = page.evaluate(
        "() => [...document.querySelectorAll('#graphs, #process-detail, #planning, #graph-planning,"
        " #graph-revision')].map(e => e.id)"
    )
    assert order == ["graphs", "process-detail", "planning", "graph-planning", "graph-revision"]
    planning = page.locator("#view-planning > .scroll > svg")
    ptext = planning.text_content()
    assert "only if the revision budget remains" in ptext or "only if the revision" in page.text_content(
        "#view-planning"
    )
    assert "Review outcome returned" in ptext
    width = page.evaluate("document.querySelector('#view-planning svg').viewBox.baseVal.width")
    assert width < 900, width
    page.locator("#graph-planning").screenshot(path=str(SHOTS / "planning-1440-root.png"))

    # Open the scope instance via navigation; its reject outcome terminates with operator action.
    scope = _view_slug(page, "planning:planning/scope")
    page.focus(f'#view-nav a[data-view-link="{scope}"]')
    page.keyboard.press("Enter")
    assert page.evaluate(f"document.getElementById('view-{scope}').open")
    stext = page.locator(f"#view-{scope} > .scroll > svg").text_content()
    assert "Rejected — planning round stops; operator action required" in stext
    page.click('[id="node-planning/scope/scope-approval"]')
    assert "Human gate" in page.text_content("#details-body")
    assert "check scope" in page.text_content("#comment-list")  # comment survived rerender
    assert "synthetic is not a target" in page.text_content("#orphan-list")
    page.locator(f"#view-{scope}").screenshot(path=str(SHOTS / "planning-scope-panel.png"))
    assert not (wide := _overflow(page)), wide
    page.screenshot(path=str(SHOTS / "planning-1440.png"), full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    assert not (wide := _overflow(page)), wide
    page.screenshot(path=str(SHOTS / "planning-390.png"), full_page=True)
    assert not requests
    page.close()
