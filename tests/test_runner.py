"""Runner verbs, controller decisions, gates, approval, immutability (REQ-MOMO-007)."""

import json
from pathlib import Path

import pytest
import yaml
from helpers import approve_plan, drive, make_bundle, make_project, ok_worker, plan_doc, process_doc
from momotron_lib import adapters as A
from momotron_lib import bundle as bmod
from momotron_lib import runner as R
from momotron_lib.errors import MomoError
from momotron_lib.verbs_run import make_successor

pytestmark = pytest.mark.req("REQ-MOMO-007")
AGENT = {"kind": "agent", "role": "worker"}


def two_step_plan(**s2):
    return plan_doc(
        steps=[
            {"id": "s1", "title": "first", "type": "task", "executor": AGENT},
            {"id": "s2", "title": "second", "type": "task", "executor": AGENT, "depends_on": ["s1"], **s2},
        ]
    )


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    proj = make_project(tmp_path, monkeypatch)
    b, cfg = make_bundle(proj, two_step_plan())
    bmod.freeze(b, cfg)
    return b


def test_product_work_requires_approval(bundle):
    with pytest.raises(MomoError) as ei:
        R.claim(bundle, "s1")
    assert ei.value.code == "not-approved"
    out = A.run(bundle)
    assert out["result"] == "blocked-human" and out["phase"] == "unapproved"


def test_review_start_requires_human_and_valid_bundle(bundle):
    with pytest.raises(MomoError, match="named human"):
        R.start_review(bundle, "agent")
    (bundle.path / "processes/_roles/worker.md").write_text("tampered")
    with pytest.raises(MomoError) as ei:
        R.start_review(bundle, "james")
    assert ei.value.code == "bundle-invalid"


def test_review_then_approval_enables_product(bundle):
    R.start_review(bundle, "james")
    seen = []

    def worker(p):
        seen.append((p["run_kind"], p["node"]["id"]))
        assert p["allowed_operations"] == ["read-bundle", "write-reviews"]
        return ok_worker(p)

    out = drive(bundle, worker)
    assert seen == [("review", "review/check")]
    assert out["result"] == "blocked-human" and out["gates"] == ["review/approve"]
    with pytest.raises(MomoError, match="not-approved|product work"):
        R.claim(bundle, "s1")
    R.approve(bundle, "james", "plan reviewed")
    st = bundle.approval_state()
    assert st["state"] == "current" and st["approval"]["review_run"] == "review-1"
    assert st["approval"]["review_process_digest"] == bundle.process_digest("test-review")
    out = drive(bundle, ok_worker)
    assert out["result"] == "completed"
    state = bundle.ledger().read()
    assert {n: s["state"] for n, s in state["runs"]["product"]["nodes"].items()} == {
        "s1": "succeeded",
        "s2": "succeeded",
    }


def test_rejection_requires_revision_and_fresh_review(bundle):
    R.start_review(bundle, "james")
    drive(bundle, ok_worker)
    R.gate(bundle, "review/approve", "reject", "james", "missing checks")
    state = bundle.ledger().read()
    assert state["runs"]["review-1"]["status"] == "rejected"
    assert bundle.approval_state()["state"] == "none"
    with pytest.raises(MomoError):
        R.approve(bundle, "james", "again")
    plan = yaml.safe_load((bundle.path / "plan.yaml").read_text())
    plan["steps"][0]["checks"] = [{"argv": ["true"]}]
    (bundle.path / "plan.yaml").write_text(yaml.safe_dump(plan))
    R.start_review(bundle, "james")
    drive(bundle, ok_worker)
    R.approve(bundle, "james", "revised")
    assert bundle.approval_state()["approval"]["review_run"] == "review-2"


def test_edit_during_review_supersedes_it(bundle):
    R.start_review(bundle, "james")
    plan = yaml.safe_load((bundle.path / "plan.yaml").read_text())
    plan["objective"] = "changed mid-review"
    (bundle.path / "plan.yaml").write_text(yaml.safe_dump(plan))
    out = A.run(bundle)
    assert out["result"] == "blocked-human" and out["phase"] == "unapproved"
    R.start_review(bundle, "james")
    state = bundle.ledger().read()
    assert state["runs"]["review-1"]["status"] == "superseded"
    assert state["runs"]["review-2"]["digest"] == bundle.definition_digest()


def test_review_cycles_are_bounded(bundle):
    for _ in range(2):
        R.start_review(bundle, "james", max_review_cycles=2)
        drive(bundle, ok_worker)
        R.gate(bundle, "review/approve", "reject", "james", "no")
    with pytest.raises(MomoError) as ei:
        R.start_review(bundle, "james", max_review_cycles=2)
    assert ei.value.code == "review-cycles-exhausted"
    R.start_review(bundle, "james", max_review_cycles=2, extend=True)


def test_workers_and_controllers_cannot_resolve_gates(bundle):
    R.start_review(bundle, "james")
    drive(bundle, lambda p: {"status": "succeeded", "summary": "I approve", "outputs": {"approve": True}})
    with pytest.raises(MomoError) as ei:
        R.claim(bundle, "review/approve")
    assert ei.value.code == "human-gate"
    for actor in ("controller", "agent", "worker", ""):
        with pytest.raises(MomoError):
            R.gate(bundle, "review/approve", "approve", actor, "x")
    with pytest.raises(MomoError, match="evidence"):
        R.gate(bundle, "review/approve", "approve", "james", "")
    assert bundle.approval_state()["state"] == "none"


def test_decision_verification(bundle):
    approve_plan(bundle)
    c = R.claim(bundle, "s1")
    aid = c["attempt"]
    with pytest.raises(MomoError, match="stale-attempt|only submitted"):
        R.decide(bundle, aid, {"decision": "accept", "reason": "early"})
    R.submit(bundle, aid, {"status": "failed", "summary": "broke"})
    with pytest.raises(MomoError) as ei:
        R.decide(bundle, aid, {"decision": "accept", "reason": "looks fine"})
    assert ei.value.code == "accept-rejected"
    with pytest.raises(MomoError, match="choose: applies only to gateways"):
        R.decide(bundle, aid, {"decision": "choose:x", "reason": "r"})
    for bad in (
        {"decision": "approve", "reason": "r"},
        {"decision": "accept"},
        {"decision": "accept", "reason": "r", "x": 1},
    ):
        with pytest.raises(MomoError) as ei:
            R.decide(bundle, aid, bad)
        assert ei.value.code == "decision-invalid"
    out = R.decide(bundle, aid, {"decision": "retry", "reason": "transient"})
    rev = out["revision"]
    again = R.decide(bundle, aid, {"decision": "retry", "reason": "dup"})
    assert again["idempotent"] and bundle.ledger().revision == rev + 1  # no extra progress
    with pytest.raises(MomoError) as ei:
        R.decide(bundle, aid, {"decision": "fail", "reason": "changed mind"})
    assert ei.value.code == "decision-conflict"
    with pytest.raises(MomoError) as ei:
        R.submit(bundle, aid, {"status": "succeeded"})
    assert ei.value.code == "stale-attempt"


def test_acceptance_checks_gate_accept(tmp_path, monkeypatch):
    proj = make_project(tmp_path, monkeypatch)
    plan = plan_doc(
        steps=[
            {
                "id": "s1",
                "title": "t",
                "type": "task",
                "executor": AGENT,
                "checks": [{"name": "made-file", "argv": ["test", "-f", "{artifacts}/out.txt"]}],
            }
        ]
    )
    b, cfg = make_bundle(proj, plan)
    bmod.freeze(b, cfg)
    approve_plan(b)
    c = R.claim(b, "s1")
    sub = R.submit(b, c["attempt"], {"status": "succeeded", "summary": "claims done"})
    assert sub["checks"][0]["passed"] is False
    with pytest.raises(MomoError, match="acceptance checks failed"):
        R.decide(b, c["attempt"], {"decision": "accept", "reason": "trust me"})

    def honest(p):
        Path(p["artifact_dir"], "out.txt").write_text("x")
        return ok_worker(p)

    R.decide(b, c["attempt"], {"decision": "retry", "reason": "no file"})
    assert drive(b, honest)["result"] == "completed"


def test_rework_is_bounded_then_human_recovery(tmp_path, monkeypatch):
    proj = make_project(tmp_path, monkeypatch)
    plan = plan_doc(
        steps=[{"id": "s1", "title": "t", "type": "task", "executor": AGENT, "rework": {"max_cycles": 2}}]
    )
    b, cfg = make_bundle(proj, plan)
    bmod.freeze(b, cfg)
    approve_plan(b)
    calls = []

    def flaky(p):
        calls.append(p["attempt"])
        return {"status": "failed", "summary": "nope"}

    out = drive(b, flaky)
    assert calls == ["product:s1#1", "product:s1#2", "product:s1#3"]
    assert out["result"] == "blocked-human" and out["blocked"] == ["s1"]
    with pytest.raises(MomoError, match="named human"):
        R.recover(b, "product:s1#3", "retry", "controller", "x")
    R.recover(b, "product:s1#3", "retry", "james", "fixed the flaky dependency")
    assert drive(b, ok_worker)["result"] == "completed"


def test_started_definition_is_immutable_and_successor_resets(bundle, tmp_path):
    approve_plan(bundle)
    R.claim(bundle, "s1")
    assert bundle.ledger().read()["locked_digest"] == bundle.definition_digest()
    script = bundle.path / "plan-assets" / "note.md"
    script.write_text("edited after start")
    for fn in (
        lambda: A.run(bundle),
        lambda: R.claim(bundle, "s2"),
        lambda: R.next_packet(bundle),
        lambda: R.resume(bundle),
    ):
        with pytest.raises(MomoError) as ei:
            fn()
        assert ei.value.code == "definition-changed"
    with pytest.raises(MomoError, match="immutable"):
        bmod.freeze(bundle, None)  # pyright: ignore[reportArgumentType] - no config: refused before use
    out = make_successor(bundle, "plan-a-v2")
    new = bmod.Bundle(out["bundle"])
    plan = yaml.safe_load((new.path / "plan.yaml").read_text())
    assert plan["successor_of"]["plan"] == "plan-a" and plan["id"] == "plan-a-v2"
    assert (new.path / "references/predecessor/execution-summary.json").is_file()
    assert not (new.path / "execution").exists()
    assert new.approval_state()["state"] == "none"
    assert A.run(new)["phase"] == "unapproved"
    approve_plan(new)
    assert drive(new, ok_worker)["result"] == "completed"


def test_editing_succeeded_step_script_after_start_fails_closed(tmp_path, monkeypatch):
    proj = make_project(tmp_path, monkeypatch)
    plan = plan_doc(
        steps=[
            {
                "id": "s1",
                "title": "t",
                "type": "task",
                "executor": {"kind": "script", "argv": ["{python}", "plan-assets/step.py"], "cwd": "bundle"},
            },
            {"id": "s2", "title": "u", "type": "task", "executor": AGENT, "depends_on": ["s1"]},
        ]
    )
    b, cfg = make_bundle(proj, plan)
    (b.path / "plan-assets/step.py").write_text(
        "import json, os\nopen(os.environ['MOMOTRON_RESULT'],'w').write(json.dumps({'status':'succeeded'}))\n"
    )
    bmod.freeze(b, cfg)
    approve_plan(b)
    out = A.run(b)
    assert out["result"] == "work-ready" and out["node"] == "s2"
    (b.path / "plan-assets/step.py").write_text("print('different')\n")
    with pytest.raises(MomoError) as ei:
        A.run(b)
    assert ei.value.code == "definition-changed"


def test_edit_before_any_product_claim_needs_reapproval(bundle):
    approve_plan(bundle)
    plan = yaml.safe_load((bundle.path / "plan.yaml").read_text())
    plan["title"] = "renamed before starting"
    (bundle.path / "plan.yaml").write_text(yaml.safe_dump(plan))
    assert bundle.approval_state()["state"] == "stale"
    with pytest.raises(MomoError) as ei:
        R.claim(bundle, "s1")
    assert ei.value.code == "not-approved"
    approve_plan(bundle)
    assert drive(bundle, ok_worker)["result"] == "completed"


def test_script_exit_zero_without_result_does_not_complete(tmp_path, monkeypatch):
    proj = make_project(tmp_path, monkeypatch)
    plan = plan_doc(
        steps=[
            {
                "id": "s1",
                "title": "t",
                "type": "task",
                "executor": {"kind": "script", "argv": ["true"], "cwd": "bundle"},
            }
        ]
    )
    b, cfg = make_bundle(proj, plan)
    bmod.freeze(b, cfg)
    approve_plan(b)
    out = A.run(b)
    assert out["result"] == "blocked-human" and out["blocked"] == ["s1"]
    att = b.ledger().read()["attempts"]["product:s1#2"]
    assert "exited 0 without a valid result file" in b.ledger().get_blob(att["result"])["summary"]


def test_diamond_dispatches_selected_arm_once(tmp_path, monkeypatch):
    diamond = process_doc(
        "diamond",
        nodes=[
            {"id": "start", "type": "start"},
            {"id": "a", "type": "task", "executor": AGENT},
            {"id": "g", "type": "gateway", "outcomes": ["x", "y"]},
            {"id": "bx", "type": "task", "executor": AGENT},
            {"id": "by", "type": "task", "executor": AGENT},
            {"id": "join", "type": "task", "executor": AGENT},
            {"id": "end", "type": "end"},
        ],
        edges=[
            {"from": "start", "to": "a"},
            {"from": "a", "to": "g"},
            {"from": "g", "to": "bx", "outcome": "x"},
            {"from": "g", "to": "by", "outcome": "y"},
            {"from": "bx", "to": "join"},
            {"from": "by", "to": "join"},
            {"from": "join", "to": "end"},
        ],
    )
    proj = make_project(tmp_path, monkeypatch, processes=[(diamond, {})])
    b, cfg = make_bundle(
        proj, plan_doc(steps=[{"id": "d", "title": "d", "type": "process", "process": "diamond"}])
    )
    bmod.freeze(b, cfg)
    approve_plan(b)
    ran = []

    def worker(p):
        ran.append(p["node"]["id"])
        out = {"route": "y"} if p["node"]["id"] == "d/a" else {}
        return {"status": "succeeded", "outputs": out}

    assert drive(b, worker)["result"] == "completed"
    assert ran == ["d/a", "d/by", "d/join"]
    nodes = b.ledger().read()["runs"]["product"]["nodes"]
    assert nodes["d/bx"]["state"] == "skipped" and nodes["d/g"]["selection"] == "y"
    assert len(nodes["d/join"]["attempts"]) == 1


def test_undeclared_choice_uses_default_or_fails(tmp_path, monkeypatch):
    gw = process_doc(
        "gw",
        nodes=[
            {"id": "start", "type": "start"},
            {"id": "a", "type": "task", "executor": AGENT},
            {"id": "g", "type": "gateway", "outcomes": ["x", "y"], "default": "y"},
            {"id": "bx", "type": "task", "executor": AGENT},
            {"id": "end", "type": "end"},
        ],
        edges=[
            {"from": "start", "to": "a"},
            {"from": "a", "to": "g"},
            {"from": "g", "to": "bx", "outcome": "x"},
            {"from": "g", "to": "end", "outcome": "y"},
            {"from": "bx", "to": "end"},
        ],
    )
    proj = make_project(tmp_path, monkeypatch, processes=[(gw, {})])
    b, cfg = make_bundle(
        proj, plan_doc(steps=[{"id": "p", "title": "p", "type": "process", "process": "gw"}])
    )
    bmod.freeze(b, cfg)
    approve_plan(b)
    out = drive(b, lambda p: {"status": "succeeded", "outputs": {"route": "zzz"}})
    assert out["result"] == "completed"
    node = b.ledger().read()["runs"]["product"]["nodes"]["p/g"]
    assert node["selection"] == "y"


def test_packet_is_self_contained(bundle):
    approve_plan(bundle)
    first = A.run(bundle)
    assert first["node"] == "s1"
    R.submit(
        bundle, first["attempt"], {"status": "succeeded", "summary": "s1 done", "outputs": {"answer": 42}}
    )
    out = A.run(bundle)
    assert out["node"] == "s2"
    p = json.loads(Path(out["packet_path"]).read_text())
    assert p["objective"] == "Do it" and p["node"]["id"] == "s2"
    assert p["definition_digest"] == bundle.definition_digest()
    assert p["role"]["path"] == "processes/_roles/worker.md" and "Role: worker" in p["role"]["text"]
    assert p["result_schema"]["required"] == ["status"]
    assert p["dependency_outputs"]["s1"]["outputs"] == {"answer": 42}
    assert p["attempt"] == "product:s2#1" and p["run"] == "product"
    import os

    secrets = [v for k, v in os.environ.items() if len(v) > 12 and ("TOKEN" in k or "KEY" in k)]
    text = json.dumps(p)
    assert not any(s in text for s in secrets)


def test_concurrent_claim_same_node_second_is_rejected(bundle):
    approve_plan(bundle)
    R.claim(bundle, "s1")
    with pytest.raises(MomoError) as ei:
        R.claim(bundle, "s1")
    assert ei.value.code == "not-ready"
    with pytest.raises(MomoError) as ei:
        R.claim(bundle, "s1", expected_revision=0)
    assert ei.value.code == "revision-conflict"


def test_cli_envelopes_and_exit_codes(bundle, run_cli):
    code, out = run_cli("ready", bundle.path)
    assert code == 11 and out["result"] == "blocked-human"
    code, out = run_cli("review", "start", bundle.path, "--actor", "james")
    assert code == 0 and out["run"] == "review-1"
    code, out = run_cli("ready", bundle.path)
    assert code == 10 and out["ready"] == ["review/check"]
    code, out = run_cli("next", bundle.path)
    assert code == 10 and out["packet"]["attempt"] is None
    code, out = run_cli("run", bundle.path)
    assert code == 10 and out["attempt"] == "review-1:review/check#1"
    Path(out["packet_path"]).with_name("result.json").write_text(json.dumps({"status": "succeeded"}))
    code, out = run_cli("submit", bundle.path, "--attempt", "review-1:review/check#1")
    assert code == 0
    code, out = run_cli(
        "decide",
        bundle.path,
        "--attempt",
        "review-1:review/check#1",
        "--decision",
        "accept",
        "--reason",
        "ok",
    )
    assert code == 0
    code, out = run_cli("approve", bundle.path, "--actor", "james", "--evidence", "ok")
    assert code == 0 and out["approval"]["review_run"] == "review-1"
    code, out = run_cli("claim", bundle.path, "--node", "s1")
    assert code == 0 and Path(out["packet_path"]).is_file()
    code, out = run_cli("claim", bundle.path, "--node", "nope")
    assert code == 2 and out["error"]["code"] == "unknown-node"


def test_completion_is_derived(bundle, run_cli):
    approve_plan(bundle)
    drive(bundle, ok_worker)
    code, out = run_cli("status", bundle.path)
    assert out["execution"]["result"] == "completed"
    code, out = run_cli("ready", bundle.path)
    assert code == 0 and out["result"] == "completed"


def test_catalog_planning_review_runs_real_scripts(tmp_path, monkeypatch):
    from momotron_lib import config as cfgmod

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    proj = tmp_path / "proj"
    proj.mkdir()
    cfg = cfgmod.resolve(proj)
    b = bmod.new_bundle(cfg, "plan-c", "Catalog review", "Exercise the default review")
    plan = yaml.safe_load((b.path / "plan.yaml").read_text())
    plan["steps"] = [
        {
            "id": "s1",
            "title": "t",
            "type": "task",
            "description": "do",
            "executor": AGENT,
            "checks": [{"argv": ["true"]}],
        }
    ]
    (b.path / "plan.yaml").write_text(yaml.safe_dump(plan))
    (b.path / "references/request.md").write_text("the ask")
    bmod.freeze(b, cfg)
    R.start_review(b, "james")
    roles = []

    def reviewer(p):
        roles.append(p["node"]["id"])
        assert p["role"]["path"] == "processes/planning-review/agents/red-team.md"
        conf = p["dependency_outputs"]["review/conformance"]
        assert conf["outputs"]["route"] == "pass" and conf["outputs"]["review"].startswith(
            "reviews/conformance-"
        )
        return {"status": "succeeded", "outputs": {"route": "pass"}}

    out = drive(b, reviewer)
    assert roles == ["review/red-team"]
    assert out["result"] == "blocked-human" and out["gates"] == ["review/approval"]
    assert list((b.path / "reviews").glob("conformance-*.md"))
    nodes = b.ledger().read()["runs"]["review-1"]["nodes"]
    assert (
        nodes["review/portability"]["state"] == "succeeded" and nodes["review/revise"]["state"] == "skipped"
    )
    R.approve(b, "james", "ok")
    assert b.approval_state()["state"] == "current"


def test_catalog_review_revise_path_ends_without_approval(tmp_path, monkeypatch):
    from momotron_lib import config as cfgmod

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    proj = tmp_path / "proj"
    proj.mkdir()
    cfg = cfgmod.resolve(proj)
    b = bmod.new_bundle(cfg, "plan-d", "t", "o")
    plan = yaml.safe_load((b.path / "plan.yaml").read_text())
    plan["steps"] = [{"id": "s1", "title": "t", "type": "task", "executor": AGENT}]
    (b.path / "plan.yaml").write_text(yaml.safe_dump(plan))
    bmod.freeze(b, cfg)
    R.start_review(b, "james")
    out = drive(b, lambda p: {"status": "succeeded", "outputs": {"route": "revise"}})
    assert out["result"] == "blocked-human" and out["review_outcome"] == "revision-required"
    assert list((b.path / "reviews").glob("conformance-*.md"))
    assert b.approval_state()["state"] == "none"
