"""Behavioural parity: the same plan and process under the YAML path and the PIM-EDN backend.

The YAML side is Momotron's unchanged runner (freeze → test review → approve → product run);
the PIM side is ``pim_backend.Workspace`` over the converted EDN fixtures. The same fake worker
drives both, so equal dispatch sequences mean equal readiness order, routing and retries.
"""

from __future__ import annotations

import pytest
from pim_helpers import (
    Worker,
    pim_attempts,
    pim_states,
    run_pim,
    run_yaml,
    write_edn_process,
    yaml_attempts,
    yaml_plan,
    yaml_states,
)

pytestmark = [pytest.mark.req("REQ-MOMO-005"), pytest.mark.pim]

ACCEPT = ["research/retrieve", "research/assess", "research/synthesize", "research/critique",
          "research/package", "decide"]
REFINE = ["research/retrieve", "research/assess", "research/synthesize", "research/critique",
          "research/refine", "research/package", "decide"]


def both(tmp_path, monkeypatch, **kw):
    wy, wp = Worker(**kw), Worker(**kw)
    y_out, y_run, _ = run_yaml(tmp_path, monkeypatch, wy)
    p_out, ws = run_pim(tmp_path, wp)
    return (y_out, y_run, wy), (p_out, ws, wp)


@pytest.mark.parametrize(
    "route,expected,refine_state",
    [("accept", ACCEPT, "skipped"), ("refine", REFINE, "succeeded"), (None, REFINE, "succeeded")],
    ids=["accept", "refine", "default-route"],
)
def test_routes_and_ready_order_match(pim_binding, tmp_path, monkeypatch, route, expected, refine_state):
    (y_out, y_run, wy), (p_out, ws, wp) = both(tmp_path, monkeypatch, route=route)
    assert wy.seen == expected
    assert wp.seen == wy.seen  # equivalent work became ready, and was dispatched, in the same order
    assert y_out["result"] == p_out["result"] == "completed"
    ys, ps = yaml_states(y_run), pim_states(ws)
    assert ys == ps  # start/end/gateway occurrences included on both sides
    assert ps["research/refine"] == refine_state
    assert ps["research/sufficient"] == "succeeded"
    # The gateway's selection is PIM's, from critique's outputs.route (else :default).
    show = ws.run_show("research", ws.provenance()[0]["run"]["id"])
    gw = next(o for o in show["occurrences"] if o["element"] == "research/sufficient")
    assert gw["selection"] == y_run["nodes"]["research/sufficient"]["selection"] == (route or "refine")


def test_checks_gate_success(pim_binding, tmp_path, monkeypatch):
    """package reports success without report.md: the citation check fails, so both backends
    retry it (rework max_cycles defaults to 1) and accept the second attempt."""
    (y_out, y_run, wy), (p_out, ws, wp) = both(tmp_path, monkeypatch, no_report=1)
    assert wp.seen == wy.seen
    assert wy.seen.count("research/package") == 2
    assert y_out["result"] == p_out["result"] == "completed"
    assert yaml_attempts(y_run) == pim_attempts(ws)
    show = ws.run_show("research", ws.provenance()[0]["run"]["id"])
    pkg = next(o for o in show["occurrences"] if o["element"] == "research/package")
    assert [a["status"] for a in pkg["attempts"]] == ["failed", "succeeded"]
    assert "checks failed" in pkg["attempts"][0]["reason"]
    assert pkg["attempts"][1]["result"]["checks"][0] == {"name": "citations", "exit": 0, "passed": True}


def test_process_retries_are_bounded(pim_binding, tmp_path, monkeypatch):
    """retrieve always fails: rework.max_cycles 2 → three attempts, then blocked for a human."""
    (y_out, y_run, wy), (p_out, ws, wp) = both(tmp_path, monkeypatch, fail={"research/retrieve": 99})
    assert wy.seen == wp.seen == ["research/retrieve"] * 3
    assert y_out["result"] == p_out["result"] == "blocked-human"
    assert y_out["blocked"] == p_out["blocked"] == ["research/retrieve"]
    assert yaml_attempts(y_run) == pim_attempts(ws) == {"research/retrieve": 3}
    assert pim_states(ws)["research/retrieve"] == y_run["nodes"]["research/retrieve"]["state"] == "blocked"


def test_plan_task_checks_and_retries_match(pim_binding, tmp_path, monkeypatch):
    (y_out, y_run, wy), (p_out, ws, wp) = both(tmp_path, monkeypatch, no_decision=1)
    assert wp.seen == wy.seen and wy.seen.count("decide") == 2
    assert y_out["result"] == p_out["result"] == "completed"
    assert yaml_attempts(y_run) == pim_attempts(ws)


def test_plan_task_retries_are_bounded(pim_binding, tmp_path, monkeypatch):
    (y_out, y_run, wy), (p_out, ws, wp) = both(tmp_path, monkeypatch, fail={"decide": 99})
    assert wp.seen == wy.seen and wy.seen.count("decide") == 2
    assert y_out["result"] == p_out["result"] == "blocked-human"
    assert y_out["blocked"] == p_out["blocked"] == ["decide"]
    assert pim_states(ws)["decide"] == "blocked"


def test_packets_carry_equivalent_execution_context(pim_binding, tmp_path, monkeypatch):
    (_, _, wy), (_, _, wp) = both(tmp_path, monkeypatch)
    for py, pp in zip(wy.packets, wp.packets, strict=True):
        assert py["node"]["id"] == pp["node"]["id"]
        for k in ("title", "description", "params", "outputs", "process"):
            assert py["node"][k] == pp["node"][k], (py["node"]["id"], k)
        assert py["checks"] == pp["checks"]
        assert (py["role"]["text"] is None) == (pp["role"]["text"] is None)
    pkg = next(p for p in wp.packets if p["node"]["id"] == "research/package")
    assert pkg["node"]["params"] == {
        "question": "Which embedded storage engines suit an append-heavy event log?", "min_sources": 3}
    assert pkg["dependency_outputs"]["research/retrieve"]["outputs"] == {"node": "research/retrieve"}
    decide = next(p for p in wp.packets if p["node"]["id"] == "decide")
    assert decide["dependency_outputs"]["research/package"]["outputs"] == {"report": "report.md"}


def test_independent_steps_have_equal_ready_sets(pim_binding, tmp_path, monkeypatch):
    """Two independent steps then a join. The ready *sets* match at every stage. Dispatch order
    within one ready set differs by design: YAML takes declaration order, PIM's ready list is
    alias-ordered (a recorded interpretation, not a parity claim)."""
    agent = {"kind": "agent", "role": "worker"}
    steps = [
        {"id": "zeta", "title": "z", "type": "task", "executor": agent},
        {"id": "alpha", "title": "a", "type": "task", "executor": agent},
        {"id": "join", "title": "j", "type": "task", "executor": agent, "depends_on": ["zeta", "alpha"]},
    ]
    from momotron_lib.pim_convert import plan_to_edn

    wy, wp = Worker(), Worker()
    run_yaml(tmp_path, monkeypatch, wy, plan=yaml_plan(steps))
    edn_path = tmp_path / "plan.edn"
    edn_path.write_text(plan_to_edn({"id": "example-research-plan", "title": "A plan",
                                     "objective": "Do it", "steps": steps})[0])
    p_out, ws = run_pim(tmp_path, wp, plan_edn=edn_path, process_dirs={})
    assert wy.seen == ["zeta", "alpha", "join"]
    assert wp.seen == ["alpha", "zeta", "join"]
    assert set(wy.seen[:2]) == set(wp.seen[:2]) and wy.seen[2] == wp.seen[2] == "join"
    assert p_out["result"] == "completed"


def test_converted_diamond_process_matches(pim_binding, tmp_path, monkeypatch):
    """A process converted by `momotron pim convert` behaves as its YAML source: the selected
    arm runs once, the other is skipped, and the join runs."""
    from helpers import process_doc

    agent = {"kind": "agent", "role": "worker"}
    diamond = process_doc(
        "diamond",
        nodes=[{"id": "start", "type": "start"},
               {"id": "a", "type": "task", "executor": agent},
               {"id": "g", "type": "gateway", "outcomes": ["x", "y"], "default": "y"},
               {"id": "bx", "type": "task", "executor": agent},
               {"id": "by", "type": "task", "executor": agent},
               {"id": "join", "type": "task", "executor": agent},
               {"id": "end", "type": "end"}],
        edges=[{"from": "start", "to": "a"}, {"from": "a", "to": "g"},
               {"from": "g", "to": "bx", "outcome": "x"}, {"from": "g", "to": "by", "outcome": "y"},
               {"from": "bx", "to": "join"}, {"from": "by", "to": "join"}, {"from": "join", "to": "end"}],
    )
    pdir = write_edn_process(tmp_path / "procs" / "diamond", diamond)
    steps = [{"id": "d", "title": "d", "type": "process", "process": "diamond"}]
    from momotron_lib.pim_convert import plan_to_edn

    class Route(Worker):
        def __call__(self, p):
            out = super().__call__(p)
            if p["node"]["id"] == "d/a":
                out["outputs"] = {"route": "x"}
            return out

    wy, wp = Route(), Route()
    y_out, y_run, _ = run_yaml(tmp_path, monkeypatch, wy, plan=yaml_plan(steps), processes=[(diamond, {})])
    edn_path = tmp_path / "plan.edn"
    edn_path.write_text(plan_to_edn({"id": "example-research-plan", "title": "A plan",
                                     "objective": "Do it", "steps": steps})[0])
    p_out, ws = run_pim(tmp_path, wp, plan_edn=edn_path, process_dirs={"diamond": pdir})
    assert wy.seen == wp.seen == ["d/a", "d/bx", "d/join"]
    assert y_out["result"] == p_out["result"] == "completed"
    assert yaml_states(y_run) == pim_states(ws)
