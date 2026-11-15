"""Runner-owned structured progress (REQ-MOMO-015)."""

import json
import threading
from pathlib import Path

import pytest
from helpers import approve_plan, make_bundle, make_project, plan_doc
from momotron_lib import bundle as bmod
from momotron_lib import ledger as L
from momotron_lib import progress as PG
from momotron_lib import runner as R
from momotron_lib.errors import MomoError

pytestmark = pytest.mark.req("REQ-MOMO-015")
STEP = {
    "id": "s1",
    "title": "one",
    "type": "task",
    "executor": {"kind": "agent", "role": "worker"},
    "checks": [{"name": "ok", "argv": ["true"]}],
}


@pytest.fixture
def running(tmp_path, monkeypatch):
    proj = make_project(tmp_path, monkeypatch)
    b, cfg = make_bundle(proj, plan_doc(steps=[STEP, dict(STEP, id="s2", depends_on=["s1"])]))
    bmod.freeze(b, cfg)
    approve_plan(b)
    claimed = R.claim(b, "s1")
    return b, claimed["attempt"]


def code(fn):
    with pytest.raises(MomoError) as ei:
        fn()
    return ei.value.code


def test_ordered_emission_duplicates_stale_and_gaps(running):
    b, aid = running
    assert PG.emit(b, aid, "milestone", {"name": "parsed"}, seq=1)["recorded"] == "milestone"
    assert PG.emit(b, aid, "milestone", {"name": "parsed"}, seq=1)["duplicate"] is True
    assert code(lambda: PG.emit(b, aid, "milestone", {"name": "different"}, seq=1)) == "progress-stale"
    assert code(lambda: PG.emit(b, aid, "milestone", {"name": "skip"}, seq=3)) == "progress-gap"
    assert PG.emit(b, aid, "checkpoint", {"message": "half"}, seq=2, event_id="e2")["seq"] == 2
    assert PG.emit(b, aid, "checkpoint", {"message": "resent"}, seq=3, event_id="e2")["duplicate"] is True
    v = PG.view(b.ledger().read(), aid)
    assert v["seq"] == 2 and [e["seq"] for e in v["events"]] == [1, 2]


def test_forged_check_pass_is_an_assertion_not_verification(running):
    b, aid = running
    PG.emit(b, aid, "check-result", {"name": "pytest", "passed": True, "exit_code": 0}, seq=1)
    v = PG.view(b.ledger().read(), aid)
    assert v["asserted"]["kind"] == "check-result" and v["verified"] is None


def test_verified_clock_advances_only_on_runner_evidence(running):
    b, aid = running
    art = L.attempt_dir(b.path, aid) / "artifacts"
    (art / "notes.md").write_text("checkpoint\n")
    out = PG.emit(b, aid, "checkpoint", {"artifact": "notes.md"}, seq=1)
    assert out["verified"] is True
    assert PG.view(b.ledger().read(), aid)["verified"]["by"] == "artifact"
    assert (
        code(lambda: PG.emit(b, aid, "checkpoint", {"artifact": "../packet.json"}, seq=2))
        == "progress-invalid"
    )
    assert (
        code(lambda: PG.emit(b, aid, "checkpoint", {"artifact": "missing.md"}, seq=2)) == "progress-invalid"
    )
    R.submit(b, aid, {"status": "succeeded"})
    v = PG.view(b.ledger().read(), aid)
    assert v["verified"]["by"] == "runner-checks" and v["events"][-1]["source"] == "runner"


def test_noisy_heartbeats_show_liveness_but_no_progress(running):
    b, aid = running
    for i in range(1, 51):
        PG.emit(b, aid, "heartbeat", None, seq=i)
    v = PG.view(b.ledger().read(), aid)
    assert v["heartbeats"] == 50 and v["liveness"]["seq"] == 50
    assert v["events"] == [] and v["asserted"] is None and v["verified"] is None


@pytest.mark.parametrize("finish", ["submit", "interrupt"])
def test_finished_or_cancelled_attempts_reject_late_events(running, finish):
    b, aid = running
    PG.emit(b, aid, "milestone", {"name": "a"}, seq=1)
    if finish == "submit":
        R.submit(b, aid, {"status": "succeeded"})
    else:
        b.ledger().transact(lambda s: L.interrupt(s, aid, "cancelled by operator"))
    assert code(lambda: PG.emit(b, aid, "milestone", {"name": "late"}, seq=2)) == "progress-stale-attempt"


@pytest.mark.parametrize(
    "kind,data,err",
    [
        ("completed", {}, "unknown event kind"),
        ("milestone", {"approve": True}, "not allowed"),
        ("milestone", {"exit_code": True}, "must be int"),
        ("milestone", {"argv": ["ok", 3]}, "argv"),
        ("milestone", {"message": "x" * 5000}, "exceeds"),
        ("milestone", ["not", "an", "object"], "JSON object"),
    ],
)
def test_malformed_payloads_are_rejected(running, kind, data, err):
    b, aid = running
    with pytest.raises(MomoError) as ei:
        PG.emit(b, aid, kind, data, seq=1)
    assert ei.value.code == "progress-invalid" and err in ei.value.message
    assert PG.view(b.ledger().read(), aid)["seq"] == 0


def test_payloads_are_redacted_and_bounded(running):
    b, aid = running
    PG.emit(b, aid, "blocker", {"message": "auth failed: Bearer abc.def api_key=XYZ123 " + "y" * 600}, seq=1)
    msg = PG.view(b.ledger().read(), aid)["events"][0]["data"]["message"]
    assert "abc.def" not in msg and "XYZ123" not in msg and len(msg) <= PG.MAX_STR


def test_wrong_identity_is_rejected(running):
    b, aid = running
    assert (
        code(lambda: PG.emit(b, aid, "milestone", {}, seq=1, definition_digest="0" * 64))
        == "progress-wrong-identity"
    )
    assert PG.emit(b, aid, "milestone", {}, seq=1, definition_digest=b.definition_digest())["seq"] == 1


def test_concurrent_writers_never_share_a_sequence(running):
    b, aid = running
    results = []

    def writer(name):
        for _ in range(20):
            seq = PG.view(b.ledger().read(), aid)["seq"] + 1
            try:
                results.append((name, PG.emit(b, aid, "milestone", {"name": name}, seq=seq)["seq"]))
            except MomoError as e:
                assert e.code in ("progress-stale", "progress-gap")

    threads = [threading.Thread(target=writer, args=(f"w{i}",)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    v = PG.view(b.ledger().read(), aid, limit=500)
    seqs = [e["seq"] for e in v["events"]]
    assert seqs == list(range(1, len(seqs) + 1)) and len(seqs) == len({s for _, s in results})


def test_retention_archives_old_events_with_audit_links(running):
    b, aid = running
    for i in range(1, PG.KEEP + 6):
        PG.emit(b, aid, "milestone", {"name": f"m{i}"}, seq=i)
    v = PG.view(b.ledger().read(), aid, limit=1000)
    assert v["events_inline"] <= PG.KEEP and v["archives"]
    blob = b.ledger().get_blob(v["archives"][0]["blob"])
    assert blob["events"][0]["seq"] == 1
    archived = sum(a["last_seq"] - a["first_seq"] + 1 for a in v["archives"])
    assert archived + v["events_inline"] == PG.KEEP + 5


def test_events_never_change_definition_completion_or_approval(running):
    b, aid = running
    before = b.ledger().read()
    digest = b.definition_digest()
    for i, kind in enumerate(("milestone", "check-result", "question", "blocker", "checkpoint"), start=1):
        PG.emit(b, aid, kind, {"name": kind, "passed": True}, seq=i)
    after = b.ledger().read()
    assert b.definition_digest() == digest
    assert after["approvals"] == before["approvals"] and after["decisions"] == before["decisions"]
    assert after["runs"]["product"]["nodes"] == before["runs"]["product"]["nodes"]
    assert after["attempts"][aid]["state"] == "running"


def test_cli_emit_show_and_projection(running, run_cli):
    b, aid = running
    rc, out = run_cli(
        "progress",
        "emit",
        b.path,
        "--attempt",
        aid,
        "--kind",
        "checkpoint",
        "--seq",
        "1",
        "--data",
        json.dumps({"message": "via cli"}),
    )
    assert rc == 0 and out["recorded"] == "checkpoint"
    rc, out = run_cli("progress", "emit", b.path, "--attempt", aid, "--kind", "checkpoint", "--seq", "5")
    assert rc == 2 and out["error"]["code"] == "progress-gap"
    rc, out = run_cli("progress", "show", b.path, "--attempt", aid)
    assert rc == 0 and out["seq"] == 1 and out["events"][0]["data"]["message"] == "via cli"
    proj = json.loads((Path(L.attempt_dir(b.path, aid)) / "progress.json").read_text())
    assert proj["seq"] == 1
