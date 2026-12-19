"""Native shared-store workspace invocation and recovery contract (#36)."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import copytree
from threading import Barrier

import pytest
from momotron_lib import pim_backend as PB
from momotron_lib.errors import MomoError
from pim_helpers import PLAN_EDN, RESEARCH, Worker

pytestmark = [pytest.mark.req("REQ-MOMO-007"), pytest.mark.pim]


def shared_workspace(tmp_path, plan=PLAN_EDN):
    return PB.Workspace.create(plan, tmp_path / "ws", process_dirs={"research": RESEARCH}, shared=True)


def claim(ws, step, claimant="alice"):
    frontier, _ = ws.plan_snapshot()
    ws._plan_write("claim", step, frontier, by=claimant)
    return ws.plan_node(step)["props"]


def persisted(ws, step):
    """Inspect the actual native run nodes and caller records after reopening."""
    entry = ws.meta["processes"]["research"]
    store = ws._shared_handle(entry)
    owner = ws.meta["plan"]["nodes"][step]
    records = store.invocations(owner, owner_namespace=ws.meta["plan"]["namespace"])["invocations"]
    runs = [n for n in store.node_list()["nodes"] if n["kind"] == "process-run"]
    return records, runs


def assert_single_child(ws, step, run):
    records, runs = persisted(ws, step)
    assert len(records) == len(runs) == 1
    assert records[0]["run"] == runs[0]["id"] == run
    assert records[0]["binding"] == runs[0]["props"]["invocation"]
    assert records[0]["binding"]["owner"] == ws.meta["plan"]["nodes"][step]
    assert records[0]["binding"]["hook"] == PB.INVOCATION_HOOK
    assert records[0]["binding"]["generation"] == 1
    assert ws.status()["orphan_runs"] == ws.status()["abandoned_runs"] == []


def test_concurrent_starts_resolve_same_native_child(pim_binding, tmp_path):
    ws = shared_workspace(tmp_path)
    props = claim(ws, "research")
    barrier = Barrier(2)

    def start():
        worker = PB.Workspace(ws.path)
        barrier.wait(timeout=10)
        return worker._start_run("research", props, "alice")

    with ThreadPoolExecutor(max_workers=2) as workers:
        a, b = list(workers.map(lambda _: start(), range(2)))
    assert a is not None and a == b
    restarted = PB.Workspace(ws.path)
    assert_single_child(restarted, "research", a["run"])
    assert restarted.provenance()[0]["invocation"] == a


def test_lost_invoke_reply_resumes_and_executes_end_to_end(pim_binding, tmp_path, monkeypatch):
    ws = shared_workspace(tmp_path)
    props = claim(ws, "research")
    native_invoke = PB.binding().Pim.invoke

    def lost_reply(self, *args, **kwargs):
        native_invoke(self, *args, **kwargs)
        raise RuntimeError("lost invocation acknowledgement")

    with monkeypatch.context() as patch:
        patch.setattr(PB.binding().Pim, "invoke", lost_reply)
        with pytest.raises(RuntimeError, match="lost invocation acknowledgement"):
            ws._start_run("research", props, "alice")
    restarted = PB.Workspace(ws.path)
    records, _ = persisted(restarted, "research")
    run = records[0]["run"]
    replay = restarted._start_run("research", props, "alice")
    assert replay is not None and replay["run"] == run
    worker = Worker()
    assert restarted.run(worker, claimant="alice")["result"] == "completed"
    assert "decide" in worker.seen
    assert_single_child(restarted, "research", run)
    assert restarted.provenance()[0]["run"]["status"] == "completed"
    assert restarted.meta["schema"] == PB.SHARED_WORKSPACE_SCHEMA
    with pytest.raises(MomoError, match="freeze is supported only for v1"):
        restarted.freeze()


def test_same_definition_distinct_step_owners(pim_binding, tmp_path):
    plan = tmp_path / "plan.edn"
    plan.write_text(
        PLAN_EDN.read_text().replace(
            "    (issue decide",
            '    (issue research2 {:title "Second research" :process "research" '
            ':params {:question "Different question" :min_sources 3}})\n\n    (issue decide',
        )
    )
    ws = shared_workspace(tmp_path, plan)
    one = ws._start_run("research", claim(ws, "research"), "alice")
    two = ws._start_run("research2", claim(ws, "research2"), "alice")
    assert one is not None and two is not None
    assert one["run"] != two["run"]
    assert one["binding"]["owner"] != two["binding"]["owner"]
    assert ws._start_run("research", ws.plan_node("research")["props"], "alice") == one
    assert ws._start_run("research2", ws.plan_node("research2")["props"], "alice") == two
    for step, invocation in (("research", one), ("research2", two)):
        records, runs = persisted(ws, step)
        assert len(records) == 1 and len(runs) == 2
        assert records[0]["run"] == invocation["run"]
    assert ws.status()["orphan_runs"] == ws.status()["abandoned_runs"] == []


@pytest.mark.parametrize("same_definition", [False, True])
def test_shared_namespace_mounts_are_filtered(pim_binding, tmp_path, same_definition):
    plan = tmp_path / "plan.edn"
    plan.write_text(
        PLAN_EDN.read_text().replace(
            "    (issue decide",
            '    (issue research2 {:title "Second research" :process "other" '
            ':params {:question "Different question" :min_sources 3}})\n\n    (issue decide',
        )
    )
    other = tmp_path / "other"
    copytree(RESEARCH, other)
    definition = other / "process.edn"
    if not same_definition:
        definition.write_text(definition.read_text().replace(':title "Research"', ':title "Other research"'))
    ws = PB.Workspace.create(
        plan, tmp_path / "ws", process_dirs={"research": RESEARCH, "other": other}, shared=True
    )
    one = ws._start_run("research", claim(ws, "research"), "alice")
    two = ws._start_run("research2", claim(ws, "research2"), "alice")
    assert one is not None and two is not None
    assert one["namespace"] == two["namespace"]
    assert one["run"] != two["run"]
    assert (one["binding"]["definition"]["mount"] == two["binding"]["definition"]["mount"]) == same_definition
    # Each mount's view contains its own definition nodes and runs.
    for pid, invocation in (("research", one), ("other", two)):
        nodes = ws._process_doc(pid, "show")["nodes"]
        runs = {one["run"], two["run"]} if same_definition else {invocation["run"]}
        assert {n["id"] for n in nodes} == {*ws.meta["processes"][pid]["nodes"].values(), *runs}
    assert ws.status()["orphan_runs"] == ws.status()["abandoned_runs"] == []
    if not same_definition:
        ws._plan_write("set", "research", ws.plan_snapshot()[0], by="alice", set_str=["process=other"])
        with pytest.raises(MomoError, match="does not match workspace definition"):
            ws.plan_node("research")


def test_equivalent_pinned_and_unpinned_processes_share_native_mount(pim_binding, tmp_path):
    plan = tmp_path / "plan.edn"
    plan.write_text(
        PLAN_EDN.read_text().replace(
            "    (issue decide",
            '    (issue research2 {:title "Second research" :process "other" '
            ':params {:question "Different question" :min_sources 3}})\n\n    (issue decide',
        )
    )
    other = tmp_path / "other"
    copytree(RESEARCH, other)
    definition = other / "process.edn"
    # Obtain the resolved app hash from this native binding, not a particular PIM checkout.
    instance = tmp_path / "native.inst.edn"
    PB.doc("instantiate", RESEARCH / "process.edn", instance)
    app_hash = PB.doc("show", instance, "research")["node"]["props"]["app_hash"]
    definition.write_text(
        definition.read_text().replace("{:app process}", f'{{:app process :app_hash "{app_hash}"}}')
    )
    assert (
        PB.validate(definition)["semantic_sha256"] != PB.validate(RESEARCH / "process.edn")["semantic_sha256"]
    )

    ws = PB.Workspace.create(
        plan, tmp_path / "ws", process_dirs={"research": RESEARCH, "other": other}, shared=True
    )
    first, second = (ws.meta["processes"][pid] for pid in ("research", "other"))
    assert (first["mount"], first["mount_sha256"], first["nodes"]) == (
        second["mount"],
        second["mount_sha256"],
        second["nodes"],
    )
    mounts = ws._shared_handle(first).graph_mounts({"in": first["namespace"]})["mounts"]
    assert len(mounts) == 1 and mounts[0]["sha256"] == first["mount_sha256"]
    one = ws._start_run("research", claim(ws, "research"), "alice")
    two = ws._start_run("research2", claim(ws, "research2"), "alice")
    assert one is not None and two is not None and one["run"] != two["run"]
    assert one["binding"]["definition"] == two["binding"]["definition"]
    assert ws.status()["orphan_runs"] == []


def test_shared_status_scans_unselected_processes_across_aliases(pim_binding, tmp_path):
    plan = tmp_path / "plan.edn"
    plan.write_text(
        PLAN_EDN.read_text().replace(
            "    (issue decide",
            '    (issue audit-step {:title "Audit" :process "audit"})\n\n    (issue decide',
        )
    )
    process_dir = tmp_path / "multiple"
    copytree(RESEARCH, process_dir)
    definition = process_dir / "process.edn"
    text = definition.read_text().rstrip().removesuffix("))")
    for alias in ("audit", "unselected"):
        text += (
            f'\n    (process {alias} {{:title "{alias}"}}'
            "\n      (start start) (end end) (sequence-flow f start end))"
        )
    definition.write_text(text + "))\n")
    ws = PB.Workspace.create(
        plan, tmp_path / "ws", process_dirs={"research": process_dir, "audit": process_dir}, shared=True
    )
    entry = ws.meta["processes"]["research"]
    assert entry["mount"] == ws.meta["processes"]["audit"]["mount"]
    child = ws._start_run("research", claim(ws, "research"), "alice")
    assert child is not None
    handle = ws._shared_handle(entry)
    audit = handle.run("run", {"op": "start", "target": entry["nodes"]["audit"]})["run"]
    unselected = handle.run("run", {"op": "start", "target": entry["nodes"]["unselected"]})["run"]
    rows = PB.Workspace(ws.path).status()["orphan_runs"]
    assert len(rows) == 2
    assert {row["run"]: row["process"] for row in rows} == {
        audit: "audit",
        unselected: f"{entry['mount']}#unselected",
    }


def test_shared_execution_and_checks_use_binding_pinned_params(pim_binding, tmp_path):
    ws = shared_workspace(tmp_path)
    worker = Worker()
    for _ in range(10):
        held = ws.next_work("alice")
        if held["node"] == "research/package":
            break
        assert ws.submit(held["attempt"], worker(held["packet"]), "alice")["decision"] == "accept"
    else:
        pytest.fail("never reached package")
    invocation = ws.provenance()[0]["invocation"]
    pinned = invocation["binding"]["params"]
    assert pinned["min_sources"] == 3
    ws._plan_write(
        "set",
        "research",
        ws.plan_snapshot()[0],
        by="alice",
        set=['params={"question":"Changed question","min_sources":1}'],
    )
    with pytest.raises(MomoError, match="invocation_drift"):
        ws._start_run("research", ws.plan_node("research")["props"], "alice")
    reopened = PB.Workspace(ws.path)
    resumed = reopened.next_work("alice")
    assert resumed["resumed"] and resumed["attempt"] == held["attempt"]
    assert resumed["packet"]["pim_attempt"] == held["packet"]["pim_attempt"]
    assert resumed["packet"]["node"]["params"] == pinned
    report = Path(resumed["packet"]["artifact_dir"]) / "report.md"
    report.write_text("Answer [1].\n\n## Sources\n- [1] a\n")
    result = {"status": "succeeded", "outputs": {"report": "report.md"}, "artifacts": ["report.md"]}
    settled = reopened.submit(resumed["attempt"], result, "alice")
    assert settled["decision"] == "retry"
    assert not settled["checks"][0]["passed"]
    assert "need 3" in settled["checks"][0]["output"]
    replay = PB.Workspace(ws.path).submit(resumed["attempt"], result, "alice")
    assert replay["pim"]["replayed"] and replay["checks"] == settled["checks"]
    assert reopened.provenance()[0]["invocation"] == invocation
    assert reopened.status()["orphan_runs"] == []


def test_shared_status_detects_native_orphan_and_ignores_legacy_invocation(pim_binding, tmp_path):
    ws = shared_workspace(tmp_path)
    entry = ws.meta["processes"]["research"]
    orphan = ws._shared_handle(entry).run("run", {"op": "start", "target": entry["nodes"][entry["alias"]]})[
        "run"
    ]
    ws._plan_write(
        "set",
        "research",
        ws.plan_snapshot()[0],
        by="alice",
        set=[
            f'invocation={{"process":"research","run":"{orphan}"}}',
        ],
    )
    assert ws.provenance()[0]["invocation"] is None
    assert ws.status()["orphan_runs"][0]["run"] == orphan
    started = ws._start_run("research", claim(ws, "research"), "alice")
    assert started is not None and started["run"] != orphan
    assert [row["run"] for row in ws.status()["orphan_runs"]] == [orphan]


def test_shared_cli_opt_in(pim_binding, run_cli, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    dest = tmp_path / "ws"
    options = ("--project", project, "--set", "backend=pim")
    code, out = run_cli(
        "pim",
        "init",
        PLAN_EDN,
        "--out",
        dest,
        "--shared-store",
        "--process-dir",
        f"research={RESEARCH}",
        *options,
    )
    assert code == 0 and out["schema"] == PB.SHARED_WORKSPACE_SCHEMA
    assert not list(dest.rglob("*.inst.edn*"))
    code, out = run_cli("pim", "next", dest, *options)
    assert code == 10 and out["result"] == "work-ready"
    code, out = run_cli("pim", "provenance", dest, *options)
    assert code == 0 and out["provenance"][0]["invocation"]["binding"]["hook"] == PB.INVOCATION_HOOK
    code, out = run_cli("pim", "freeze", dest, *options)
    assert code == 2 and out["error"]["code"] == "pim-gap"


def test_stale_claimant_cannot_start_after_takeover(pim_binding, tmp_path):
    ws = shared_workspace(tmp_path)
    stale = claim(ws, "research")
    other = PB.Workspace(ws.path)
    assert other.takeover("research", "alice", "bob")["result"] == "ok"
    with pytest.raises(MomoError) as error:
        ws._start_run("research", stale, "alice")
    assert error.value.code == "not-claimant"
    assert persisted(other, "research") == ([], [])
    inv = other._start_run("research", other.plan_node("research")["props"], "bob")
    assert inv is not None
    assert_single_child(other, "research", inv["run"])


def test_shared_workspace_rejects_independent_replacement_store(pim_binding, tmp_path):
    ws = shared_workspace(tmp_path)
    replacement = PB.Workspace.create(
        PLAN_EDN, tmp_path / "replacement", process_dirs={"research": RESEARCH}, shared=True
    )
    assert ws.meta["plan"]["nodes"] == replacement.meta["plan"]["nodes"]
    assert ws.meta["processes"]["research"]["nodes"] == replacement.meta["processes"]["research"]["nodes"]
    identity = ws.meta["store_identity"]
    assert identity["store_id"] != replacement.meta["store_identity"]["store_id"]
    assert identity["journal_id"] != replacement.meta["store_identity"]["journal_id"]

    old_head = ws.plan_snapshot()[0]
    claim(ws, "research")
    reopened = PB.Workspace(ws.path)
    assert reopened.meta["store_identity"] == identity
    assert reopened.plan_snapshot()[0] != old_head

    store_file = ws.path / ws.meta["store"]
    replacement_head = replacement.plan_snapshot()[0]
    (replacement.path / replacement.meta["store"]).replace(store_file)
    for open_or_run in (lambda: PB.Workspace(ws.path), lambda: reopened.next_work("alice")):
        with pytest.raises(MomoError) as error:
            open_or_run()
        assert error.value.code == "pim-store-mismatch"
        assert error.value.detail["expected"] == identity
        assert error.value.detail["actual"] == replacement.meta["store_identity"]

    native = pim_binding.Pim(f"edn:{store_file}", replacement.meta["plan"]["namespace"])
    assert native.store_identity()["head"] == replacement_head
