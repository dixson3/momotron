"""Process model: expansion, validation, selected-path joins, catalog (REQ-MOMO-005)."""
import subprocess
import sys

import pytest
import yaml
from conftest import SKILL
from helpers import make_bundle, make_project, plan_doc, process_doc, write_json, write_process
from momotron_lib import bundle as bmod
from momotron_lib import config as cfgmod
from momotron_lib import graph as gmod
from momotron_lib.schema import validate_process
from momotron_lib.yamlio import load_yaml

pytestmark = pytest.mark.req("REQ-MOMO-005")
AGENT = {"kind": "agent", "role": "worker"}


def T(i):
    return {"id": i, "type": "task", "executor": AGENT}


def proc(pid, nodes, edges, **kw):
    return process_doc(pid, nodes=[{"id": "start", "type": "start"}, *nodes, {"id": "end", "type": "end"}],
                       edges=edges, **kw)


def build(tmp_path, monkeypatch, processes, plan):
    proj = make_project(tmp_path, monkeypatch, processes=[(p, {}) for p in processes])
    b, cfg = make_bundle(proj, plan)
    bmod.freeze(b, cfg)
    return b


DIAMOND = proc("diamond", [T("a"), {"id": "g", "type": "gateway", "outcomes": ["x", "y"]}, T("bx"), T("by"), T("join")],
               [{"from": "start", "to": "a"}, {"from": "a", "to": "g"},
                {"from": "g", "to": "bx", "outcome": "x"}, {"from": "g", "to": "by", "outcome": "y"},
                {"from": "bx", "to": "join"}, {"from": "by", "to": "join"}, {"from": "join", "to": "end"}])


def test_catalog_ships_valid_replaceable_processes():
    for pid in ("planning-review", "research"):
        d = SKILL / "processes" / pid
        doc = validate_process(load_yaml(d / "process.yaml"), pid)
        gmod.validate_process_topology(doc, pid)
        for f in ("index.md", "log.md", "context.md"):
            assert (d / f).is_file(), (pid, f)
        for n in doc["nodes"]:
            role = (n.get("executor") or {}).get("role")
            if role:
                assert (d / role).is_file(), role
    pr = load_yaml(SKILL / "processes/planning-review/process.yaml")
    assert pr["kind"] == "review" and any(n["type"] == "gate" for n in pr["nodes"])


def test_research_example_plan_builds_with_namespaced_ids(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    proj = tmp_path / "proj"
    proj.mkdir()
    cfg = cfgmod.resolve(proj)
    b = bmod.new_bundle(cfg, "example-research-plan", "x", "y")
    (b.path / "plan.yaml").write_text((SKILL / "processes/research/examples/plan-with-research.yaml").read_text())
    bmod.freeze(b, cfg)
    assert b.validate()["valid"], b.validate()
    g = gmod.build_product_graph(b)
    assert "research/retrieve" in g.nodes and "research/package" in g.nodes
    assert g.nodes["research/retrieve"].params == {"question": yaml.safe_load(
        (b.path / "plan.yaml").read_text())["steps"][0]["params"]["question"], "min_sources": 3}
    assert {(e.src, e.dst) for e in g.preds("decide")} == {("research/end", "decide")}
    rg = gmod.build_review_graph(b)
    assert "review/approval" in rg.nodes and rg.nodes["review/approval"].kind == "gate"


def test_repeated_instances_have_separate_nodes(tmp_path, monkeypatch):
    plan = plan_doc(steps=[{"id": "one", "title": "1", "type": "process", "process": "diamond"},
                           {"id": "two", "title": "2", "type": "process", "process": "diamond", "depends_on": ["one"]}])
    b = build(tmp_path, monkeypatch, [DIAMOND], plan)
    g = gmod.build_product_graph(b)
    assert "one/a" in g.nodes and "two/a" in g.nodes
    assert {(e.src, e.dst) for e in g.preds("two/start")} == {("one/end", "two/start")}


def test_subprocess_expansion_and_param_binding(tmp_path, monkeypatch):
    inner = proc("inner", [T("w")], [{"from": "start", "to": "w"}, {"from": "w", "to": "end"}],
                 parameters={"topic": {"type": "string", "required": True}})
    outer = proc("outer", [{"id": "sub", "type": "subprocess", "process": "inner", "params": {"topic": "${subject}"}}],
                 [{"from": "start", "to": "sub"}, {"from": "sub", "to": "end"}],
                 parameters={"subject": {"type": "string", "required": True}})
    plan = plan_doc(steps=[{"id": "p", "title": "p", "type": "process", "process": "outer", "params": {"subject": "cats"}}])
    b = build(tmp_path, monkeypatch, [inner, outer], plan)
    g = gmod.build_product_graph(b)
    assert g.nodes["p/sub/w"].params == {"topic": "cats"}
    assert {(e.src, e.dst) for e in g.preds("p/sub/start")} == {("p/start", "p/sub/start")}
    assert {(e.src, e.dst) for e in g.succs("p/sub/end")} == {("p/sub/end", "p/end")}


def test_typed_param_violation(tmp_path, monkeypatch):
    research_like = proc("rl", [T("w")], [{"from": "start", "to": "w"}, {"from": "w", "to": "end"}],
                         parameters={"question": {"type": "string", "required": True}})
    plan = plan_doc(steps=[{"id": "p", "title": "p", "type": "process", "process": "rl", "params": {"question": 4}}])
    proj = make_project(tmp_path, monkeypatch, processes=[(research_like, {})])
    b, cfg = make_bundle(proj, plan)
    bmod.freeze(b, cfg)
    v = b.validate()
    assert not v["valid"] and "expected string" in v["problems"][0]["message"]


def test_diamond_selected_arm_only_and_join_once(tmp_path, monkeypatch):
    plan = plan_doc(steps=[{"id": "d", "title": "d", "type": "process", "process": "diamond"}])
    b = build(tmp_path, monkeypatch, [DIAMOND], plan)
    g = gmod.build_product_graph(b)
    st = {n: {"state": "pending"} for n in g.nodes}
    for n in ("d/start", "d/a"):
        st[n] = {"state": "succeeded"}
    st["d/g"] = {"state": "succeeded", "selection": "x"}
    assert gmod.classify(g, "d/bx", st) == "ready"
    assert gmod.classify(g, "d/by", st) == "skip"
    st["d/by"] = {"state": "skipped"}
    assert gmod.classify(g, "d/join", st) == "waiting"
    st["d/bx"] = {"state": "succeeded"}
    assert gmod.classify(g, "d/join", st) == "ready"
    st["d/bx"] = {"state": "failed"}
    assert gmod.classify(g, "d/join", st) == "blocked"


def test_skip_propagates_through_unselected_chain(tmp_path, monkeypatch):
    p = proc("chain", [{"id": "g", "type": "gateway", "outcomes": ["x", "y"]}, T("x1"), T("x2"), T("y1"), T("j")],
             [{"from": "start", "to": "g"}, {"from": "g", "to": "x1", "outcome": "x"}, {"from": "x1", "to": "x2"},
              {"from": "g", "to": "y1", "outcome": "y"}, {"from": "x2", "to": "j"}, {"from": "y1", "to": "j"},
              {"from": "j", "to": "end"}])
    b = build(tmp_path, monkeypatch, [p], plan_doc(steps=[{"id": "c", "title": "c", "type": "process", "process": "chain"}]))
    g = gmod.build_product_graph(b)
    st = {n: {"state": "pending"} for n in g.nodes}
    st["c/start"] = {"state": "succeeded"}
    st["c/g"] = {"state": "succeeded", "selection": "y"}
    assert gmod.classify(g, "c/x1", st) == "skip"
    st["c/x1"] = {"state": "skipped"}
    assert gmod.classify(g, "c/x2", st) == "skip"


@pytest.mark.parametrize("nodes,edges,needle", [
    ([T("a"), T("b")], [{"from": "start", "to": "a"}, {"from": "a", "to": "b"}, {"from": "b", "to": "a"},
                        {"from": "b", "to": "end"}], "cycle"),
    ([T("a"), T("orphan")], [{"from": "start", "to": "a"}, {"from": "a", "to": "end"},
                             {"from": "orphan", "to": "end"}], "unreachable from start"),
    ([T("a"), T("dead")], [{"from": "start", "to": "a"}, {"from": "a", "to": "end"},
                           {"from": "a", "to": "dead"}], "cannot reach end"),
    ([T("a")], [{"from": "start", "to": "a"}, {"from": "a", "to": "ghost"}], "unknown node 'ghost'"),
    ([{"id": "g", "type": "gateway", "outcomes": ["x"]}], [{"from": "start", "to": "g"}, {"from": "g", "to": "end"}],
     "has no outcome"),
    ([{"id": "g", "type": "gateway", "outcomes": ["x"]}],
     [{"from": "start", "to": "g"}, {"from": "g", "to": "end", "outcome": "z"}], "not declared"),
    ([T("a")], [{"from": "start", "to": "a", "outcome": "x"}, {"from": "a", "to": "end"}], "declares an outcome"),
    ([{"id": "h", "type": "gate"}, T("a")], [{"from": "start", "to": "h"}, {"from": "h", "to": "a", "outcome": "approve"},
                                            {"from": "h", "to": "end"}, {"from": "a", "to": "end"}], "mixes"),
])
def test_invalid_topologies(tmp_path, monkeypatch, nodes, edges, needle):
    p = proc("bad", nodes, edges)
    b = build_unfrozen_ok(tmp_path, monkeypatch, p)
    v = b.validate()
    assert not v["valid"] and needle in v["problems"][0]["message"], v


def build_unfrozen_ok(tmp_path, monkeypatch, p):
    return build(tmp_path, monkeypatch, [p], plan_doc(steps=[{"id": "s", "title": "s", "type": "process", "process": p["id"]}]))


def test_two_ends_rejected(tmp_path, monkeypatch):
    p = process_doc("ends", nodes=[{"id": "start", "type": "start"}, {"id": "e1", "type": "end"}, {"id": "e2", "type": "end"}],
                    edges=[{"from": "start", "to": "e1"}, {"from": "start", "to": "e2"}])
    v = build_unfrozen_ok(tmp_path, monkeypatch, p).validate()
    assert "exactly one start and one end" in v["problems"][0]["message"]


def test_ambiguous_mixed_join_rejected(tmp_path, monkeypatch):
    p = proc("mixed", [T("d"), {"id": "g", "type": "gateway", "outcomes": ["x", "y"]}, T("bx"), T("n")],
             [{"from": "start", "to": "d"}, {"from": "start", "to": "g"}, {"from": "g", "to": "bx", "outcome": "x"},
              {"from": "g", "to": "end", "outcome": "y"}, {"from": "bx", "to": "n"}, {"from": "d", "to": "n"},
              {"from": "n", "to": "end"}, {"from": "d", "to": "end"}])
    v = build_unfrozen_ok(tmp_path, monkeypatch, p).validate()
    assert not v["valid"] and "conditional on gateway" in v["problems"][0]["message"]


def test_plan_level_cycle_and_mixed_step_join(tmp_path, monkeypatch):
    plan = plan_doc(steps=[
        {"id": "a", "title": "a", "type": "task", "executor": AGENT, "depends_on": ["b"]},
        {"id": "b", "title": "b", "type": "task", "executor": AGENT, "depends_on": ["a"]}])
    proj = make_project(tmp_path, monkeypatch)
    b, cfg = make_bundle(proj, plan)
    bmod.freeze(b, cfg)
    assert "cycle" in b.validate()["problems"][0]["message"]


def test_review_phase_script_must_use_bundle_cwd(tmp_path, monkeypatch):
    review = proc("test-review", [{"id": "s", "type": "task", "executor": {"kind": "script", "argv": ["true"], "cwd": "repo"}},
                                  {"id": "ok", "type": "gate"}],
                  [{"from": "start", "to": "s"}, {"from": "s", "to": "ok"}, {"from": "ok", "to": "end"}], kind="review")
    proj = make_project(tmp_path, monkeypatch, review=review)
    b, cfg = make_bundle(proj, plan_doc())
    bmod.freeze(b, cfg)
    assert "review-phase scripts must use cwd: bundle" in b.validate()["problems"][0]["message"]


def test_project_and_user_replacements_of_catalog_processes(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    proj = tmp_path / "proj"
    custom_review = proc("planning-review", [{"id": "only-human", "type": "gate"}],
                         [{"from": "start", "to": "only-human"}, {"from": "only-human", "to": "end"}], kind="review")
    write_process(proj / ".momotron/processes/planning-review", custom_review)
    write_json(tmp_path / "xdg/momotron/config.json",
               {"processes": {"research": proc("research", [T("quick")],
                                               [{"from": "start", "to": "quick"}, {"from": "quick", "to": "end"}])}})
    cfg = cfgmod.resolve(proj)
    b = bmod.new_bundle(cfg, "p", "t", "o")
    (b.path / "plan.yaml").write_text(yaml.safe_dump(plan_doc("p", steps=[
        {"id": "r", "title": "r", "type": "process", "process": "research"}], review_process="planning-review")))
    out = bmod.freeze(b, cfg)
    assert out["review_process"] == "planning-review"
    closure = b.closure()
    assert closure is not None
    assert closure["processes"]["planning-review"]["source"]["tier"] == "project"
    assert closure["processes"]["research"]["source"]["origin"] == "user:inline"
    assert set(gmod.build_review_graph(b).nodes) == {"review/start", "review/only-human", "review/end"}
    assert "r/quick" in gmod.build_product_graph(b).nodes


def test_check_citations_script(tmp_path):
    script = SKILL / "processes/research/scripts/check_citations.py"
    art = tmp_path / "art"
    art.mkdir()

    def run(n):
        return subprocess.run([sys.executable, script, art, str(n)], capture_output=True, text=True)

    assert run(1).returncode == 1  # no report
    (art / "report.md").write_text("Claim [1] and [2].\n\n## Sources\n- [1] a\n")
    r = run(2)
    assert r.returncode == 1 and "cited but not listed: ['2']" in r.stdout
    (art / "report.md").write_text("Claim [1] and [2].\n\n## Sources\n- [1] a\n- [2] b\n")
    assert run(2).returncode == 0 and run(3).returncode == 1
