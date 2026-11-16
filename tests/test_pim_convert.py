"""YAML → PIM EDN conversion and the converted fixtures (edn-native-pim P7)."""

from __future__ import annotations

import pytest
import yaml
from helpers import plan_doc, process_doc
from momotron_lib import pim_convert as C
from momotron_lib.errors import MomoError
from momotron_lib.schema import validate_plan, validate_process
from pim_helpers import PLAN_EDN, PLAN_YAML, PROCESS_EDN, PROCESS_YAML

pytestmark = pytest.mark.req("REQ-MOMO-005")


def test_yaml_originals_are_kept_as_regression_evidence():
    assert validate_process(yaml.safe_load(PROCESS_YAML.read_text()), "p")["id"] == "research"
    assert validate_plan(yaml.safe_load(PLAN_YAML.read_text()), "p")["id"] == "example-research-plan"
    assert PROCESS_EDN.is_file() and PLAN_EDN.is_file()


@pytest.mark.pim
def test_converted_yaml_is_semantically_the_edn_fixture(pim_binding, tmp_path):
    from momotron_lib import pim_backend as PB

    text, gaps, notes = C.process_to_edn(yaml.safe_load(PROCESS_YAML.read_text()), namespace="research-process")
    assert gaps == [] and [n["field"] for n in notes] == ["parameters"]
    (tmp_path / "p.edn").write_text(text)
    assert PB.validate(tmp_path / "p.edn")["semantic_sha256"] == PB.validate(PROCESS_EDN)["semantic_sha256"]

    text, gaps, notes = C.plan_to_edn(yaml.safe_load(PLAN_YAML.read_text()))
    assert gaps == [] and {n["field"] for n in notes} == {"review_process", "criteria", "process"}
    (tmp_path / "plan.edn").write_text(text)
    assert PB.validate(tmp_path / "plan.edn")["semantic_sha256"] == PB.validate(PLAN_EDN)["semantic_sha256"]


@pytest.mark.pim
def test_fixtures_map_every_field(pim_binding, tmp_path):
    from momotron_lib import pim_backend as PB

    PB.doc("instantiate", PLAN_EDN, tmp_path / "plan.inst.edn")
    show = lambda a: PB.doc("show", tmp_path / "plan.inst.edn", a)["node"]  # noqa: E731
    epic = show("example-research-plan")
    assert epic["kind"] == "epic"
    assert epic["props"]["objective"].startswith("Pick a storage engine")
    assert epic["props"]["review_process"] == "planning-review"
    assert epic["props"]["criteria"] == [{"id": "c1", "text": "Decision cites the research report",
                                          "verified_by": ["decide"]}]
    research, decide = show("research")["props"], show("decide")["props"]
    assert research["process"] == "research" and research["params"]["min_sources"] == 3
    assert decide["executor"] == {"kind": "agent", "role": "worker"}
    assert decide["checks"] == [{"argv": ["test", "-s", "{artifacts}/decision.md"]}]
    assert {e["type"] for e in show("decide")["edges_out"]} == {"blocks", "parent-child"}

    PB.doc("instantiate", PROCESS_EDN, tmp_path / "proc.inst.edn")
    pshow = lambda a: PB.doc("show", tmp_path / "proc.inst.edn", a)["node"]  # noqa: E731
    src = yaml.safe_load(PROCESS_YAML.read_text())
    proc = pshow("research")["props"]
    for k in ("title", "version", "kind", "description", "outputs"):
        assert proc[k] == src[k], k
    assert proc["parameters"]["min_sources"] == {"type": "integer", "default": 3,
                                                 "description": "Minimum independent sources to cite."}
    kinds = {"start": "start-event", "end": "end-event", "task": "task", "gateway": "exclusive-gateway"}
    for n in src["nodes"]:
        node = pshow(f"research/{n['id']}")
        assert node["kind"] == kinds[n["type"]]
        for k in ("title", "description", "executor", "outputs", "rework", "checks", "outcomes", "default"):
            if k in n:
                assert node["props"][k] == n[k], (n["id"], k)


def test_gaps_are_reported_not_dropped():
    plan = plan_doc(steps=[
        {"id": "s1", "title": "t", "type": "task", "executor": {"kind": "agent", "role": "worker"}},
        {"id": "ok", "title": "gate", "type": "gate", "depends_on": ["s1"]},
    ])
    _, gaps, _ = C.plan_to_edn(plan)
    assert gaps == [{"path": "plan-a.steps.ok", "field": "type",
                     "reason": "human approval gate (approve/reject) is outside the bounded profile"}]
    with pytest.raises(MomoError) as ei:
        C.require_no_gaps(gaps, "plan.yaml")
    assert ei.value.code == "pim-gap" and ei.value.detail["gaps"] == gaps

    proc = process_doc(
        "rev",
        nodes=[{"id": "start", "type": "start"},
               {"id": "sub", "type": "subprocess", "process": "other"},
               {"id": "approve", "type": "gate", "outcomes": ["approve", "reject"]},
               {"id": "draft", "type": "task", "executor": {"kind": "builtin", "op": "x"}, "candidate": "stage"},
               {"id": "end", "type": "end"}],
        edges=[], kind="review", approval_gate="approve",
    )
    _, gaps, _ = C.process_to_edn(proc)
    assert {(g["path"], g["field"]) for g in gaps} == {
        ("rev.approval_gate", "approval_gate"), ("rev.kind", "kind"),
        ("rev.nodes.sub", "type"), ("rev.nodes.approve", "type"),
        ("rev.nodes.draft.executor", "executor"), ("rev.nodes.draft.candidate", "candidate"),
    }


def test_edn_writer():
    assert C.edn({"a": [1, 2.5, True, None], "log tail": "q\"\n"}) == '{:a [1 2.5 true nil] "log tail" "q\\"\\n"}'
    assert C.edn(C.Keyword("accept")) == ":accept"
    with pytest.raises(MomoError):
        C.edn(float("nan"))
    with pytest.raises(MomoError):
        C.plan_to_edn(plan_doc(pid="9bad"))


def test_cli_convert(run_cli, tmp_path):
    out = tmp_path / "research.edn"
    code, env = run_cli("pim", "convert", PROCESS_YAML, "--out", out)
    assert code == 0 and out.read_text().startswith(";; Momotron process 'research'")
    bad = tmp_path / "plan.yaml"
    bad.write_text(yaml.safe_dump(plan_doc(steps=[{"id": "g", "title": "g", "type": "gate"}])))
    code, env = run_cli("pim", "convert", bad, "--out", tmp_path / "x.edn")
    assert code == 2 and env["error"]["code"] == "pim-gap"
