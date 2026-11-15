"""Opt-in group/role session policies and verified rotation (REQ-MOMO-017)."""

import json
import os
import shutil

import pytest
from helpers import approve_plan, make_bundle, make_project, plan_doc
from momotron_lib import adapters as A
from momotron_lib import adapters_ext as X
from momotron_lib import bundle as bmod
from momotron_lib import ledger as L
from momotron_lib import runner as R
from momotron_lib import sessions as S
from momotron_lib.errors import MomoError
from momotron_lib.schema import validate_plan
from test_adapters import FIX, log_lines, make_exe, wait_for

pytestmark = pytest.mark.req("REQ-MOMO-017")


def step(sid, session=None, role="worker", **extra):
    ex = {"kind": "agent", "role": role}
    if session:
        ex["session"] = session
    return {"id": sid, "title": sid, "type": "task", "executor": ex, **extra}


@pytest.fixture
def fake(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    make_exe(bin_dir, "acpx", FIX / "fake_acpx.py")
    monkeypatch.setenv("FAKE_ACPX_LOG", str(tmp_path / "acpx.log"))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    for k in ("FAKE_ACPX_MODE", "FAKE_ACPX_SHOW", "FAKE_ACPX_SET", "FAKE_ACPX_NOMODEL", "FAKE_ACPX_USAGE"):
        monkeypatch.delenv(k, raising=False)
    proj = make_project(tmp_path, monkeypatch)

    def bundle(session=None, plan_id="plan-a"):
        doc = plan_doc(steps=[step("s1", session), step("s2", session, depends_on=["s1"])])
        b, cfg = make_bundle(proj, doc, plan_id=plan_id)
        bmod.freeze(b, cfg)
        approve_plan(b)
        return b

    return {
        "tmp": tmp_path,
        "proj": proj,
        "bundle": bundle,
        "log": tmp_path / "acpx.log",
        "db": tmp_path / "acpx.log.db.json",
    }


def adapters(cfg=None):
    return {"current": A.CurrentSession(), "acpx": X.AcpxAdapter({"timeout": 60, **(cfg or {})})}


def calls(fake, word):
    return [c for c in log_lines(fake["log"]) if word in c]


def receipt(b, aid):
    return b.ledger().read()["attempts"][aid]["receipt"]


def finish(b, aid):
    assert wait_for(lambda: (L.attempt_dir(b.path, aid) / "result.json").is_file())
    assert wait_for(lambda: not X._alive(receipt(b, aid).get("pid")))


def run_two(fake, b, cfg=None, before_s2=None):
    assert A.run(b, "acpx", adapters=adapters(cfg))["attempt"] == "product:s1#1"
    finish(b, "product:s1#1")
    if before_s2:
        before_s2()
    out = A.run(b, "acpx", adapters=adapters(cfg))  # records s1, then dispatches s2
    return out


BOUNDED = {"policy": "bounded-group", "group": "impl", "max_tasks_per_generation": 1}
PERSIST = {"policy": "persistent-group", "group": "impl"}


# ------------------------------------------------------------ defaults and schema


def test_default_stays_fresh_per_attempt(fake):
    b = fake["bundle"]()
    run_two(fake, b)
    finish(b, "product:s2#1")
    r1, r2 = receipt(b, "product:s1#1"), receipt(b, "product:s2#1")
    assert r1["session"] != r2["session"] and len(calls(fake, "new")) == 2
    assert r1["identity"]["policy"] == S.POLICY_FRESH and "sessions" not in b.ledger().read()


@pytest.mark.parametrize(
    "session,extra,msg",
    [
        ({"policy": "bounded-group", "group": "g"}, {}, "max_tasks_per_generation"),
        ({"policy": "persistent-group"}, {}, "needs a group"),
        (PERSIST, {"independent": True}, "fresh session"),
    ],
)
def test_schema_requires_group_finite_rotation_and_fresh_reviewers(session, extra, msg):
    s = step("s1", session)
    s["executor"].update(extra)
    with pytest.raises(MomoError) as ei:
        validate_plan(plan_doc(steps=[s]), "t")
    assert msg in ei.value.message


def test_review_runs_and_independent_steps_are_always_fresh():
    assert S.effective_policy(PERSIST, "review", False)["policy"] == S.POLICY_FRESH
    assert S.effective_policy(PERSIST, "product", True)["policy"] == S.POLICY_FRESH
    assert S.effective_policy(None, "product", False)["policy"] == S.POLICY_FRESH


# ------------------------------------------------------------- reuse and rotation


def test_persistent_group_reuses_one_session_and_keeps_per_attempt_results(fake):
    b = fake["bundle"](PERSIST)
    run_two(fake, b)
    finish(b, "product:s2#1")
    r1, r2 = receipt(b, "product:s1#1"), receipt(b, "product:s2#1")
    assert r1["session"] == r2["session"] and len(calls(fake, "new")) == 1
    assert r2["identity"]["session_plan"]["action"] == "reuse"
    rec = next(iter(b.ledger().read()["sessions"].values()))
    assert rec["generation"] == 1 and rec["tasks"] == 2 and rec["acp_session_id"]
    for aid in ("product:s1#1", "product:s2#1"):  # each attempt keeps its own result file
        res = json.loads((L.attempt_dir(b.path, aid) / "result.json").read_text())
        assert aid.split(":")[1].split("#")[0] in res["summary"]


def test_bounded_group_rotates_with_a_verified_handoff(fake):
    b = fake["bundle"](BOUNDED)

    run_two(fake, b)
    finish(b, "product:s2#1")
    r1, r2 = receipt(b, "product:s1#1"), receipt(b, "product:s2#1")
    assert r1["session"] != r2["session"] and r2["identity"]["generation"] == 2
    assert "max_tasks_per_generation" in r2["identity"]["session_plan"]["reason"]
    handoff = json.loads((L.attempt_dir(b.path, "product:s2#1") / "handoff.json").read_text())
    assert handoff["predecessor_generation"] == 1 and handoff["accepted"][0]["attempt"] == "product:s1#1"
    assert "summary.md" in handoff["accepted"][0]["artifacts"] and handoff["problems"] == []
    assert "handoff.json" in (L.attempt_dir(b.path, "product:s2#1") / "prompt.txt").read_text()
    rec = next(iter(b.ledger().read()["sessions"].values()))
    assert rec["generation"] == 2 and rec["predecessor"]["generation"] == 1 and rec["predecessor"]["handoff"]
    assert rec["history"][0]["attempts"] == ["product:s1#1"]


def test_tampered_verified_artifact_blocks_rotation(fake):
    b = fake["bundle"](BOUNDED)

    def recorded_hash_differs():  # setup: the runner had verified a different summary.md
        b.ledger().transact(
            lambda s: (
                s.setdefault("progress", {})
                .setdefault("product:s1#1", {})
                .update(
                    events=[
                        {
                            "seq": 1,
                            "kind": "checkpoint",
                            "source": "worker",
                            "data": {},
                            "verified": {"artifact": "summary.md", "sha256": "0" * 64},
                        }
                    ]
                )
            )
        )

    run_two(fake, b, before_s2=recorded_hash_differs)
    res = json.loads((L.attempt_dir(b.path, "product:s2#1") / "result.json").read_text())
    assert res["outputs"]["reason"] == "session-handoff-unverified" and "summary.md" in res["summary"]
    assert len(calls(fake, "prompt")) == 1  # s2 was never prompted


def test_lost_session_rotates_instead_of_claiming_the_same_session(fake):
    b = fake["bundle"](PERSIST)
    run_two(fake, b, before_s2=lambda: fake["db"].write_text("{}"))
    finish(b, "product:s2#1")
    plan = receipt(b, "product:s2#1")["identity"]["session_plan"]
    assert plan["action"] == "rotate" and "lost" in plan["reason"]


def test_relocated_bundle_does_not_reuse_the_old_session(fake):
    b = fake["bundle"](PERSIST)
    assert A.run(b, "acpx", adapters=adapters())["attempt"] == "product:s1#1"
    finish(b, "product:s1#1")
    moved = fake["tmp"] / "moved"
    shutil.copytree(b.path, moved)
    b2 = bmod.Bundle(moved)
    role = receipt(b, "product:s1#1")["identity"]["role"]
    pol = S.effective_policy(PERSIST, "product", False)
    probe = adapters()["acpx"]._group_probe
    assert probe(b, pol, "product:s2#1", role, str(b.path), "claude")[0] is False  # original: reusable
    lost, usage = probe(b2, pol, "product:s2#1", role, str(moved), "claude")
    assert lost is True and usage is None


def test_unsupported_model_in_a_group_fails_before_any_prompt(fake):
    b = fake["bundle"](PERSIST)
    A.run(b, "acpx", adapters=adapters({"model": "m-nope"}))
    assert not calls(fake, "prompt")
    res = json.loads((L.attempt_dir(b.path, "product:s1#1") / "result.json").read_text())
    assert res["outputs"]["reason"] == "model-unadvertised"


# --------------------------------------------------------------- planning rules


def _state(digest="d1", attempts=None, **rec):
    base = {"generation": 1, "tasks": 1, "attempts": ["a1"], "digest": digest}
    return {
        "attempts": attempts or {"a1": {"state": "decided"}, "a2": {"state": "running"}},
        "sessions": {"g\0r": {**base, **rec}},
    }


POL = {"policy": "bounded-group", "group": "g", "max_tasks_per_generation": 3, "max_context_tokens": 1000}


def test_unknown_usage_falls_back_to_the_task_limit():
    st = _state()
    assert S.plan_session(st, {"id": "a2"}, POL, "r", "d1", usage=None)["action"] == "reuse"
    assert S.plan_session(_state(tasks=3), {"id": "a2"}, POL, "r", "d1", usage=None)["action"] == "rotate"
    assert S.plan_session(st, {"id": "a2"}, POL, "r", "d1", usage=1500)["action"] == "rotate"


def test_candidate_change_and_role_change_start_new_generations_or_sessions():
    assert S.plan_session(_state(), {"id": "a2"}, POL, "r", "d2")["action"] == "rotate"
    assert S.plan_session(_state(), {"id": "a2"}, POL, "other-role", "d1")["action"] == "new"


def test_dispatch_is_serialized_and_ambiguous_effects_need_recovery():
    busy = _state(attempts={"a1": {"state": "running"}, "a2": {"state": "running"}})
    assert S.plan_session(busy, {"id": "a2"}, POL, "r", "d1")["problem"]["code"] == "session-busy"
    amb = _state(attempts={"a1": {"state": "interrupted"}, "a2": {"state": "running"}})
    assert (
        S.plan_session(amb, {"id": "a2"}, POL, "r", "d1")["problem"]["code"] == "session-reconcile-required"
    )


def test_stale_output_cannot_complete_another_attempt(fake):
    b = fake["bundle"](PERSIST)
    run_two(fake, b)
    finish(b, "product:s2#1")
    with pytest.raises(MomoError):
        R.submit(b, "product:s1#1", {"status": "succeeded", "summary": "late duplicate"})
