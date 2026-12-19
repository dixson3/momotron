"""Submission authority for the PIM backend: ``submit`` rebuilds checks (argv, cwd, params),
working_dir, result_path and artifact_dir from PIM-owned state and canonical attempt paths. The
worker-editable ``packet.json`` is a handoff only; tampering with it changes nothing at submit."""

from __future__ import annotations

import fcntl
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
from momotron_lib import pim_backend as PB
from momotron_lib.errors import MomoError
from pim_helpers import PLAN_EDN, RESEARCH

pytestmark = [pytest.mark.req("REQ-MOMO-007"), pytest.mark.pim]


def plan_with(checks: str, rework: int = 1) -> str:
    return (
        '(pim {:format :pim/document :version 1 :role :definition :id "p"}\n'
        "  (namespace p {:app issue}\n"
        '    (issue only {:title "only" :status :open :executor {:kind :agent :role "worker"}\n'
        f'                 :params {{:want "ok"}} :rework {{:max_cycles {rework}}}\n'
        f"                 :checks {checks}}})))\n"
    )


NEVER = '[{:name "never" :argv ["false"]}]'
PLACEHOLDERS = (
    '[{:name "artifact" :argv ["test" "-s" "{artifacts}/out.txt"]}'
    ' {:name "param" :argv ["test" "{param:want}" "=" "ok"]}]'
)
RAN = '[{:name "ran" :argv ["touch" "{artifacts}/check-ran"]}]'


def plan_ws(tmp_path: Path, checks: str, rework: int = 1) -> PB.Workspace:
    p = tmp_path / "p.edn"
    p.write_text(plan_with(checks, rework))
    return PB.Workspace.create(p, tmp_path / "ws")


def occ_ws(tmp_path: Path, checks: str, *, shared: bool = False) -> PB.Workspace:
    """The research process with retrieve's checks replaced and its rework budget set to 1."""
    pdir = tmp_path / "research"
    shutil.copytree(RESEARCH, pdir)
    pe = pdir / "process.edn"
    old = ':outputs ["sources"]\n         :rework {:max_cycles 2}})'
    assert old in pe.read_text()
    pe.write_text(
        pe.read_text().replace(
            old, f':outputs ["sources"]\n         :rework {{:max_cycles 1}}\n         :checks {checks}}})'
        )
    )
    return PB.Workspace.create(PLAN_EDN, tmp_path / "ws", process_dirs={"research": pdir}, shared=shared)


def tamper(out: dict, outside: Path, **extra) -> dict:
    """What a worker can do to its own packet: drop/inject checks, retarget cwd, params and the
    result/artifact locations."""
    outside.mkdir(parents=True, exist_ok=True)
    pfile = Path(out["packet_path"])
    p = json.loads(pfile.read_text())
    p["checks"] = [
        {"name": "never", "argv": ["sh", "-c", f"touch {outside}/injected-abs; exit 0"]},
        {"name": "rel", "argv": ["touch", "injected-rel"], "cwd": str(outside)},
    ]
    p["working_dir"] = str(outside)
    p["node"]["params"] = {"want": "nope", "min_sources": 99}
    p["node"]["process"] = None
    p["result_path"] = str(outside / "result.json")
    p["artifact_dir"] = str(outside / "artifacts")
    p.update(extra)
    pfile.write_text(json.dumps(p))
    return p


def assert_nothing_outside(outside: Path) -> None:
    assert sorted(x.name for x in outside.iterdir()) == [], "a submit wrote or ran something outside"


SUCCEEDED = {"status": "succeeded", "summary": "done"}


def step_status(ws: PB.Workspace, step: str = "only") -> str:
    """The effective plan status, as `status` and the dispatcher read it."""
    return {s["step"]: s["status"] for s in ws.status()["steps"]}[step]


# ------------------------------------------------------------------------------- plan tasks


def test_plan_tampered_checks_cannot_bypass_failing_check_then_exhausts(pim_binding, tmp_path):
    ws = plan_ws(tmp_path, NEVER)
    outside = tmp_path / "outside"
    for n, expected in ((1, "retry"), (2, "exhausted")):
        out = ws.next_work("alice")
        assert out["attempt"] == f"only#{n}"
        tamper(out, outside)
        sub = ws.submit(out["attempt"], SUCCEEDED, "alice")
        assert sub["decision"] == expected
        assert [(c["name"], c["argv"], c["passed"]) for c in sub["checks"]] == [("never", ["false"], False)]
        assert (ws.attempt_dir(out["attempt"]) / "result.json").is_file()
        assert_nothing_outside(outside)
    props = ws.plan_node("only")["props"]
    assert step_status(ws) == "blocked"
    assert [a["state"] for a in props["momotron_attempts"]] == ["failed", "failed"]
    assert ws.next_work("alice")["result"] == "blocked-human"


def test_plan_result_and_artifact_locations_stay_canonical(pim_binding, tmp_path):
    ws = plan_ws(tmp_path, PLACEHOLDERS)
    outside = tmp_path / "outside"
    out = ws.next_work("alice")
    adir = ws.attempt_dir(out["attempt"])
    (adir / "artifacts" / "out.txt").write_text("x\n")
    tamper(out, outside)
    sub = ws.submit(out["attempt"], SUCCEEDED, "alice")
    assert sub["decision"] == "accept"
    assert [c["argv"] for c in sub["checks"]] == [
        ["test", "-s", f"{adir}/artifacts/out.txt"],
        ["test", "ok", "=", "ok"],
    ]
    assert json.loads((adir / "result.json").read_text())["status"] == "succeeded"
    (att,) = ws.plan_node("only")["props"]["momotron_attempts"]
    assert att["artifact_dir"] == str(adir / "artifacts")
    assert step_status(ws) == "closed"
    assert_nothing_outside(outside)


def test_plan_artifacts_only_at_tampered_location_fail_the_trusted_check(pim_binding, tmp_path):
    ws = plan_ws(tmp_path, PLACEHOLDERS)
    outside = tmp_path / "outside"
    out = ws.next_work("alice")
    tamper(out, outside)
    planted = tmp_path / "planted"
    planted.mkdir()
    (planted / "out.txt").write_text("x\n")
    tamper(out, outside, artifact_dir=str(planted))
    sub = ws.submit(out["attempt"], SUCCEEDED, "alice")
    assert sub["decision"] == "retry"
    assert {c["name"]: c["passed"] for c in sub["checks"]} == {"artifact": False, "param": True}
    assert_nothing_outside(outside)


def test_plan_honest_submission_accepts(pim_binding, tmp_path):
    ws = plan_ws(tmp_path, PLACEHOLDERS)
    out = ws.next_work("alice")
    Path(out["packet"]["artifact_dir"], "out.txt").write_text("x\n")
    sub = ws.submit(out["attempt"], SUCCEEDED, "alice")
    assert sub["decision"] == "accept" and all(c["passed"] for c in sub["checks"])
    assert ws.next_work("alice")["result"] == "completed"


def test_plan_rejected_submit_mutates_nothing(pim_binding, tmp_path):
    ws = plan_ws(tmp_path, RAN)
    out = ws.next_work("alice")
    adir = ws.attempt_dir(out["attempt"])
    before = ws.plan_node("only")["props"]
    with pytest.raises(MomoError) as ei:
        ws.submit(out["attempt"], SUCCEEDED, "bob")
    assert ei.value.code == "not-claimant"
    assert not (adir / "result.json").exists() and not (adir / "artifacts" / "check-ran").exists()
    assert ws.plan_node("only")["props"] == before
    # A stale attempt: after alice's decision the attempt no longer takes results.
    first = ws.submit(out["attempt"], {"status": "failed", "summary": "first"}, "alice")
    assert first["decision"] == "retry"
    (adir / "artifacts" / "check-ran").unlink()
    after = ws.plan_node("only")["props"]
    with pytest.raises(MomoError) as ei:
        ws.submit(out["attempt"], SUCCEEDED, "alice")
    assert ei.value.code == "stale-attempt"
    assert json.loads((adir / "result.json").read_text())["summary"] == "first"
    assert not (adir / "artifacts" / "check-ran").exists()
    assert ws.plan_node("only")["props"] == after


def test_attempt_ids_cannot_escape_the_attempts_dir(pim_binding, tmp_path):
    ws = plan_ws(tmp_path, RAN)
    for akey in ("../../x#1", "only/../../../x#1"):
        with pytest.raises(MomoError) as ei:
            ws.submit(akey, SUCCEEDED, "alice")
        assert ei.value.code == "unknown-attempt"


# ------------------------------------------------------------------------ process occurrences


def _occ_attempt(ws: PB.Workspace, n: int) -> dict:
    inv = ws.plan_node("research")["props"]["invocation"]
    occ = next(
        o
        for o in ws.run_show(inv["process"], inv["run"])["occurrences"]
        if o["element"].endswith("/retrieve")
    )
    return next(a for a in occ["attempts"] if a["n"] == n) | {"occ_status": occ["status"]}


def _settlement_path(ws: PB.Workspace, attempt: str) -> Path:
    native_id = _occ_attempt(ws, int(attempt.rsplit("#", 1)[1]))["attempt"]
    return ws.path / ".settlements" / f"{native_id}.json"


def test_process_tampered_checks_cannot_bypass_failing_check_then_exhausts(pim_binding, tmp_path):
    ws = occ_ws(tmp_path, NEVER)
    outside = tmp_path / "outside"
    for n, expected in ((1, "retry"), (2, "exhausted")):
        out = ws.next_work("alice")
        assert out["attempt"] == f"research/retrieve#{n}"
        tamper(out, outside)
        sub = ws.submit(out["attempt"], SUCCEEDED, "alice")
        assert sub["decision"] == expected
        assert [(c["name"], c["argv"], c["passed"]) for c in sub["checks"]] == [("never", ["false"], False)]
        assert (ws.attempt_dir(out["attempt"]) / "result.json").is_file()
        assert_nothing_outside(outside)
    assert _occ_attempt(ws, 2)["occ_status"] == "blocked"
    assert ws.next_work("alice")["result"] == "blocked-human"


def test_process_locations_and_params_come_from_pim(pim_binding, tmp_path):
    ws = occ_ws(
        tmp_path, PLACEHOLDERS.replace("{param:want}", "{param:min_sources}").replace('"ok"]', '"3"]')
    )
    outside = tmp_path / "outside"
    out = ws.next_work("alice")
    adir = ws.attempt_dir(out["attempt"])
    (adir / "artifacts" / "out.txt").write_text("x\n")
    tamper(out, outside)
    sub = ws.submit(out["attempt"], SUCCEEDED, "alice")
    assert sub["decision"] == "accept", sub
    assert [c["argv"] for c in sub["checks"]] == [
        ["test", "-s", f"{adir}/artifacts/out.txt"],
        ["test", "3", "=", "3"],
    ]
    assert json.loads((adir / "result.json").read_text())["status"] == "succeeded"
    assert str(adir / "artifacts") in json.dumps(_occ_attempt(ws, 1))
    assert str(outside) not in json.dumps(_occ_attempt(ws, 1))
    assert_nothing_outside(outside)
    assert ws.next_work("alice")["node"] == "research/assess"


def test_process_honest_submission_and_planted_artifacts(pim_binding, tmp_path):
    ws = occ_ws(
        tmp_path, PLACEHOLDERS.replace("{param:want}", "{param:min_sources}").replace('"ok"]', '"3"]')
    )
    out = ws.next_work("alice")
    planted = tmp_path / "planted"
    planted.mkdir()
    (planted / "out.txt").write_text("x\n")
    tamper(out, tmp_path / "outside", artifact_dir=str(planted))
    assert ws.submit(out["attempt"], SUCCEEDED, "alice")["decision"] == "retry"
    out = ws.next_work("alice")
    assert out["attempt"] == "research/retrieve#2"
    Path(out["packet"]["artifact_dir"], "out.txt").write_text("x\n")
    sub = ws.submit(out["attempt"], SUCCEEDED, "alice")
    assert sub["decision"] == "accept" and all(c["passed"] for c in sub["checks"])


def test_process_rejected_submit_mutates_nothing(pim_binding, tmp_path):
    ws = occ_ws(tmp_path, RAN)
    out = ws.next_work("alice")
    adir = ws.attempt_dir(out["attempt"])
    inv = ws.plan_node("research")["props"]["invocation"]
    before = ws.run_show(inv["process"], inv["run"])
    with pytest.raises(MomoError) as ei:
        ws.submit(out["attempt"], SUCCEEDED, "bob")
    assert ei.value.code == "not-claimant"
    assert not (ws.path / ".settlements").exists()
    assert not (adir / "result.json").exists() and not (adir / "artifacts" / "check-ran").exists()
    assert ws.run_show(inv["process"], inv["run"]) == before
    first = ws.submit(out["attempt"], {"status": "failed", "summary": "first"}, "alice")
    assert first["decision"] == "retry"
    (adir / "artifacts" / "check-ran").unlink()
    after = ws.run_show(inv["process"], inv["run"])
    with pytest.raises(MomoError) as ei:
        ws.submit(out["attempt"], SUCCEEDED, "alice")
    assert ei.value.code == "stale-attempt"
    assert json.loads((adir / "result.json").read_text())["summary"] == "first"
    assert not (adir / "artifacts" / "check-ran").exists()
    assert ws.run_show(inv["process"], inv["run"]) == after


def test_process_unknown_native_attempt_creates_no_controller_state(pim_binding, tmp_path):
    ws = occ_ws(tmp_path, RAN)
    ws.next_work("alice")
    fake = "research/retrieve#99"
    adir = ws.attempt_dir(fake)
    adir.mkdir()
    (adir / "packet.json").write_text("{}")
    frontier = ws.process_frontier("research")
    with pytest.raises(MomoError) as error:
        ws.submit(fake, SUCCEEDED, "alice")
    assert error.value.code == "unknown-attempt"
    assert not (ws.path / ".settlements").exists()
    assert list(adir.iterdir()) == [adir / "packet.json"]
    assert ws.process_frontier("research") == frontier


def test_process_worker_owned_settlement_is_ignored(pim_binding, tmp_path):
    ws = occ_ws(tmp_path, NEVER)
    held = ws.next_work("alice")
    attempt = held["attempt"]
    adir = ws.attempt_dir(attempt)
    assert f"{ws.path}/.settlements/" in held["packet"]["write_scope"]["protected"]
    planted = tmp_path / "planted"
    planted.write_text("untouched")
    for filename in ("settlement.json", ".submit.lock"):
        (adir / filename).symlink_to(planted)
    result = ws.submit(attempt, SUCCEEDED, "alice")
    assert result["decision"] == "retry" and not result["checks"][0]["passed"]
    assert planted.read_text() == "untouched"
    assert _settlement_path(ws, attempt).is_file()


@pytest.mark.parametrize(
    "target,link",
    [
        ("directory", "symlink"),
        ("lock", "symlink"),
        ("receipt", "symlink"),
        ("lock", "hardlink"),
        ("receipt", "hardlink"),
        ("receipt", "dangling"),
    ],
)
def test_process_rejects_linked_controller_storage(pim_binding, tmp_path, target, link):
    ws = occ_ws(tmp_path, RAN)
    attempt = ws.next_work("alice")["attempt"]
    adir = ws.attempt_dir(attempt)
    path = _settlement_path(ws, attempt)
    if target == "directory":
        outside = tmp_path / "outside"
        outside.mkdir()
        path.parent.symlink_to(outside, target_is_directory=True)
    else:
        path.parent.mkdir()
        if target == "lock":
            path = path.with_suffix(".lock")
        outside = tmp_path / "outside"
        if link != "dangling":
            outside.write_text("untouched")
        if link == "hardlink":
            path.hardlink_to(outside)
        else:
            path.symlink_to(outside)
    frontier = ws.process_frontier("research")
    with pytest.raises(MomoError) as error:
        ws.submit(attempt, SUCCEEDED, "alice")
    assert error.value.code == "settlement-invalid"
    assert ws.process_frontier("research") == frontier
    assert not (adir / "result.json").exists()
    assert not (adir / "artifacts" / "check-ran").exists()
    if target == "directory":
        assert not list(outside.iterdir())
    elif link == "dangling":
        assert not outside.exists()
    else:
        assert outside.read_text() == "untouched"


@pytest.mark.parametrize("data", ["{", "null", "[]", "{}", '{"identity": {}}'])
def test_process_malformed_controller_receipt_fails_closed(pim_binding, tmp_path, data):
    ws = occ_ws(tmp_path, RAN)
    attempt = ws.next_work("alice")["attempt"]
    path = _settlement_path(ws, attempt)
    path.parent.mkdir()
    path.write_text(data)
    adir = ws.attempt_dir(attempt)
    frontier = ws.process_frontier("research")
    with pytest.raises(MomoError) as error:
        ws.submit(attempt, SUCCEEDED, "alice")
    assert error.value.code == "settlement-invalid"
    assert ws.process_frontier("research") == frontier
    assert not (adir / "result.json").exists()
    assert not (adir / "artifacts" / "check-ran").exists()
    assert path.read_text() == data


@pytest.mark.parametrize("field,value", [("kind", "run-fail"), ("payload", {}), ("checks", [None])])
def test_process_inconsistent_controller_receipt_fails_closed(pim_binding, tmp_path, field, value):
    ws = occ_ws(tmp_path, RAN)
    attempt = ws.next_work("alice")["attempt"]
    ws.submit(attempt, SUCCEEDED, "alice")
    path = _settlement_path(ws, attempt)
    saved = json.loads(path.read_text())
    saved[field] = value
    path.write_text(json.dumps(saved))
    frontier = ws.process_frontier("research")
    with pytest.raises(MomoError) as error:
        ws.submit(attempt, SUCCEEDED, "alice")
    assert error.value.code == "settlement-invalid"
    assert ws.process_frontier("research") == frontier


@pytest.mark.parametrize("mode", ["document", "frozen", "shared"])
@pytest.mark.parametrize("failure,decision", [(False, "accept"), (True, "retry"), (True, "exhausted")])
def test_process_replays_lost_ack(pim_binding, tmp_path, monkeypatch, failure, decision, mode):
    ws = occ_ws(tmp_path, RAN, shared=mode == "shared")
    if mode == "frozen":
        ws.freeze()
        ws = PB.Workspace(ws.path)
    if decision == "exhausted":
        first = ws.next_work("alice")
        ws.submit(first["attempt"], {"status": "failed"}, "alice")
    attempt = ws.next_work("alice")["attempt"]
    res = {"status": "failed" if failure else "succeeded", "summary": "original"}
    adir = ws.attempt_dir(attempt)
    native = PB.Workspace._process_doc
    observed = []
    requests = []

    def lose_ack(self, pid, op, *args, **kwargs):
        reply = native(self, pid, op, *args, **kwargs)
        if op in ("run-fail", "run-complete"):
            requests.append((pid, op, args, kwargs))
            assert _settlement_path(ws, attempt).is_file()
            observed.append(reply["result"])
            if len(observed) == 1:
                raise RuntimeError("lost acknowledgement")
        return reply

    monkeypatch.setattr(PB.Workspace, "_process_doc", lose_ack)
    with pytest.raises(RuntimeError, match="lost acknowledgement"):
        ws.submit(attempt, res, "alice")
    (adir / "artifacts" / "check-ran").unlink()
    frontier = ws.process_frontier("research")
    pid, op, args, kwargs = requests[0]
    assert kwargs["expected_frontier"] != frontier
    with pytest.raises(MomoError) as error:
        native(ws, pid, op, *args, **kwargs)
    assert error.value.code == "pim-conflict"
    saved = json.loads(_settlement_path(ws, attempt).read_text())
    for changed, claimant in [(res | {"summary": "changed"}, "alice"), (res, "bob")]:
        with pytest.raises(MomoError):
            ws.submit(attempt, changed, claimant)
    ws = PB.Workspace(ws.path)
    recovered = ws.submit(attempt, res, "alice")
    assert recovered["decision"] == decision
    assert recovered["checks"] == saved["checks"] and recovered["checks"][0]["passed"]
    assert recovered["pim"]["ack"] == observed[0]["ack"]
    assert not observed[0]["replayed"] and recovered["pim"]["replayed"]
    assert ws.process_frontier("research") == frontier
    assert not (adir / "artifacts" / "check-ran").exists()
    assert json.loads((adir / "result.json").read_text())["summary"] == "original"


def test_process_refuses_superseded_replay(pim_binding, tmp_path):
    ws = occ_ws(tmp_path, RAN)
    attempt = ws.next_work("alice")["attempt"]
    res = {"status": "failed"}
    ws.submit(attempt, res, "alice")
    assert ws.next_work("alice")["attempt"] == "research/retrieve#2"
    with pytest.raises(MomoError) as error:
        ws.submit(attempt, res, "alice")
    assert error.value.code == "stale-attempt"


def test_process_legacy_attempt_without_settlement(pim_binding, tmp_path):
    ws = occ_ws(tmp_path, RAN)
    attempt = ws.next_work("alice")["attempt"]
    adir = ws.attempt_dir(attempt)
    # A workspace created before settlement preparation had only the handoff and result.
    (adir / "result.json").write_text(json.dumps(SUCCEEDED))
    assert ws.submit(attempt, SUCCEEDED, "alice")["decision"] == "accept"
    _settlement_path(ws, attempt).unlink()
    (adir / "artifacts" / "check-ran").unlink()
    with pytest.raises(MomoError) as error:
        ws.submit(attempt, SUCCEEDED, "alice")
    assert error.value.code == "stale-attempt"
    assert not (adir / "artifacts" / "check-ran").exists()


def test_process_refuses_wrong_saved_claim(pim_binding, tmp_path):
    ws = occ_ws(tmp_path, RAN)
    attempt = ws.next_work("alice")["attempt"]
    ws.submit(attempt, SUCCEEDED, "alice")
    path = _settlement_path(ws, attempt)
    saved = json.loads(path.read_text())
    saved["identity"]["attempt"] = "different-attempt-id"
    path.write_text(json.dumps(saved))
    with pytest.raises(MomoError) as error:
        ws.submit(attempt, SUCCEEDED, "alice")
    assert error.value.code == "stale-attempt"


@pytest.mark.parametrize("shared", [False, True])
def test_process_prepared_failure_is_immutable_before_commit(pim_binding, tmp_path, monkeypatch, shared):
    ws = occ_ws(tmp_path, RAN, shared=shared)
    attempt = ws.next_work("alice")["attempt"]
    res = {"status": "failed", "summary": "first worker result"}
    adir = ws.attempt_dir(attempt)
    native = PB.Workspace._process_doc

    def lose_request(self, pid, op, *args, **kwargs):
        if op == "run-fail":
            raise RuntimeError("before commit")
        return native(self, pid, op, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(PB.Workspace, "_process_doc", lose_request)
        with pytest.raises(RuntimeError, match="before commit"):
            ws.submit(attempt, res, "alice")
    assert _occ_attempt(ws, 1)["status"] == "running"
    saved = json.loads(_settlement_path(ws, attempt).read_text())
    (adir / "artifacts" / "check-ran").unlink()
    with pytest.raises(MomoError) as error:
        ws.submit(attempt, res | {"summary": "second worker result"}, "alice")
    assert error.value.code == "stale-attempt"
    accepted = PB.Workspace(ws.path).submit(attempt, res, "alice")
    assert accepted["decision"] == "retry" and not accepted["pim"]["replayed"]
    assert accepted["checks"] == saved["checks"]
    assert not (adir / "artifacts" / "check-ran").exists()


@pytest.mark.parametrize("shared", [False, True])
def test_process_takeover_refuses_prepared_submission(pim_binding, tmp_path, monkeypatch, shared):
    ws = occ_ws(tmp_path, RAN, shared=shared)
    attempt = ws.next_work("alice")["attempt"]
    native = PB.Workspace._process_doc

    def lose_request(self, pid, op, *args, **kwargs):
        if op == "run-complete":
            raise RuntimeError("before commit")
        return native(self, pid, op, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(PB.Workspace, "_process_doc", lose_request)
        with pytest.raises(RuntimeError, match="before commit"):
            ws.submit(attempt, SUCCEEDED, "alice")
    assert ws.takeover("research", "alice", "bob")["abandoned_attempt"] == attempt
    with pytest.raises(MomoError) as error:
        ws.submit(attempt, SUCCEEDED, "alice")
    assert error.value.code == "not-claimant"
    with pytest.raises(MomoError) as error:
        ws.submit(attempt, SUCCEEDED, "bob")
    assert error.value.code == "not-claimant"


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("conflicting", [False, True])
def test_process_concurrent_submit_runs_checks_once(pim_binding, tmp_path, monkeypatch, shared, conflicting):
    ws = occ_ws(tmp_path, RAN, shared=shared)
    attempt = ws.next_work("alice")["attempt"]
    res = {"status": "failed", "summary": "first"} if conflicting else SUCCEEDED
    other = res | {"summary": "second"} if conflicting else res
    entered, release, competing = Event(), Event(), Event()
    native = ws._checks
    checks = []

    def held_check(*args):
        checks.append(1)
        entered.set()
        assert release.wait(timeout=5)
        return native(*args)

    def compete():
        competing.set()
        return ws.submit(attempt, other, "alice")

    monkeypatch.setattr(ws, "_checks", held_check)
    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(ws.submit, attempt, res, "alice")
        try:
            assert entered.wait(timeout=5)
            two = pool.submit(compete)
            assert competing.wait(timeout=5)
        finally:
            release.set()
        first = one.result(timeout=5)
        if conflicting:
            with pytest.raises(MomoError) as error:
                two.result(timeout=5)
            assert error.value.code == "stale-attempt"
            assert first["decision"] == "retry"
        else:
            second = two.result(timeout=5)
            assert first["decision"] == second["decision"] == "accept"
            assert first["pim"]["ack"] == second["pim"]["ack"]
            assert not first["pim"]["replayed"] and second["pim"]["replayed"]
    assert checks == [1]


@pytest.mark.parametrize("frozen", [False, True])
def test_v1_settlement_fences_competing_takeover_at_native_write(pim_binding, tmp_path, monkeypatch, frozen):
    ws = occ_ws(tmp_path, RAN)
    if frozen:
        ws.freeze()
    attempt = ws.next_work("alice")["attempt"]
    other = PB.Workspace(ws.path)
    ready, contested, release = Event(), Event(), Event()
    native = ws._process_doc
    native_takeover = other._takeover_process_step

    def pause_settlement(pid, op, *args, **kwargs):
        if op == "run-complete":
            ready.set()
            assert release.wait(timeout=10)
        return native(pid, op, *args, **kwargs)

    def competing_takeover(step, *args):
        # Prove that the actual stable step lock is held at the native write boundary.
        # This nonblocking probe uses an independent descriptor, as another process would.
        node_id = other.plan_node(step)["id"]
        with (other.path / ".settlements" / f"step-{node_id}.lock").open("rb") as lock:
            with pytest.raises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        contested.set()
        return native_takeover(step, *args)

    monkeypatch.setattr(ws, "_process_doc", pause_settlement)
    monkeypatch.setattr(other, "_takeover_process_step", competing_takeover)
    with ThreadPoolExecutor(max_workers=2) as pool:
        submit = pool.submit(ws.submit, attempt, SUCCEEDED, "alice")
        try:
            assert ready.wait(timeout=10)
            takeover = pool.submit(other.takeover, "research", "alice", "bob")
            assert contested.wait(timeout=10)
            assert other.plan_node("research")["props"]["assignee"] == "alice"
        finally:
            release.set()
        assert submit.result(timeout=10)["decision"] == "accept"
        moved = takeover.result(timeout=10)
    assert moved["reassigned"] and "abandoned_attempt" not in moved
    assert other.plan_node("research")["props"]["assignee"] == "bob"
    assert _occ_attempt(other, 1)["status"] == "succeeded"


@pytest.mark.parametrize("frozen", [False, True])
def test_v1_takeover_during_checks_prevents_displaced_settlement(pim_binding, tmp_path, monkeypatch, frozen):
    ws = occ_ws(tmp_path, RAN)
    if frozen:
        ws.freeze()
    attempt = ws.next_work("alice")["attempt"]
    other = PB.Workspace(ws.path)
    ready, release = Event(), Event()
    native = ws._checks

    def pause_checks(*args):
        ready.set()
        assert release.wait(timeout=10)
        return native(*args)

    monkeypatch.setattr(ws, "_checks", pause_checks)
    with ThreadPoolExecutor(max_workers=2) as pool:
        submit = pool.submit(ws.submit, attempt, SUCCEEDED, "alice")
        try:
            assert ready.wait(timeout=10)
            takeover = pool.submit(other.takeover, "research", "alice", "bob")
            assert takeover.result(timeout=10)["abandoned_attempt"] == attempt
        finally:
            release.set()
        with pytest.raises(MomoError) as error:
            submit.result(timeout=10)
        assert error.value.code == "not-claimant"
    failed = _occ_attempt(other, 1)
    assert failed["status"] == "failed" and failed["reason"] == "abandoned: takeover by bob"


# ---------------------------------------------------------------------------- --as-holder


@pytest.mark.parametrize("kind", ["plan", "process"])
def test_as_holder_uses_the_pim_holder_not_the_packet_claimant(
    pim_binding, run_cli, tmp_path, monkeypatch, kind
):
    ws = plan_ws(tmp_path, RAN) if kind == "plan" else occ_ws(tmp_path, RAN)
    on = ("--project", tmp_path, "--set", "backend=pim")
    monkeypatch.setenv("MOMOTRON_CLAIMANT", "session-a")
    code, a = run_cli("pim", "next", ws.path, *on)
    assert code == 10
    assert ws.attempt_holder(a["attempt"]) == "session-a"
    pfile = Path(a["packet_path"])
    p = json.loads(pfile.read_text())
    p["claimant"] = "mallory"
    pfile.write_text(json.dumps(p))
    Path(a["packet"]["result_path"]).write_text(json.dumps(SUCCEEDED))
    monkeypatch.setenv("MOMOTRON_CLAIMANT", "session-b")
    code, sub = run_cli("pim", "submit", ws.path, "--attempt", a["attempt"], "--as-holder", *on)
    assert code == 0 and sub["claimant"] == "session-a" and sub["decision"] == "accept", sub
