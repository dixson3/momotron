"""First-class planning execution (REQ-MOMO-014): bootstrap, frozen workflow, candidate
publication, review handoff, rounds, authority, questions, research, durability."""

import json
import shutil
from pathlib import Path

import pytest
import yaml
from conftest import SKILL
from helpers import REVIEW_PROCESS, make_project, process_doc, write_json, write_process
from momotron_lib import adapters as A
from momotron_lib import bundle as bmod
from momotron_lib import config as cfgmod
from momotron_lib import planning as P
from momotron_lib import render
from momotron_lib import runner as R
from momotron_lib.errors import MomoError

pytestmark = pytest.mark.req("REQ-MOMO-014")
STEP = {
    "id": "s1",
    "title": "do it",
    "type": "task",
    "executor": {"kind": "agent", "role": "worker"},
    "checks": [{"argv": ["true"]}],
}
SCOPE_GATE = "planning/scope/scope-approval"


class Worker:
    """An agent doing planning/review nodes from the packet alone."""

    def __init__(self, verdict_steps=None):
        self.seen: list[str] = []
        self.packets: dict[str, dict] = {}
        self.steps = [STEP] if verdict_steps is None else verdict_steps
        self.edit = None  # optional callable(candidate_dir, packet)

    def __call__(self, p):
        nid = p["node"]["id"]
        self.seen.append(nid)
        self.packets[nid] = p
        if p.get("candidate_dir"):
            d = Path(p["candidate_dir"])
            doc = yaml.safe_load((d / "plan.yaml").read_text())
            doc["steps"] = list(self.steps)
            (d / "plan.yaml").write_text(yaml.safe_dump(doc))
            if self.edit:
                self.edit(d, p)
        return {"status": "succeeded", "summary": f"did {nid}", "outputs": {}}


def drive(b, cfg, worker, max_loops=60, controller=None):
    for _ in range(max_loops):
        out = A.run(b, cfg=cfg, controller=controller)
        if out["result"] == "work-ready" and out.get("attempt"):
            pk = json.loads(Path(out["packet_path"]).read_text())
            R.submit(b, out["attempt"], worker(pk), cfg=cfg)
            continue
        return out
    raise AssertionError("did not settle")


@pytest.fixture
def proj(tmp_path, monkeypatch):
    return make_project(tmp_path, monkeypatch)


def start(proj, plan_id="p1", **kw):
    cfg = cfgmod.resolve(proj)
    b = bmod.new_bundle(cfg, plan_id, "A plan", "Build the thing")
    P.start(b, cfg, "alice", **kw)
    return b, cfg


def to_review_handoff(b, cfg, worker):
    out = drive(b, cfg, worker)
    assert out["gates"] == [SCOPE_GATE], out
    R.gate(b, SCOPE_GATE, "approve", "alice", "scope ok")
    out = drive(b, cfg, worker)
    assert out["result"] == "blocked-human" and out["review_handoff"] == ["planning/review/review"], out
    return out


def reject_review(b, cfg, worker):
    """Drive the bound review (test-review) to its gate and reject it."""
    out = drive(b, cfg, worker)
    assert out["phase"] == "review" and out["gates"] == ["review/approve"], out
    R.gate(b, "review/approve", "reject", "alice", "not good enough")


# ----------------------------------------------------------------- bootstrap


def test_objective_only_start_reaches_a_planning_node_without_product_approval(proj):
    b, cfg = start(proj)
    assert b.plan()["steps"] == [] and b.closure() is None  # no product plan, nothing frozen
    out = A.run(b, cfg=cfg)
    assert out["result"] == "work-ready" and out["phase"] == "planning"
    assert out["node"] == "planning/scope/capture"
    pk = json.loads(Path(out["packet_path"]).read_text())
    assert pk["phase"] == "planning" and pk["planning"]["round"] == 1
    assert "processes" not in pk["role"]["path"] and pk["role"]["path"].startswith("planning/workflow/")
    assert b.approval_state()["state"] == "none"
    st = b.ledger().read()
    assert st["schema_version"] == 2 and st["planning"]["candidate"]["revision"] == 0


def test_planning_start_requires_a_human_and_happens_once(proj):
    cfg = cfgmod.resolve(proj)
    b = bmod.new_bundle(cfg, "p1", "A", "x")
    with pytest.raises(MomoError) as ei:
        P.start(b, cfg, "agent")
    assert ei.value.code == "human-required"
    P.start(b, cfg, "alice")
    with pytest.raises(MomoError) as ei:
        P.start(b, cfg, "alice")
    assert ei.value.code == "planning-exists"


# -------------------------------------------------------------- authority


def test_scope_approval_planning_completion_and_agents_never_authorize_product(proj):
    b, cfg = start(proj)
    w = Worker()
    drive(b, cfg, w)
    with pytest.raises(MomoError, match="human"):
        R.gate(b, SCOPE_GATE, "approve", "agent", "I approve")
    R.gate(b, SCOPE_GATE, "approve", "alice", "scope ok")
    assert b.approval_state()["state"] == "none"
    to = drive(b, cfg, w)
    assert to["review_handoff"]
    assert b.approval_state()["state"] == "none" and "product" not in b.ledger().read()["runs"]
    with pytest.raises(MomoError) as ei:
        R.claim(b, "s1")
    assert ei.value.code == "not-approved"
    # a runner-owned review cannot be claimed or answered by a worker
    with pytest.raises(MomoError) as ei:
        R.claim(b, "planning/review/review")
    assert ei.value.code == "runner-owned"


def test_planning_without_review_ends_candidate_ready_and_authorizes_nothing(tmp_path, monkeypatch):
    nr = process_doc(
        "planning-noreview",
        kind="planning",
        nodes=[
            {"id": "start", "type": "start"},
            {"id": "draft", "type": "subprocess", "process": "planning-draft"},
            {"id": "end", "type": "end"},
        ],
        edges=[{"from": "start", "to": "draft"}, {"from": "draft", "to": "end"}],
    )
    proj = make_project(tmp_path, monkeypatch, processes=[(nr, {})])
    b, cfg = start(proj, planning_process="planning-noreview")
    out = drive(b, cfg, Worker())
    assert out["planning_status"] == "candidate-ready" and b.approval_state()["state"] == "none"
    assert len(b.plan()["steps"]) == 1  # published candidate
    with pytest.raises(MomoError) as ei:
        R.claim(b, "s1")
    assert ei.value.code == "not-approved"


def test_only_the_designated_review_gate_grants_approval(tmp_path, monkeypatch):
    two = process_doc(
        "two-gate-review",
        kind="review",
        approval_gate="final",
        nodes=[
            {"id": "start", "type": "start"},
            {"id": "triage", "type": "gate"},
            {"id": "final", "type": "gate"},
            {"id": "end", "type": "end"},
        ],
        edges=[
            {"from": "start", "to": "triage"},
            {"from": "triage", "to": "final", "outcome": "approve"},
            {"from": "final", "to": "end", "outcome": "approve"},
        ],
    )
    proj = make_project(tmp_path, monkeypatch, review=two)
    b, cfg = start(proj, authorize=True)
    w = Worker()
    out = drive(b, cfg, w)
    R.gate(b, SCOPE_GATE, "approve", "alice", "ok")
    out = drive(b, cfg, w)
    assert out["phase"] == "review" and out["gates"] == ["review/triage"], out
    R.gate(b, "review/triage", "approve", "alice", "triaged")
    assert b.approval_state()["state"] == "none"
    out = R.gate(b, "review/final", "approve", "alice", "final")
    appr = b.approval_state()["approval"]
    assert out["approval"] and appr["gate"] == "review/final" and appr["authority"] == "designated-gate"
    assert appr["candidate_revision"] == 1
    # an ambiguous review process without a designation cannot be frozen
    amb = dict(two)
    amb.pop("approval_gate")
    write_process(proj / ".momotron/processes/two-gate-review", amb)
    b2, cfg2 = start(proj, "p2")
    with pytest.raises(MomoError) as ei:
        bmod.freeze_into(b2.path, dict(b2.plan(), steps=[STEP]), cfg2)
    assert ei.value.code == "approval-gate-ambiguous"


# --------------------------------------------------------- configurability


def test_project_component_override_changes_execution_order(proj):
    shutil.copytree(SKILL / "examples/planning-draft", proj / ".momotron/processes/planning-draft")
    b, cfg = start(proj)
    w = Worker()
    to_review_handoff(b, cfg, w)
    assert w.seen.index("planning/draft/design-note") < w.seen.index("planning/draft/draft")
    closure = b.workflow_closure() or {}
    assert closure["processes"]["planning-draft"]["source"]["tier"] == "project"
    assert "planning/draft/design-note" in w.packets["planning/draft/draft"]["dependency_outputs"]


def test_wrapper_with_distinct_id_composes_and_freezes(proj):
    shutil.copytree(SKILL / "examples/planning-assessed", proj / ".momotron/processes/planning-assessed")
    write_json(
        proj / ".momotron/config.json",
        {"review_process": "test-review", "planning_process": "planning-assessed"},
    )
    b, cfg = start(proj)
    w = Worker()
    to_review_handoff(b, cfg, w)
    assert w.seen.index("planning/assess") < w.seen.index("planning/draft/draft")
    procs = set((b.workflow_closure() or {})["processes"])
    assert {
        "planning-assessed",
        "planning-scope",
        "planning-draft",
        "planning-review-handoff",
        "planning-revision",
    } <= procs


def test_wrapper_reusing_its_base_id_is_rejected(proj):
    wrap = process_doc(
        "planning",
        kind="planning",
        nodes=[
            {"id": "start", "type": "start"},
            {"id": "base", "type": "subprocess", "process": "planning"},
            {"id": "end", "type": "end"},
        ],
        edges=[{"from": "start", "to": "base"}, {"from": "base", "to": "end"}],
    )
    write_process(proj / ".momotron/processes/planning", wrap)
    cfg = cfgmod.resolve(proj)
    b = bmod.new_bundle(cfg, "p1", "A", "x")
    with pytest.raises(MomoError) as ei:
        P.start(b, cfg, "alice")
    assert ei.value.code == "recursive-subprocess" and "distinct id" in ei.value.message


def test_planning_only_operations_are_rejected_outside_planning(proj):
    bad = process_doc(
        "sneaky",
        nodes=[
            {"id": "start", "type": "start"},
            {"id": "pub", "type": "task", "executor": {"kind": "builtin", "op": "publish-candidate"}},
            {"id": "end", "type": "end"},
        ],
        edges=[{"from": "start", "to": "pub"}, {"from": "pub", "to": "end"}],
    )
    write_process(proj / ".momotron/processes/sneaky", bad)
    cfg = cfgmod.resolve(proj)
    b = bmod.new_bundle(cfg, "p1", "A", "x")
    (b.path / "plan.yaml").write_text(
        yaml.safe_dump(
            dict(
                yaml.safe_load((b.path / "plan.yaml").read_text()),
                steps=[{"id": "x", "title": "x", "type": "process", "process": "sneaky"}],
            )
        )
    )
    bmod.freeze(b, cfg)
    v = b.validate()
    assert not v["valid"] and "planning-only" in v["problems"][0]["message"]
    with pytest.raises(MomoError) as ei:
        bmod.freeze_into(
            b.path,
            dict(b.plan(), steps=[{"id": "x", "title": "x", "type": "process", "process": "planning"}]),
            cfgmod.resolve(proj),
        )
    assert "planning process" in ei.value.message


# ---------------------------------------------------------------- isolation


def test_workflow_digest_is_stable_through_revisions_and_config_changes(proj):
    b, cfg = start(proj, authorize=True)
    wf = b.ledger().read()["planning"]["workflow_digest"]
    w = Worker()
    drive(b, cfg, w)
    # catalog/project edits after start never reach the running workflow
    shutil.copytree(SKILL / "examples/planning-draft", proj / ".momotron/processes/planning-draft")
    R.gate(b, SCOPE_GATE, "approve", "alice", "ok")
    reject_review(b, cfg, w)
    P.revise(b, "alice", "try again")
    w.steps = [STEP, dict(STEP, id="s2", depends_on=["s1"])]
    reject_review(b, cfg, w)
    st = b.ledger().read()
    assert [c["revision"] for c in st["planning"]["candidate_history"]] == [0, 1, 2]
    assert len({c["digest"] for c in st["planning"]["candidate_history"]}) == 3
    assert st["planning"]["workflow_digest"] == wf == b.workflow_digest()
    assert "planning/draft/design-note" not in w.seen
    assert all(r["digest"] == wf for r in st["runs"].values() if r["kind"] == "planning")
    # tampering with the frozen workflow fails closed
    (b.path / "planning/workflow/planning-revision/agents/reviser.md").write_text("tampered")
    assert not b.validate()["valid"]
    with pytest.raises(MomoError) as ei:
        P.revise(b, "alice", "again")
    assert ei.value.code == "workflow-changed"


# -------------------------------------------------------------- publication


def test_invalid_candidate_is_never_published(proj):
    b, cfg = start(proj)
    w = Worker(verdict_steps=[])  # a candidate with no steps is invalid
    drive(b, cfg, w)
    R.gate(b, SCOPE_GATE, "approve", "alice", "ok")
    out = drive(b, cfg, w)
    assert out["blocked"] == ["planning/draft/draft"], out
    st = b.ledger().read()
    draft = [a for a in st["attempts"].values() if a["node"] == "planning/draft/draft"]
    assert len(draft) == 3 and all(not a["checks"][-1]["passed"] for a in draft)
    assert st["planning"]["candidate"]["revision"] == 0 and b.plan()["steps"] == []


def test_stale_and_drifted_candidates_cannot_replace_the_current_one(proj):
    b, cfg = start(proj)
    w = Worker()
    drive(b, cfg, w)
    R.gate(b, SCOPE_GATE, "approve", "alice", "ok")
    # the draft is accepted, then a newer candidate is recorded before publication
    for _ in range(10):
        out = A.run(b, cfg=cfg, max_steps=1)
        st = b.ledger().read()
        drafts = [a for a in st["attempts"].values() if a["node"] == "planning/draft/draft"]
        if drafts and drafts[-1]["state"] == "decided":
            break
        if out.get("attempt"):
            pk = json.loads(Path(out["packet_path"]).read_text())
            R.submit(b, out["attempt"], w(pk), cfg=cfg)
    doc = yaml.safe_load((b.path / "plan.yaml").read_text())
    doc["motivation"] = "edited by a human"
    (b.path / "plan.yaml").write_text(yaml.safe_dump(doc))
    out = P.publish(b, cfg)
    assert out["reason"] == "definition-drift"
    R.recover(b, out["attempt"], "retry", "alice", "adopting the edit")
    P.adopt(b, "alice", "manual motivation")
    out = P.publish(b, cfg)
    assert out["reason"] == "stale-candidate"  # drafted from revision 0, revision 1 is current
    assert yaml.safe_load((b.path / "plan.yaml").read_text())["motivation"] == "edited by a human"
    assert b.ledger().read()["planning"]["candidate"]["source"] == "adopted"
    with pytest.raises(MomoError):
        P.publish(b, cfg)  # nothing ready: the node is blocked, competing calls cannot publish


@pytest.mark.parametrize("damage", [False, True])
def test_interrupted_publication_recovers_conservatively(proj, damage):
    b, cfg = start(proj)
    w = Worker()
    drive(b, cfg, w)
    R.gate(b, SCOPE_GATE, "approve", "alice", "ok")
    orig = P.publish
    calls = []

    def crashing(bundle, cfg=None, fail_after=None):
        calls.append(1)
        return orig(bundle, cfg, fail_after=1)

    P.publish = crashing
    try:
        with pytest.raises(RuntimeError, match="injected"):
            drive(b, cfg, w)
    finally:
        P.publish = orig
    st = b.ledger().read()
    assert st["planning"]["publication"]["phase"] == "prepared"
    if damage:
        (b.path / "plan-assets").mkdir(exist_ok=True)
        (b.path / "plan-assets/foreign.txt").write_text("neither old nor new")
    out = drive(b, cfg, w)
    st = b.ledger().read()
    assert st["planning"]["publication"] is None
    if damage:
        assert st["planning"]["candidate"]["revision"] == 0 and st["planning"]["publication_conflicts"]
        assert out["blocked"] == ["planning/draft/publish"]
    else:
        assert st["planning"]["candidate"]["revision"] == 1 and b.plan()["steps"][0]["id"] == "s1"
        assert out["review_handoff"] == ["planning/review/review"]


# ------------------------------------------------------------------- review


def test_review_binds_the_candidate_and_stale_reviews_cannot_approve(proj):
    b, cfg = start(proj)
    w = Worker()
    to_review_handoff(b, cfg, w)
    out = R.start_review(b, "alice")
    assert out["bound_attempt"] == "planning-1:planning/review/review#1"
    rr = b.ledger().read()["runs"][out["run"]]
    assert rr["candidate_revision"] == 1 and rr["digest"] == b.definition_digest()
    drive(b, cfg, w)
    doc = yaml.safe_load((b.path / "plan.yaml").read_text())
    doc["motivation"] = "late edit"
    (b.path / "plan.yaml").write_text(yaml.safe_dump(doc))
    with pytest.raises(MomoError):
        R.approve(b, "alice", "approving a stale candidate")
    out = drive(b, cfg, w)
    st = b.ledger().read()
    assert st["runs"]["review-1"]["status"] == "superseded" and b.approval_state()["state"] == "none"
    att = st["attempts"]["planning-1:planning/review/review#1"]
    assert att["decision"]["decision"] == "retry"


def test_revision_round_gets_a_fresh_review_and_review_history(proj):
    b, cfg = start(proj, authorize=True)
    w = Worker()
    drive(b, cfg, w)
    R.gate(b, SCOPE_GATE, "approve", "alice", "ok")
    out = drive(b, cfg, w)
    assert out["phase"] == "review"
    R.gate(b, "review/approve", "reject", "alice", "missing a step")
    st = b.ledger().read()
    assert st["planning"]["status"] == "rejected" and len(st["planning"]["rounds"]) == 1  # no auto-revision
    P.revise(b, "alice", "add the step")
    w.steps = [STEP, dict(STEP, id="s2", depends_on=["s1"])]
    out = drive(b, cfg, w)
    assert out["phase"] == "review" and out["run"] == "review-2"
    rev = w.packets["revision/revise"]["planning"]
    assert rev["round_kind"] == "revision" and rev["rounds"][0]["outcome"] == "rejected"
    assert rev["reviews"][0]["run"] == "review-1"
    R.approve(b, "alice", "good now")
    st = b.ledger().read()
    assert st["planning"]["status"] == "approved"
    assert st["approvals"][-1]["review_run"] == "review-2" and st["approvals"][-1]["candidate_revision"] == 2


# ------------------------------------------------------------------- bounds


def _revision_requested_review(tmp_path, monkeypatch):
    rev = process_doc(
        "rev-review",
        kind="review",
        approval_gate="approve",
        nodes=[
            {"id": "start", "type": "start"},
            {"id": "verdict", "type": "gateway", "outcomes": ["pass", "revise"], "default": "revise"},
            {"id": "approve", "type": "gate"},
            {"id": "end", "type": "end"},
        ],
        edges=[
            {"from": "start", "to": "verdict"},
            {"from": "verdict", "to": "approve", "outcome": "pass"},
            {"from": "approve", "to": "end", "outcome": "approve"},
        ],
    )
    return make_project(tmp_path, monkeypatch, review=rev)


def test_revision_budget_survives_restart_and_needs_a_human_to_extend(tmp_path, monkeypatch):
    proj = _revision_requested_review(tmp_path, monkeypatch)
    b, cfg = start(proj, authorize=True, max_rounds=1)
    w = Worker()
    drive(b, cfg, w)
    R.gate(b, SCOPE_GATE, "approve", "alice", "ok")
    drive(b, cfg, w)  # review 1 requests revision → round 2 → review 2 requests revision
    b = bmod.Bundle(b.path)  # restart: fresh objects, durable ledger only
    st = b.ledger().read()
    assert [r["outcome"] for r in st["planning"]["rounds"]] == ["revision-requested", "revision-requested"]
    assert st["planning"]["status"] == "revision-exhausted" and P.remaining_rounds(st["planning"]) == 0
    out = A.run(b, cfg=cfg)
    assert out["result"] == "blocked-human" and out["planning_status"] == "revision-exhausted"
    with pytest.raises(MomoError) as ei:
        P.revise(b, "alice", "more")
    assert ei.value.code == "revision-budget-exhausted"
    with pytest.raises(MomoError):
        P.extend(b, "controller", 1, "self-extend")
    out = P.extend(b, "alice", 1, "one more try")
    assert out["started"] == "planning-3"


# ------------------------------------------------------------------ questions


def test_questions_survive_restart_reach_dependents_and_need_a_human(proj):
    b, cfg = start(proj)

    class Asker(Worker):
        def __call__(self, p):
            res = super().__call__(p)
            if p["node"]["id"] == "planning/scope/scope" and not any(
                q["status"] == "answered" for q in p["planning"]["questions"]
            ):
                res["outputs"] = {"questions": ["Which region?"], "answers": {"q1": "agent guess"}}
            return res

    w = Asker()

    def eager(ctx, aid):  # a controller that tries to accept regardless
        return {"decision": "accept", "reason": "looks fine"}

    with pytest.raises(MomoError) as ei:
        drive(b, cfg, w, controller=eager)
    assert ei.value.code == "accept-rejected" and "questions" in ei.value.message
    out = drive(b, cfg, w)
    assert out["result"] == "blocked-human" and out["questions"][0]["text"] == "Which region?", out
    b = bmod.Bundle(b.path)  # restart
    st = b.ledger().read()
    q1 = st["planning"]["questions"]["q1"]
    assert q1["status"] == "open" and "answer" not in q1  # the agent's own 'answers' are ignored
    assert st["decisions"][q1["attempt"]]["decision"] == "block"
    with pytest.raises(MomoError):
        P.answer(b, "q1", "eu-west", "worker")
    P.answer(b, "q1", "eu-west", "alice")
    out = drive(b, cfg, w)
    assert out["gates"] == [SCOPE_GATE]
    scope_q = w.packets["planning/scope/scope"]["planning"]["questions"]
    assert scope_q == [
        {
            "id": "q1",
            "node": "planning/scope/scope",
            "text": "Which region?",
            "status": "answered",
            "answer": "eu-west",
        }
    ]
    R.gate(b, SCOPE_GATE, "approve", "alice", "ok")
    drive(b, cfg, w)
    assert w.packets["planning/draft/draft"]["planning"]["questions"][0]["answer"] == "eu-west"


# ------------------------------------------------------------------- research


def test_research_subprocess_informs_the_draft_before_approval(proj):
    b, cfg = start(
        proj,
        planning_process="planning-with-research",
        params={"research_question": "Which store?", "min_sources": 1},
    )

    class Researcher(Worker):
        def __call__(self, p):
            nid = p["node"]["id"]
            res = super().__call__(p)
            art = Path(p["artifact_dir"])
            if nid == "planning/research/critique":
                res["outputs"] = {"route": "accept"}
            if nid == "planning/research/package":
                (art / "report.md").write_text("Use SQLite [1].\n\n## Sources\n- [1] docs\n")
                res.update(outputs={"report": "report.md"}, artifacts=["report.md"])
            return res

    w = Researcher()
    drive(b, cfg, w)
    R.gate(b, SCOPE_GATE, "approve", "alice", "ok")
    out = drive(b, cfg, w)
    assert out["review_handoff"] == ["planning/review/review"], out
    deps = w.packets["planning/draft/draft"]["dependency_outputs"]
    pkg = deps["planning/research/package"]
    assert pkg["outputs"]["report"] == "report.md" and (Path(pkg["artifact_dir"]) / "report.md").is_file()
    assert w.packets["planning/research/retrieve"]["node"]["params"]["question"] == "Which store?"
    st = b.ledger().read()
    chk = st["attempts"][st["runs"]["planning-1"]["nodes"]["planning/research/package"]["attempts"][-1]][
        "checks"
    ]
    assert chk[0]["passed"]  # the research process's citation check ran from planning/workflow/
    assert b.approval_state()["state"] == "none"


# ---------------------------------------------------- product safety, durability


def test_planning_approval_then_product_locks_and_planning_is_closed(proj):
    b, cfg = start(proj, authorize=True)
    w = Worker()
    drive(b, cfg, w)
    R.gate(b, SCOPE_GATE, "approve", "alice", "ok")
    drive(b, cfg, w)
    R.approve(b, "alice", "ship")
    out = drive(b, cfg, w)
    assert out["result"] == "completed" and out["phase"] == "product"
    st = b.ledger().read()
    assert st["locked_digest"] == b.definition_digest() and st["planning"]["status"] == "approved"
    for fn in (lambda: P.revise(b, "alice", "x"), lambda: P.adopt(b, "alice", "x")):
        with pytest.raises(MomoError):
            fn()
    html = render.render_html(b)
    assert 'id="graph-planning"' in html and 'id="graph-revision"' in html and 'id="planning"' in html
    assert 'id="node-planning/draft/publish"' in html


def test_relocated_planning_bundle_resumes_with_identities_intact(proj, tmp_path):
    b, cfg = start(proj)
    w = Worker()
    out = A.run(b, cfg=cfg)
    assert out["node"] == "planning/scope/capture"
    wf = b.ledger().read()["planning"]["workflow_digest"]
    moved = tmp_path / "elsewhere" / "p1"
    shutil.copytree(b.path, moved)
    shutil.rmtree(proj)
    mb = bmod.Bundle(moved)
    assert mb.validate()["valid"] and mb.workflow_digest() == wf
    out = R.resume(mb)
    assert out["actions"][0]["action"] == "interrupted"  # a dead session's claim is never retried silently
    R.recover(mb, out["actions"][0]["attempt"], "retry", "alice", "session died")
    cfg2 = cfgmod.resolve(moved.parent)
    out = drive(mb, cfg2, w)
    assert out["gates"] == [SCOPE_GATE]


def test_schema1_ledger_upgrades_without_reinterpreting_approvals(tmp_path, monkeypatch):
    proj = make_project(tmp_path, monkeypatch)
    from helpers import approve_plan, make_bundle, plan_doc

    b, cfg = make_bundle(proj, plan_doc())
    bmod.freeze(b, cfg)
    approve_plan(b)
    raw = json.loads((b.path / "execution/state.json").read_text())
    raw["schema_version"] = 1
    raw.pop("planning")
    for a in raw["approvals"]:
        a.pop("authority"), a.pop("gate")
    (b.path / "execution/state.json").write_text(json.dumps(raw))
    before = list(raw["approvals"])
    st = b.ledger().read()
    assert st["schema_version"] == 2 and st["migrated_from"] == 1 and st["planning"] is None
    assert st["approvals"] == before and b.approval_state()["state"] == "current"
    R.claim(b, "s1")
    st = json.loads((b.path / "execution/state.json").read_text())
    assert st["schema_version"] == 2 and "authority" not in st["approvals"][0]
    assert any(ev["event"].startswith("ledger upgraded from schema 1") for ev in st["events"])


def test_review_process_reference_is_unchanged_for_manual_flow(proj):
    """Manual new/freeze/review/approve without planning keeps working (no planning state)."""
    from helpers import approve_plan, make_bundle, plan_doc

    b, cfg = make_bundle(proj, plan_doc())
    bmod.freeze(b, cfg)
    approve_plan(b)
    assert b.ledger().read()["planning"] is None and b.approval_state()["state"] == "current"
    assert REVIEW_PROCESS["id"] == b.review_pid()


def test_cancel_abandons_running_work_and_only_a_human_restarts(proj):
    b, cfg = start(proj)
    out = A.run(b, cfg=cfg)
    aid = out["attempt"]
    with pytest.raises(MomoError):
        P.cancel(b, "worker", "stop")
    out = P.cancel(b, "alice", "wrong objective")
    assert out["abandoned"] == [aid]
    st = b.ledger().read()
    assert st["planning"]["status"] == "cancelled" and st["runs"]["planning-1"]["status"] == "cancelled"
    with pytest.raises(MomoError):
        R.submit(b, aid, {"status": "succeeded"})  # a late result from the abandoned attempt is rejected
    out = A.run(b, cfg=cfg)
    assert out["result"] == "blocked-human" and out["planning_status"] == "cancelled"
    assert P.revise(b, "alice", "restart as a revision")["run"] == "planning-2"
    assert A.run(b, cfg=cfg)["node"] == "revision/revise"
