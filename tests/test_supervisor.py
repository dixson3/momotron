"""Deterministic foreground supervision (REQ-MOMO-016)."""

import time

import pytest
from helpers import approve_plan, make_bundle, make_project, plan_doc
from momotron_lib import bundle as bmod
from momotron_lib import ledger as L
from momotron_lib import progress as PG
from momotron_lib import runner as R
from momotron_lib import supervisor as SV
from momotron_lib.errors import MomoError

pytestmark = pytest.mark.req("REQ-MOMO-016")
STEP = {"id": "s1", "title": "one", "type": "task", "executor": {"kind": "agent", "role": "worker"}}
CFG = {**SV.DEFAULTS, "quiet_after": 60.0, "stall_after": 300.0}


@pytest.fixture
def running(tmp_path, monkeypatch):
    proj = make_project(tmp_path, monkeypatch)
    b, cfg = make_bundle(proj, plan_doc(steps=[STEP, dict(STEP, id="s2", depends_on=["s1"])]))
    bmod.freeze(b, cfg)
    approve_plan(b)
    return b, R.claim(b, "s1")["attempt"]


def health(b, aid, now, prev=None, cfg=CFG):
    return SV.classify(b.ledger().read(), aid, now, cfg, prev)


def code(fn):
    with pytest.raises(MomoError) as ei:
        fn()
    return ei.value.code


def test_missing_telemetry_is_unknown_even_with_a_live_process(running):
    b, aid = running
    b.ledger().transact(lambda s: L.set_receipt(s, aid, {"adapter": "acpx", "pid": 1}))
    h = health(b, aid, time.time() + 10_000)
    assert h["health"] == "unknown" and "telemetry" in h["why"]


def test_healthy_quiet_and_provider_delay_within_budget(running):
    b, aid = running
    PG.emit(b, aid, "milestone", {"name": "parsed"}, seq=1)
    t0 = time.time()
    assert health(b, aid, t0 + 10)["health"] == "healthy"
    assert health(b, aid, t0 + 200)["health"] == "quiet"  # a slow provider is not a stall
    assert health(b, aid, t0 + 290)["health"] == "quiet"


def test_stalled_requires_liveness_without_progress(running):
    b, aid = running
    PG.emit(b, aid, "milestone", {"name": "parsed"}, seq=1)
    t0 = time.time()
    assert health(b, aid, t0 + 1000)["health"] == "unknown"  # silent: no proof of a stall
    time.sleep(0.01)
    PG.emit(b, aid, "heartbeat", None, seq=2)
    assert health(b, aid, t0 + 1000)["health"] == "stalled"


def test_clock_backwards_or_jump_is_unknown_not_stalled(running):
    b, aid = running
    PG.emit(b, aid, "milestone", {"name": "a"}, seq=1)
    PG.emit(b, aid, "heartbeat", None, seq=2)
    t0 = time.time()
    assert health(b, aid, t0 + 1000, prev=t0 + 2000)["health"] == "unknown"  # backwards
    assert health(b, aid, t0 + 1000, prev=t0 - 5000)["health"] == "unknown"  # suspended host
    assert health(b, aid, t0 + 1000, prev=t0 + 990)["health"] == "stalled"


def test_blocked_and_budget_exhaustion_escalate_under_act_only(running):
    b, aid = running
    PG.emit(b, aid, "milestone", {"name": "a"}, seq=1)
    t0 = time.time()
    cfg = {**CFG, "attempt_seconds": 30.0}
    assert health(b, aid, t0 + 40, cfg=cfg).get("budget_exhausted") is True
    clock = iter([t0 + 40, t0 + 40, t0 + 40])
    out = SV.supervise(b, "obs", 1, 0, "observe", cfg, clock=lambda: next(clock), sleep=lambda s: None)
    assert out["last"]["actions"] == [] and SV.status_view(b.ledger().read())["actions"] == []
    b.ledger().transact(lambda s: s["supervision"]["health"].clear())
    clock = iter([t0 + 41, t0 + 41, t0 + 41])
    out = SV.supervise(b, "act", 1, 0, "act", cfg, clock=lambda: next(clock), sleep=lambda s: None)
    assert [a["kind"] for a in out["last"]["actions"]] == ["escalate"]
    b.ledger().transact(lambda s: L.interrupt(s, aid, "operator cancelled"))
    assert health(b, aid, t0 + 50)["health"] == "blocked"


def test_two_supervisors_one_lease_and_dead_owner_takeover_fences(running):
    b, _ = running
    now = time.time()
    a = SV.acquire(b, "alpha", now, ttl=60)
    assert code(lambda: SV.acquire(b, "beta", now + 1, ttl=60)) == "supervisor-busy"
    # alpha dies: its lease expires, beta takes over with a higher fencing token
    bl = SV.acquire(b, "beta", now + 61, ttl=60)
    assert bl["token"] > a["token"]
    assert (
        code(lambda: SV.apply_action(b, a["token"], "x1", "escalate", None, now + 62)) == "supervisor-fenced"
    )
    assert SV.apply_action(b, bl["token"], "x1", "escalate", None, now + 62)["token"] == bl["token"]
    # a late alpha tick is rejected, never applied
    assert code(lambda: SV.tick(b, a["token"], now + 63, CFG)) == "supervisor-fenced"


def test_actions_are_idempotent_and_revision_checked(running):
    b, aid = running
    now = time.time()
    tok = SV.acquire(b, "alpha", now)["token"]
    first = SV.apply_action(b, tok, "cp-1", "request-checkpoint", aid, now)
    again = SV.apply_action(b, tok, "cp-1", "request-checkpoint", aid, now)
    assert again["idempotent"] is True and again["revision"] == first["revision"]
    assert PG.view(b.ledger().read(), aid)["checkpoint_requested"]["action"] == "cp-1"
    stale = b.ledger().read()["revision"] - 1
    assert (
        code(lambda: SV.apply_action(b, tok, "cp-2", "escalate", aid, now, expected_revision=stale))
        == "revision-conflict"
    )
    assert code(lambda: SV.apply_action(b, tok, "x", "cancel", aid, now)) == "supervisor-action-invalid"


def test_supervision_never_dispatches_claims_or_decides(running):
    b, aid = running
    PG.emit(b, aid, "milestone", {"name": "a"}, seq=1)
    before = b.ledger().read()
    t0 = time.time()
    clock = iter(t0 + 400 + i for i in range(20))
    for owner in ("alpha", "beta"):  # sequential runs, as after a crash and restart
        SV.supervise(b, owner, 3, 0, "act", CFG, clock=lambda: next(clock), sleep=lambda s: None)
    after = b.ledger().read()
    assert set(after["attempts"]) == set(before["attempts"])
    assert after["attempts"][aid]["state"] == "running"
    assert after["decisions"] == before["decisions"] and after["approvals"] == before["approvals"]
    assert after["runs"]["product"]["nodes"] == before["runs"]["product"]["nodes"]


def test_stop_and_resume(running, run_cli):
    b, _ = running
    rc, out = run_cli("supervise", "stop", b.path)
    assert rc == 0 and out["stop_requested"]
    rc, out = run_cli("supervise", "run", b.path, "--owner", "alpha", "--ticks", "3", "--interval", "0")
    assert rc == 0 and out["stopped"] == "stop requested" and out["ticks"] == 0
    rc, out = run_cli("supervise", "run", b.path, "--owner", "alpha", "--ticks", "2", "--interval", "0")
    assert out["stopped"] == "ticks" and out["ticks"] == 2  # a fresh run clears the stop request
    rc, out = run_cli("supervise", "status", b.path)
    assert rc == 0 and out["lease"] is None and out["token"] >= 2
