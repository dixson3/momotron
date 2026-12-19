"""Multi-worker coordination, init atomicity, packet fidelity and binding resolution for the PIM
backend (edn-native-pim P7, correction 1). Interleavings follow the reviewer's repros
(race.py, init_retry.py)."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path
from threading import Event, Thread

import pytest
from conftest import SKILL
from momotron_lib import pim_backend as PB
from momotron_lib.errors import MomoError
from pim_helpers import PLAN_EDN, RESEARCH, Worker, assert_busy, strip_at

pytestmark = [pytest.mark.req("REQ-MOMO-007"), pytest.mark.pim]

ONLY = (
    '(pim {:format :pim/document :version 1 :role :definition :id "p"}\n'
    "  (namespace p {:app issue}\n"
    '    (issue only {:title "only" :status :open :executor {:kind :agent :role "worker"}})))\n'
)


def ws_pair(tmp_path, plan=PLAN_EDN, **kw):
    a = PB.Workspace.create(plan, tmp_path / "ws", **kw)
    return a, PB.Workspace(tmp_path / "ws")


def only_plan(tmp_path, text=ONLY) -> Path:
    p = tmp_path / "p.edn"
    p.write_text(text)
    return p


def claim_step(ws: PB.Workspace, alias: str, who: str) -> None:
    f, _ = ws.plan_file()
    ws._plan_write("claim", alias, PB.doc("ready", f)["frontier"], by=who)


# ------------------------------------------------------------- finding 1: process run start


def test_only_the_step_claimant_starts_its_run(pim_binding, tmp_path):
    """race.py, race 1: alice claims the process step; bob's next must not start or work it."""
    alice, bob = ws_pair(tmp_path, process_dirs={"research": RESEARCH})
    claim_step(alice, "research", "alice")
    assert_busy(bob.next_work("bob"), ["research"], "bob")
    assert "invocation" not in alice.plan_node("research")["props"]
    with pytest.raises(MomoError) as ei:
        bob._start_run("research", bob.plan_node("research")["props"], "bob")
    assert ei.value.code == "not-claimant"
    out = alice.next_work("alice")
    assert out["node"] == "research/retrieve"
    inv = alice.plan_node("research")["props"]["invocation"]
    assert inv["started_by"] == "alice" and out["packet"]["run"] == inv["run"]
    st = alice.status()
    assert st["abandoned_runs"] == [] and st["orphan_runs"] == []


def test_losing_invocation_race_adopts_recorded_run_and_records_abandoned(pim_binding, tmp_path):
    """Two handles of the same claimant both read the step without an invocation and both start a
    run: the first recorded invocation wins, the other run is listed as abandoned."""
    one, two = ws_pair(tmp_path, process_dirs={"research": RESEARCH})
    claim_step(one, "research", "alice")
    stale = two.plan_node("research")["props"]  # read before either run starts
    first = one._start_run("research", one.plan_node("research")["props"], "alice")
    adopted = two._start_run("research", stale, "alice")
    assert first is not None and adopted == first
    props = one.plan_node("research")["props"]
    assert props["invocation"]["run"] == first["run"]
    (lost,) = props["abandoned_runs"]
    assert lost["run"] != first["run"] and lost["abandoned_by"] == "alice"
    assert lost["reason"] == "another invocation was recorded first"
    st = one.status()
    assert [a["run"] for a in st["abandoned_runs"]] == [lost["run"]] and st["orphan_runs"] == []
    assert one.provenance()[0]["abandoned_runs"][0]["run"] == lost["run"]
    assert one.run(Worker(), claimant="alice")["result"] == "completed"


def test_orphan_runs_are_listed(pim_binding, tmp_path):
    ws = PB.Workspace.create(PLAN_EDN, tmp_path / "ws", process_dirs={"research": RESEARCH})
    f, _ = ws.process_file("research")
    run = PB.doc("run-start", f, "research")["result"]["run"]  # a run no step links to
    assert ws.status()["orphan_runs"] == [{"process": "research", "run": run, "status": "running"}]


def test_run_start_is_frontier_checked(pim_binding, tmp_path):
    ws = PB.Workspace.create(PLAN_EDN, tmp_path / "ws", process_dirs={"research": RESEARCH})
    f, _ = ws.process_file("research")
    old = ws.process_frontier("research")
    PB.doc("run-start", f, "research")
    with pytest.raises(MomoError) as ei:
        PB.doc("run-start", f, "research", expected_frontier=old)
    assert ei.value.code == "pim-conflict"


# ------------------------------------------------------------ finding 2: plan-task ownership


def test_plan_task_claim_and_attempt_are_one_write(pim_binding, tmp_path):
    """race.py, race 2: once alice holds the task, bob can neither take it over nor submit it."""
    alice, bob = ws_pair(tmp_path, plan=only_plan(tmp_path))
    held = alice.next_work("alice")
    props = alice.plan_node("only")["props"]
    assert (props["status"], props["assignee"]) == ("in_progress", "alice")
    assert strip_at(props["momotron_attempts"]) == [{"n": 1, "claimant": "alice", "state": "running"}]
    assert_busy(bob.next_work("bob"), ["only"], "bob")
    with pytest.raises(MomoError) as ei:
        bob.submit(held["attempt"], {"status": "succeeded"}, "bob")
    assert ei.value.code == "not-claimant"
    assert alice.plan_node("only")["props"]["momotron_attempts"] == props["momotron_attempts"]
    Path(held["packet"]["artifact_dir"], "x").write_text("x")
    assert alice.submit(held["attempt"], {"status": "succeeded"}, "alice")["decision"] == "accept"
    assert bob.next_work("bob")["result"] == "completed"


def test_stale_plan_write_conflicts_instead_of_overwriting(pim_binding, tmp_path):
    alice, bob = ws_pair(tmp_path, plan=only_plan(tmp_path))
    old, _ = alice.plan_snapshot()
    alice.next_work("alice")
    with pytest.raises(MomoError) as ei:  # bob's write based on the pre-claim read
        bob._plan_write("set", "only", old, by="bob", set=['momotron_attempts=[{:n 1 :claimant "bob"}]'])
    assert ei.value.code == "pim-conflict"
    assert alice.plan_node("only")["props"]["momotron_attempts"][0]["claimant"] == "alice"


def test_failed_attempt_and_retry_status_are_one_write(pim_binding, tmp_path):
    alice, bob = ws_pair(tmp_path, plan=only_plan(tmp_path))
    held = alice.next_work("alice")
    out = alice.submit(held["attempt"], {"status": "failed", "summary": "no"}, "alice")
    assert out["decision"] == "retry"
    props = alice.plan_node("only")["props"]
    assert props["status"] == "open" and props["momotron_attempts"][0]["state"] == "failed"
    second = bob.next_work("bob")  # a retry is ordinary ready work for whoever claims next
    assert second["attempt"] == "only#2"
    assert [a["claimant"] for a in bob.plan_node("only")["props"]["momotron_attempts"]] == ["alice", "bob"]


def test_crash_window_is_owned_by_the_assignee(pim_binding, tmp_path):
    """A claimed step whose last attempt is decided but whose follow-up write was lost (crash):
    only its assignee finishes it; another worker sees in-progress and cannot reopen it."""
    alice, bob = ws_pair(tmp_path, plan=only_plan(tmp_path))
    alice.next_work("alice")
    alice._set_attempts("only", [{"n": 1, "claimant": "alice", "state": "failed", "reason": "x"}], "alice")
    assert alice.plan_node("only")["props"]["status"] == "in_progress"
    assert_busy(bob.next_work("bob"), ["only"], "bob")
    assert bob.plan_node("only")["props"]["status"] == "in_progress"
    out = alice.next_work("alice")  # alice finishes the retry, then claims attempt 2
    assert out["attempt"] == "only#2"


def test_two_workspaces_interleaved_run_to_completion(pim_binding, tmp_path):
    """Two workers alternate next/submit on one workspace: every attempt is submitted by its
    claimant, no attempt is lost or duplicated, and the plan completes."""
    alice, bob = ws_pair(tmp_path, process_dirs={"research": RESEARCH})
    w = Worker()
    handles = [(alice, "alice"), (bob, "bob")]
    done = 0
    for i in range(60):
        ws, who = handles[i % 2]
        out = ws.next_work(who)
        if out["result"] == "completed":
            done += 1
            if done == 2:
                break
            continue
        if out["result"] == "in-progress":
            continue
        assert out["result"] == "work-ready", out
        ws.submit(out["attempt"], w(out["packet"]), who)
    assert done == 2
    assert w.seen == [
        "research/retrieve",
        "research/assess",
        "research/synthesize",
        "research/critique",
        "research/package",
        "decide",
    ]
    st = alice.status()
    assert st["abandoned_runs"] == [] and st["orphan_runs"] == []


# --------------------------------------------------------------------------- init atomicity


def test_failed_init_leaves_nothing_and_can_be_retried(pim_binding, tmp_path):
    """init_retry.py: a failing init must not leave a half-built workspace behind."""
    bad = tmp_path / "bad.edn"
    bad.write_text(PLAN_EDN.read_text().replace(":min_sources 3", ':min_sources "three"'))
    with pytest.raises(MomoError):
        PB.Workspace.create(bad, tmp_path / "ws", process_dirs={"research": RESEARCH})
    assert not (tmp_path / "ws").exists()
    assert [p.name for p in tmp_path.iterdir()] == ["bad.edn"]  # no temporary directory left
    ws = PB.Workspace.create(PLAN_EDN, tmp_path / "ws", process_dirs={"research": RESEARCH})
    assert ws.ready_steps() == ["research"]
    shown = PB.doc("show", ws.path / "plan.inst.edn")
    assert ".init-" not in json.dumps(shown["definition"])  # lineage never names the temp dir
    with pytest.raises(MomoError) as ei:
        PB.Workspace.create(PLAN_EDN, tmp_path / "ws", process_dirs={"research": RESEARCH})
    assert ei.value.code == "pim-workspace-exists"


# ---------------------------------------------------------------------------- packet fidelity


def test_packet_carries_runner_fields_and_description_asset(pim_binding, tmp_path):
    d = tmp_path / "p"
    (d / "plan-assets").mkdir(parents=True)
    (d / "plan-assets" / "task.md").write_text("Long description from the asset.\n")
    plan = d / "plan.edn"
    plan.write_text(
        '(pim {:format :pim/document :version 1 :role :definition :id "p"}\n'
        "  (namespace p {:app issue}\n"
        '    (issue only {:title "only" :status :open :description "short"\n'
        '                 :description_asset "plan-assets/task.md" :outcomes ["a" "b"]\n'
        '                 :executor {:kind :agent :role "worker" :session "s1" :independent true\n'
        '                            :allowed_operations ["read-bundle" "write-artifacts"]}})))\n'
    )
    ws = PB.Workspace.create(plan, tmp_path / "ws")
    p = ws.next_work("me")["packet"]
    assert p["node"]["description"] == "Long description from the asset.\n"
    assert p["node"]["outcomes"] == ["a", "b"]
    assert p["allowed_operations"] == ["read-bundle", "write-artifacts"]
    assert (p["session"], p["independent"]) == ("s1", True)
    assert {a["path"] for a in p["write_scope"]["allowed"]} == {p["result_path"], p["artifact_dir"] + "/"}
    assert f"{ws.path}/plan.inst.edn" in p["write_scope"]["protected"]
    assert p["permissions"].startswith("You may write only these destinations:")
    default = PB.Workspace.create(PLAN_EDN, tmp_path / "ws2", process_dirs={"research": RESEARCH})
    assert default.next_work("me")["packet"]["allowed_operations"] == [
        "read-bundle",
        "write-artifacts",
        "edit-working-dir",
    ]


@pytest.mark.parametrize("adapter", ["acpx", "command"])
def test_unsupported_adapter_is_a_gap_at_init(pim_binding, tmp_path, adapter):
    text = ONLY.replace(':role "worker"}', f':role "worker" :adapter "{adapter}"}}')
    with pytest.raises(MomoError) as ei:
        PB.Workspace.create(only_plan(tmp_path, text), tmp_path / "ws")
    assert ei.value.code == "pim-gap"
    assert ei.value.detail["gaps"][0]["path"] == "steps.only.executor.adapter"
    assert not (tmp_path / "ws").exists()


def test_unsupported_adapter_in_a_process_is_a_gap(pim_binding, tmp_path):
    import shutil

    pdir = tmp_path / "research"
    shutil.copytree(RESEARCH, pdir)
    pe = pdir / "process.edn"
    pe.write_text(pe.read_text().replace('"agents/critic.md"}', '"agents/critic.md" :adapter "acpx"}'))
    with pytest.raises(MomoError) as ei:
        PB.Workspace.create(PLAN_EDN, tmp_path / "ws", process_dirs={"research": pdir})
    assert [g["path"] for g in ei.value.detail["gaps"]] == [
        "processes.research.research/critique.executor.adapter"
    ]


# ------------------------------------------------------------------------- binding resolution


def _probe(code: str, env: dict) -> dict:
    full = {k: v for k, v in os.environ.items() if not k.startswith("MOMOTRON_PIM") and k != "PYTHONPATH"}
    full.update(env)
    p = subprocess.run(
        [sys.executable, "-c", code],
        env=full,
        capture_output=True,
        text=True,
        timeout=120,
        cwd=str(SKILL / "scripts"),
    )
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout.strip().splitlines()[-1])


PROBE = (
    "import json, sys; before = list(sys.path)\n"
    "from momotron_lib import pim_backend as PB\n"
    "cfg = json.loads(sys.argv[1]) if len(sys.argv) > 1 else None\n"
)


def test_explicit_site_is_loaded_from_its_path_without_sys_path(pim_binding):
    site = Path(pim_binding.__file__).resolve().parents[1]
    out = _probe(
        PROBE + "PB.binding()\n"
        "print(json.dumps({'file': PB.binding_info()['file'], 'same': sys.path == before}))",
        {"MOMOTRON_PIM_SITE": str(site)},
    )
    assert out["same"] is True and Path(out["file"]).resolve().is_relative_to(site)


def test_importable_pim_without_document_api_falls_back_to_the_checkout(pim_binding, tmp_path):
    site = Path(pim_binding.__file__).resolve().parents[1]
    # A checkout layout (<checkout>/target/pim-py/site) built in tmp, whatever layout the real
    # binding uses (an installed release lives at releases/<rev>/pim-py/site, not in a checkout).
    checkout = tmp_path / "checkout"
    (checkout / "target" / "pim-py").mkdir(parents=True)
    (checkout / "target" / "pim-py" / "site").symlink_to(site, target_is_directory=True)
    fake = tmp_path / "fake"
    (fake / "pim").mkdir(parents=True)
    (fake / "pim" / "__init__.py").write_text("OLD = True\n")
    code = (
        PROBE + f"PB.binding(cfg_values={{'pim': {{'checkout': {str(checkout)!r}}}}})\n"
        "print(json.dumps({'file': PB.binding_info()['file']}))"
    )
    out = _probe(code, {"PYTHONPATH": str(fake)})
    assert Path(out["file"]).resolve().is_relative_to(site)


def test_cli_binding_reports_the_loaded_file(pim_binding, run_cli, monkeypatch):
    site = Path(pim_binding.__file__).resolve().parents[1]
    code, out = run_cli("pim", "binding", site.parents[2])
    assert code == 0 and out["built"] is False and out["site"] == str(site)
    assert Path(out["file"]).resolve().is_relative_to(site)


def test_error_detail_keeps_the_full_message(pim_binding, tmp_path):
    from test_pim_backend import BAD_PROCESS

    bad = tmp_path / "bad.edn"
    bad.write_text(BAD_PROCESS.replace("(end e)", '(end e) (task b {:executor {:kind :agent :role "w"}})'))
    with pytest.raises(MomoError) as ei:
        PB.validate(bad)
    full = ei.value.detail["pim"]["message"]
    assert len(full.splitlines()) >= 2 and ei.value.message.endswith(full.splitlines()[0])


# ------------------------------------------------------------------- correction 2: takeover


def test_reassigned_step_reports_needs_takeover(pim_binding, tmp_path):
    """reassign.py: a human reassigns a crashed worker's step; the new assignee must not resume
    the old worker's open attempt."""
    ws = PB.Workspace.create(only_plan(tmp_path), tmp_path / "ws")
    ws.next_work("alice")
    fr, _ = ws.plan_snapshot()
    ws._plan_write("set", "only", fr, by="human", set_str=["assignee=bob"])
    out = ws.next_work("bob")
    assert out["result"] == "needs-takeover"
    assert out["steps"] == [{"step": "only", "from": "alice", "attempt": "only#1"}]
    ws2 = PB.Workspace.create(PLAN_EDN, tmp_path / "ws2", process_dirs={"research": RESEARCH})
    ws2.next_work("alice")
    fr, _ = ws2.plan_snapshot()
    ws2._plan_write("set", "research", fr, by="human", set_str=["assignee=bob"])
    out = ws2.next_work("bob")
    assert out["result"] == "needs-takeover"
    assert out["steps"] == [{"step": "research", "from": "alice", "attempt": "research/retrieve#1"}]


def test_plan_task_takeover_then_submit(pim_binding, tmp_path):
    alice, bob = ws_pair(tmp_path, plan=only_plan(tmp_path))
    held = alice.next_work("alice")  # alice then crashes
    out = bob.takeover("only", "alice", "bob")
    assert out == {
        "result": "ok",
        "step": "only",
        "from": "alice",
        "claimant": "bob",
        "abandoned_attempt": "only#1",
        "attempt": "only#2",
    }
    props = bob.plan_node("only")["props"]
    assert props["assignee"] == "bob"
    first, second = props["momotron_attempts"]
    assert (first["state"], first["abandoned_by"], first["reason"]) == ("abandoned", "bob", "takeover by bob")
    assert (second["claimant"], second["state"]) == ("bob", "running")
    with pytest.raises(MomoError) as ei:  # alice's old attempt is no longer open
        alice.submit(held["attempt"], {"status": "succeeded"}, "alice")
    assert ei.value.code == "stale-attempt"
    resumed = bob.next_work("bob")
    assert (resumed["attempt"], resumed["resumed"]) == ("only#2", True)
    assert bob.submit("only#2", {"status": "succeeded"}, "bob")["decision"] == "accept"
    assert bob.next_work("bob")["result"] == "completed"


def test_process_step_takeover_then_continue(pim_binding, tmp_path):
    alice, bob = ws_pair(tmp_path, process_dirs={"research": RESEARCH})
    held = alice.next_work("alice")
    assert held["attempt"] == "research/retrieve#1"
    out = bob.takeover("research", "alice", "bob")
    assert out["abandoned_attempt"] == "research/retrieve#1"
    assert (out["occurrence_status"], out["cycles"], out["max_cycles"]) == ("pending", 1, 2)
    assert "blocked" not in out
    assert bob.plan_node("research")["props"]["assignee"] == "bob"
    show = bob.run_show("research", held["packet"]["run"])
    retrieve = next(o for o in show["occurrences"] if o["element"] == "research/retrieve")
    assert retrieve["attempts"][0]["reason"] == "abandoned: takeover by bob"
    assert bob.run(Worker(), claimant="bob")["result"] == "completed"
    show = bob.run_show("research", held["packet"]["run"])
    retrieve = next(o for o in show["occurrences"] if o["element"] == "research/retrieve")
    assert [(a["n"], a["status"], a["actor"]) for a in retrieve["attempts"]] == [
        (1, "failed", "alice"),
        (2, "succeeded", "bob"),
    ]


def test_takeover_that_exhausts_the_pim_budget_says_blocked(pim_binding, tmp_path):
    ws = PB.Workspace.create(PLAN_EDN, tmp_path / "ws", process_dirs={"research": RESEARCH})
    w = Worker()
    out = ws.next_work("alice")
    while out["node"] != "research/assess":  # assess: rework max_cycles 1 (default)
        ws.submit(out["attempt"], w(out["packet"]), "alice")
        out = ws.next_work("alice")
    first = ws.takeover("research", "alice", "bob")
    assert first["occurrence_status"] == "pending"
    assert ws.next_work("bob")["attempt"] == "research/assess#2"
    second = ws.takeover("research", "bob", "carol")
    assert second["occurrence_status"] == "blocked" and second["blocked"] is True
    assert "blocked" in second["warning"]
    assert ws.next_work("carol")["result"] == "blocked-human"


def test_takeover_refused_when_old_is_not_the_holder(pim_binding, tmp_path):
    ws = PB.Workspace.create(only_plan(tmp_path), tmp_path / "ws")
    with pytest.raises(MomoError) as ei:  # nothing claimed yet
        ws.takeover("only", "alice", "bob")
    assert ei.value.code == "not-holder"
    ws.next_work("alice")
    with pytest.raises(MomoError) as ei:
        ws.takeover("only", "mallory", "bob")
    assert ei.value.code == "not-holder"
    ws2 = PB.Workspace.create(PLAN_EDN, tmp_path / "ws2", process_dirs={"research": RESEARCH})
    ws2.next_work("alice")
    with pytest.raises(MomoError) as ei:
        ws2.takeover("research", "mallory", "bob")
    assert ei.value.code == "not-holder"
    assert ws2.plan_node("research")["props"]["assignee"] == "alice"


def test_takeover_with_stale_frontier_is_refused(pim_binding, tmp_path):
    for plan, step, kw in [
        (only_plan(tmp_path), "only", {}),
        (PLAN_EDN, "research", {"process_dirs": {"research": RESEARCH}}),
    ]:
        ws = PB.Workspace.create(plan, tmp_path / f"ws-{step}", **kw)
        stale, _ = ws.plan_snapshot()
        ws.next_work("alice")
        with pytest.raises(MomoError) as ei:
            ws.takeover(step, "alice", "bob", expected_frontier=stale)
        assert ei.value.code == "pim-conflict"
        assert ws.plan_node(step)["props"]["assignee"] == "alice"  # nothing written
        current, _ = ws.plan_snapshot()
        assert ws.takeover(step, "alice", "bob", expected_frontier=current)["claimant"] == "bob"


def test_cli_takeover(pim_binding, run_cli, tmp_path):
    on = ("--project", tmp_path, "--set", "backend=pim")
    ws = PB.Workspace.create(only_plan(tmp_path), tmp_path / "ws")
    ws.next_work("alice")
    code, out = run_cli(
        "pim", "takeover", ws.path, "--step", "only", "--from", "alice", "--claimant", "bob", *on
    )
    assert code == 0 and out["attempt"] == "only#2"
    code, out = run_cli(
        "pim", "takeover", ws.path, "--step", "only", "--from", "alice", "--claimant", "carol", *on
    )
    assert code == 2 and out["error"]["code"] == "not-holder"


# ---------------------------------------------------------- correction 2: claimant identity


def test_default_claimants_are_unique_and_never_share_work(pim_binding, tmp_path):
    """race2.py R3/R4: two workers on default claimants get different work, never the same."""
    ws3, other3 = ws_pair(tmp_path, plan=only_plan(tmp_path))
    assert ws3.claimant != other3.claimant
    s1 = ws3.next_work()
    s2 = other3.next_work()
    assert s1["result"] == "work-ready" and s1["claimant"] == ws3.claimant
    assert_busy(s2, ["only"], other3.claimant)
    with pytest.raises(MomoError) as ei:
        other3.submit(s1["attempt"], {"status": "succeeded"})
    assert ei.value.code == "not-claimant"
    ws4 = PB.Workspace.create(PLAN_EDN, tmp_path / "ws4", process_dirs={"research": RESEARCH})
    other4 = PB.Workspace(tmp_path / "ws4")
    m1, m2 = ws4.next_work(), other4.next_work()
    assert m1["attempt"] == "research/retrieve#1" and m2["result"] == "in-progress"
    # Separate processes draw separate claimants too.
    code = "import sys; sys.path.insert(0, sys.argv[1]); from momotron_lib import pim_backend as PB; print(PB.default_claimant())"
    outs = {
        subprocess.run(
            [sys.executable, "-c", code, str(SKILL / "scripts")], capture_output=True, text=True, check=True
        ).stdout.strip()
        for _ in range(2)
    }
    assert len(outs) == 2


def test_claim_before_attempt_crash_window_is_recovered_by_the_assignee(pim_binding, tmp_path):
    """The plan task is claimed with PIM's `claim`; if the worker dies before writing its attempt,
    the assignee recreates the attempt on resume and nobody else can take the step."""
    alice, bob = ws_pair(tmp_path, plan=only_plan(tmp_path))
    claim_step(alice, "only", "alice")  # the claim landed; the attempt write did not
    props = alice.plan_node("only")["props"]
    assert (props["status"], props["assignee"], props.get("momotron_attempts")) == (
        "in_progress",
        "alice",
        None,
    )
    assert bob.next_work("bob")["result"] == "in-progress"
    out = alice.next_work("alice")
    assert out["attempt"] == "only#1" and out["resumed"] is True
    assert strip_at(alice.plan_node("only")["props"]["momotron_attempts"]) == [
        {"n": 1, "claimant": "alice", "state": "running"}
    ]


# ------------------------------------------------------------------- correction 3


def _cli_ws(tmp_path):
    ws = PB.Workspace.create(PLAN_EDN, tmp_path / "ws", process_dirs={"research": RESEARCH})
    return ws, ("--project", tmp_path, "--set", "backend=pim")


def test_cli_sessions_need_distinct_claimants_and_cannot_impersonate(
    pim_binding, run_cli, tmp_path, monkeypatch
):
    """cli.sh: session A takes work; session B (another MOMOTRON_CLAIMANT) sees the holder, cannot
    submit A's attempt, and needs --as-holder (reported) to do so on purpose."""
    ws, on = _cli_ws(tmp_path)
    monkeypatch.setenv("MOMOTRON_CLAIMANT", "session-a")
    code, a = run_cli("pim", "next", ws.path, *on)
    assert code == 10 and (a["claimant"], a["claimant_source"]) == ("session-a", "env")
    Path(a["packet"]["result_path"]).write_text(json.dumps({"status": "succeeded", "summary": "x"}))
    monkeypatch.setenv("MOMOTRON_CLAIMANT", "session-b")
    code, b = run_cli("pim", "next", ws.path, *on)
    assert code == 12
    assert_busy(b, ["research"], "session-b")
    (h,) = b["holders"]
    assert (h["assignee"], h["attempt"], h["attempt_holder"]) == (
        "session-a",
        "research/retrieve#1",
        "session-a",
    )
    assert h["held_seconds"] >= 0
    code, sub = run_cli("pim", "submit", ws.path, "--attempt", a["attempt"], *on)
    assert code == 2 and sub["error"]["code"] == "not-claimant"
    assert (sub["error"]["detail"]["claimant"], sub["error"]["detail"]["claimant_source"]) == (
        "session-b",
        "env",
    )
    code, sub = run_cli("pim", "submit", ws.path, "--attempt", a["attempt"], "--as-holder", *on)
    assert code == 0 and sub["as_holder"] is True and sub["claimant"] == "session-a"
    assert sub["warning"].startswith("AS-HOLDER")
    code, c = run_cli("pim", "next", ws.path, "--claimant", "session-a", *on)  # flag beats env
    assert (c["claimant"], c["claimant_source"], c["node"]) == ("session-a", "flag", "research/assess")


def test_cli_run_uses_a_process_claimant(pim_binding, run_cli, tmp_path, monkeypatch):
    monkeypatch.delenv("MOMOTRON_CLAIMANT", raising=False)
    plan = tmp_path / "s.edn"
    plan.write_text(ONLY.replace('{:kind :agent :role "worker"}', '{:kind :script :argv ["true"]}'))
    ws = PB.Workspace.create(plan, tmp_path / "ws")
    code, out = run_cli("pim", "run", ws.path, "--project", tmp_path, "--set", "backend=pim")
    assert out["claimant_source"] == "process" and not (ws.path / ".momotron-claimant").exists()


def test_claimed_gateway_is_completed_on_resume_not_handed_out(pim_binding, tmp_path, monkeypatch):
    """gw.py: a crash after claiming the gateway but before run-complete; resume lets PIM route it."""
    ws = PB.Workspace.create(PLAN_EDN, tmp_path / "ws", process_dirs={"research": RESEARCH})
    w = Worker(route="accept")
    for _ in range(4):  # retrieve, assess, synthesize, critique
        o = ws.next_work("alice")
        ws.submit(o["attempt"], w(o["packet"]), "alice")
    real = PB.doc

    def crash(op, *a, **k):
        if op == "run-complete" and "outputs" not in k:
            raise SystemExit("crash before gateway run-complete")
        return real(op, *a, **k)

    monkeypatch.setattr(PB, "doc", crash)
    with pytest.raises(SystemExit):
        ws.next_work("alice")
    monkeypatch.setattr(PB, "doc", real)
    run = ws.provenance()[0]["run"]["id"]
    gw = next(o for o in ws.run_show("research", run)["occurrences"] if o["element"] == "research/sufficient")
    assert gw["status"] == "running"
    out = PB.Workspace(tmp_path / "ws").next_work("alice")
    assert out["node"] == "research/package" and out["resumed"] is False
    gw = next(o for o in ws.run_show("research", run)["occurrences"] if o["element"] == "research/sufficient")
    assert (gw["status"], gw["selection"]) == ("succeeded", "accept")


def test_losing_process_takeover_spends_no_budget(pim_binding, tmp_path, monkeypatch):
    """Carol competes while Bob's reassignment has committed but its run-fail has not."""
    ws = PB.Workspace.create(PLAN_EDN, tmp_path / "ws", process_dirs={"research": RESEARCH})
    ws.next_work("alice")
    bob, carol = PB.Workspace(ws.path), PB.Workspace(ws.path)
    reassigned, contested, release = Event(), Event(), Event()
    real_commit = bob._commit_takeover
    real_step_lock = carol._step_settlement_lock
    replies = {}

    def hold_reassignment(*args):
        result = real_commit(*args)
        reassigned.set()
        assert release.wait(timeout=10)
        return result

    def contest_lock(step):
        # Carol is a separate caller and must contend on the actual held inode before
        # Bob can proceed. This proves the intended interleaving without sleeps.
        node_id = carol.plan_node(step)["id"]
        with (ws.path / ".settlements" / f"step-{node_id}.lock").open("rb") as lock:
            with pytest.raises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        contested.set()
        return real_step_lock(step)

    def take_over(workspace, claimant):
        try:
            replies[claimant] = workspace.takeover("research", "alice", claimant)
        except BaseException as error:
            replies[claimant] = error

    monkeypatch.setattr(bob, "_commit_takeover", hold_reassignment)
    monkeypatch.setattr(carol, "_step_settlement_lock", contest_lock)
    # Daemon workers and bounded waits let the regression fail even if locking breaks.
    winner = Thread(target=take_over, args=(bob, "bob"), daemon=True)
    loser = Thread(target=take_over, args=(carol, "carol"), daemon=True)
    winner.start()
    try:
        assert reassigned.wait(timeout=10)
        loser.start()
        assert contested.wait(timeout=10)
    finally:
        release.set()
        winner.join(timeout=10)
        if loser.ident is not None:
            loser.join(timeout=10)
    assert not winner.is_alive() and not loser.is_alive(), "takeover threads did not finish"
    assert isinstance(replies["carol"], MomoError) and replies["carol"].code == "not-holder"
    out = replies["bob"]
    assert isinstance(out, dict), out
    assert out["abandoned_attempt"] == "research/retrieve#1" and out["occurrence_status"] == "pending"
    props = ws.plan_node("research")["props"]
    assert props["assignee"] == "bob"
    assert [(t["from"], t["to"]) for t in props["takeovers"]] == [("alice", "bob")]
    show = ws.run_show("research", props["invocation"]["run"])
    retrieve = next(o for o in show["occurrences"] if o["element"] == "research/retrieve")
    assert [(a["actor"], a["status"]) for a in retrieve["attempts"]] == [("alice", "failed")]  # spent once
    assert retrieve["cycles"] == 1


def test_interrupted_process_takeover_is_reported_and_rerunnable(pim_binding, tmp_path, monkeypatch):
    ws = PB.Workspace.create(PLAN_EDN, tmp_path / "ws", process_dirs={"research": RESEARCH})
    ws.next_work("alice")
    real = PB.doc

    def fail_runfail(op, *a, **k):
        if op == "run-fail":
            raise MomoError("pim-internal-error", "simulated outage")
        return real(op, *a, **k)

    monkeypatch.setattr(PB, "doc", fail_runfail)
    with pytest.raises(MomoError) as ei:
        ws.takeover("research", "alice", "bob")
    assert ei.value.code == "takeover-incomplete"
    assert "was reassigned to 'bob'" in ei.value.message and "re-run the same takeover" in ei.value.message
    monkeypatch.setattr(PB, "doc", real)
    assert ws.next_work("bob")["result"] == "needs-takeover"  # alice's attempt still open
    again = ws.takeover("research", "alice", "bob")  # idempotent re-run finishes it
    assert again["abandoned_attempt"] == "research/retrieve#1"
    assert ws.next_work("bob")["attempt"] == "research/retrieve#2"
