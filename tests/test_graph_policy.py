# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""momotron-graph-runtime `policy`: guidance resolved into opt-in ADR and docs hooks, sealed
completion guards, distinct hook runs with evidence. Real pim binding; agents are test doubles."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from momotron_lib import graph_execute as X
from momotron_lib import graph_layout as G
from momotron_lib import graph_paths as paths
from momotron_lib import graph_planning as P
from momotron_lib import graph_policy as Y
from momotron_lib.errors import MomoError
from test_graph_layout import no_leaked_owners  # noqa: F401 - owner hygiene
from test_graph_planning import AGENTS, _cli, drive

pytestmark = pytest.mark.req("REQ-MOMO-029")

pytestmark = pytest.mark.pim

PLAN = """(pim {:format :pim/document :version 1 :role :definition :id "hooks-plan"}
  (namespace work {:app issue}
    (epic e1 {:title "Storage engine" E1_PROPS})
    (epic e2 {:title "Query API" E2_PROPS})
    (epic e3 {:title "Reporting" E3_PROPS})
    (issue t1 {:title "Write the engine"}) (issue t2 {:title "Write the API"}) (issue t3 {:title "Write reports"})
    (contains c1 e1 t1) (contains c2 e2 t2) (contains c3 e3 t3)
    (depends-on d1 e3 e1)))
"""
ADR = {"index": "docs/adr/README.md", "adr_dir": "docs/adr"}
DOCS = {"index": "docs/guides/INDEX.md", "root": "docs/guides"}


def plan_text(e1="", e2="", e3="") -> str:
    return PLAN.replace("E1_PROPS", e1).replace("E2_PROPS", e2).replace("E3_PROPS", e3)


def policy(*rules) -> dict:
    return {"schema": "momotron-policy/1", "rules": list(rules)}


def rule(rid, hook, strength, **kw) -> dict:
    params = ADR if hook == "adr-sync" else DOCS
    return {
        "id": rid,
        "hook": hook,
        "strength": strength,
        "scope": "repo",
        "select": {"kind": "epic"},
        "params": params,
        "text": f"{hook} at epic boundaries",
        "rationale": "keep records current",
        **kw,
    }


@pytest.fixture
def workspace(tmp_path) -> Path:
    ws = tmp_path / "target repo"
    (ws / "docs" / "adr").mkdir(parents=True)
    (ws / "docs" / "guides").mkdir(parents=True)
    (ws / "docs/adr/0001-first.md").write_text("# 0001 First\n\nStatus: accepted\n")
    (ws / "docs/adr/README.md").write_text("# ADRs\n\n- [0001](0001-first.md)\n")
    (ws / "docs/guides/INDEX.md").write_text("# Guides\n\n- [Start](start.md)\n")
    (ws / "docs/guides/start.md").write_text("# Start\n")
    return ws


@pytest.fixture
def setup(pim_binding, tmp_path):
    made = []

    def make(text, pol):
        project = tmp_path / "policy project"
        (project / ".momotron").mkdir(parents=True, exist_ok=True)
        (project / ".momotron" / "policy.json").write_text(json.dumps(pol))
        pd = G.create_plan(project, "hooks")
        pd.plan_file.write_text(text)
        run = pd.run(G.start(pd, pim_binding)["run_id"])
        cm = G.open_store(pim_binding, run.plan, run.store_dir)
        made.append(cm)
        pl = P.Planner(run, pim_binding, cm.__enter__())
        return pl, Y.Policy(pl)

    yield make
    for cm in made:
        cm.__exit__(None, None, None)


def test_resolve_reuses_legacy_absolute_policy_sources_in_decisions_and_gates(setup, workspace, monkeypatch):
    guidance = policy(rule("docs", "docs-sync", "should"))
    guidance["gates"] = [{"id": "gate", "select": {"alias": "t1"}}]
    pl, pol = setup(plan_text(), guidance)
    assert drive(pl, AGENTS)["state"] == "validated"
    policy_file = pl.run.plan.path.parents[2] / Y.POLICY_FILE
    with monkeypatch.context() as old:
        old.setattr(paths, "record_path", lambda name, bases: str(name))
        legacy = pol.resolve()["resolution"]
    assert legacy["decisions"][0]["source"]["source"] == str(policy_file)
    assert legacy["gates"][0]["source"]["source"] == str(policy_file)
    assert pol.resolve()["resolution"]["id"] == legacy["id"]
    assert len(pol.resolutions()) == 1

    ctl = X.Controller(pl, workspace, None)
    ctl.controller_step()
    assert len(pol.resolutions()) == 1
    assert not [a for a in ctl.attempts() if a.get("hook") in Y.HOOKS]


def compare(entries: dict):
    """A hook agent double: per (hook, owner) an update entry, or no-change."""

    def agent(packet):
        e = entries.get((packet["hook"], packet["owner"]))
        if e is None:
            return {
                "status": "succeeded",
                "outputs": {
                    "route": "no-change",
                    "decision": "no user-visible change",
                    "evidence": [f"compared {packet['owner']}"],
                },
            }
        return {
            "status": "succeeded",
            "outputs": {
                "route": "update",
                "decision": f"record {e[0]}",
                "key": e[0],
                "text": e[1],
                "evidence": ["decision log"],
            },
        }

    return agent


def test_selected_hooks_run_distinctly_and_a_failed_hook_blocks_only_its_owner(setup, workspace, tmp_path):
    pl, pol = setup(
        plan_text(e1=':hooks {:docs-sync "include"}', e3=':hooks {:adr-sync "exclude"}'),
        policy(rule("adr-epics", "adr-sync", "should"), rule("docs-optional", "docs-sync", "may")),
    )
    assert drive(pl, AGENTS)["state"] == "validated"
    res = pol.resolve()
    assert res["result"] == "ok" and res["interventions"] == []

    # why: every hook with its rule, level and source; omitted hooks with the reason
    why = pol.why()
    inc = {(d["owner"], d["hook"]): d for d in why["included"]}
    assert set(inc) == {("e1", "adr-sync"), ("e2", "adr-sync"), ("e1", "docs-sync")}
    src = inc[("e1", "adr-sync")]["source"]
    assert src["sha256"] == G.sha256_file(pl.run.plan.path.parents[2] / ".momotron/policy.json")
    assert src["source"].endswith("policy.json") and "revision" in src
    assert (inc[("e1", "adr-sync")]["rule"], inc[("e1", "adr-sync")]["level"]) == ("adr-epics", "should")
    assert (inc[("e1", "docs-sync")]["level"], inc[("e1", "docs-sync")]["plan_selection"]) == (
        "may",
        "include",
    )
    om = {(d["owner"], d["hook"]): d["reason"] for d in why["omitted"]}
    assert om[("e3", "adr-sync")] == "plan excludes it, overriding should rule adr-epics"
    assert om[("e2", "docs-sync")] == "may rule docs-optional not selected by the plan"
    # the guidance rules are in the graph with strength and scope labels
    rules = pl._call("recall", pl._h(Y.GUIDANCE_NS).run, "recall", {"scope": "repo"})["nodes"]
    assert sorted(n["props"]["rule_id"] for n in rules) == ["adr-epics", "docs-optional"]
    assert all(f"strength:{n['props']['strength']}" in n["labels"] for n in rules)

    sealed = pol.seal()["sealed"]
    assert {(s["owner"], s["hook"]) for s in sealed} == {
        ("e1", "adr-sync"),
        ("e1", "docs-sync"),
        ("e2", "adr-sync"),
        ("e3", None),
    }
    with pytest.raises(MomoError) as ei:  # pim keeps a sealed generation immutable
        pl._call(
            "guard-seal", pl._h(pol.plan_ns).guard_seal, sealed[0]["owner_id"], ["docs-sync"], plan="plan"
        )
    assert ei.value.code == "pim-conflict" and "already_sealed" in ei.value.detail["pim"]["message"]

    with pytest.raises(MomoError) as ei:  # hooks start only after the owner's work
        pol.run_hook("e2", "adr-sync", workspace, compare({}))
    assert ei.value.code == "owner-not-finished"
    for t in ("t1", "t2", "t3"):
        pol.close(t)

    agent = compare(
        {
            ("adr-sync", "e2"): ("e2", "[0001](0001-first.md) query decisions"),
            ("adr-sync", "e1"): ("e1", "[0009](0009-engine.md) storage decisions"),  # not written yet
        }
    )
    e2_adr = pol.run_hook("e2", "adr-sync", workspace, agent)
    readme_after_e2 = G.sha256_file(workspace / "docs/adr/README.md")
    e1_docs = pol.run_hook("e1", "docs-sync", workspace, agent)
    e1_adr = pol.run_hook("e1", "adr-sync", workspace, agent)
    assert (e2_adr["outcome"], e1_docs["outcome"], e1_adr["outcome"]) == (
        "succeeded",
        "succeeded",
        "exhausted",
    )
    assert len({e2_adr["run"], e1_docs["run"], e1_adr["run"]}) == 3
    assert e2_adr["definition_sha256"] == e1_adr["definition_sha256"] != e1_docs["definition_sha256"]

    ev = e2_adr["evidence"]
    assert ev["route"] == "update" and ev["tools"]["verify"]["outputs"]["ok"] is True
    assert ev["affected"]["docs/adr/README.md"] == readme_after_e2
    assert ev["sha256"] == G.sha256_file(Path(ev["file"]))
    assert e1_docs["evidence"]["route"] == "no-change" and e1_docs["evidence"]["evidence"] == ["compared e1"]
    assert e1_docs["evidence"]["tools"]["check"]["tool"] == "md-link-check"

    # only the failed hook's owner is refused, and only its dependent is not ready
    pol.close("e2")
    with pytest.raises(MomoError) as ei:
        pol.close("e1")
    assert ei.value.code == "close-guarded" and "adr-sync" in ei.value.message
    assert "e3" not in pol.ready()
    pol.close("e3")  # e3 sealed no hooks; its readiness waits on e1, its close does not

    # fix the record and retry: a new invocation attempt succeeds and the guard passes
    (workspace / "docs/adr/0009-engine.md").write_text("# 0009 Engine\n\nStatus: accepted\n")
    retry = pol.run_hook("e1", "adr-sync", workspace, agent)
    assert retry["outcome"] == "succeeded" and retry["attempt"] == 2 and retry["run"] != e1_adr["run"]
    # a retry is a new run, hence a new operation key: the one entry is rewritten, not duplicated
    lines = (workspace / "docs/adr/README.md").read_text().splitlines()
    assert len([ln for ln in lines if ln.startswith("- e1: ")]) == 1
    assert retry["evidence"]["tools"]["verify"]["outputs"]["ok"] is True
    assert pol.close("e1")["closed"] is True


def test_plan_selection_overrides_defaults_must_conflicts_and_stale_seals(setup, workspace, tmp_path):
    pl, pol = setup(
        plan_text(e2=':hooks {:docs-sync "exclude"}', e3=':hooks {:adr-sync "exclude"}'),
        policy(rule("adr-required", "adr-sync", "must"), rule("docs-default", "docs-sync", "should")),
    )
    assert drive(pl, AGENTS)["state"] == "validated"
    r1 = pol.resolve()
    why = pol.why()
    om = {(d["owner"], d["hook"]): d["reason"] for d in why["omitted"]}
    assert om == {("e2", "docs-sync"): "plan excludes it, overriding should rule docs-default"}  # override
    inc = {(d["owner"], d["hook"]): d for d in why["included"]}
    assert inc[("e3", "adr-sync")]["reason"] == "must rule adr-required (conflicts with the plan's exclude)"
    assert why["conflicts"] == [{"owner": "e3", "hook": "adr-sync", "rule": "adr-required"}]
    # the conflict is a visible, persisted intervention; sealing waits for it
    assert r1["result"] == "blocked-human"
    iv = r1["interventions"][0]
    assert (iv["hook"], iv["owner"], iv["status"], iv["generation"]) == ("policy", "e3", "open", 1)
    code, ivs = _cli(tmp_path, pl, "interventions")
    assert iv["request_id"] in {i["request_id"] for i in ivs["interventions"]}
    assert pl.next()["result"] == "blocked-human"
    with pytest.raises(MomoError) as ei:
        pol.seal()
    assert ei.value.code == "policy-conflict"
    pl.answer(iv["request_id"], 1, "revise-plan", "operator", "drop the exclude")

    # the policy edit is a plan edit: a new revision, a new resolution, and the old seal is stale
    pl.run.plan.plan_file.write_text(plan_text(e2=':hooks {:docs-sync "exclude"}'))
    r2 = pl.revise({})["revision"]
    res2 = pol.resolve()["resolution"]
    assert res2["n"] == 2 and res2["revision"] == r2["digest"] and res2["conflicts"] == []
    with pytest.raises(MomoError) as ei:
        pol.seal(1)
    assert ei.value.code == "stale-seal"
    with pytest.raises(MomoError) as ei:
        pol.seal()
    assert ei.value.code == "plan-not-validated"
    # the revised plan is validated again, in a new validation generation
    done = drive(pl, AGENTS)
    assert done["state"] == "validated" and done["subject"] == r2["digest"]
    gens = pl.status()["validation"]
    assert [(g["hook_generation"], g["status"]) for g in gens] == [(1, "accepted"), (2, "accepted")]
    assert pl.validated_subject() == r2["digest"]
    with pytest.raises(MomoError) as ei:  # execution of r2 needs its own store mount
        pol.seal()
    assert ei.value.code == "plan-not-mounted"
    # mount the validated revision (a new mount name: pim never rebinds one, ADR 0015), then seal
    m = pol.mount_revision()["mount"]
    assert (m["name"], m["digest"], m["previous"]) == ("plan-r2", r2["digest"], "plan")
    assert pol.mount_revision()["existing"] is True
    sealed = pol.seal()["sealed"]
    assert {s["plan"] for s in sealed} == {"plan-r2"}
    old_ids = {
        n["id"] for n in pl._h(pol.plan_ns).node_list()["nodes"] if "pim-mount:plan@" in str(n["labels"])
    }
    assert not old_ids & {s["owner_id"] for s in sealed}  # the seals bind the new mount's owners
    with pytest.raises(MomoError) as ei:  # the first resolution's seal is stale
        pol.seal(1)
    assert ei.value.code == "stale-seal"
    # and the revised plan executes on its mount
    from momotron_lib import graph_execute as X
    from test_graph_execute import Worker

    out = X.Controller(pl, workspace, Worker()).run_loop()
    assert out["result"] == "completed", out
    assert pol.exec_mount()["name"] == "plan-r2" and set(out["closed"]) == {
        "e1",
        "e2",
        "e3",
        "t1",
        "t2",
        "t3",
    }


def test_cli_policy_resolve_and_why(setup, tmp_path):
    pl, _ = setup(plan_text(), policy(rule("adr-epics", "adr-sync", "should")))
    code, out = _cli(tmp_path, pl, "policy-resolve")
    assert code == 0 and out["resolution"]["n"] == 1
    code, why = _cli(tmp_path, pl, "policy-why")
    assert code == 0 and {(d["owner"], d["hook"]) for d in why["included"]} == {
        ("e1", "adr-sync"),
        ("e2", "adr-sync"),
        ("e3", "adr-sync"),
    }
    code, out = _cli(tmp_path, pl, "policy-seal")
    assert code == 2 and out["error"]["code"] == "plan-not-validated"


def test_select_alias_matches_exactly_as_a_string_or_a_list():
    node = {"alias": "e", "kind": "epic", "props": {}}
    assert Y.Policy._matches({"alias": "e1"}, node) is False  # no substring match
    assert Y.Policy._matches({"alias": ["e1", "e2"]}, node) is False
    assert Y.Policy._matches({"alias": "e"}, node) is True
    assert Y.Policy._matches({"alias": ["x", "e"], "kind": "epic"}, node) is True
    assert Y.Policy._matches({"alias": "e", "kind": "task"}, node) is False


def test_a_plan_include_without_a_rule_needs_params(setup):
    pl, pol = setup(
        plan_text(e1=':hooks {:docs-sync "include"}'), policy(rule("adr-epics", "adr-sync", "should"))
    )
    with pytest.raises(MomoError) as ei:
        pol.resolve()
    assert ei.value.code == "hook-params-missing"
    assert ei.value.detail["problems"] == [
        "e1: hooks.docs-sync is included by the plan, but no policy rule supplies its required params "
        "['index', 'root']"
    ]
    assert pol.resolutions() == []  # nothing was recorded
