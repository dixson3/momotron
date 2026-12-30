# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""momotron-graph-runtime `execute` (fixtures `setup`, `workspace`, `fake_acpx` live in conftest): a controller drives validated plans through a worker,
sealed completion hooks and guarded closes; decision gates, controller restarts, duplicate
worker replies and a disconnected observer. Real pim binding; workers are test doubles or a
fake acpx executable on PATH."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import Mock, call

import pytest
from momotron_lib import graph_execute as X
from momotron_lib import graph_layout as G
from momotron_lib import graph_policy as Y
from momotron_lib import pim_backend as PB
from momotron_lib import worker_deadline as WD
from momotron_lib.errors import MomoError
from test_graph_layout import ENTRY, _env, no_leaked_owners  # noqa: F401 - owner hygiene
from test_graph_policy import policy, rule

pytestmark = [
    pytest.mark.pim,
    pytest.mark.req("REQ-MOMO-005"),
    pytest.mark.req("REQ-MOMO-006"),
    pytest.mark.req("REQ-MOMO-007"),
    pytest.mark.req("REQ-MOMO-008"),
    pytest.mark.req("REQ-MOMO-015"),
    pytest.mark.req("REQ-MOMO-017"),
    pytest.mark.req("REQ-MOMO-019"),
]

FIX = Path(__file__).parent / "fixtures"

PLAN = """(pim {:format :pim/document :version 1 :role :definition :id "exec-plan"}
  (namespace work {:app issue}
    (epic e1 {:title "Storage engine" :hooks {:docs-sync "include"}})
    (epic e2 {:title "Query API"})
    (epic e3 {:title "Reporting"})
    (issue t1 {:title "Write the engine" :acceptance "engine.txt exists"})
    (issue t2 {:title "Write the API" :acceptance "api.txt exists"})
    (issue t3 {:title "Write reports"})
    (contains c1 e1 t1) (contains c2 e2 t2) (contains c3 e3 t3)
    (depends-on d1 e3 e1)))
"""


EPIC_ADR = rule("adr-epics", "adr-sync", "should")
DOCS_MAY = rule("docs-optional", "docs-sync", "may")


class Worker:
    """A worker double: writes `<owner>.txt` into the workspace and reports it as an artifact;
    hook packets get an evidenced no-change; `fail` owners report failure."""

    def __init__(self, fail=()):
        self.fail = set(fail)
        self.seen: list[tuple] = []

    def __call__(self, packet):
        owner = packet["owner"]
        self.seen.append((owner, packet.get("hook") or "work", packet["attempt"]))
        if packet.get("hook"):
            return {
                "status": "succeeded",
                "outputs": {
                    "route": "no-change",
                    "decision": "nothing to record",
                    "evidence": [f"read {owner}"],
                },
            }
        if owner in self.fail:
            return {"status": "failed", "summary": f"cannot do {owner}"}
        ws = Path(packet["workspace"])
        (ws / f"{owner}.txt").write_text(f"{packet['issue']['title']}\n")
        return {
            "status": "succeeded",
            "summary": f"did {owner}",
            "outputs": {"summary": f"did {owner}", "artifacts": [f"{owner}.txt"]},
        }


def one_result_per_attempt(ctl: X.Controller) -> list[dict]:
    """Every attempt of every run, read from pim: unique ids, one terminal result each, and the
    accepted digest equals the persisted one."""
    atts = ctl.attempts()
    ids = [a["attempt"] for a in atts]
    assert len(ids) == len(set(ids)), ids
    for a in atts:
        assert a["status"] in ("succeeded", "failed"), a
        if a["occurrence_kind"] != "task":
            continue  # gateways are routed by pim, not results
        pending = ctl.run.path / "attempts" / a["attempt"] / "pending.json"
        doc = json.loads(pending.read_text())
        if a["status"] == "succeeded":
            accepted = ctl.pl.pim.result_digest("complete", a.get("outputs") or {}, a.get("result"))
        else:
            accepted = ctl.pl.pim.result_digest("fail", reason=a.get("reason"))
        assert accepted == doc["result_sha256"], a  # pim holds exactly the persisted result
        assert json.loads((pending.parent / "ack.json").read_text())["kind"] == doc["kind"]
    return atts


def test_driver_uses_show_actionable_and_recovers_running_first(tmp_path):
    pr = X.T.ProcRun("work", "run", "namespace")
    first = {"occurrence": "ready-1", "kind": "task"}
    second = {"occurrence": "ready-2", "kind": "task"}
    running = {
        "occurrence": "running-1",
        "status": "running",
        "kind": "task",
        "attempts": [{"attempt": "previous"}, {"attempt": "current"}],
    }
    running_row = {"occurrence": "running-1", "element": "work#process/task", "element_id": "id"}
    dispatcher = Mock(spec=X.T.Dispatcher)
    dispatcher.show.side_effect = [
        {"occurrences": [running], "actionable": [first, second]},
        {"occurrences": [], "actionable": [first, second]},
        {"occurrences": [], "actionable": [second]},
        {"occurrences": [], "actionable": []},
    ]
    dispatcher.row.return_value = running_row
    planner = Mock()
    planner._disp.return_value = dispatcher
    planner.run.path = tmp_path
    driver = X.Driver(planner, tmp_path, None)
    driver._step = Mock()

    assert driver.drive(pr) == {"steps": 3}
    assert dispatcher.show.call_args_list == [call(pr)] * 4
    dispatcher.actionable.assert_not_called()
    dispatcher.row.assert_called_once_with(pr, "running-1")
    assert driver._step.call_args_list == [
        call(pr, {**running_row, "kind": "task"}, "current", {}, None, X.WORKER),
        call(pr, first, None, {}, None, X.WORKER),
        call(pr, second, None, {}, None, X.WORKER),
    ]


def test_runs_to_completion_without_routine_approvals(setup, workspace):
    pl = setup()
    w = Worker()
    ctl = X.Controller(pl, workspace, w)
    out = ctl.run_loop()
    assert out["result"] == "completed", out
    assert out["interventions"] == [] and out["paused"] == {}
    assert sorted(out["closed"]) == ["e1", "e2", "e3", "t1", "t2", "t3"]
    assert (workspace / "t1.txt").is_file() and (workspace / "t3.txt").is_file()
    # hooks ran where sealed: adr on every epic, docs on e1 only, each its own run
    hooks = sorted((o, h) for o, h, _ in w.seen if h != "work")
    assert hooks == [("e1", "adr-sync"), ("e1", "docs-sync"), ("e2", "adr-sync"), ("e3", "adr-sync")]
    ev = sorted(
        p.relative_to(ctl.run.path / "artifacts" / "hooks").parts[:2]
        for p in (ctl.run.path / "artifacts" / "hooks").rglob("evidence.json")
    )
    assert ev == [("adr-sync", "e1"), ("adr-sync", "e2"), ("adr-sync", "e3"), ("docs-sync", "e1")]
    atts = one_result_per_attempt(ctl)
    work = [a for a in atts if a["hook"] == "work"]
    assert sorted(a["owner"] for a in work) == ["t1", "t2", "t3"]
    # the artifact is verified and part of the accepted result
    t1 = next(a for a in work if a["owner"] == "t1")
    res = json.loads((ctl.run.path / "attempts" / t1["attempt"] / "pending.json").read_text())
    assert res["result"]["artifacts"] == {"t1.txt": G.sha256_file(workspace / "t1.txt")}
    ctl_doc = json.loads((ctl.run.path / X.CONTROLLER_FILE).read_text())
    assert ctl_doc["lease"] is None and ctl_doc["phase"] == "completed"


GATE = {"id": "start-api", "select": {"alias": "t2"}, "at": "start", "question": "Start the API work?"}


def test_a_configured_decision_gate_pauses_only_its_branch(setup, workspace):
    pl = setup(pol={**policy(EPIC_ADR, DOCS_MAY), "gates": [GATE]})
    w = Worker()
    out = X.Controller(pl, workspace, w).run_loop()
    assert out["result"] == "blocked-human"
    # unrelated work proceeded (e1 and its dependent e3 closed); only t2's branch waits
    assert out["closed"] == ["e1", "e3", "t1", "t3"] and out["open"] == ["e2", "t2"]
    assert list(out["paused"]) == ["t2"] and "t2" not in {o for o, _, _ in w.seen}
    iv = next(i for i in out["interventions"] if i["hook"] == X.GATE_HOOK)
    assert (iv["owner"], iv["generation"], iv["options"]) == ("t2", 1, ["approve", "reject"])
    assert iv["reason"] == "Start the API work?"
    # persisted before waiting: a second controller sees the same request, not a new one
    again = X.Controller(pl, workspace, w).run_loop()
    assert [i["request_id"] for i in again["interventions"]] == [iv["request_id"]]
    with pytest.raises(MomoError) as ei:
        pl.answer(iv["request_id"], iv["generation"] + 1, "approve", "operator")
    assert ei.value.code == "stale-generation"
    pl.answer(iv["request_id"], iv["generation"], "approve", "operator", "go")
    done = X.Controller(pl, workspace, w).run_loop()
    assert done["result"] == "completed" and done["interventions"] == []
    assert ("t2", "work") in {(o, h) for o, h, _ in w.seen}
    one_result_per_attempt(X.Controller(pl, workspace, w))


@pytest.mark.parametrize("mode", ["native", "agent"])
@pytest.mark.parametrize("choice", ["approve", "reject"])
def test_plan_gate_blocks_dependent_work_across_resume(setup, workspace, tmp_path, fake_acpx, choice, mode):
    text = """(pim {:format :pim/document :version 1 :role :definition :id "exec-plan"}
      (namespace work {:app issue}
        (issue decision {:title "Authorize release"
                         :decision-gate {:question "Release now?" :options ["reject" "approve"]}})
        (epic release {:title "Release"})
        (issue publish {:title "Publish"})
        (issue announce {:title "Announce"})
        (issue independent {:title "Unrelated work"})
        (contains c1 release publish)
        (depends-on d1 release decision)
        (depends-on d2 announce release)))
    """
    pl = setup(text=text, pol=policy())
    ws = ("--controller", mode, "--workspace", workspace)
    code, waiting = _x(tmp_path, pl, fake_acpx, "execute", *ws, "--wait")
    assert code == 11 and waiting["result"] == "blocked-human", waiting
    (iv,) = (waiting if mode == "native" else waiting["observe"])["interventions"]
    if mode == "native":
        assert iv["options"] == ["reject", "approve"] and waiting["receipt"]["reason"] == "Release now?"
        assert not X._controller_doc(pl.run).get("lease")
        code, seen = _x(tmp_path, pl, fake_acpx, "observe", "--workspace", workspace)
        assert (
            code == 11
            and seen["interventions"] == waiting["interventions"]
            and seen["controller"]["phase"] == "blocked-human"
        )
    assert iv["owner"] == "decision" and iv["reason"] == "Release now?"
    assert [a["owner"] for a in X.Controller(pl, workspace, Worker()).attempts()] == ["independent"]

    answer = ("--request", iv["request_id"], "--generation", iv["generation"], "--actor", "operator")
    if choice == "reject":

        def reject():
            return _x(tmp_path, pl, fake_acpx, "answer", *answer, "--choice", "reject")

        with ThreadPoolExecutor(max_workers=2) as threads:
            answers = [threads.submit(reject), threads.submit(reject)]
            results = sorted((future.result() for future in answers), key=lambda pair: pair[0])
        assert results[0][0] == 0, results
        assert results[1][0] == 2 and results[1][1]["error"]["code"] == "intervention-answered", results
    else:
        code, accepted = _x(tmp_path, pl, fake_acpx, "answer", *answer, "--choice", choice)
        assert code == 0, accepted
    code, resumed = _x(tmp_path, pl, fake_acpx, "execute", *ws, "--wait")
    if choice == "approve":
        assert code == 0 and resumed["result"] == "completed", resumed
        assert {a["owner"] for a in X.Controller(pl, workspace, Worker()).attempts()} == {
            "independent",
            "publish",
            "announce",
        }
        return

    assert code == 11 and resumed["reason"] == "gate-rejected", resumed
    assert (resumed if mode == "native" else resumed["observe"])["interventions"] == []
    assert [g["request_id"] for g in resumed["rejected_gates"]] == [iv["request_id"]]
    code, replay = _x(tmp_path, pl, fake_acpx, "answer", *answer, "--choice", "approve")
    assert code == 2 and replay["error"]["code"] == "intervention-answered", replay
    code, refusal = _x(tmp_path, pl, fake_acpx, "close", *ws, "--owner", "decision")
    assert code == 2 and refusal["error"]["code"] == "controller-unauthorized", refusal
    code, seen = _x(tmp_path, pl, fake_acpx, "observe")
    assert code == 11 and seen["rejected_gates"] == resumed["rejected_gates"], seen
    assert len([i for i in pl.interventions() if i["hook"] == X.GATE_HOOK]) == 1
    assert {a["owner"] for a in X.Controller(pl, workspace, Worker()).attempts()} == {"independent"}


def test_start_gate_on_container_prevents_early_child_dispatch(setup, workspace):
    start = {**GATE, "select": {"alias": "e1"}}
    pl = setup(pol={**policy(DOCS_MAY), "gates": [start]})
    w = Worker()
    waiting = X.Controller(pl, workspace, w).run_loop()
    (iv,) = waiting["interventions"]
    assert iv["owner"] == "e1"
    assert {o for o, _, _ in w.seen} == {"t2"}
    pl.answer(iv["request_id"], iv["generation"], "reject", "operator")
    resumed = X.Controller(pl, workspace, w).run_loop()
    assert resumed["reason"] == "gate-rejected" and resumed["closed"] == ["e2", "t2"]
    assert {o for o, _, _ in w.seen} == {"t2"}


def test_exhausted_work_pauses_its_owner_and_retry_resumes(setup, workspace):
    pl = setup(pol=policy(EPIC_ADR, DOCS_MAY))
    w = Worker(fail={"t2"})
    out = X.Controller(pl, workspace, w).run_loop()
    assert out["result"] == "blocked-human" and out["open"] == ["e2", "t2"]
    iv = next(i for i in out["interventions"] if i["hook"] == X.EXHAUSTED_HOOK)
    assert iv["owner"] == "t2" and "exhausted" in iv["reason"] and iv["generation"] == 1
    w.fail.clear()
    pl.answer(iv["request_id"], 1, "retry", "operator")
    done = X.Controller(pl, workspace, w).run_loop()
    assert done["result"] == "completed"
    work = [a for a in one_result_per_attempt(X.Controller(pl, workspace, w)) if a["owner"] == "t2"]
    assert [(a["invocation_attempt"], a["status"]) for a in work] == [
        (1, "failed"),
        (1, "failed"),
        (2, "succeeded"),
    ]


def test_a_duplicate_worker_reply_is_one_accepted_result(setup, workspace):
    pl = setup(pol=policy(DOCS_MAY))
    replies = {}

    def worker(packet):
        replies[packet["owner"]] = (packet["attempt"], Worker()(packet))
        return replies[packet["owner"]][1]

    assert X.Controller(pl, workspace, worker).run_loop()["result"] == "completed"
    attempt, reply = replies["t1"]
    again = X.accept_reply(pl, attempt, json.loads(json.dumps(reply)))
    assert again["replayed"] is True
    ack = json.loads((pl.run.path / "attempts" / attempt / "ack.json").read_text())
    assert ack["replayed"] is False and ack["replays"] == 1
    with pytest.raises(MomoError) as ei:  # a different reply for the accepted attempt
        X.accept_reply(pl, attempt, {**reply, "summary": "something else"})
    assert ei.value.code == "pim-result-conflict"
    pending = json.loads((pl.run.path / "attempts" / attempt / "pending.json").read_text())
    assert pending["result"]["summary"] == "did t1"  # the persisted result is untouched
    atts = one_result_per_attempt(X.Controller(pl, workspace, worker))
    assert [a["status"] for a in atts if a["owner"] == "t1"] == ["succeeded"]
    with pytest.raises(MomoError) as ei:
        X.accept_reply(pl, "0" * 64, reply)
    assert ei.value.code == "unknown-attempt"


def test_reply_scan_redacts_invalid_keys_and_survives_interrupted_acceptance(
    setup, workspace, tmp_path, fake_acpx, monkeypatch
):
    from momotron_lib import graph_record as R

    pl = setup(backend="edn", pol=policy(DOCS_MAY))
    ctl = X.Controller(pl, workspace, None)
    token = "ghp_" + "q" * 36
    marker = "[REDACTED:github-token]"
    suspected = "password = " + "example-only"
    decision = ctl.controller_step()["decision"]
    packet = json.loads(Path(decision["packet"]).read_bytes())
    bad: dict[str, Any] = Worker()(packet)
    bad["outputs"][token] = "undeclared"
    failed = X.accept_reply(pl, decision["attempt"], bad)
    assert failed["kind"] == "fail" and failed["redactions"]
    assert marker in (Path(decision["packet"]).parent / "pending.json").read_text()

    decision = ctl.controller_step()["decision"]
    packet = json.loads(Path(decision["packet"]).read_bytes())
    good: dict[str, Any] = Worker()(packet)
    good["summary"] = token
    good["outputs"]["summary"] = f"{token} {suspected}"
    good["extra"] = {token: token}

    def interrupted(*_args, **_kwargs):
        raise RuntimeError("interrupted before pending")

    with monkeypatch.context() as patch:
        patch.setattr(X, "submit", interrupted)
        with pytest.raises(RuntimeError, match="interrupted before pending"):
            X.accept_reply(pl, decision["attempt"], good)
    attempt_dir = Path(decision["packet"]).parent
    assert not (attempt_dir / "pending.json").exists()
    code, reply = _agent(tmp_path, pl, fake_acpx, "worker-reply", "--attempt", decision["attempt"])
    assert code == 0 and reply["kind"] == "complete", reply
    assert "rotate" in reply["redaction_warning"]
    assert {row["class"] for row in reply["redactions"]} == {"token", "suspected"}
    assert X.accept_reply(pl, decision["attempt"], good)["replayed"]
    assert decision["attempt"] in {row["attempt"] for row in X.observe(pl)["redactions"]}
    ctl.worker = Worker()
    assert ctl.run_loop()["result"] == "completed"
    one_result_per_attempt(ctl)
    assert R.Recorder(pl, workspace).publish()["result"] == "ok"
    assert suspected in (pl.run.store_dir / G.EDN_STORE_FILE).read_text()
    for file in (
        pl.run.store_dir / G.EDN_STORE_FILE,
        *(attempt_dir / name for name in ("pending.json", "result.json", "attempt.json")),
        pl.run.path / R.GRAPH_FILE,
    ):
        text = file.read_text()
        assert token not in text and marker in text, file.name


# ------------------------------------------------------------ formatting before the digest

FORMATTER = """
import sys
from pathlib import Path

log = Path(sys.argv[1])
for name in sys.argv[2:]:
    f = Path(name)
    text = f.read_text()
    if "BAD" in text:
        print(f"cannot format {name}: syntax error", file=sys.stderr)
        sys.exit(3)
    with log.open("a") as out:
        out.write(name + chr(10))
    f.write_text(text.upper())
"""


def _format_policy(tmp_path, *, command=None, match=("*.txt",), **entry) -> dict:
    script = tmp_path / "formatter.py"
    script.write_text(FORMATTER)
    command = command or [sys.executable, str(script), str(tmp_path / "formatter.log")]
    return {**policy(DOCS_MAY), "format": [{"match": list(match), "command": command, **entry}]}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_declared_artifacts_are_formatted_before_their_digest_is_accepted(setup, workspace, tmp_path):
    pol = _format_policy(tmp_path)
    pl = setup(pol=pol)
    replies = {}

    def worker(packet):
        reply: dict[str, Any] = Worker()(packet)
        if packet["owner"] == "t1" and not packet.get("hook"):
            ws = Path(packet["workspace"])
            (ws / ".momotron").mkdir(exist_ok=True)
            (ws / ".momotron" / "plan-data.txt").write_text("plan data\n")
            (ws / "t1.md").write_text("notes\n")
            reply["outputs"]["artifacts"] += [".momotron/plan-data.txt", "t1.md"]
        replies[packet["owner"]] = (packet["attempt"], reply)
        return reply

    assert X.Controller(pl, workspace, worker).run_loop()["result"] == "completed"
    attempt, reply = replies["t1"]
    adir = pl.run.path / "attempts" / attempt
    written, formatted = b"Write the engine\n", b"WRITE THE ENGINE\n"
    assert (workspace / "t1.txt").read_bytes() == formatted
    accepted = json.loads((adir / "pending.json").read_text())["result"]["artifacts"]
    assert accepted["t1.txt"] == _sha(formatted) != _sha(written)  # the digest is of the formatted bytes
    # plan data and files no pattern matches are never passed to a formatter
    assert (workspace / ".momotron" / "plan-data.txt").read_text() == "plan data\n"
    assert accepted[".momotron/plan-data.txt"] == _sha(b"plan data\n") and accepted["t1.md"] == _sha(
        b"notes\n"
    )
    (record,) = json.loads((adir / "attempt.json").read_text())["format"]
    policy_file = pl.run.plan.path.parents[2] / ".momotron" / "policy.json"
    assert record == {
        "entry": 0,
        "command": pol["format"][0]["command"],
        "files": ["t1.txt"],
        "exit": 0,
        "changed": ["t1.txt"],
        "policy_sha256": _sha(policy_file.read_bytes()),
    }
    # only the attempt's own evidence names the formatter: the journal holds the result alone
    assert "formatter.py" not in (adir / "pending.json").read_text()
    # the formatter is idempotent, and a repeated reply does not run it again
    runs = (tmp_path / "formatter.log").read_text().splitlines()
    assert runs.count("t1.txt") == 1
    again = X.accept_reply(pl, attempt, json.loads(json.dumps(reply)))
    assert again["replayed"] is True
    assert (tmp_path / "formatter.log").read_text().splitlines() == runs
    subprocess.run([*pol["format"][0]["command"], "t1.txt"], cwd=workspace, check=True)
    assert (workspace / "t1.txt").read_bytes() == formatted
    one_result_per_attempt(X.Controller(pl, workspace, worker))


def test_a_failing_formatter_fails_the_attempt_and_the_worker_is_asked_again(setup, workspace, tmp_path):
    pl = setup(pol=_format_policy(tmp_path))
    tries = []

    def worker(packet):
        reply = Worker()(packet)
        if packet["owner"] == "t1" and not packet.get("hook"):
            tries.append((packet["attempt"], reply))
            if len(tries) == 1:
                (Path(packet["workspace"]) / "t1.txt").write_text("BAD engine\n")
        return reply

    ctl = X.Controller(pl, workspace, worker)
    assert ctl.run_loop()["result"] == "completed"
    t1 = [a for a in one_result_per_attempt(ctl) if a["owner"] == "t1" and a["hook"] == "work"]
    assert [a["status"] for a in t1] == ["failed", "succeeded"]
    assert "exited 3" in t1[0]["reason"] and "cannot format t1.txt: syntax error" in t1[0]["reason"]
    first, reply = tries[0]
    evidence = json.loads((pl.run.path / "attempts" / first / "attempt.json").read_text())
    assert evidence["kind"] == "fail" and evidence["format"][0]["exit"] == 3
    assert evidence["format"][0]["changed"] == []
    # a late repeat of the superseded reply does not run the formatter again: it carries the
    # recorded failure, which pim refuses as stale
    runs = (tmp_path / "formatter.log").read_text()
    with pytest.raises(MomoError) as ei:
        X.accept_reply(pl, first, json.loads(json.dumps(reply)))
    assert ei.value.code == "pim-stale-attempt"
    assert (tmp_path / "formatter.log").read_text() == runs


def test_a_formatter_that_cannot_run_is_reported_before_anything_is_accepted(setup, workspace, tmp_path):
    good = _format_policy(tmp_path)
    pl = setup(pol=_format_policy(tmp_path, command=[str(tmp_path / "no-such-formatter")]))
    policy_file = pl.run.plan.path.parents[2] / ".momotron" / "policy.json"
    seen = []

    def worker(packet):
        seen.append((packet["attempt"], Worker()(packet)))
        return seen[-1][1]

    with pytest.raises(MomoError) as ei:
        X.Controller(pl, workspace, worker).run_loop()
    assert ei.value.code == "formatter-unavailable" and ei.value.detail["entry"] == 0
    attempt, reply = seen[-1]
    adir = pl.run.path / "attempts" / attempt
    assert not (adir / "attempt.json").exists() and not (adir / "pending.json").exists()
    assert (workspace / "t1.txt").read_text() == "Write the engine\n"
    # a formatter that runs past its timeout is the same configuration problem
    slow = [sys.executable, "-c", "import time; time.sleep(5)"]
    policy_file.write_text(json.dumps(_format_policy(tmp_path, command=slow, timeout=0.2)))
    with pytest.raises(MomoError) as ei:
        X.accept_reply(pl, attempt, reply)
    assert ei.value.code == "formatter-unavailable"
    assert not (adir / "pending.json").exists()
    # once the configuration is fixed the same reply is accepted
    policy_file.write_text(json.dumps(good))
    assert X.accept_reply(pl, attempt, reply)["kind"] == "complete"
    assert (workspace / "t1.txt").read_text() == "WRITE THE ENGINE\n"
    assert X.Controller(pl, workspace, worker).run_loop()["result"] == "completed"


def test_a_malformed_format_entry_is_a_policy_error(setup, tmp_path):
    assert Y.format_problems(None) == [] and Y.format_problems([]) == []
    assert Y.format_problems({"match": ["*.py"]}) == ["format: expected a list of {match, command} entries"]
    bad = [
        "ruff",
        {"match": [], "command": ["ruff"]},
        {"match": ["*.py"], "command": "ruff format"},
        {"match": ["*.py"], "command": ["ruff"], "timeout": 600},
        {"match": ["*.py"], "command": ["ruff"], "cwd": "."},
    ]
    problems = Y.format_problems(bad)
    assert [p.split(":")[0] for p in problems] == [
        "format[0]", "format[1].match", "format[2].command", "format[3].timeout", "format[4]"
    ]  # fmt: skip
    pl = setup(pol=_format_policy(tmp_path))
    policy_file = pl.run.plan.path.parents[2] / ".momotron" / "policy.json"
    policy_file.write_text(json.dumps({**policy(DOCS_MAY), "format": bad}))
    with pytest.raises(MomoError) as ei:
        Y.Policy(pl).load()
    assert ei.value.code == "policy-invalid" and ei.value.detail["problems"] == problems


# ------------------------------------------------------------ CLI, acpx sessions, restarts


def _agent(tmp_path, pl, fake, verb, *args, **kw):
    if verb == "run":
        kw.setdefault("historical", False)
    if verb in ("execute", "run"):
        args = ("--controller", "agent", *args)
    return _x(tmp_path, pl, fake, verb, *args, **kw)


def _x(tmp_path, pl, fake, verb, *args, env=None, historical=True) -> tuple[int, Any]:
    site = Path(pl.pim.__file__).resolve().parents[1]
    e = _env(tmp_path, site)
    e["PATH"] = f"{fake['bin']}{os.pathsep}{e['PATH']}"
    e["FAKE_ACPX_LOG"] = str(fake["log"])
    e.update(env or {})
    p = subprocess.run(
        [
            sys.executable,
            str(ENTRY),
            *(["run"] if verb == "run" else ["graph", verb]),
            str(pl.run.plan.given_path),
            "--project",
            str(pl.run.plan.given_project_root),
            *(["--run", pl.run.run_id] if historical else []),
            *map(str, args),
        ],
        capture_output=True,
        text=True,
        env=e,
        cwd=str(tmp_path),
        timeout=600,
    )
    try:
        return p.returncode, json.loads(p.stdout)
    except ValueError:
        return p.returncode, {"stdout": p.stdout[-2000:], "stderr": p.stderr[-2000:]}


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_compact_progress(setup, workspace, tmp_path, fake_acpx, backend):
    pl = setup(backend=backend, pol=policy(EPIC_ADR, DOCS_MAY))
    code, view = _agent(
        tmp_path, pl, fake_acpx, "observe", "--compact", "--expect-run", pl.run.run_id, historical=False
    )
    assert code == 0 and view["plan"] == "exec" and view["run_id"] == pl.run.run_id
    assert (view["closed_tasks"], view["total_tasks"], view["all_owners_closed"]) == (0, 3, False)
    assert view["controller"]["state"] == "stopped" and view["controller"]["health"] == "unknown"
    assert view["current_owner"] is None
    assert X.Controller(pl, workspace, Worker()).run_loop()["result"] == "completed"
    code, view = _agent(tmp_path, pl, fake_acpx, "observe", "--compact")
    assert code == 0 and (view["closed_tasks"], view["total_tasks"], view["all_owners_closed"]) == (
        3,
        3,
        True,
    )


def test_compact_rejection_and_open_request(setup, workspace, tmp_path, fake_acpx):
    pl = setup(pol={**policy(EPIC_ADR, DOCS_MAY), "gates": [GATE]})
    waiting = X.Controller(pl, workspace, Worker()).run_loop()
    (gate,) = waiting["interventions"]
    pl.answer(gate["request_id"], gate["generation"], "reject", "operator")
    other = pl.raise_request(
        "another",
        hook="work",
        generation=2,
        reason="Retry work?",
        subject="t1",
        options=["retry", "stop"],
        title="Retry",
        owner="t1",
    )
    code, view = _agent(tmp_path, pl, fake_acpx, "observe", "--compact")
    assert code == 11 and view["reason"] == "gate-rejected"
    assert view["rejected_gates"][0]["request_id"] == gate["request_id"]
    assert view["rejected_gates"][0]["action"] == "reject"
    (request,) = view["interventions"]
    assert (request["request_id"], request["generation"], request["reason"], request["options"]) == (
        other["request_id"],
        2,
        "Retry work?",
        ["retry", "stop"],
    )


def test_compact_open_epic(setup, workspace):
    text = """(pim {:format :pim/document :version 1 :role :definition :id "exec-plan"}
      (namespace work {:app issue}
        (epic e1 {:title "Container"})
        (issue t1 {:title "Leaf"})
        (contains c1 e1 t1)))"""
    gate = {**GATE, "select": {"alias": "e1"}, "at": "close"}
    pl = setup(text=text, pol={**policy(), "gates": [gate]})
    X.Controller(pl, workspace, Worker()).run_loop()
    compact = X.observe(pl, compact=True)
    assert (compact["closed_tasks"], compact["total_tasks"], compact["all_owners_closed"]) == (1, 1, False)


def test_compact_empty_graph(setup, monkeypatch, capsys):
    from momotron_lib.cli import main

    pl = setup()
    # PIM requires at least one mounted node, so simulate an empty owner traversal at the CLI.
    monkeypatch.setattr(G, "binding", lambda _: pl.pim)
    monkeypatch.setattr(X.Controller, "state", lambda _: {})
    code = main(
        ["graph", "observe", str(pl.run.plan.path), "--project", str(pl.run.plan.project_root), "--compact"]
    )
    compact = json.loads(capsys.readouterr().out)
    assert code == 0
    assert (compact["closed_tasks"], compact["total_tasks"], compact["all_owners_closed"]) == (0, 0, False)


def test_compact_selection_and_traversal(setup, monkeypatch, capsys, tmp_path):
    from momotron_lib.cli import main

    def allocate(pd):
        path = pd.runs_dir / "20261219-100"
        path.mkdir(parents=True)
        return path

    monkeypatch.setattr(G.PlanDir, "_allocate_run_dir", allocate)
    pl = setup()
    pd = pl.run.plan
    old = pd.runs_dir / "20261219-99"
    old.mkdir()
    (old / G.RUN_FILE).write_bytes((pl.run.path / G.RUN_FILE).read_bytes())
    assert pd.latest_run_id() == "20261219-100"
    monkeypatch.setattr(G, "binding", lambda _: pl.pim)
    # Live reads now run in an isolated, deadline-bound child.
    opens = tmp_path / "opens"
    original_open = G.open_run_store

    def opened(pim, run):
        with opens.open("a") as stream:
            print(run.run_id, file=stream)
        return original_open(pim, run)

    monkeypatch.setattr(G, "open_run_store", opened)
    latest = Mock(side_effect=["20261219-100", "20261219-100", "20261219-101"])
    monkeypatch.setattr(G.PlanDir, "latest_run_id", latest)
    state = X.Controller.state
    traversals = tmp_path / "traversals"

    def counted(controller):
        with traversals.open("a") as stream:
            print(controller.run.run_id, file=stream)
        return state(controller)

    monkeypatch.setattr(X.Controller, "state", counted)
    observe = ["graph", "observe", str(pd.path), "--project", str(pd.project_root), "--compact"]
    args = [*observe, "--expect-run"]
    assert main([*args, "20261219-99"]) == 13
    mismatch = json.loads(capsys.readouterr().out)
    assert mismatch["actual_run_id"] == "20261219-100" and mismatch["expected_run_id"] == "20261219-99"
    assert not opens.exists() and not traversals.exists()
    assert main([*args, "20261219-100"]) == 0
    assert json.loads(capsys.readouterr().out)["run_id"] == "20261219-100"
    assert opens.read_text() == traversals.read_text() == "20261219-100\n" and latest.call_count == 2
    assert main([*args, "20261219-100", "--run", "20261219-99"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "usage"
    monkeypatch.setattr(G, "open_run_store", Mock(side_effect=MomoError("store-open", "failed")))
    assert main([*observe, "--run", pl.run.run_id]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "store-open"


def _wait_dead(pid: int, limit: float = 240.0) -> None:
    import time

    end = time.time() + limit
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.2)
    raise AssertionError(f"controller prompt {pid} did not finish")


def _db(fake) -> Any:
    return json.loads(fake["db"].read_text())


def test_execute_prompts_the_controller_session_which_alone_dispatches_the_worker(
    setup, workspace, tmp_path, fake_acpx
):
    pl = setup(pol=policy(EPIC_ADR, DOCS_MAY))
    marker = tmp_path / "pause"
    marker.touch()
    env = {"FAKE_CONTROLLER_PAUSE": str(marker), "FAKE_GRAPH_HOOK_UPDATE": "e1:docs-sync"}
    ws = ("--workspace", workspace)
    # the operator's entry returns a receipt at once; it does not run the decision loop
    code, out = _agent(tmp_path, pl, fake_acpx, "execute", *ws, env=env)
    assert code == 0 and out["action"] == "launched", out
    rc = out["receipt"]
    assert rc["worker_timeout"] == rc["controller_timeout"] == 1800
    assert rc["wait_timeout"] is None
    directory = pl.run.path / "controller" / rc["prompt_id"]
    packet = json.loads((directory / "packet.json").read_text())
    assert json.loads((directory / "receipt.json").read_text()) == rc
    assert packet["worker_timeout"] == 1800
    assert packet["verbs"]["dispatch"][-4:] == ["--launch-prompt-id", rc["prompt_id"], "--timeout", "1800"]
    assert all(argv.count("--timeout") == int(name == "dispatch") for name, argv in packet["verbs"].items())
    names = {r: rc["sessions"][r]["name"] for r in X.ROLES}
    assert names["controller"] != names["worker"] and all(
        rc["sessions"][r]["acpx_record_id"] for r in X.ROLES
    )
    assert rc["heartbeat_file"].endswith(X.CONTROLLER_FILE) and rc["exit"] is None
    # while the controller prompt runs (paused after its first decision), observe returns at once
    import time

    for _ in range(300):
        doc = json.loads((pl.run.path / X.CONTROLLER_FILE).read_text())
        if doc.get("phase") == "decided":
            break
        time.sleep(0.1)
    code, seen = _agent(tmp_path, pl, fake_acpx, "observe")
    ctl = seen["controller"]
    assert ctl["state"] == "running" and ctl["health"] == "healthy", ctl
    assert ctl["prompt"]["pid"] == rc["pid"] and ctl["lease"]["owner"] == names["controller"]
    assert ctl["lease"]["pid"] == rc["pid"]
    code, compact = _agent(tmp_path, pl, fake_acpx, "observe", "--compact")
    assert code == 0 and compact["controller"]["health"] == "healthy"
    assert compact["controller"]["state"] == "running"
    assert compact["current_owner"] in {"t1", "t2", "t3", "e1", "e2", "e3"}
    code, busy = _agent(tmp_path, pl, fake_acpx, "execute", *ws, env=env)  # one controller prompt at a time
    assert code == 2 and busy["error"]["code"] == "controller-busy"
    marker.unlink()
    _wait_dead(rc["pid"])

    code, seen = _agent(tmp_path, pl, fake_acpx, "observe")
    assert seen["controller"]["state"] == "stopped" and seen["controller"]["phase"] == "blocked-human"
    closed = sorted(a for a, g in seen["graph"].items() if g["closed"])
    assert closed == ["e2", "t1", "t2"]  # e1's failed docs hook holds e1 and its dependent e3
    ivs = [i for i in seen["interventions"] if i["hook"] == X.EXHAUSTED_HOOK]
    assert [i["owner"] for i in ivs] == ["e1"] and "exhausted" in ivs[0]["reason"]
    # A stopped agent run still requires a fresh launch.
    code, refused = _agent(tmp_path, pl, fake_acpx, "close", *ws, "--owner", "e1")
    assert code == 2 and refused["error"]["code"] == "controller-unauthorized", refused

    db = _db(fake_acpx)
    prompts = db["prompts"]
    assert prompts[0]["session"] == names["controller"] and prompts[0]["role"] == "controller"
    assert prompts[0]["parent_env"] == "execute" and prompts[0]["role_env"] == "controller"
    workers = prompts[1:]
    assert workers and {p["session"] for p in workers} == {names["worker"]}
    dispatched = [c["out"].get("attempt") for c in db["controller"] if c["verb"] == "dispatch"]
    for p in workers:  # every worker prompt was issued by the controller's dispatch of that attempt
        assert p["role_env"] == "worker" and p["parent_env"] == f"dispatch:{p['attempt']}"
        assert p["attempt"] in dispatched
    assert [p["order"] for p in prompts] == list(range(1, len(prompts) + 1))
    # epics close only after their hooks: e2's ADR dispatch comes before its close
    seq = [(c["verb"], c["out"].get("owner")) for c in db["controller"] if c["verb"] in ("dispatch", "close")]
    assert seq.index(("dispatch", "e2")) < seq.index(("close", "e2"))
    assert ("close", "e1") not in seq and ("close", "e3") not in seq
    one_result_per_attempt(X.Controller(pl, workspace, Worker()))


def test_concurrent_launch_pins_only_winner(setup, workspace, tmp_path, fake_acpx):
    from concurrent.futures import ThreadPoolExecutor

    pl = setup(pol=policy(EPIC_ADR, DOCS_MAY))
    marker = tmp_path / "hold-worker"
    marker.touch()

    def launch(seconds):
        return _agent(
            tmp_path,
            pl,
            fake_acpx,
            "execute",
            "--workspace",
            workspace,
            "--timeout",
            seconds,
            env={"FAKE_WORKER_PAUSE": str(marker)},
        )

    try:
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(launch, [3600, 5400]))
        assert sorted(code for code, _ in results) == [0, 2], results
        winner = next(out["receipt"] for code, out in results if code == 0)
        doc = X._controller_doc(pl.run)
        assert doc["prompts"] == [winner["prompt_id"]]
        assert doc["worker_timeout"] == winner["worker_timeout"]
    finally:
        marker.unlink()
    _wait_dead(winner["pid"])


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
@pytest.mark.parametrize("verb", ["run", "execute"])
def test_stale_waiter_cannot_replace_new_launch(
    setup, workspace, tmp_path, fake_acpx, monkeypatch, backend, verb
):
    wait_args = ["--wait"] if verb == "execute" else []
    pl = setup(backend=backend, pol=policy(EPIC_ADR, DOCS_MAY))
    ws = ("--workspace", workspace)
    code, launched = _agent(tmp_path, pl, fake_acpx, "execute", *ws, "--timeout", "5400")
    assert code == 0
    first = launched["receipt"]
    directory = Path(first["packet"]).parent

    class LateWaiter:
        def wait(self, timeout):
            _wait_dead(first["pid"])
            code, newer = _agent(tmp_path, pl, fake_acpx, verb, *ws, "--timeout", "3600", *wait_args)
            assert code == 0, newer
            return 0

    from contextlib import nullcontext

    # Attach the simulated waiter to the existing launch after its reservation.
    monkeypatch.setattr(X, "_prepared_launch", lambda *args: nullcontext({}))
    monkeypatch.setattr(X, "_launch_prompt", lambda *args: (LateWaiter(), first, directory))
    X.launch_controller(pl, Mock(spec=X.Sessions), workspace, wait=True, controller="agent")
    doc = X._controller_doc(pl.run)
    assert doc["prompt"]["prompt_id"] != first["prompt_id"]
    assert doc["previous_worker_timeout"] == 5400 and doc["worker_timeout"] == 3600
    assert json.loads((directory / "receipt.json").read_text())["worker_timeout"] == 5400


def test_final_observation_selection_guard(setup, monkeypatch):
    pl = setup(backend="edn")
    pinned = X._store_selection(pl.run)
    prompt = pl.run.path / "controller" / "original"
    opened = Mock(side_effect=AssertionError("unexpected store open"))
    monkeypatch.setattr(G, "open_run_store", opened)
    for field, value in pinned._asdict().items():
        changed = value / "other" if isinstance(value, Path) else f"{value}-other"
        with pytest.raises(MomoError) as caught:
            X._final_observation(pl, pinned._replace(**{field: changed}), prompt)
        assert caught.value.code == "store-mismatch"
        assert caught.value.detail == {
            "stage": "final-observation",
            "run_id": pl.run.run_id,
            "prompt_id": prompt.name,
            "receipt": "controller/original/receipt.json",
        }
    opened.assert_not_called()


def trace_final_turn(tmp_path):
    (tmp_path / "sitecustomize.py").write_text(f"""
import sys
from pathlib import Path

def trace(frame, event, arg):
    if event == "call" and frame.f_code.co_name == "close_owner":
        with Path({str(tmp_path / "closes")!r}).open("a") as log:
            log.write(frame.f_locals["alias"] + "\\n")
    if event == "call" and frame.f_code.co_name == "_final_observation":
        with Path({str(tmp_path / "reads")!r}).open("a") as log:
            log.write("read\\n")

sys.setprofile(trace)
""")
    return {"PYTHONPATH": str(tmp_path)}


def assert_single_completion(pl, workspace, fake_acpx, view, log_dir):
    assert (log_dir / "reads").read_text().splitlines() == ["read"]
    assert sorted((log_dir / "closes").read_text().splitlines()) == sorted(view["graph"])
    assert view["graph"] and all(node["closed"] for node in view["graph"].values())
    with G.open_run_store(pl.pim, pl.run) as live:
        current = X.P.Planner(pl.run, pl.pim, live)
        attempts = one_result_per_attempt(X.Controller(current, workspace, Worker()))
        assert len({(a["owner"], a["hook"], a["element"]) for a in attempts}) == len(attempts) == 15
    roles = [p["role"] for p in _db(fake_acpx)["prompts"]]
    assert roles.count("controller") == 1 and roles.count("worker") == 7


def test_final_observation_replacement(setup, workspace, tmp_path, fake_acpx):
    pl = setup(backend="ladybug", pol=policy(EPIC_ADR, DOCS_MAY))
    store = pl.run.store_dir
    uuid = pl.run.meta["store"]["store_uuid"]
    G.owner_stop(pl.pim, store)
    assert G.owner_status(pl.pim, store)["state"] == "stopped"
    ready = tmp_path / "ready"
    release = tmp_path / "release"
    executable = fake_acpx["bin"] / "acpx"
    original = executable.rename(executable.with_name("acpx.real"))
    executable.write_text(f"""#!/bin/sh
"{original}" "$@" || exit $?
if [ "$MOMOTRON_PROMPT_ROLE" = controller ]; then
    touch "{ready}"
    timeout 90 sh -c 'until test -f "$1"; do sleep 0.02; done' sh "{release}" || exit 1
fi
""")
    executable.chmod(0o755)

    def check_owner():
        status = G.owner_status(pl.pim, store)
        assert status["state"] == "running" and status["store_uuid"] == uuid

    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(
            _agent,
            tmp_path,
            pl,
            fake_acpx,
            "execute",
            "--wait",
            "--workspace",
            workspace,
            env=trace_final_turn(tmp_path),
        )
        replacement = None
        try:
            deadline = time.monotonic() + 90
            while not ready.exists() and not future.done() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert ready.exists()
            check_owner()
            G.owner_stop(pl.pim, store)
            assert G.owner_status(pl.pim, store)["state"] == "stopped"
            replacement = G.serve_owner(pl.pim, store)
            assert replacement is not None and replacement.poll() is None
            check_owner()
            release.touch()
            code, out = future.result(timeout=90)
            assert replacement.poll() is None
            check_owner()
            assert code == 0 and out["result"] == "completed" and out["receipt"]["exit"] == 0, out
            observed, view = _agent(tmp_path, pl, fake_acpx, "observe")
            assert replacement.poll() is None
            check_owner()
            assert observed == 0 and view["graph"] == out["observe"]["graph"]
            assert_single_completion(pl, workspace, fake_acpx, view, tmp_path)
        finally:
            release.touch()
            try:
                future.result(timeout=90)
            finally:
                ready.unlink(missing_ok=True)
                release.unlink(missing_ok=True)
                if replacement is not None and replacement.poll() is None:
                    G.owner_stop(pl.pim, store)
                    replacement.wait(timeout=15)


@pytest.mark.parametrize("verb", ["run", "execute"])
@pytest.mark.parametrize("gate", [False, True, "persistent"])
def test_final_observation_owner_loss(setup, workspace, tmp_path, fake_acpx, verb, gate):
    pol = policy(EPIC_ADR, DOCS_MAY)
    if gate is True:
        pol = {**pol, "gates": [GATE]}
    pl = setup(backend="ladybug", pol=pol)
    uuid = pl.run.meta["store"]["store_uuid"]
    executable = fake_acpx["bin"] / "acpx"
    original = executable.rename(executable.with_name("acpx.real"))
    marker = tmp_path / "owner-stop"
    executable.write_text(f"""#!/bin/sh
{original} "$@" || exit $?
if [ "$MOMOTRON_PROMPT_ROLE" = controller ]; then
    {sys.executable} - <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, {str(ENTRY.parent)!r})
sys.path.insert(0, {str(Path(pl.pim.__file__).resolve().parents[1])!r})
import pim
from momotron_lib import graph_layout as layout
store = Path({str(pl.run.store_dir)!r})
status = layout.owner_status(pim, store)
assert status["state"] == "running" and status["store_uuid"] == {uuid!r}
layout.owner_stop(pim, store)
assert layout.owner_status(pim, store)['state'] == 'stopped'
Path({str(marker)!r}).touch()
PY
fi
""")
    executable.chmod(0o755)
    args = ["--workspace", workspace]
    if verb == "execute":
        args.append("--wait")
    env = trace_final_turn(tmp_path)
    if gate == "persistent":
        with (tmp_path / "sitecustomize.py").open("a") as script:
            script.write(f"""
import sys
from pathlib import Path

def stop_before_read(frame, event, arg):
    trace(frame, event, arg)
    if event == "return" and frame.f_code.co_name == "_h" and Path({str(marker)!r}).exists():
        from momotron_lib import graph_layout as layout
        fresh = frame.f_locals["self"]
        sys.setprofile(None)
        layout.owner_stop(fresh.pim, fresh.run.store_dir)
        with Path({str(marker)!r}).open("a") as log:
            log.write("lost\\n")

sys.setprofile(stop_before_read)
""")
        env["PYTHONPATH"] = str(tmp_path)
    code, out = _agent(tmp_path, pl, fake_acpx, verb, *args, historical=False, env=env)
    assert marker.exists(), out
    if gate == "persistent":
        assert marker.read_text().splitlines() == ["lost"]
        assert code == 2 and out["error"]["detail"]["stage"] == "final-observation", out
        assert out["error"]["code"] == "pim-internal-error"
        observed, view = _agent(tmp_path, pl, fake_acpx, "observe")
        assert observed == 0 and view["graph"] and all(n["closed"] for n in view["graph"].values())
        assert_single_completion(pl, workspace, fake_acpx, view, tmp_path)
        return
    assert code == (11 if gate else 0) and out["result"] == ("blocked-human" if gate else "completed"), out
    assert out["receipt"]["exit"] == 0
    with G.open_run_store(pl.pim, pl.run) as live:
        assert live.store_identity()["store_id"] == uuid
        current = X.P.Planner(pl.run, pl.pim, live)
        accepted = one_result_per_attempt(X.Controller(current, workspace, Worker()))
        assert len({(a["owner"], a["hook"], a["element"]) for a in accepted}) == len(accepted)
    assert len([p for p in _db(fake_acpx)["prompts"] if p["role"] == "controller"]) == 1
    observed, view = _agent(tmp_path, pl, fake_acpx, "observe")
    assert observed == code and view["graph"] == out["observe"]["graph"]
    assert view["controller"]["state"] == "stopped" and view["controller"]["phase"] == out["result"]
    assert view["interventions"] == out["observe"]["interventions"]
    if gate:
        closed = sorted(key for key, node in view["graph"].items() if node["closed"])
        closes = tmp_path / "closes"
        assert sorted(closes.read_text().splitlines() if closes.exists() else []) == closed
        question = view["interventions"][0]
        assert question["owner"] == "t2" and question["request_id"] and question["generation"]
        assert question["options"] == ["approve", "reject"]
    else:
        assert not view["interventions"]
        assert view["graph"] and all(node["closed"] for node in view["graph"].values())


@pytest.mark.parametrize("fault", ["release", "expiry", "missing", "uuid", "control", "historical"])
def test_final_observation_edn(setup, workspace, tmp_path, fake_acpx, fault):
    pl = setup(backend="edn")
    store = pl.run.store_dir
    saved = tmp_path / "saved"
    marker = tmp_path / "controller-finished"
    reads = tmp_path / "reads"
    (tmp_path / "sitecustomize.py").write_text(f"""
import sys, time
from pathlib import Path

def trace(frame, event, arg):
    if event == "call" and frame.f_code.co_name == "close_owner":
        with Path({str(tmp_path / "closes")!r}).open("a") as log:
            log.write(frame.f_locals["alias"] + "\\n")
    if event != "call" or frame.f_code.co_name != "_final_observation":
        return
    marker = Path({str(marker)!r})
    with Path({str(reads)!r}).open("a") as log:
        log.write("read\\n")
    marker.touch()
    deadline = time.monotonic() + 30
    while marker.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not marker.exists()

sys.setprofile(trace)
""")
    env = {
        "PYTHONPATH": str(tmp_path),
        "MOMOTRON_STORE_BUSY_BUDGET_MS": "1000",
        "PIM_EDN_LOCK_TIMEOUT_MS": "1",
    }
    if fault == "historical":
        latest = G.rerun(pl.run.plan, pl.pim, backend="ladybug")
        assert latest["run_id"] != pl.run.run_id
        (pl.run.plan.project_root / ".momotron/config.json").write_text(
            json.dumps({"pim": {"store": "ladybug"}})
        )
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            _agent,
            tmp_path,
            pl,
            fake_acpx,
            "execute",
            "--wait",
            "--workspace",
            workspace,
            env=env,
            historical=fault == "historical",
        )
        lock = None
        try:
            deadline = time.monotonic() + 90
            while not marker.exists() and not future.done() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert marker.exists(), future.result(timeout=5)
            if fault in ("release", "expiry"):
                lock = _hold_store_lock(pl)
            elif fault == "missing":
                store.rename(saved)
            elif fault == "uuid":
                saved.write_bytes((store / "store.edn").read_bytes())
                data = saved.read_bytes()
                uuid = pl.run.meta["store"]["store_uuid"].encode()
                assert uuid in data
                replacement = G.rerun(pl.run.plan, pl.pim, backend="edn")
                other = pl.run.plan.run(replacement["run_id"])
                (store / "store.edn").write_bytes((other.store_dir / "store.edn").read_bytes())
            marker.unlink()
            if fault == "release":
                assert lock is not None
                time.sleep(0.3)
                lock.close()
            code, out = future.result(timeout=30)
            if fault == "missing":
                assert not store.exists()
        finally:
            marker.unlink(missing_ok=True)
            if lock:
                lock.close()
            if saved.is_dir():
                saved.rename(store)
            elif saved.exists():
                saved.replace(store / "store.edn")
    assert reads.read_text().splitlines() == ["read"]
    if fault in ("release", "control", "historical"):
        assert code == 0 and out["result"] == "completed", out
    else:
        assert code == 2, out
        error = out["error"]
        assert (
            error["code"]
            == {"expiry": "store-busy", "missing": "store-missing", "uuid": "store-identity-mismatch"}[fault]
        ), out
        assert error["detail"]["stage"] == "final-observation" and error["detail"]["run_id"] == pl.run.run_id
        assert (pl.run.path / error["detail"]["receipt"]).is_file()
        assert "graph observe" in error["message"] and "nothing was written" not in error["message"]
    observed, view = _agent(tmp_path, pl, fake_acpx, "observe")
    assert observed == 0 and view["graph"] and all(node["closed"] for node in view["graph"].values())
    assert_single_completion(pl, workspace, fake_acpx, view, tmp_path)


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
@pytest.mark.parametrize("verb", ["run", "execute"])
@pytest.mark.parametrize("exit_code, expected", [(70, (1, "failed")), (0, (12, "in-progress"))])
def test_final_observation_unfinished(
    setup, workspace, tmp_path, fake_acpx, backend, verb, exit_code, expected
):
    """A controller stopping after claim cannot turn an unfinished graph into success."""
    pl = setup(backend=backend)
    exe = fake_acpx["bin"] / "acpx"
    real = exe.rename(exe.with_name("acpx.real"))
    exe.write_text(f'''#!/bin/sh
"{real}" "$@"
rc=$?
if [ "$MOMOTRON_PROMPT_ROLE" = controller ] && [ "$rc" = 70 ]; then exit {exit_code}; fi
exit "$rc"
''')
    exe.chmod(0o755)
    code, result = _agent(
        tmp_path,
        pl,
        fake_acpx,
        verb,
        "--workspace",
        workspace,
        *(["--wait"] if verb == "execute" else []),
        historical=verb == "execute",
        env={"FAKE_CONTROLLER_CRASH": "step=after-claim:do:t1"},
    )
    assert (code, result["result"]) == expected, result
    assert result["receipt"]["exit"] == exit_code
    observed, view = _agent(tmp_path, pl, fake_acpx, "observe")
    assert observed == 0 and view["graph"] == result["observe"]["graph"]
    assert any(not node["closed"] for node in view["graph"].values())
    assert len(json.loads(fake_acpx["db"].read_bytes())["prompts"]) == 1


def test_run_waits_with_independent_budgets(setup, workspace, tmp_path, fake_acpx):
    pl = setup(pol=policy(EPIC_ADR, DOCS_MAY))
    code, out = _agent(
        tmp_path,
        pl,
        fake_acpx,
        "run",
        "--workspace",
        workspace,
        "--timeout",
        "5400",
        "--controller-timeout",
        "300",
        "--wait-timeout",
        "120",
        historical=False,
    )
    assert code == 0, out
    receipt = out["receipt"]
    assert receipt["worker_timeout"] == 5400 and receipt["controller_timeout"] == 300
    assert receipt["wait_timeout"] == 120 and receipt["wait_grace"] == 0


def test_invalid_launch_budgets(setup, workspace, tmp_path, fake_acpx):
    pl = setup(pol=policy(EPIC_ADR, DOCS_MAY))
    for value in ("0", "-1", "1.5", "abc", "99999999999999999999999999"):
        code, out = _agent(tmp_path, pl, fake_acpx, "execute", "--workspace", workspace, "--timeout", value)
        assert code == 2, out
    code, out = _agent(tmp_path, pl, fake_acpx, "execute", "--workspace", workspace, "--wait-timeout", "2")
    assert code == 2, out
    assert not (pl.run.path / "controller").exists()


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
@pytest.mark.parametrize("verb", ["run", "execute"])
def test_caller_wait_expiry_leaves_controller_live(setup, workspace, tmp_path, fake_acpx, backend, verb):
    wait_args = ["--wait"] if verb == "execute" else []
    pl = setup(backend=backend, pol=policy(EPIC_ADR, DOCS_MAY))
    marker = tmp_path / "pause"
    marker.touch()
    try:
        code, out = _agent(
            tmp_path,
            pl,
            fake_acpx,
            verb,
            "--workspace",
            workspace,
            *wait_args,
            "--wait-timeout",
            "1",
            "--timeout",
            "3600",
            "--controller-timeout",
            "3600",
            *(["--acpx-agent", "pi", "--model", "provider/model"] if verb == "execute" else []),
            env={"FAKE_WORKER_PAUSE": str(marker)},
        )
        assert code == 12 and out["reason"] == "caller-wait-timeout", out
        receipt = out["receipt"]
        assert receipt["exit"] is None and receipt["wait_grace"] == 0
        workers = []
        for _ in range(300):
            workers = [p for p in _db(fake_acpx)["prompts"] if p["role"] == "worker"]
            if workers:
                break
            time.sleep(0.1)
        assert len(workers) == 1
        os.kill(workers[0]["pid"], 0)
        for prompt in _db(fake_acpx)["prompts"]:
            argv = prompt["argv"]
            assert argv[argv.index("--timeout") + 1] == "3600"
            if verb == "execute":
                assert "pi" in argv and "provider/model" in argv
        assert X.observe(pl)["controller"]["state"] == "running"
        assert json.loads((Path(receipt["packet"]).parent / "receipt.json").read_text())["exit"] is None
    finally:
        marker.unlink()
    _wait_dead(receipt["pid"])
    assert all(node["closed"] for node in X.observe(pl)["graph"].values())
    one_result_per_attempt(X.Controller(pl, workspace, Worker()))


def test_a_decision_gate_through_the_controller_session(setup, workspace, tmp_path, fake_acpx):
    pl = setup(pol={**policy(EPIC_ADR, DOCS_MAY), "gates": [GATE]})
    ws = ("--workspace", workspace)
    before = X.state_digest(pl)
    assert X.observe(pl)["interventions"] == []
    code, out = _agent(
        tmp_path, pl, fake_acpx, "execute", *ws, "--wait", "--timeout", "5400", "--controller-timeout", "2400"
    )
    assert code == 11 and out["result"] == "blocked-human", out
    first = out["receipt"]
    assert first["wait_timeout"] == 2520 and first["wait_grace"] == 120
    for prompt in _db(fake_acpx)["prompts"]:
        argv = prompt["argv"]
        assert argv[argv.index("--timeout") + 1] == ("2400" if prompt["role"] == "controller" else "5400")
    assert json.loads(Path(first["packet"]).read_text())["state_sha256"] == before
    assert out["observe"]["interventions"][0]["owner"] == "t2"
    assert out["observe"]["graph"]["e1"]["closed"]
    # no observer was running; a new observer process reads the persisted question
    code, seen = _agent(tmp_path, pl, fake_acpx, "observe")
    assert code == 11 and seen["controller"]["state"] == "stopped"
    assert seen["controller"]["phase"] == "blocked-human"
    iv = next(i for i in seen["interventions"] if i["hook"] == X.GATE_HOOK)
    assert iv["owner"] == "t2" and seen["graph"]["t2"]["closed"] is False and seen["graph"]["e1"]["closed"]
    code, ans = _agent(
        tmp_path,
        pl,
        fake_acpx,
        "answer",
        "--request",
        iv["request_id"],
        "--generation",
        iv["generation"],
        "--choice",
        "approve",
        "--actor",
        "operator",
    )
    assert code == 0, ans
    code, done = _agent(tmp_path, pl, fake_acpx, "execute", *ws, "--wait", env={"FAKE_DISPATCH_PROBES": "1"})
    assert code == 0 and done["result"] == "completed", done
    assert done["receipt"]["prompt_id"] != first["prompt_id"]
    probes = [c for c in _db(fake_acpx)["controller"] if c["verb"] in ("conflict", "stale")]
    assert {c["verb"] for c in probes} == {"conflict", "stale"}
    assert all(c["exit"] == 2 for c in probes)
    assert done["receipt"]["worker_timeout"] == 5400
    assert done["receipt"]["controller_timeout"] == 1800
    code, seen = _agent(tmp_path, pl, fake_acpx, "observe")
    assert code == 0 and seen["interventions"] == [] and all(g["closed"] for g in seen["graph"].values())

    # distinct, persistent, named controller and worker sessions of this plan run, with receipts
    names = seen["sessions"]
    assert names["controller"] != names["worker"]
    assert all(pl.run.run_id in n and n.startswith("momo-exec-") for n in names.values())
    recs = {r: json.loads((pl.run.path / "sessions" / f"{r}.json").read_text()) for r in X.ROLES}
    assert {r: rec["session_name"] for r, rec in recs.items()} == names
    assert all(rec["native"]["acpx_record_id"] and rec["reused"] for rec in recs.values())
    db = _db(fake_acpx)
    assert len(db["sessions"]) == 2  # created once each across both controller prompts
    ctl_prompts = [p for p in db["prompts"] if p["role"] == "controller"]
    assert len(ctl_prompts) == 2 and {p["session"] for p in ctl_prompts} == {names["controller"]}
    assert len({p["record"] for p in ctl_prompts}) == 1  # the SAME controller session resumed
    assert {p["session"] for p in db["prompts"] if p["role"] == "worker"} == {names["worker"]}
    one_result_per_attempt(X.Controller(pl, workspace, Worker()))


@pytest.mark.parametrize(
    ("budget", "elapsed"), [(5400, 1801), (3600, 1801), (1800, 1799), (1800, 1800), (1800, 1801)]
)
def test_interrupted_prompt_keeps_original_deadline(setup, workspace, tmp_path, fake_acpx, budget, elapsed):
    pl = setup(pol=policy(EPIC_ADR, DOCS_MAY))
    ws = ("--workspace", workspace, "--wait")
    clock = tmp_path / "sitecustomize.py"
    clock.write_text(
        "import time, os\nreal = time.monotonic\nfixed = real()\ntime.monotonic = lambda: fixed + float(os.environ.get('OFFSET', 0))\n"
    )
    env = {"PYTHONPATH": str(tmp_path), "FAKE_INTERRUPT_DISPATCH": "yes"}
    options = [] if budget == 1800 else ["--timeout", str(budget)]
    code, out = _agent(tmp_path, pl, fake_acpx, "execute", *ws, *options, env=env)
    assert code == 1, out
    first = next(p for p in _db(fake_acpx)["prompts"] if p["role"] == "worker")
    evidence = pl.run.path / "attempts" / first["attempt"] / "worker-deadline.json"
    from test_native_controller import until

    until(evidence, lambda pin: pin.get("retry_released"))
    original = json.loads(evidence.read_text())
    clock.write_text(f"import time\ntime.monotonic = lambda: {original['start'] + elapsed!r}\n")
    if elapsed == budget:
        late = tmp_path / "late.json"
        late.write_text(json.dumps({"status": "succeeded", "summary": "late", "outputs": {}}))
        code, out = _agent(
            tmp_path,
            pl,
            fake_acpx,
            "worker-reply",
            "--attempt",
            first["attempt"],
            "--result",
            late,
            env={"PYTHONPATH": str(tmp_path)},
        )
        assert code and not evidence.with_name("pending.json").exists(), out
    elif elapsed > budget:
        evidence.with_name("result.json").write_text(
            json.dumps({"status": "succeeded", "summary": "late", "outputs": {}})
        )
    code, out = _agent(
        tmp_path, pl, fake_acpx, "execute", *ws, "--timeout", "3600", env={"PYTHONPATH": str(tmp_path)}
    )
    if elapsed > budget:
        assert code and not evidence.with_name("pending.json").exists(), out
        assert json.loads(evidence.read_text()) == original
        return
    assert code == 0, out
    resumed = json.loads(evidence.read_text())
    assert resumed["deadline"] == original["deadline"] and resumed["seconds"] == budget
    prompts = [p for p in _db(fake_acpx)["prompts"] if p.get("attempt") == first["attempt"]]
    expected = [str(budget)]
    if elapsed < budget:
        expected.append(str(budget - elapsed))
    else:
        assert resumed["expiry"] == "worker-timeout"
    assert [p["argv"][p["argv"].index("--timeout") + 1] for p in prompts] == expected
    one_result_per_attempt(X.Controller(pl, workspace, Worker()))


def test_manual_delivery_of_timely_result_after_deadline(setup, workspace, tmp_path, fake_acpx):
    pl = setup()
    code, out = _agent(
        tmp_path,
        pl,
        fake_acpx,
        "execute",
        "--workspace",
        workspace,
        "--wait",
        env={"FAKE_INTERRUPT_DISPATCH": "yes", "FAKE_TIMELY_REPLY": "1"},
    )
    assert code == 1, out
    worker = next(p for p in _db(fake_acpx)["prompts"] if p["role"] == "worker")
    attempt = worker["attempt"]
    directory = pl.run.path / "attempts" / attempt
    from test_native_controller import until

    until(directory / "worker-deadline.json", lambda pin: pin.get("released"))
    # The worker finished before expiry. Only the observer is late.
    (tmp_path / "sitecustomize.py").write_text(
        "import time\nmono,wall = time.monotonic,time.time\n"
        "time.monotonic=lambda: mono()+1900\ntime.time=lambda: wall()+1900\n"
    )
    for _ in range(2):
        code, out = _agent(
            tmp_path, pl, fake_acpx, "worker-reply", "--attempt", attempt, env={"PYTHONPATH": str(tmp_path)}
        )
        assert code == 0, out
        assert json.loads((directory / "pending.json").read_text())["kind"] == "complete"
    assert out["replayed"]


def test_cleanup_expiry_does_not_disclose_adapter_arguments(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    run = SimpleNamespace(run_id="run", meta={})
    doc = {}
    deadline = WD.Deadline(run, "a", tmp_path, nullcontext, lambda _: doc, lambda *_: None)
    secret = "PRIVATE-CREDENTIAL-SENTINEL"
    proc = Mock(pid=99999999)
    proc.wait.side_effect = subprocess.TimeoutExpired([secret], 1, output=secret, stderr=secret)
    monkeypatch.setattr(WD.subprocess, "Popen", Mock(return_value=proc))
    monkeypatch.setattr(WD.os, "killpg", Mock())
    with pytest.raises(MomoError) as error:
        deadline.run_prompt(["fake", "--timeout", "1", secret], tmp_path, {}, 1)
    assert proc.wait.call_args_list[-1] == call(timeout=60)
    assert deadline.data is not None
    assert deadline.data["cleanup_expiry"] == "cleanup-timeout"
    assert "terminated_at" not in deadline.data
    assert secret not in deadline.path.read_text() + str(error.value.to_json())


def test_controller_timeout_requires_explicit_evidence(tmp_path):
    log = tmp_path / "acpx.log"
    log.write_text("secret timeout exit 124\n")
    assert not X._controller_expired(log)
    log.write_text(json.dumps({"type": "error", "code": "PROMPT_TIMEOUT"}))
    assert X._controller_expired(log)


@pytest.mark.parametrize("release_mode", ["valid", "wrong", "missing", "late"])
def test_detached_writer_prevents_redispatch(setup, workspace, tmp_path, fake_acpx, release_mode):
    pl = setup(pol=policy(EPIC_ADR, DOCS_MAY))
    gate = tmp_path / "writer.fifo"
    os.mkfifo(gate)
    ws = ("--workspace", workspace, "--wait")
    with gate.open("r+b", buffering=0) as release:
        code, out = _agent(
            tmp_path,
            pl,
            fake_acpx,
            "execute",
            *ws,
            "--timeout",
            "6",
            env={"FAKE_DETACHED_WRITER": str(gate), "FAKE_RELEASE": release_mode},
        )
        assert code == 12, out
        first = next(p for p in _db(fake_acpx)["prompts"] if p["role"] == "worker")
        code, out = _agent(tmp_path, pl, fake_acpx, "execute", *ws)
        assert code == 12, out
        assert len([p for p in _db(fake_acpx)["prompts"] if p["role"] == "worker"]) == 1
        directory = pl.run.path / "attempts" / first["attempt"]
        pin = json.loads((directory / "worker-deadline.json").read_bytes())
        assert pin["exit"] == 0 and pin["waiting_for_writer"]
        assert (directory / "result.json").exists()
        assert (workspace / "t1.txt").read_text() == "initial"
        if release_mode == "late":
            time.sleep(max(0, pin["deadline"] - time.monotonic()) + 0.05)
        release.write(b"1")
    for _ in range(200):
        if Path(str(gate) + ".finished").exists():
            break
        time.sleep(0.025)
    assert Path(str(gate) + ".finished").exists()
    assert (workspace / "t1.txt").read_text() == "initial final"
    if release_mode != "valid":
        from test_surviving_dispatch import assert_refused

        assert_refused(tmp_path, pl, fake_acpx, directory, workspace)
        assert not (directory / "worker-completion.json").exists()
        return
    path = pl.run.path / "attempts" / first["attempt"] / "result.json"
    from test_native_controller import until

    until(path.with_name("worker-deadline.json"), lambda pin: pin.get("released"))
    code, out = _agent(tmp_path, pl, fake_acpx, "execute", *ws)
    assert code == 0, out
    assert len([p for p in _db(fake_acpx)["prompts"] if p.get("attempt") == first["attempt"]]) == 1
    one_result_per_attempt(X.Controller(pl, workspace, Worker()))


def test_legacy_launch_records_are_read_only():
    from types import SimpleNamespace

    root = Path(__file__).resolve().parents[1] / ".momotron/plans/okf-sync/runs/20261226-01"
    run = SimpleNamespace(path=root, run_id=root.name)
    records = sorted((root / "controller").glob("prompt-*/receipt.json"))
    assert len(records) == 5
    for path in records:
        packet_path = path.with_name("packet.json")
        original = (packet_path.read_bytes(), path.read_bytes())
        packet, receipt = map(json.loads, original)
        assert packet["prompt_id"] == receipt["prompt_id"]
        assert "--timeout" not in packet["verbs"]["dispatch"]
        assert X._launch_timeout(run, {"prompt": receipt}) is None
        assert (packet_path.read_bytes(), path.read_bytes()) == original


def test_deadline_rejects_uncertain_evidence(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    run = SimpleNamespace(run_id="run")
    pin = dict(
        run="run",
        attempt="a",
        host=WD.platform.node(),
        writer_id="test-writer",
        writer_tick=10**17,
        boot=WD.boot(),
        start=0,
        seconds=1800,
        deadline=1800,
        started_at=WD.now().isoformat(),
    )
    doc = {"worker_starts": {"a": pin}}

    def reopen():
        return WD.Deadline(run, "a", tmp_path, nullcontext, lambda _: doc, None)

    path = tmp_path / "worker-deadline.json"
    for content in [
        None,
        "{",
        json.dumps(dict(pin, pgid=os.getpgrp())),
        json.dumps(dict(pin, pgid=99999999, deadline=1801)),
        json.dumps(dict(pin, pgid=99999999, boot="other")),
    ]:
        if content is not None:
            path.write_text(content)
        with pytest.raises(MomoError):
            reopen()
    path.write_text(json.dumps(dict(pin, pgid=99999999, terminated_at=WD.now().isoformat())))
    fifo = tmp_path / "worker-output.fifo"
    os.mkfifo(fifo)
    with fifo.open("r+b", buffering=0), pytest.raises(MomoError):
        reopen()
    restored = reopen().data
    assert restored is not None and restored["seconds"] == 1800


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
@pytest.mark.parametrize("verb", ["run", "execute"])
def test_a_controller_restart_resumes_with_the_same_attempts(
    setup, workspace, tmp_path, fake_acpx, backend, verb
):
    wait_args = ["--wait"] if verb == "execute" else []
    pl = setup(backend=backend, pol=policy(EPIC_ADR, DOCS_MAY))
    ws = ("--workspace", workspace)
    attempts = pl.run.path / "attempts"

    def crash(spec):
        before = {p.name for p in attempts.iterdir()}
        code, out = _agent(
            tmp_path, pl, fake_acpx, verb, *ws, *wait_args, env={"FAKE_CONTROLLER_CRASH": spec}
        )
        assert code == 1 and out["result"] == "failed" and out["receipt"]["exit"] == 70, out
        return {p.name for p in attempts.iterdir()} - before

    # 1. the controller agent dies in controller-step after claiming t1's step
    crash("step=after-claim:do:t1")
    ctl = X.Controller(pl, workspace, Worker())
    t1 = [a for a in ctl.attempts() if a["owner"] == "t1"]
    assert [(a["status"], a["actor"]) for a in t1] == [("running", "worker")]
    claimed = t1[0]["attempt"]
    # 2. it dies mid-dispatch: pim accepted t2's result, the acknowledgement was not recorded
    new = crash("dispatch=after-submit:do:t2")
    t2_attempt = next(
        a
        for a in new
        if (attempts / a / "pending.json").is_file()
        and json.loads((attempts / a / "packet.json").read_text())["owner"] == "t2"
    )
    assert not (attempts / t2_attempt / "ack.json").exists()
    # 3. it dies after claiming a tool step of e1's ADR hook
    crash("step=after-claim:verify:e1")

    code, done = _agent(tmp_path, pl, fake_acpx, verb, *ws, *wait_args)
    assert code == 0 and done["result"] == "completed", done
    atts = one_result_per_attempt(X.Controller(pl, workspace, Worker()))
    by = {}
    for a in atts:
        by.setdefault((a["owner"], a["hook"], a["element"].rsplit("/", 1)[-1]), []).append(a)
    # the same attempt ids were resumed: one attempt per step, no double application
    assert [a["attempt"] for a in by[("t1", "work", "do")]] == [claimed]
    assert [a["attempt"] for a in by[("t2", "work", "do")]] == [t2_attempt]
    assert len(by[("e1", "adr-sync", "verify")]) == 1
    assert all(len(v) == 1 for v in by.values()), {k: len(v) for k, v in by.items()}
    # the lost acknowledgement was settled by an identical re-send that pim replayed
    assert json.loads((attempts / t2_attempt / "ack.json").read_text())["replayed"] is True
    ctl_doc = json.loads((pl.run.path / X.CONTROLLER_FILE).read_text())
    assert ctl_doc["restarts"] == 3 and ctl_doc["token"] == 4 and len(ctl_doc["prompts"]) == 4
    db = _db(fake_acpx)
    assert len({p["session"] for p in db["prompts"] if p["role"] == "controller"}) == 1


def test_a_reply_without_a_known_attempt_is_refused_and_changes_nothing(
    setup, workspace, tmp_path, fake_acpx
):
    pl = setup(pol=policy(DOCS_MAY))
    ctl = X.Controller(pl, workspace, Worker())
    assert ctl.run_loop()["result"] == "completed"
    before = ctl.attempts()
    files = sorted(p.relative_to(pl.run.path).as_posix() for p in (pl.run.path / "attempts").rglob("*"))
    reply = {"status": "succeeded", "summary": "x", "outputs": {"summary": "x"}}
    for attempt, code in ((None, "attempt-missing"), ("", "attempt-missing"), ("  ", "attempt-missing"),
                          ("f" * 64, "unknown-attempt"), ("../escape", "unknown-attempt")):  # fmt: skip
        with pytest.raises(MomoError) as ei:
            X.accept_reply(pl, attempt, reply)
        assert ei.value.code == code, attempt
        with pytest.raises(MomoError) as ei:
            X.Controller(pl, workspace, Worker()).dispatch(attempt)
        assert ei.value.code == code, attempt
    code, out = _agent(tmp_path, pl, fake_acpx, "worker-reply")  # the CLI without --attempt
    assert code == 2 and out["error"]["code"] == "attempt-missing"
    assert ctl.attempts() == before  # pim holds the same attempts and results
    assert (
        sorted(p.relative_to(pl.run.path).as_posix() for p in (pl.run.path / "attempts").rglob("*")) == files
    )


# ------------------------------------------------- EDN run stores: lock contention and I/O errors


def _hold_store_lock(pl):
    """Hold the EDN store's advisory lock exclusively, as another process writing it would."""
    import fcntl

    fh = (pl.run.store_dir / "store.edn.lock").open("rb")
    fcntl.flock(fh, fcntl.LOCK_EX)
    return fh


def test_a_locked_edn_store_is_reported_busy_and_records_no_refusal(setup, workspace, monkeypatch):
    pl = setup(backend="edn")
    ctl = X.Controller(pl, workspace, Worker())
    assert ctl.run_loop()["result"] == "completed"
    # Validation also writes acknowledgements, but has no execution pending record.
    submissions = X._controller_doc(pl.run)["accepted_submissions"]
    acks = [pl.run.path / "attempts" / key / "ack.json" for key in sorted(submissions)]
    lost, conflicting = acks[:2]
    lost.unlink()  # a result pim accepted whose acknowledgement was lost

    monkeypatch.setenv("MOMOTRON_STORE_BUSY_BUDGET_MS", "1000")
    monkeypatch.setenv("PIM_EDN_LOCK_TIMEOUT_MS", "1")
    real_init = pl.pim.Pim.__init__
    lock_env = []

    def open_handle(*args, **kwargs):
        lock_env.append(os.environ.get("PIM_EDN_LOCK_TIMEOUT_MS"))
        return real_init(*args, **kwargs)

    monkeypatch.setattr(pl.pim.Pim, "__init__", open_handle)
    ctl = X.Controller(pl, workspace, Worker())
    ctl.acquire()
    lock = _hold_store_lock(pl)
    try:
        began = time.monotonic()
        with pytest.raises(MomoError) as ei:
            ctl.settle()
        assert time.monotonic() - began < 1.5  # allow 500 ms for scheduling and lock polling
        assert ei.value.code == "store-busy" and ei.value.detail["waited_ms"] >= 1000
        assert ei.value.detail["pim"]["waited_ms"] >= 1000
        assert ei.value.detail["pim"]["lock_timeout_ms"] == 1000
        assert lock_env == ["1"] and os.environ.get("PIM_EDN_LOCK_TIMEOUT_MS") == "1"
        assert ei.value.detail["store"] == str(pl.run.store_dir / "store.edn")
        assert not lost.is_file()  # still pending: not recorded as a refusal
        with pytest.raises(MomoError) as ei:
            pl.status()  # plan-status reads the round series; a locked store is not "not started"
        assert ei.value.code == "store-busy"
    finally:
        lock.close()
    settled = ctl.settle()
    assert [s["replayed"] for s in settled] == [True] and lost.is_file()

    # A changed pending record must be refused before PIM sees it.
    pending = json.loads((conflicting.parent / "pending.json").read_text())
    pending["result_sha256"] = "0" * 64
    (conflicting.parent / "pending.json").write_text(json.dumps(pending))
    conflicting.unlink()
    with pytest.raises(MomoError, match="unverified pending submission") as rejected:
        ctl.settle()
    assert rejected.value.code == "result-conflict"
    assert not conflicting.exists() and not conflicting.with_name("refusal.json").exists()
    ctl.release("test")


@pytest.mark.parametrize("code", ["result_digest_mismatch", "output_contract_violation", None])
def test_settle_recovers_rejected_payloads_across_an_interruption(setup, workspace, monkeypatch, code):
    pl = setup(backend="edn")
    ctl = X.Controller(pl, workspace, None)
    decision = ctl.controller_step()["decision"]
    packet = json.loads(Path(decision["packet"]).read_text())
    attempt = decision["attempt"]
    real = pl.pim.Pim.run_complete

    def refuse(self, *args, **kwargs):
        if kwargs.get("attempt") == attempt:
            details = {"contract_code": code} if code else {}
            raise pl.pim.PimError("conflict", "stale_attempt: sample refusal", details)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(pl.pim.Pim, "run_complete", refuse)
    with pytest.raises(MomoError):
        X.accept_reply(pl, attempt, Worker()(packet), packet["owner"])
    adir = Path(decision["packet"]).parent
    assert (adir / "pending.json").is_file()
    if code is None:
        with pytest.raises(MomoError, match="sample refusal") as ei:
            ctl.settle()
        assert ei.value.code == "pim-conflict"
        assert not (adir / "ack.json").exists()
        return

    # Interrupt after PIM has recorded the failure and before Momotron acknowledges it.
    write = X.T._write_json

    def interrupt(path, doc):
        if path == adir / "ack.json":
            raise OSError("interrupted before acknowledgement")
        return write(path, doc)

    with monkeypatch.context() as crash:
        crash.setattr(X.T, "_write_json", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            ctl.settle()
    failed = next(a for a in ctl.attempts() if a["attempt"] == attempt)
    assert failed["status"] == "failed" and failed["reason"] == f"{code}: stale_attempt: sample refusal"
    monkeypatch.setattr(pl.pim.Pim, "run_complete", real)
    out = ctl.controller_step()
    ack = json.loads((adir / "ack.json").read_text())
    assert ack["contract_code"] == code and "failure_refused" not in ack
    assert out["settled"] == [{"attempt": attempt, "refused": ack["refused"]}]
    assert out["decision"]["owner"] == decision["owner"] and out["decision"]["attempt"] != attempt


@pytest.mark.parametrize("call", ["submission", "claim"])
def test_an_unknown_write_outcome_on_edn_is_reported_and_settled_by_the_next_run(
    setup, workspace, monkeypatch, pim_binding, call
):
    """pim commits the command and then reports an I/O error: the caller cannot know it landed."""
    pl = setup(backend="edn")
    name = "run_complete" if call == "submission" else "run"
    real = getattr(pim_binding.Pim, name)
    failed = []

    def commit_then_fail(self, *args, **kwargs):
        out = real(self, *args, **kwargs)
        target = call == "submission" or (len(args) > 1 and args[1].get("op") == "claim")
        if target and self.namespace == pl._ns("plan-task") and not failed:
            failed.append(out)
            raise pim_binding.PimError("io_error", "append failed: the outcome is unknown")
        return out

    monkeypatch.setattr(pim_binding.Pim, name, commit_then_fail)
    with pytest.raises(MomoError) as ei:
        X.Controller(pl, workspace, Worker()).run_loop()
    assert ei.value.code == "store-write-unknown" and "unknown" in ei.value.message
    assert ei.value.detail["pim"]["code"] == "io_error" and len(failed) == 1

    monkeypatch.undo()
    ctl = X.Controller(pl, workspace, Worker())
    assert ctl.run_loop()["result"] == "completed"
    atts = one_result_per_attempt(ctl)  # nothing claimed or submitted twice
    by_occurrence: dict = {}
    for a in atts:
        by_occurrence.setdefault((a["run"], a["element"]), []).append(a["attempt"])
    assert all(len(v) == 1 for v in by_occurrence.values()), by_occurrence


# ---------------------------------------------------------- EDN read sessions and step cost


def test_a_read_view_refreshes_after_a_write_and_on_the_next_verb(setup, workspace):
    pl = setup(backend="edn")
    with PB.read_scope():
        assert pl.interventions() == []
        opened = pl.raise_request(
            "test",
            hook="test",
            generation=1,
            reason="test",
            subject="test",
            options=["approve"],
            title="Test",
        )
        assert [i["request_id"] for i in pl.interventions()] == [opened["request_id"]]
        with G.open_run_store(pl.pim, pl.run) as other_store, ThreadPoolExecutor(max_workers=1) as pool:
            other = X.P.Planner(pl.run, pl.pim, other_store)
            written = pool.submit(
                other.raise_request,
                "other",
                hook="test",
                generation=1,
                reason="test",
                subject="test",
                options=["approve"],
                title="Other handle",
            ).result(timeout=30)
        known = {opened["request_id"], written["request_id"]}
        assert {i["request_id"] for i in pl.interventions()} == known
    assert {i["request_id"] for i in X.observe(pl)["interventions"]} == known

    # A raw PIM handle represents a writer outside the Momotron scope and its invalidation counter.
    raw = pl.pim.Pim(pl.store.store_uri, pl.pns, cwd=pl.run.plan.path)
    raw.node_create(
        {
            "kind": "task",
            "label": [X.P.INTERVENTION_LABEL],
            "prop": ['title="Another"', 'request_id="another"', 'request_status="open"', "generation=1"],
        }
    )
    assert {i["request_id"] for i in X.observe(pl)["interventions"]} == known | {"another"}


def test_dispatch_rechecks_attempt_identity_after_waiting_on_a_worker(setup, workspace, tmp_path):
    pl = setup(backend="edn")
    ctl = X.Controller(pl, workspace, None)
    decision = ctl.controller_step()["decision"]
    attempt = decision["attempt"]
    site = Path(pl.pim.__file__).resolve().parents[1]

    def worker(packet):
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import pim, sys\n"
                    "uri, ns, occurrence, attempt, actor = sys.argv[1:]\n"
                    "h = pim.Pim(uri, ns, actor=actor)\n"
                    "h.run_fail(occurrence, attempt=attempt, reason='worker lost', by=actor)\n"
                    "h.run('run', {'op': 'claim', 'target': occurrence}, by=actor)\n"
                ),
                pl.store.store_uri,
                packet["namespace"],
                packet["occurrence"],
                attempt,
                packet["actor"],
            ],
            env={**_env(tmp_path, site), "PYTHONPATH": str(site)},
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        return Worker()(packet)

    ctl.worker = worker
    with pytest.raises(MomoError) as ei:
        ctl.dispatch(attempt)
    assert ei.value.code == "stale-attempt"  # Momotron checks before persisting or sending the result.
    assert not Path(decision["packet"]).with_name("pending.json").exists()


def test_opening_a_read_session_retries_busy_and_maps_store_errors(setup, monkeypatch):
    pl = setup(backend="edn")
    monkeypatch.setenv("MOMOTRON_STORE_BUSY_BUDGET_MS", "400")
    monkeypatch.setattr(PB, "PIM_LOCK_WAIT_MS", 100)
    calls = []
    real = pl.pim.Pim.read_session

    def capture(self, *, lock_timeout_ms):
        calls.append(lock_timeout_ms)
        if len(calls) == 1:
            raise pl.pim.PimError("db_busy", "locked")
        if len(calls) == 3:
            raise pl.pim.PimError("wal_error", "bad digest")
        return real(self, lock_timeout_ms=lock_timeout_ms)

    monkeypatch.setattr(pl.pim.Pim, "read_session", capture)
    assert X.observe(pl)["result"] == "ok" and calls == [100, 100]
    with pytest.raises(MomoError) as ei:
        X.observe(pl)
    assert ei.value.code == "store-defective" and ei.value.detail["pim"]["op"] == "read-session"


@pytest.mark.parametrize("tasks", [2, 6])
def test_the_cost_of_a_step_counts_physical_loads_and_session_queries(
    setup, workspace, monkeypatch, capfd, tasks
):
    from conftest import record_evidence

    issues = "\n".join(f'(issue t{i} {{:title "Task {i}"}})' for i in range(tasks))
    plan = f'(pim {{:format :pim/document :version 1 :role :definition :id "cost"}} (namespace work {{:app issue}} {issues}))'
    pl = setup(text=plan, pol=policy(), backend="edn")
    ctl = X.Controller(pl, workspace, None)
    queries = []
    physical = ("pim-edn-load live", "pim-edn-load capture")
    query = pl.pim.ReadSession._query

    def counted(session, name, *args, **kwargs):
        queries.append(name)
        return query(session, name, *args, **kwargs)

    monkeypatch.setattr(pl.pim.ReadSession, "_query", counted)

    def count(fn):
        capfd.readouterr()
        queries.clear()
        with monkeypatch.context() as local:
            local.setenv("PIM_EDN_LOAD_TRACE", "1")
            out = fn()
        loads = [line for line in capfd.readouterr().err.splitlines() if line in physical]
        return len(loads), len(queries), out

    before = pl.store.store_identity()["seq"]
    first_loads, first_queries, first = count(ctl.controller_step)
    writes = pl.store.store_identity()["seq"] - before
    assert first["decision"]["action"] == "dispatch" and writes > 0 and first_queries > 0
    # Allow setup and checked per-call reads, plus store reads/reloads for each committed command.
    assert first_loads <= 6 + 4 * writes, (first_loads, writes)
    ctl.worker = Worker()
    assert ctl.run_loop()["result"] == "completed"

    # A fresh planner shares the open store but starts with no cached namespace handles.
    fresh = X.P.Planner(pl.run, pl.pim, pl.store)
    step_loads, step_queries, done = count(X.Controller(fresh, workspace, None).controller_step)
    observe_loads, observe_queries, view = count(lambda: X.observe(fresh))
    assert done["result"] == "completed" and all(o["closed"] for o in view["graph"].values())
    assert step_loads == observe_loads == 1  # same exact count and upper bound for two and six tasks
    assert step_queries > observe_queries > 0
    record_evidence(
        f"step-cost-edn-{tasks}-tasks",
        {
            "tasks": tasks,
            "first_step_loads": first_loads,
            "first_step_writes": writes,
            "first_step_queries": first_queries,
            "completed_step_loads": step_loads,
            "completed_step_queries": step_queries,
            "observe_loads": observe_loads,
            "observe_queries": observe_queries,
        },
    )
