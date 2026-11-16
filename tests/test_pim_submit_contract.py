"""Submission authority for the PIM backend: ``submit`` rebuilds checks (argv, cwd, params),
working_dir, result_path and artifact_dir from PIM-owned state and canonical attempt paths. The
worker-editable ``packet.json`` is a handoff only; tampering with it changes nothing at submit."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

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


def occ_ws(tmp_path: Path, checks: str) -> PB.Workspace:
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
    return PB.Workspace.create(PLAN_EDN, tmp_path / "ws", process_dirs={"research": pdir})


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
