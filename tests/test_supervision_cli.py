"""Status/CLI integration of progress, supervision, sessions and trials; repair successors
(REQ-MOMO-019)."""

import json

import pytest
from helpers import approve_plan, make_bundle, make_project, plan_doc
from momotron_lib import bundle as bmod
from momotron_lib import ledger as L
from momotron_lib import progress as PG
from momotron_lib import runner as R
from momotron_lib.errors import MomoError
from momotron_lib.verbs_bundle import supervision_view

pytestmark = pytest.mark.req("REQ-MOMO-019")
STEP = {
    "id": "s1",
    "title": "one",
    "type": "task",
    "executor": {"kind": "agent", "role": "worker"},
    "checks": [{"name": "ok", "argv": ["true"]}],
}


@pytest.fixture
def proj(tmp_path, monkeypatch):
    return make_project(tmp_path, monkeypatch)


def approved(proj, plan_id="plan-a", steps=None):
    b, cfg = make_bundle(proj, plan_doc(steps=steps or [STEP]), plan_id=plan_id)
    bmod.freeze(b, cfg)
    approve_plan(b)
    return b, cfg


def test_status_shows_evidence_source_age_session_and_usage(proj, run_cli):
    b, _ = approved(proj)
    aid = R.claim(b, "s1")["attempt"]
    art = L.attempt_dir(b.path, aid) / "artifacts"
    (art / "note.md").write_text("n\n")
    PG.emit(b, aid, "heartbeat", None, seq=1)
    PG.emit(b, aid, "milestone", {"name": "parsed", "artifact": "note.md"}, seq=2)
    rc, out = run_cli("status", b.path)
    assert rc == 0
    a = out["supervision"]["attempts"][aid]
    assert a["liveness"]["source"] == "worker events" and a["liveness"]["heartbeats"] == 1
    assert "not verified" in a["asserted"]["source"] and a["asserted"]["age_seconds"] >= 0
    assert a["verified"]["last"]["by"] == "artifact" and a["verified"]["age_seconds"] >= 0
    assert a["usage"] == {"available": False, "reason": "acpx did not report usage"}
    assert a["session"] is None  # current-session hand-off: no adapter session
    b.ledger().transact(
        lambda s: L.attempt(s, aid).update(
            receipt={
                "adapter": "acpx",
                "identity": {
                    "session_name": "momo-x",
                    "policy": "persistent-group",
                    "group": "g",
                    "generation": 2,
                },
                "native": {"usage_tokens": 1234},
            }
        )
    )
    v = supervision_view(b.ledger().read())["attempts"][aid]
    assert v["session"]["generation"] == 2 and v["usage"] == {"available": True, "tokens": 1234}


def test_cli_progress_supervise_advise_trial_verbs_return_envelopes(proj, run_cli):
    b, _ = approved(proj)
    aid = R.claim(b, "s1")["attempt"]
    assert run_cli("progress", "emit", b.path, "--attempt", aid, "--kind", "milestone", "--seq", "1")[0] == 0
    assert run_cli("supervise", "run", b.path, "--owner", "o", "--ticks", "1", "--interval", "0")[0] == 0
    rc, out = run_cli("supervise", "status", b.path)
    assert rc == 0 and aid in out["health"]
    rc, out = run_cli("advise", "status", b.path)
    assert rc == 0 and out["status"] == "capability-unavailable"
    rc, out = run_cli("trial", "status", b.path)
    assert rc == 0 and out["trials"] == {}
    rc, out = run_cli("trial", "activate", b.path)
    assert rc == 2 and out["error"]["code"] == "trial-not-authorized"


def test_failed_acceptance_then_explicit_repair_successor_and_fresh_acceptance(proj, run_cli):
    b, _ = approved(proj)
    aid = R.claim(b, "s1")["attempt"]
    R.submit(b, aid, {"status": "failed", "summary": "independent acceptance found a defect"})
    R.decide(b, aid, {"decision": "block", "reason": "acceptance failed; one attempt only"})
    assert b.ledger().read()["runs"]["product"]["nodes"]["s1"]["state"] == "blocked"
    rc, out = run_cli("successor", b.path, "plan-a-repair-1", "--repair")
    assert rc == 0 and out["successor_of"]["repairs"] == "1"
    s = bmod.Bundle(out["bundle"])
    assert s.ledger().read()["attempts"] == {}  # fresh state; nothing reused
    approve_plan(s)
    aid2 = R.claim(s, "s1")["attempt"]
    R.submit(s, aid2, {"status": "succeeded", "summary": "fresh acceptance passed"})
    R.decide(s, aid2, {"decision": "accept", "reason": "checks passed"})
    assert s.ledger().read()["runs"]["product"]["nodes"]["s1"]["state"] == "succeeded"
    assert b.ledger().read()["runs"]["product"]["nodes"]["s1"]["state"] == "blocked"  # history kept


def test_repair_successors_are_bounded_without_an_operator_rescope(proj, run_cli):
    b, _ = approved(proj)
    path = b.path
    for i in (1, 2):
        rc, out = run_cli("successor", path, f"plan-a-r{i}", "--repair")
        assert rc == 0 and out["successor_of"]["repairs"] == str(i)
        path = out["bundle"]
    from pathlib import Path

    assert (Path(path) / "references" / "predecessor" / "predecessor" / "execution-summary.json").is_file()
    rc, out = run_cli("successor", path, "plan-a-r3", "--repair")
    assert rc == 2 and out["error"]["code"] == "successor-limit"
    rc, out = run_cli(
        "successor", path, "plan-a-r3", "--repair", "--rescope-actor", "worker", "--rescope-evidence", "x"
    )
    assert rc == 2  # a non-human cannot re-scope
    rc, out = run_cli(
        "successor",
        path,
        "plan-a-r3",
        "--repair",
        "--rescope-actor",
        "alice",
        "--rescope-evidence",
        "operator re-scoped the repair",
    )
    assert rc == 0 and out["successor_of"]["repairs"] == "3"
    assert bmod.Bundle(out["bundle"]).plan()["successor_of"]["rescoped_by"] == "alice"
    rc, out = run_cli("successor", path, "plan-a-amend")  # a non-repair amendment is not counted
    assert rc == 0 and out["successor_of"]["repairs"] == "2"


def test_progress_view_limit_zero_returns_no_events(proj):
    b, _ = approved(proj)
    aid = R.claim(b, "s1")["attempt"]
    PG.emit(b, aid, "milestone", {"name": "a"}, seq=1)
    assert PG.view(b.ledger().read(), aid, limit=0)["events"] == []
    with pytest.raises(MomoError):
        PG.view(b.ledger().read(), "product:nope#1")


def test_new_modules_ship_in_the_skill_tree():
    from conftest import SKILL

    lib = SKILL / "scripts" / "momotron_lib"
    for mod in ("progress", "supervisor", "sessions", "advisor", "trial"):
        assert (lib / f"{mod}.py").is_file(), mod
    assert (
        json.loads((SKILL / "schemas" / "progress-event.schema.json").read_text())["additionalProperties"]
        is False
    )
