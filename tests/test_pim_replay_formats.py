"""Native occurrence submission replay across persisted workspace formats."""

from __future__ import annotations

import json
import multiprocessing
import os
import shutil
from pathlib import Path
from queue import Empty

import pytest
from momotron_lib import pim_backend as PB
from momotron_lib.errors import MomoError
from pim_helpers import PLAN_EDN, RESEARCH

pytestmark = [pytest.mark.req("REQ-MOMO-007"), pytest.mark.pim]


@pytest.fixture(params=["document", "frozen", "shared"])
def workspace(pim_binding, tmp_path, request):
    process_dir = tmp_path / "research"
    shutil.copytree(RESEARCH, process_dir)
    definition = process_dir / "process.edn"
    original = ':outputs ["sources"]\n         :rework {:max_cycles 2}})'
    replacement = (
        ':outputs ["sources"]\n         :rework {:max_cycles 1}\n'
        '         :checks [{:name "record-check" :argv '
        '["sh" "-c" "echo checked >> \\"$1\\"" "check" "{artifacts}/check.log"]}]})'
    )
    source = definition.read_text()
    assert original in source
    definition.write_text(source.replace(original, replacement))
    ws = PB.Workspace.create(
        PLAN_EDN,
        tmp_path / "ws",
        process_dirs={"research": process_dir},
        shared=request.param == "shared",
    )
    if request.param == "frozen":
        ws.freeze()
    return ws, request.param


def retrieve(run):
    return next(o for o in run["occurrences"] if o["element"] == "research/retrieve")


@pytest.mark.parametrize(
    "decision,worker_status,occurrence_status,attempt_number",
    [
        ("accept", "succeeded", "succeeded", 1),
        ("retry", "failed", "pending", 1),
        ("exhausted", "failed", "blocked", 2),
    ],
)
def test_completed_submission_replayed_after_reopen(
    workspace, decision, worker_status, occurrence_status, attempt_number
):
    ws, mode = workspace
    if attempt_number == 2:
        first = ws.next_work("alice")
        assert (
            ws.submit(first["attempt"], {"status": "failed", "summary": "first"}, "alice")["decision"]
            == "retry"
        )

    held = ws.next_work("alice")
    attempt, packet = held["attempt"], held["packet"]
    assert attempt == f"research/retrieve#{attempt_number}"
    run_id = packet["run"]
    occurrence = retrieve(ws.run_show("research", run_id))
    occurrence_id = occurrence["occurrence"]
    native_attempt_id = packet["pim_attempt"]
    assert occurrence["attempts"][-1]["attempt"] == native_attempt_id

    artifact = Path(packet["artifact_dir"]) / "sources.txt"
    artifact.write_text("source evidence\n")
    result = {
        "status": worker_status,
        "summary": "original worker submission",
        "outputs": {"sources": ["sources.txt"]},
        "artifacts": ["sources.txt"],
    }
    first = ws.submit(attempt, result, "alice")
    assert first["decision"] == decision and first["attempt"] == attempt
    assert first["status"] == worker_status and not first["pim"]["replayed"]
    assert [(check["name"], check["passed"]) for check in first["checks"]] == [("record-check", True)]
    result_path = Path(packet["result_path"])
    check_log = artifact.parent / "check.log"
    assert check_log.read_text() == "checked\n"
    saved_result = result_path.read_bytes()
    assert json.loads(saved_result) == result
    state = ws.run_show("research", run_id)
    frontier = ws.process_frontier("research")
    plan = ws.plan_node("research")
    settled = retrieve(state)
    assert state["run"] == run_id and settled["occurrence"] == occurrence_id
    assert settled["status"] == occurrence_status
    assert len(settled["attempts"]) == attempt_number
    assert settled["attempts"][-1]["attempt"] == native_attempt_id
    assert settled["attempts"][-1]["status"] == worker_status

    ws = PB.Workspace(ws.path)
    assert ws.status()["mode"] == mode
    replay = ws.submit(attempt, result, "alice")
    assert replay["decision"] == decision and replay["attempt"] == attempt
    assert replay["checks"] == first["checks"] and replay["status"] == worker_status
    assert replay["pim"]["replayed"] and replay["pim"]["ack"] == first["pim"]["ack"]

    with pytest.raises(MomoError) as conflict:
        ws.submit(attempt, result | {"summary": "conflicting submission"}, "alice")
    assert conflict.value.code == "stale-attempt"
    with pytest.raises(MomoError) as wrong_claimant:
        ws.submit(attempt, result, "bob")
    assert wrong_claimant.value.code == "not-claimant"
    assert ws.run_show("research", run_id) == state
    assert ws.process_frontier("research") == frontier
    assert ws.plan_node("research") == plan
    assert result_path.read_bytes() == saved_result
    assert artifact.read_text() == "source evidence\n"
    assert check_log.read_text() == "checked\n"

    if decision == "retry":
        newer = ws.next_work("alice")
        assert newer["attempt"] == "research/retrieve#2"
        assert newer["packet"]["run"] == run_id
        assert newer["packet"]["pim_attempt"] != native_attempt_id
        advanced = ws.run_show("research", run_id)
        with pytest.raises(MomoError) as stale:
            ws.submit(attempt, result, "alice")
        assert stale.value.code == "stale-attempt"
        assert ws.run_show("research", run_id) == advanced
        assert result_path.read_bytes() == saved_result
        assert check_log.read_text() == "checked\n"
    elif decision == "accept":
        assert ws.next_work("alice")["node"] == "research/assess"
    else:
        assert ws.next_work("alice")["result"] == "blocked-human"


def _race_child_creation(path, site, start, replies):
    PB.binding(site)

    class RacingWorkspace(PB.Workspace):
        def _start_run(self, step, props, claimant):
            # Both callers must observe the claimed step without a child before either
            # invokes it. Synchronize here, outside the native store's write lock.
            start.wait(timeout=15)
            return super()._start_run(step, props, claimant)

    ws = RacingWorkspace(path)
    first = ws.next_work("alice")
    resumed = ws.next_work("alice")
    replies.put((os.getpid(), first, resumed))


def test_independent_processes_racing_shared_child_creation(pim_binding, tmp_path):
    ws = PB.Workspace.create(PLAN_EDN, tmp_path / "ws", process_dirs={"research": RESEARCH}, shared=True)
    # Spawn creates fresh interpreters and native handles in independent OS processes.
    ctx = multiprocessing.get_context("spawn")
    start = ctx.Barrier(2)
    replies = ctx.Queue()
    site = Path(pim_binding.__file__).resolve().parents[1]
    workers = [
        ctx.Process(target=_race_child_creation, args=(ws.path, site, start, replies)) for _ in range(2)
    ]
    try:
        for worker in workers:
            worker.start()
        try:
            outcomes = [replies.get(timeout=30) for _ in workers]
        except Empty:
            pytest.fail(f"child creation race did not return both replies: {[w.exitcode for w in workers]}")
        for worker in workers:
            worker.join(timeout=5)
            assert worker.exitcode == 0
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(timeout=5)
        replies.close()

    assert {pid for pid, _, _ in outcomes} == {worker.pid for worker in workers}
    assert os.getpid() not in {pid for pid, _, _ in outcomes}
    identities = set()
    for _, first, resumed in outcomes:
        assert first["result"] == resumed["result"] == "work-ready"
        assert first["attempt"] == resumed["attempt"] == "research/retrieve#1"
        assert resumed["resumed"]
        for reply in (first, resumed):
            identities.add((reply["packet"]["run"], reply["packet"]["pim_attempt"]))
    [(run_id, attempt_id)] = identities

    reopened = PB.Workspace(ws.path)
    [provenance] = reopened.provenance()
    invocation = provenance["invocation"]
    assert provenance["run"]["id"] == invocation["run"] == run_id
    owner = reopened.plan_node("research")["id"]
    # Count persisted native binding records and run nodes, including any orphan.
    store = reopened._shared_handle(reopened.meta["processes"]["research"])
    records = store.invocations(owner, owner_namespace=reopened.meta["plan"]["namespace"])["invocations"]
    [record] = records
    [run_node] = [node for node in store.node_list()["nodes"] if node["kind"] == "process-run"]
    assert record["run"] == run_node["id"] == run_id
    binding = invocation["binding"]
    assert record["binding"] == run_node["props"]["invocation"] == binding
    assert binding["owner"] == owner
    assert binding["hook"] == PB.INVOCATION_HOOK and binding["generation"] == 1
    occurrence = retrieve(reopened.run_show("research", run_id))
    [attempt] = occurrence["attempts"]
    assert attempt["attempt"] == attempt_id and attempt["status"] == "running"
    assert reopened.status()["orphan_runs"] == reopened.status()["abandoned_runs"] == []
