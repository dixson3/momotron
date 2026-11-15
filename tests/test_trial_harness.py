"""Budgeted live-trial harness against the frozen supervised-live graph and /2 checker
(REQ-MOMO-019). No model calls: everything is ledger bookkeeping and deterministic fixtures."""

import json
import shutil
import subprocess
import sys
import threading
import time

import pytest
import yaml
from conftest import ROOT
from helpers import approve_plan, make_bundle, make_project, plan_doc
from momotron_lib import bundle as bmod
from momotron_lib import runner as R
from momotron_lib import trial as T
from momotron_lib.errors import MomoError

pytestmark = pytest.mark.req("REQ-MOMO-019")
SRC = ROOT / "Momotron" / "supervised-execution-repair-1"
LIVE = SRC / "processes" / "supervised-live"
CHECKER = SRC / "plan-assets" / "check-evidence.py"
GATE = "evaluation/authorize-live"


def auth_doc(**over):
    doc = {
        "schema": "supervised-live-authorization/1",
        "id": "trial-1",
        "actor": "alice",
        "model_id": "provider/model-x",
        "fixture_ids": ["fixture-a", "fixture-b"],
        "limits": {"prompts": 24, "seconds": 2700, "attempt_seconds": 600},
    }
    doc.update(over)
    return doc


@pytest.fixture
def live(tmp_path, monkeypatch):
    if not (LIVE / "process.yaml").is_file():
        pytest.skip("frozen supervised-live process not present in this checkout")
    proc = yaml.safe_load((LIVE / "process.yaml").read_text())
    files = {"agents/evaluator.md": (LIVE / "agents" / "evaluator.md").read_text()}
    proj = make_project(tmp_path, monkeypatch, processes=[(proc, files)])
    doc = plan_doc(
        steps=[{"id": "evaluation", "title": "live", "type": "process", "process": "supervised-live"}],
        bindings={"repo": {"description": "disposable checkout"}},
    )
    b, cfg = make_bundle(proj, doc)
    bmod.freeze(b, cfg)
    approve_plan(b)
    (tmp_path / "checkout").mkdir()
    bmod.record_bindings(b, {"repo": str(tmp_path / "checkout")})
    return b


def authorize(b, doc=None, outcome="approve"):
    doc = doc or auth_doc()
    R.gate(b, GATE, outcome, doc["actor"], json.dumps(doc))
    return doc


def code(fn):
    with pytest.raises(MomoError) as ei:
        fn()
    return ei.value.code


# ------------------------------------------------------------ frozen product graph


def test_reject_skips_evaluation_and_rollout_with_zero_live_claims(live):
    b = live
    R.gate(b, GATE, "reject", "alice", "not now")
    st = b.ledger().read()
    nodes = st["runs"]["product"]["nodes"]
    assert (
        nodes["evaluation/evaluate"]["state"] == "skipped"
        and nodes["evaluation/rollout"]["state"] == "skipped"
    )
    assert not [a for a in st["attempts"].values() if a["node"] == "evaluation/evaluate"]
    assert code(lambda: R.claim(b)) in ("nothing-ready", "no-run", "not-approved")
    assert code(lambda: T.activate(b, "product", time.time())) == "trial-not-authorized"


def test_gate_stays_blocked_until_an_operator_approves(live):
    b = live
    assert code(lambda: T.activate(b, "product", time.time())) == "trial-not-authorized"
    with pytest.raises(MomoError):
        R.gate(b, GATE, "approve", "worker", json.dumps(auth_doc()))  # a worker cannot authorize
    authorize(b)
    assert R.claim(b)["node"] == "evaluation/evaluate"


# ------------------------------------------------------- authorization and budget


def test_authorization_is_durable_across_restart_and_never_reset(live):
    b = live
    authorize(b)
    first = T.activate(b, "product", 1000.0)
    again = T.activate(bmod.Bundle(b.path), "product", 5000.0)  # restart: new process view
    assert again["activated_at"] == 1000.0 and again["deadline"] == 1000.0 + 2700
    T.reserve(b, "trial-1", "r1", "a1", "smoke", 1001.0)
    assert T.reserve(bmod.Bundle(b.path), "trial-1", "r1", "a1", "smoke", 1002.0)["idempotent"] is True
    assert len(b.ledger().read()["trial_authorizations"]["trial-1"]["reservations"]) == 1
    assert first["authorization"] == auth_doc()


@pytest.mark.parametrize(
    "limits,err",
    [
        ({"prompts": 25, "seconds": 2700, "attempt_seconds": 600}, "limits.prompts"),
        ({"prompts": 24, "seconds": 9999, "attempt_seconds": 600}, "limits.seconds"),
        ({"prompts": 24, "seconds": 2700}, "limits.attempt_seconds"),
    ],
)
def test_limits_above_the_ceiling_are_refused(live, limits, err):
    b = live
    authorize(b, auth_doc(limits=limits))
    with pytest.raises(MomoError) as ei:
        T.activate(b, "product", 1000.0)
    assert ei.value.code == "trial-authorization-invalid" and err in ei.value.message


def test_lower_operator_limits_and_concurrent_reservations(live):
    b = live
    authorize(b, auth_doc(limits={"prompts": 3, "seconds": 600, "attempt_seconds": 60}))
    T.activate(b, "product", 1000.0)
    ok, refused = [], []

    def worker(i):
        try:
            ok.append(T.reserve(b, "trial-1", f"r{i}", f"a{i}", "worker", 1001.0)["id"])
        except MomoError as e:
            refused.append(e.code)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert len(ok) == 3 and refused == ["trial-budget-exhausted"] * 5
    assert len(b.ledger().read()["trial_authorizations"]["trial-1"]["reservations"]) == 3


def test_deadline_attempt_time_and_cost_telemetry_stop_new_calls(live):
    b = live
    authorize(b, auth_doc(limits={"prompts": 10, "seconds": 100, "attempt_seconds": 30}))
    T.activate(b, "product", 1000.0)
    T.reserve(b, "trial-1", "r1", "a1", "worker", 1001.0)
    T.add_segment(b, "trial-1", "a1", "active", 1001.0, 1031.0)
    assert code(lambda: T.reserve(b, "trial-1", "r2", "a1", "retry", 1032.0)) == "trial-attempt-time"
    assert code(lambda: T.reserve(b, "trial-1", "r3", "a2", "worker", 1100.0)) == "trial-deadline"
    assert (
        code(lambda: T.add_segment(b, "trial-1", "a1", "active", 1010.0, 1020.0)) == "trial-segment-invalid"
    )


def test_monetary_limit_without_cost_telemetry_blocks_launch(live):
    b = live
    authorize(b, auth_doc(limits={"prompts": 5, "seconds": 600, "attempt_seconds": 60, "cost": 5}))
    T.activate(b, "product", 1000.0)
    assert (
        code(lambda: T.reserve(b, "trial-1", "r1", "a1", "worker", 1001.0))
        == "trial-cost-telemetry-unavailable"
    )


# ------------------------------------------------------------ child decisions


def test_child_decision_pause_resume_and_refusals(live):
    b = live
    authorize(b)
    T.activate(b, "product", 1000.0)
    req = T.request_child_decision(
        b,
        "trial-1",
        "q1",
        "product:evaluation/evaluate#1",
        "/tmp/child",
        "review/approval",
        "pk-1",
        "d" * 64,
        "approve",
        1010.0,
        timeout=600,
    )
    assert req["status"] == "pending"
    assert T.status_view(b.ledger().read())["trial-1"]["pending_child_decisions"][0]["request_id"] == "q1"
    assert (
        code(
            lambda: T.resolve_child_decision(
                b, "trial-1", "q1", "approve", "worker", "auto", "d" * 64, 1020.0
            )
        )
        == "human-required"
    )
    assert (
        code(lambda: T.resolve_child_decision(b, "trial-1", "q1", "approve", "alice", "ok", "e" * 64, 1020.0))
        == "trial-decision-stale"
    )
    d = T.resolve_child_decision(b, "trial-1", "q1", "approve", "alice", "reviewed", "d" * 64, 1030.0)
    assert d["actor"] == "alice"
    again = T.resolve_child_decision(b, "trial-1", "q1", "approve", "alice", "reviewed", "d" * 64, 1031.0)
    assert again["idempotent"] is True
    assert (
        code(lambda: T.resolve_child_decision(b, "trial-1", "q1", "reject", "alice", "x", "d" * 64, 1032.0))
        == "trial-decision-conflict"
    )
    rec = b.ledger().read()["trial_authorizations"]["trial-1"]
    assert len(rec["child_decisions"]) == 1 and rec["pending_child"] == {}


def test_timeout_and_budget_exhaustion_during_a_human_wait(live):
    b = live
    authorize(b, auth_doc(limits={"prompts": 5, "seconds": 100, "attempt_seconds": 60}))
    T.activate(b, "product", 1000.0)
    T.request_child_decision(
        b, "trial-1", "q1", "p#1", "/c", "g", "pk", "d" * 64, "approve", 1001.0, timeout=10
    )
    T.add_segment(b, "trial-1", "p#1", "suspended", 1001.0, 1050.0)  # waiting: not active time
    assert (
        code(
            lambda: T.resolve_child_decision(b, "trial-1", "q1", "approve", "alice", "late", "d" * 64, 1050.0)
        )
        == "trial-decision-timeout"
    )
    assert (
        b.ledger().read()["trial_authorizations"]["trial-1"]["pending_child"]["q1"]["status"] == "timed-out"
    )
    assert code(lambda: T.reserve(b, "trial-1", "r9", "p#1", "worker", 1200.0)) == "trial-deadline"
    assert T.active_seconds(b.ledger().read()["trial_authorizations"]["trial-1"]["attempts"]["p#1"]) == 0


# ---------------------------------------------------------- fixtures and manifest


def test_fixtures_are_recreated_from_immutable_inputs(tmp_path):
    src = tmp_path / "input"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "a.py").write_text("x = 1\n")
    out = T.prepare_fixture(src, tmp_path / "run-1")
    assert out["fixture_input_digest"] == T.tree_digest(src)
    assert code(lambda: T.prepare_fixture(src, tmp_path / "run-1")) == "trial-fixture-exists"


def _checker(tmp_path, trial_json, b):
    packet = tmp_path / "packet.json"
    packet.write_text(json.dumps({"bundle": str(b.path), "run": "product"}))
    checker = tmp_path / "check-evidence.py"
    shutil.copy2(CHECKER, checker)  # the plan's frozen /2 checker, unmodified
    return subprocess.run(
        [sys.executable, str(checker), "trial", str(trial_json), str(packet)],
        capture_output=True,
        text=True,
        timeout=60,
    )


def _manifest(b, tmp_path, ended_at, verdict_override=None, drop_auth=False):
    art = tmp_path / "art"
    art.mkdir(exist_ok=True)
    (art / "harness.log").write_text("ok\n")
    checks = [
        {
            "argv": ["uv", "run", "pytest", "-q", "tests/test_trial_harness.py"],
            "exit_code": 0,
            "log": "harness.log",
        }
    ]
    doc = T.write_manifest(
        b,
        "trial-1",
        art,
        ended_at,
        {"status": "NOT_RUN", "reason": "no live calls in synthetic tests"},
        T.not_run(["fixture-a", "fixture-b"], "no live calls in synthetic tests"),
        checks,
    )
    if verdict_override:
        doc = dict(doc, verdict=verdict_override, violations=[])
        (art / "trial.json").write_text(json.dumps(doc))
    if drop_auth:
        (art / "authorization.json").unlink()
    return art / "trial.json", doc


def test_inconclusive_manifest_passes_the_frozen_checker(live, tmp_path):
    b = live
    authorize(b)
    T.activate(b, "product", 1000.0)
    path, doc = _manifest(b, tmp_path, 1500.0)
    assert doc["verdict"] == "INCONCLUSIVE" and doc["prompt_count"] == 0 and doc["elapsed_seconds"] == 500.0
    p = _checker(tmp_path, path, b)
    assert p.returncode == 0, p.stdout + p.stderr


def test_overrun_is_truthful_fail_and_a_green_relabel_is_rejected(live, tmp_path):
    b = live
    authorize(b, auth_doc(limits={"prompts": 5, "seconds": 100, "attempt_seconds": 60}))
    T.activate(b, "product", 1000.0)
    path, doc = _manifest(b, tmp_path, 1500.0)
    assert doc["verdict"] == "FAIL" and doc["violations"]
    assert _checker(tmp_path, path, b).returncode == 0
    path, _ = _manifest(b, tmp_path, 1500.0, verdict_override="INCONCLUSIVE")
    assert _checker(tmp_path, path, b).returncode != 0


def test_malformed_or_missing_evidence_is_rejected(live, tmp_path):
    b = live
    authorize(b)
    T.activate(b, "product", 1000.0)
    path, _ = _manifest(b, tmp_path, 1500.0, drop_auth=True)
    assert _checker(tmp_path, path, b).returncode != 0
    path, doc = _manifest(b, tmp_path, 1500.0)
    path.write_text(json.dumps(dict(doc, prompt_count=7)))
    assert _checker(tmp_path, path, b).returncode != 0
    path.write_text("{not json")
    assert _checker(tmp_path, path, b).returncode != 0
