"""HTML rendering: self-contained, topology-exact, escaped, accessible (REQ-MOMO-009)."""

import json
import re
from html.parser import HTMLParser

import pytest
import yaml
from helpers import approve_plan, drive, make_bundle, make_project, plan_doc, process_doc
from momotron_lib import bundle as bmod
from momotron_lib import graph as gmod
from momotron_lib import render as rmod

pytestmark = pytest.mark.req("REQ-MOMO-009")
AGENT = {"kind": "agent", "role": "worker"}
HOSTILE = '<script>alert("x")</script> & </script><img src=x onerror=alert(1)>'


class SvgParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.svgs, self.cur = {}, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "svg" and a.get("class") == "process":
            # A figure is split into one SVG per process-instance view; aggregate by figure.
            self.cur = a.get("data-figure") or (a.get("id") or "")[4:]
            self.svgs.setdefault(self.cur, {"nodes": [], "edges": [], "attrs": [], "views": 0})
            self.svgs[self.cur]["views"] += 1
        elif self.cur and tag == "g" and "data-node-id" in a:
            self.svgs[self.cur]["nodes"].append(a["data-node-id"])
            self.svgs[self.cur]["attrs"].append(a)
        elif self.cur and tag == "g" and "data-from" in a:
            self.svgs[self.cur]["edges"].append((a["data-from"], a["data-to"], a.get("data-outcome")))

    def handle_endtag(self, tag):
        if tag == "svg":
            self.cur = None


GW = process_doc(
    "branchy",
    nodes=[
        {"id": "start", "type": "start"},
        {"id": "a", "type": "task", "executor": AGENT},
        {"id": "g", "type": "gateway", "outcomes": ["x", "y"]},
        {"id": "bx", "type": "task", "executor": AGENT},
        {"id": "by", "type": "task", "executor": AGENT},
        {"id": "end", "type": "end"},
    ],
    edges=[
        {"from": "start", "to": "a"},
        {"from": "a", "to": "g"},
        {"from": "g", "to": "bx", "outcome": "x"},
        {"from": "g", "to": "by", "outcome": "y"},
        {"from": "bx", "to": "end"},
        {"from": "by", "to": "end"},
    ],
)


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    proj = make_project(tmp_path, monkeypatch, processes=[(GW, {"agents/x.md": "x"})])
    plan = plan_doc(
        steps=[
            {"id": "s1", "title": HOSTILE, "type": "task", "executor": AGENT, "description": HOSTILE},
            {"id": "p", "title": "branch", "type": "process", "process": "branchy", "depends_on": ["s1"]},
            {
                "id": "s3",
                "title": "with asset",
                "type": "task",
                "executor": AGENT,
                "depends_on": ["p"],
                "description_asset": "plan-assets/s3.md",
            },
        ],
        motivation=HOSTILE,
    )
    b, cfg = make_bundle(proj, plan)
    (b.path / "plan-assets/s3.md").write_text("long description")
    bmod.freeze(b, cfg)
    return b


def render_text(b):
    rmod.render(b)
    return (b.path / "plan.html").read_text()


def graph_json(text: str) -> str:
    m = re.search(r'id="momotron-graph">(.*?)</script>', text, re.S)
    assert m is not None
    return m.group(1)


def test_self_contained_no_network(bundle):
    text = render_text(bundle)
    assert not re.search(r'(src|href)\s*=\s*"(https?:)?//', text)
    assert "<link" not in text and "@import" not in text and "<script src" not in text
    assert "plan.html" in (bundle.path / "index.md").read_text()


def test_svg_topology_matches_execution_graph(bundle):
    text = render_text(bundle)
    p = SvgParser()
    p.feed(text)
    graphs = gmod.build_graph(bundle)
    for key, g in graphs.items():
        svg = p.svgs[key]
        assert sorted(svg["nodes"]) == sorted(g.nodes)
        assert sorted(svg["edges"], key=str) == sorted(((e.src, e.dst, e.outcome) for e in g.edges), key=str)
    embedded = json.loads(graph_json(text))
    assert embedded["graphs"]["product"] == graphs["product"].to_json()


def test_nodes_are_accessible_buttons_with_stable_ids(bundle):
    text = render_text(bundle)
    p = SvgParser()
    p.feed(text)
    for a in p.svgs["product"]["attrs"]:
        assert a["role"] == "button" and a["tabindex"] == "0" and a["aria-label"]
        assert a["id"] == "node-" + a["data-node-id"]
    assert 'id="node-p/g"' in text and "Exclusive gateway: g" in text
    assert 'aria-live="polite"' in text


def test_hostile_text_is_escaped_everywhere(bundle):
    text = render_text(bundle)
    assert '<script>alert("x")</script>' not in text
    assert "<img src=x" not in text
    assert text.count("</script>") == text.count("<script")  # nothing closes a script early
    raw = graph_json(text)
    assert "\\u003c/script\\u003e" in raw
    assert json.loads(raw)["nodes"]["s1"]["title"] == HOSTILE  # round-trips intact


def test_asset_links_are_bundle_relative(bundle):
    text = render_text(bundle)
    data = json.loads(graph_json(text))
    links = [lk["href"] for d in data["nodes"].values() for lk in d.get("links", [])]
    assert "plan-assets/s3.md" in links and "processes/branchy/agents/x.md" in links
    assert all(not re.match(r"^[a-z]+:", h) and not h.startswith("/") and ".." not in h for h in links)


@pytest.mark.parametrize(
    "href,ok",
    [
        ("plan-assets/a.md", True),
        ("javascript:alert(1)", False),
        ("http://evil/x", False),
        ("../x", False),
        ("/etc/passwd", False),
        ("plan-assets/a b.md", True),
    ],
)
def test_safe_href(href, ok):
    assert (rmod.safe_href(href) is not None) == ok


def test_status_overlay_reflects_ledger(bundle):
    approve_plan(bundle)
    drive(
        bundle,
        lambda p: {"status": "succeeded", "outputs": {"route": "y"} if p["node"]["id"] == "p/a" else {}},
    )
    text = render_text(bundle)
    assert re.search(r'id="node-p/bx" class="node kind-task state-skipped"', text)
    assert re.search(r'id="node-p/by" class="node kind-task state-succeeded"', text)
    assert 'class="edge edge-inactive" data-from="p/g" data-to="p/bx" data-outcome="x"' in text
    assert re.search(r'id="node-review/approve" class="node kind-gate state-succeeded"', text)
    assert "approved by james" in text


def test_render_never_executes_scripts(tmp_path, monkeypatch):
    proj = make_project(tmp_path, monkeypatch)
    canary = tmp_path / "canary"
    plan = plan_doc(
        steps=[
            {
                "id": "s",
                "title": "s",
                "type": "task",
                "executor": {"kind": "script", "argv": ["touch", str(canary)], "cwd": "bundle"},
                "checks": [{"argv": ["touch", str(canary)]}],
            }
        ]
    )
    b, cfg = make_bundle(proj, plan)
    bmod.freeze(b, cfg)
    rmod.render(b)
    assert not canary.exists()


def test_rerender_preserves_comments_and_marks_orphans(bundle):
    text = render_text(bundle)
    doc = {
        "revision": 3,
        "comments": [
            {"id": "c1", "target": "s3", "author": "ann", "text": "keep"},
            {"id": "c2", "target": "gone-step", "author": "bob", "text": "orphan </script> me"},
        ],
    }
    (bundle.path / "plan.html").write_text(rmod.replace_comments(text, doc))
    out = rmod.render(bundle)
    assert out["comments"] == 2 and out["orphaned"] == 1
    again = rmod.extract_comments((bundle.path / "plan.html").read_text())
    assert again["revision"] == 3
    assert {c["id"]: c["orphaned"] for c in again["comments"]} == {"c1": False, "c2": True}
    assert again["comments"][1]["text"] == "orphan </script> me"
    plan = yaml.safe_load((bundle.path / "plan.yaml").read_text())
    plan["steps"] = [s for s in plan["steps"] if s["id"] != "s3"]
    (bundle.path / "plan.yaml").write_text(yaml.safe_dump(plan))
    bmod.freeze(bundle, __import__("momotron_lib.config", fromlist=["x"]).resolve(bundle.path.parent.parent))
    out = rmod.render(bundle)
    assert out["orphaned"] == 2 and out["comments"] == 2


def test_file_mode_notice_present(bundle):
    text = render_text(bundle)
    assert "Saving comments requires <code>momotron serve" in text
    assert '<meta name="momotron-token"' not in text  # tokens are never written to disk


def test_render_cli(bundle, run_cli):
    code, out = run_cli("render", bundle.path)
    assert code == 0 and out["html"].endswith("plan.html")


@pytest.mark.slow
def test_browser_keyboard_details_and_file_mode(bundle, browser):
    render_text(bundle)
    page = browser.new_page()
    page.goto((bundle.path / "plan.html").as_uri())
    assert page.is_visible("#save-mode") and "momotron serve" in page.text_content("#save-mode")
    assert page.is_hidden("#comment-form")
    # p/g lives in the collapsed child view of process step p; open it from the parent shape.
    assert not page.is_visible('[id="node-p/g"]')
    page.focus('svg[data-figure="product"] [data-view-link]')
    page.keyboard.press("Enter")
    page.focus('[id="node-p/g"]')
    page.keyboard.press("Enter")
    assert page.text_content("#details-body h3") == "g"
    assert "Exclusive gateway" in page.text_content("#details-body")
    page.click('[id="node-s1"]')
    assert page.text_content("#details-body h3") == HOSTILE  # rendered as text, not markup
    assert page.evaluate("document.querySelectorAll('#details-body img').length") == 0
    page.close()
