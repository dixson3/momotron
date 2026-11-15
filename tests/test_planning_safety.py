"""Publication exclusion, bound-review cancellation and publication crash recovery
(REQ-MOMO-014.c; acceptance findings R1/R2 of the supervised-execution plan).

Every scenario uses a temporary project. Separate-process tests use file barriers with
bounded waits and kill any child that outlives its timeout.
"""

import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from conftest import SKILL
from helpers import make_project
from momotron_lib import adapters as A
from momotron_lib import bundle as bmod
from momotron_lib import ledger as L
from momotron_lib import planning as P
from momotron_lib import runner as R
from momotron_lib.errors import MomoError
from test_planning import SCOPE_GATE, Worker, drive, reject_review, start, to_review_handoff

pytestmark = pytest.mark.req("REQ-MOMO-014")
SCRIPTS = SKILL / "scripts"
MEMBERS = ("plan.yaml", "plan-assets", "processes")
ALL_POINTS = [
    "plan.yaml:staged",
    "plan.yaml:installed",
    "plan.yaml:done",
    "plan-assets:staged",
    "plan-assets:moved-old",
    "plan-assets:installed",
    "plan-assets:done",
    "processes:staged",
    "processes:installed",
    "processes:done",
    "applied",
]


@pytest.fixture
def proj(tmp_path, monkeypatch):
    return make_project(tmp_path, monkeypatch)


@pytest.fixture(autouse=True)
def _no_hook():
    P.FAULT_HOOK = None
    yield
    P.FAULT_HOOK = None


class Crash(Exception):
    pass


class AssetWorker(Worker):
    """A drafter that changes plan.yaml and adds a plan-assets file, so every member moves."""

    def __call__(self, p):
        out = super().__call__(p)
        if p.get("candidate_dir"):
            d = Path(p["candidate_dir"])
            (d / "plan-assets").mkdir(exist_ok=True)
            (d / "plan-assets" / "note.md").write_text("drafted note\n")
        return out


def asset_worker() -> Worker:
    return AssetWorker()


def publish_ready(b, cfg, w):
    """Drive planning until the draft is accepted and publish-candidate is next."""
    drive(b, cfg, w)
    R.gate(b, SCOPE_GATE, "approve", "alice", "scope ok")
    for _ in range(20):
        st = b.ledger().read()
        drafts = [a for a in st["attempts"].values() if a["node"] == "planning/draft/draft"]
        if drafts and drafts[-1]["state"] == "decided":
            return
        out = A.run(b, cfg=cfg, max_steps=1)
        if out.get("attempt") and out["result"] == "work-ready":
            R.submit(b, out["attempt"], w(json.loads(Path(out["packet_path"]).read_text())), cfg=cfg)
    raise AssertionError("draft never accepted")


def must(x):
    assert x is not None
    return x


def crash_at(point):
    def hook(p, _path):
        if p == point:
            raise Crash(point)

    return hook


def leftovers(b) -> list[str]:
    return sorted(p.name for p in b.path.iterdir() if p.name.endswith((".pubtmp", ".pubold", ".tmp")))


def codes(*calls) -> list[str]:
    out = []
    for c in calls:
        try:
            c()
            out.append("allowed")
        except MomoError as e:
            out.append(e.code)
    return out


def child_env(tmp_path) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONPATH")}
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")
    return env


def spawn(tmp_path, code: str, *args) -> subprocess.Popen:
    script = tmp_path / f"child-{time.monotonic_ns()}.py"
    script.write_text(f"import sys\nsys.path.insert(0, {str(SCRIPTS)!r})\n" + textwrap.dedent(code))
    return subprocess.Popen(
        [sys.executable, str(script), *map(str, args)],
        env=child_env(tmp_path),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def wait_for(path: Path, proc: subprocess.Popen, timeout=60.0):
    deadline = time.monotonic() + timeout
    while not path.exists():
        if proc.poll() is not None:
            raise AssertionError(
                f"child exited early ({proc.returncode}): {proc.stderr.read() if proc.stderr else ''}"
            )
        if time.monotonic() > deadline:
            raise AssertionError(f"barrier {path.name} not reached in {timeout}s")
        time.sleep(0.02)


def reap(*procs):
    for p in procs:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=10)


PUBLISH_CHILD = """
import json, time
from pathlib import Path
from momotron_lib import config as cfgmod
from momotron_lib import planning as P
from momotron_lib.bundle import Bundle
bundle, proj, ready, release, point = sys.argv[1:6]
def hook(p, _path):
    if p == point:
        Path(ready).write_text("x")
        deadline = time.monotonic() + 60
        while not Path(release).exists():
            if time.monotonic() > deadline:
                raise SystemExit("release barrier timeout")
            time.sleep(0.02)
P.FAULT_HOOK = hook
out = P.publish(Bundle(bundle), cfgmod.resolve(Path(proj)))
print(json.dumps({"published": out.get("published"), "revision": out.get("candidate_revision")}))
"""

KILL_CHILD = """
import os, signal
from pathlib import Path
from momotron_lib import config as cfgmod
from momotron_lib import planning as P
from momotron_lib.bundle import Bundle
bundle, proj, point = sys.argv[1:4]
def hook(p, _path):
    if p == point:
        os.kill(os.getpid(), signal.SIGKILL)
P.FAULT_HOOK = hook
P.publish(Bundle(bundle), cfgmod.resolve(Path(proj)))
raise SystemExit("hook point never reached")
"""

FREEZE_CHILD = """
import json
from pathlib import Path
from momotron_lib import bundle as bmod
from momotron_lib import config as cfgmod
from momotron_lib.errors import MomoError
bundle, proj = sys.argv[1:3]
try:
    bmod.freeze(bmod.Bundle(bundle), cfgmod.resolve(Path(proj)))
    print(json.dumps({"code": "ok"}))
except MomoError as e:
    print(json.dumps({"code": e.code}))
"""


# ------------------------------------------------- R1: publication exclusion


def test_r1_competing_transitions_are_refused_while_publication_is_prepared(proj):
    """Deterministic interleaving of the reviewed R1 reproduction: an old candidate is
    reviewable while a new one is publishing; no approval or product claim can slip in."""
    b, cfg = start(proj)
    w = Worker()
    to_review_handoff(b, cfg, w)
    R.start_review(b, "alice")
    reject_review(b, cfg, w)
    P.revise(b, "alice", "new draft")
    w.steps = [w.steps[0], dict(w.steps[0], id="s2", depends_on=["s1"])]
    seen = {}

    def hook(point, _path):
        if point == "plan.yaml:installed" and not seen:
            assert b.ledger().read()["planning"]["publication"]["phase"] == "prepared"
            seen["codes"] = codes(
                lambda: R.start_review(b, "alice"),
                lambda: R.claim(b, "s1"),
                lambda: R.gate(b, "review/approve", "approve", "alice", "approve old candidate"),
                lambda: P.adopt(b, "alice", "adopt mid-publication"),
                lambda: P.revise(b, "alice", "revise mid-publication"),
                lambda: P.cancel(b, "alice", "cancel mid-publication"),
            )

    P.FAULT_HOOK = hook
    drive(b, cfg, w)
    assert seen["codes"] == ["publish-pending"] * 6
    st = b.ledger().read()
    assert st["locked_digest"] is None and st["approvals"] == []
    assert "product" not in st["runs"]
    assert st["planning"]["publication"] is None
    assert st["planning"]["candidate"]["revision"] == 2
    assert st["planning"]["candidate"]["digest"] == b.definition_digest()
    assert [s["id"] for s in b.plan()["steps"]] == ["s1", "s2"]


def test_r1_separate_processes_cannot_interleave_with_publication(proj, tmp_path):
    """A real publisher process paused mid-replacement: another process's review start, claim
    and gate are refused by the durable intent; freeze waits on the publication lock."""
    b, cfg = start(proj)
    w = asset_worker()
    publish_ready(b, cfg, w)
    ready, release = tmp_path / "ready", tmp_path / "release"
    pub = spawn(tmp_path, PUBLISH_CHILD, b.path, proj, ready, release, "plan.yaml:installed")
    frz = None
    try:
        wait_for(ready, pub)
        assert (
            codes(
                lambda: R.start_review(b, "alice"),
                lambda: R.claim(b),
                lambda: R.gate(b, SCOPE_GATE, "approve", "alice", "again"),
            )
            == ["publish-pending"] * 3
        )
        frz = spawn(tmp_path, FREEZE_CHILD, b.path, proj)
        time.sleep(1.0)
        assert frz.poll() is None, "freeze must wait for the publication lock"
        release.write_text("go")
        out, err = pub.communicate(timeout=60)
        assert pub.returncode == 0, err
        assert json.loads(out.strip().splitlines()[-1]) == {"published": True, "revision": 1}
        fout, ferr = frz.communicate(timeout=60)
        assert frz.returncode == 0, ferr
        assert json.loads(fout.strip().splitlines()[-1])["code"]  # ran only after release
    finally:
        reap(pub, *([frz] if frz else []))
    st = b.ledger().read()
    assert st["planning"]["publication"] is None and st["planning"]["candidate"]["revision"] == 1
    assert (b.path / "plan-assets" / "note.md").read_text() == "drafted note\n"


def test_freeze_refuses_while_a_publication_is_pending(proj):
    b, cfg = start(proj)
    publish_ready(b, cfg, asset_worker())
    P.FAULT_HOOK = crash_at("plan.yaml:installed")
    with pytest.raises(Crash):
        P.publish(b, cfg)
    P.FAULT_HOOK = None
    with pytest.raises(MomoError) as ei:
        bmod.freeze(b, cfg)
    assert ei.value.code == "publish-pending"


# ---------------------------------------------- R2: bound-review cancellation


def test_r2_cancel_terminates_a_bound_review_at_its_approval_gate(proj):
    b, cfg = start(proj)
    w = Worker()
    to_review_handoff(b, cfg, w)
    R.start_review(b, "alice")
    out = drive(b, cfg, w)
    assert out["gates"] == ["review/approve"]
    res = P.cancel(b, "alice", "stop lifecycle")
    assert res["cancelled_reviews"] == ["review-1"]
    st = b.ledger().read()
    assert st["runs"]["review-1"]["status"] == "cancelled"
    assert st["planning"]["status"] == "cancelled"
    with pytest.raises(MomoError) as ei:
        R.approve(b, "alice", "approve after cancel")
    assert ei.value.code == "no-review"
    with pytest.raises(MomoError):
        R.gate(b, "review/approve", "approve", "alice", "approve after cancel")
    st = b.ledger().read()
    assert st["approvals"] == [] and "product" not in st["runs"]
    assert A.run(b, cfg=cfg)["result"] == "blocked-human"
    assert b.ledger().read()["runs"]["review-1"]["status"] == "cancelled"  # never revived


def test_r2_cancel_rejects_stale_review_results_and_controller_decisions(proj):
    b, cfg = start(proj)
    w = Worker()
    to_review_handoff(b, cfg, w)
    R.start_review(b, "alice")
    out = A.run(b, cfg=cfg)
    assert out["result"] == "work-ready" and out["phase"] == "review"
    aid = out["attempt"]
    res = P.cancel(b, "alice", "stop during review")
    assert aid in res["abandoned"]
    with pytest.raises(MomoError) as ei:
        R.submit(b, aid, {"status": "succeeded", "summary": "late"})
    assert ei.value.code in ("stale-run", "stale-attempt")
    with pytest.raises(MomoError) as ei:
        R.decide(b, aid, {"decision": "accept", "reason": "stale proposal"})
    assert ei.value.code in ("stale-attempt", "stale-run")
    st = b.ledger().read()
    assert st["attempts"][aid]["state"] == "abandoned"
    assert st["runs"]["review-1"]["status"] == "cancelled"


def test_r2_cancel_leaves_an_unrelated_standalone_review_active(proj):
    b, cfg = start(proj)
    w = Worker()
    to_review_handoff(b, cfg, w)
    R.start_review(b, "alice")
    reject_review(b, cfg, w)
    P.revise(b, "alice", "next round")
    out = R.start_review(b, "bob")  # no review-candidate node is ready: standalone
    assert out["bound_attempt"] is None
    res = P.cancel(b, "alice", "stop the revision round")
    assert res["cancelled_reviews"] == []
    assert b.ledger().read()["runs"][out["run"]]["status"] == "active"


def test_r2_cancel_closes_open_planning_questions(proj):
    b, cfg = start(proj)
    out = A.run(b, cfg=cfg)
    R.submit(b, out["attempt"], {"status": "succeeded", "outputs": {"questions": ["Which repo?"]}}, cfg=cfg)
    res = P.cancel(b, "alice", "wrong objective")
    assert res["cancelled_questions"] == ["q1"]
    with pytest.raises(MomoError) as ei:
        P.answer(b, "q1", "this one", "alice")
    assert ei.value.code == "question-cancelled"


# -------------------------------------------- crash boundaries and durability


@pytest.mark.parametrize("point", ALL_POINTS)
def test_crash_at_every_boundary_rolls_forward_exactly_once(proj, point):
    b, cfg = start(proj)
    publish_ready(b, cfg, asset_worker())
    staged = None
    P.FAULT_HOOK = crash_at(point)
    with pytest.raises(Crash):
        P.publish(b, cfg)
    P.FAULT_HOOK = None
    pub = b.ledger().read()["planning"]["publication"]
    assert pub["phase"] == "prepared" and set(pub["members"]) == set(MEMBERS)
    staged = pub["staged_digest"]
    with pytest.raises(MomoError) as ei:
        R.start_review(b, "alice")
    assert ei.value.code == "publish-pending"
    rec = must(P.recover_publication(b))
    assert rec["recovered"] in ("committed", "rolled-forward")
    assert b.definition_digest() == staged and leftovers(b) == []
    st = b.ledger().read()
    assert st["planning"]["publication"] is None and st["planning"]["candidate"]["revision"] == 1
    assert P.recover_publication(b) is None  # idempotent finalization


@pytest.mark.parametrize(
    "point",
    ["plan.yaml:installed", "plan-assets:moved-old", "plan-assets:installed", "processes:staged", "applied"],
)
def test_killed_publisher_process_is_recovered_by_another_process(proj, tmp_path, point):
    b, cfg = start(proj)
    publish_ready(b, cfg, asset_worker())
    child = spawn(tmp_path, KILL_CHILD, b.path, proj, point)
    try:
        child.communicate(timeout=120)
    finally:
        reap(child)
    assert child.returncode == -signal.SIGKILL
    staged = b.ledger().read()["planning"]["publication"]["staged_digest"]
    out = A.run(b, cfg=cfg)
    assert out["steps"][0]["publication"]["recovered"] in ("committed", "rolled-forward")
    assert b.definition_digest() == staged and leftovers(b) == []


def test_crash_before_any_file_change_leaves_no_intent(proj):
    b, cfg = start(proj)
    publish_ready(b, cfg, asset_worker())
    before = b.definition_digest()
    P.FAULT_HOOK = crash_at("prepare:copied")
    with pytest.raises(Crash):
        P.publish(b, cfg)
    P.FAULT_HOOK = None
    assert b.ledger().read()["planning"]["publication"] is None
    assert b.definition_digest() == before
    assert P.publish(b, cfg)["published"] is True


def test_damaged_temp_copy_between_renames_is_discarded_and_restaged(proj):
    b, cfg = start(proj)
    publish_ready(b, cfg, asset_worker())
    P.FAULT_HOOK = crash_at("plan-assets:moved-old")
    with pytest.raises(Crash):
        P.publish(b, cfg)
    P.FAULT_HOOK = None
    assert not (b.path / "plan-assets").exists()
    (b.path / ".plan-assets.pubtmp" / "foreign.txt").write_text("damage")
    staged = b.ledger().read()["planning"]["publication"]["staged_digest"]
    assert must(P.recover_publication(b))["recovered"] == "rolled-forward"
    assert b.definition_digest() == staged and leftovers(b) == []


@pytest.mark.parametrize("damage", ["live-member", "both-intermediates"])
def test_unresolvable_mixture_blocks_for_human_reconciliation(proj, damage):
    b, cfg = start(proj)
    publish_ready(b, cfg, asset_worker())
    P.FAULT_HOOK = crash_at("plan-assets:moved-old")
    with pytest.raises(Crash):
        P.publish(b, cfg)
    P.FAULT_HOOK = None
    if damage == "live-member":
        os.replace(b.path / ".plan-assets.pubold", b.path / "plan-assets")
        (b.path / "plan-assets" / "foreign.txt").write_text("neither old nor new")
    else:
        (b.path / ".plan-assets.pubtmp" / "foreign.txt").write_text("damage")
        (b.path / ".plan-assets.pubold" / "foreign.txt").write_text("damage")
    rec = must(P.recover_publication(b))
    assert rec["recovered"] == "conflict" and "plan-assets" in rec["reason"]
    if damage == "both-intermediates":  # preserved as evidence, not overwritten
        assert (b.path / ".plan-assets.pubtmp").is_dir() and (b.path / ".plan-assets.pubold").is_dir()
    st = b.ledger().read()
    blk = must(L.publication_block(st))
    assert blk["kind"] == "conflict" and blk["attempt"] == rec["attempt"]
    assert (
        codes(
            lambda: R.start_review(b, "alice"),
            lambda: R.claim(b),
            lambda: R.gate(b, SCOPE_GATE, "approve", "alice", "x"),
            lambda: bmod.freeze(b, cfg),
        )
        == ["publication-conflict"] * 4
    )
    out = A.run(b, cfg=cfg)
    assert out["result"] == "blocked-human" and out["publication_conflict"]["attempt"] == rec["attempt"]
    with pytest.raises(MomoError) as ei:
        R.recover(b, rec["attempt"], "accept-with-evidence", "alice", "looks fine")
    assert ei.value.code == "invalid-recovery"
    R.recover(b, rec["attempt"], "retry", "alice", "restored by hand; retry publication")
    assert L.publication_block(b.ledger().read()) is None


def test_damaged_staged_copy_with_unchanged_definition_is_reported_as_such(proj):
    b, cfg = start(proj)
    publish_ready(b, cfg, asset_worker())
    before = b.definition_digest()
    P.FAULT_HOOK = crash_at("plan.yaml:staged")
    with pytest.raises(Crash):
        P.publish(b, cfg)
    P.FAULT_HOOK = None
    pub = b.ledger().read()["planning"]["publication"]
    (b.path / pub["dir"] / "new" / "plan.yaml").write_text("damaged: true\n")
    rec = must(P.recover_publication(b))
    assert rec["recovered"] == "conflict" and "staged copy is damaged" in rec["reason"]
    assert b.definition_digest() == before and leftovers(b) == []


@pytest.mark.parametrize("copy,code", [("new", "staged-tampered"), ("old", "backup-damaged")])
def test_copies_are_verified_before_the_intent_is_recorded(proj, copy, code):
    b, cfg = start(proj)
    publish_ready(b, cfg, asset_worker())
    before = b.definition_digest()

    def hook(point, path):
        if point == "prepare:copied":
            (path / copy / "plan.yaml").write_text("tampered: true\n")

    P.FAULT_HOOK = hook
    out = P.publish(b, cfg)
    assert out["action"] == "blocked" and out["reason"] == code
    st = b.ledger().read()
    assert st["planning"]["publication"] is None and b.definition_digest() == before


def test_legacy_intent_without_member_digests_still_recovers(proj):
    b, cfg = start(proj)
    publish_ready(b, cfg, asset_worker())
    P.FAULT_HOOK = crash_at("plan.yaml:done")
    with pytest.raises(Crash):
        P.publish(b, cfg)
    P.FAULT_HOOK = None

    def strip(state):
        state["planning"]["publication"].pop("members")

    b.ledger().transact(strip, event="simulate pre-upgrade intent")
    staged = b.ledger().read()["planning"]["publication"]["staged_digest"]
    assert must(P.recover_publication(b))["recovered"] == "rolled-forward"
    assert b.definition_digest() == staged


# ----------------------------------------- F1: lifecycle edits during publication


def _ledger_and_definition(b):
    return b.ledger().read()["revision"], b.definition_digest()


def test_f1_cancel_revise_adopt_refused_while_publication_pending_or_conflicted(proj):
    import shutil

    b, cfg = start(proj)
    publish_ready(b, cfg, asset_worker())
    P.FAULT_HOOK = crash_at("plan-assets:moved-old")
    with pytest.raises(Crash):
        P.publish(b, cfg)
    P.FAULT_HOOK = None
    pub = b.ledger().read()["planning"]["publication"]
    ops = (
        lambda: P.cancel(b, "alice", "cancel"),
        lambda: P.revise(b, "alice", "revise"),
        lambda: P.adopt(b, "alice", "adopt"),
    )
    before = _ledger_and_definition(b)
    assert codes(*ops) == ["publish-pending"] * 3
    assert _ledger_and_definition(b) == before  # nothing changed
    # an unresolvable mixture becomes a conflict that blocks for a human
    os.replace(b.path / ".plan-assets.pubold", b.path / "plan-assets")
    (b.path / "plan-assets" / "foreign.txt").write_text("neither old nor new")
    rec = must(P.recover_publication(b))
    assert rec["recovered"] == "conflict"
    before = _ledger_and_definition(b)
    assert codes(*ops) == ["publication-conflict"] * 3
    assert _ledger_and_definition(b) == before
    assert "plan adopt" not in str(codes(lambda: P.cancel(b, "alice", "x")))
    with pytest.raises(MomoError) as ei:
        P.cancel(b, "alice", "x")
    assert "/old copy" in ei.value.message and "recover" in ei.value.message
    # the documented recovery still works: restore the preserved prior definition, then recover
    old = b.path / pub["dir"] / "old"
    for m in MEMBERS:
        if (b.path / m).is_dir():
            shutil.rmtree(b.path / m)
        elif (b.path / m).exists():
            (b.path / m).unlink()
        if (old / m).is_dir():
            shutil.copytree(old / m, b.path / m)
        elif (old / m).is_file():
            shutil.copy2(old / m, b.path / m)
    R.recover(b, rec["attempt"], "retry", "alice", "restored the prior definition")
    assert L.publication_block(b.ledger().read()) is None
    assert P.adopt(b, "alice", "nothing to adopt").get("unchanged") is True
    assert P.cancel(b, "alice", "stop after recovery") is not None
    assert b.ledger().read()["planning"]["status"] == "cancelled"
    assert P.revise(b, "alice", "new round")["run"]


def test_f1_lifecycle_operations_still_work_without_a_publication(proj):
    b, cfg = start(proj)
    A.run(b, cfg=cfg)
    assert P.cancel(b, "alice", "wrong objective")["abandoned"]
    assert P.revise(b, "alice", "restart")["run"] == "planning-2"
    doc = (b.path / "plan.yaml").read_text().replace("Build the thing", "Build the thing well")
    (b.path / "plan.yaml").write_text(doc)
    assert P.adopt(b, "alice", "manual edit")["candidate"]["source"] == "adopted"
