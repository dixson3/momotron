"""PIM backend: resume, provenance, error envelopes, configuration and the CLI (edn-native-pim P7)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
from momotron_lib import pim_backend as PB
from momotron_lib.errors import MomoError
from pim_helpers import PLAN_EDN, RESEARCH, Worker, assert_busy

pytestmark = [pytest.mark.req("REQ-MOMO-007"), pytest.mark.pim]


def new_ws(tmp_path, plan=PLAN_EDN, **kw) -> PB.Workspace:
    return PB.Workspace.create(plan, tmp_path / "ws", process_dirs={"research": RESEARCH}, **kw)


def handle(ws: PB.Workspace, worker, out: dict, claimant: str = "momotron") -> dict:
    res = worker(out["packet"])
    return ws.submit(out["attempt"], res, claimant)


def run_until(ws: PB.Workspace, worker, stop_at: str, claimant: str = "momotron") -> dict:
    """Drive until ``stop_at`` is handed out; return that (unsubmitted) envelope."""
    for _ in range(50):
        out = ws.next_work(claimant)
        assert out["result"] == "work-ready", out
        if out["node"] == stop_at:
            return out
        handle(ws, worker, out, claimant)
    raise AssertionError("never reached " + stop_at)


# ------------------------------------------------------------------------------ resume


def test_resume_mid_run_in_document_mode_keeps_ids(pim_binding, tmp_path):
    w = Worker()
    ws = new_ws(tmp_path)
    held = run_until(ws, w, "research/critique")
    run_id = held["packet"]["run"]
    before = ws.run_show("research", run_id)
    del ws  # "close"

    again = PB.Workspace(tmp_path / "ws")  # "reopen" from the files alone
    out = again.next_work("momotron")
    assert out["resumed"] is True
    assert (out["attempt"], out["packet"]["pim_attempt"], out["packet"]["run"]) == (
        held["attempt"],
        held["packet"]["pim_attempt"],
        run_id,
    )
    handle(again, w, out)
    done = again.run(w, claimant="momotron")
    assert done["result"] == "completed"
    after = again.run_show("research", run_id)
    prior = {o["element"]: [a["attempt"] for a in o["attempts"]] for o in before["occurrences"]}
    for o in after["occurrences"]:  # earlier attempts are kept with their ids
        assert [a["attempt"] for a in o["attempts"]][: len(prior[o["element"]])] == prior[o["element"]]
    assert w.seen.count("research/critique") == 1  # handed out twice (before and after), claimed once
    crit = next(o for o in after["occurrences"] if o["element"] == "research/critique")
    assert len(crit["attempts"]) == 1


def test_resume_after_freeze_to_sqlite(pim_binding, tmp_path):
    w = Worker(route="refine")
    ws = new_ws(tmp_path)
    run_until(ws, w, "research/synthesize")
    run_id = ws.provenance()[0]["run"]["id"]
    frozen = ws.freeze()
    # pim doc freeze writes a LadybugDB store directory (formerly an SQLite file)
    assert set(frozen) == {"plan", "research"} and (tmp_path / "ws" / "plan.db").is_dir()
    with pytest.raises(MomoError) as ei:
        ws.freeze()
    assert ei.value.code == "pim-already-frozen"

    again = PB.Workspace(tmp_path / "ws")
    assert again.frozen
    out = again.next_work("momotron")
    assert out["resumed"] and out["node"] == "research/synthesize"
    handle(again, w, out)
    assert again.run(w, claimant="momotron")["result"] == "completed"
    prov = again.provenance()[0]
    assert prov["run"]["id"] == prov["invocation"]["run"] == run_id
    assert again.status()["mode"] == "frozen"
    assert again.status()["steps"][1]["occurrences"]["research/refine"] == "succeeded"


def test_other_claimant_does_not_get_held_work(pim_binding, tmp_path):
    w = Worker()
    ws = new_ws(tmp_path)
    held = ws.next_work("alice")
    assert held["node"] == "research/retrieve"
    other = PB.Workspace(tmp_path / "ws").next_work("bob")
    assert_busy(other, ["research"], "bob")  # alice owns it
    assert ws.next_work("alice")["attempt"] == held["attempt"]
    handle(ws, w, held, "alice")
    with pytest.raises(MomoError) as ei:  # a result for a settled attempt is stale
        ws.submit(held["attempt"], {"status": "succeeded"}, "alice")
    assert ei.value.code == "stale-attempt"


def test_crash_after_plan_decision_is_finished_on_resume(pim_binding, tmp_path):
    """A plan-step decision recorded before its close was written is completed on resume."""
    plan = tmp_path / "p.edn"
    plan.write_text(
        '(pim {:format :pim/document :version 1 :role :definition :id "p"}\n'
        "  (namespace p {:app issue}\n"
        '    (issue only {:title "only" :status :open :executor {:kind :agent :role "worker"}})))\n'
    )
    ws = PB.Workspace.create(plan, tmp_path / "ws")
    out = ws.next_work("momotron")
    ws._set_attempts("only", [{"n": 1, "claimant": "momotron", "state": "succeeded"}], "momotron")
    assert ws.status()["steps"][0]["status"] == "in_progress"
    assert PB.Workspace(tmp_path / "ws").next_work("momotron")["result"] == "completed"
    assert out["attempt"] == "only#1"


# -------------------------------------------------------------------------- provenance


def test_invocation_and_cross_run_provenance_are_distinct(pim_binding, tmp_path):
    """Two plan steps invoke the same process: one PIM process instance, two runs with distinct
    ids and disjoint occurrences; each step's invocation names its own run, while each run's
    definition provenance (process node, pinned digest) is the shared definition."""
    plan = tmp_path / "two.edn"
    plan.write_text(
        '(pim {:format :pim/document :version 1 :role :definition :id "two"}\n'
        "  (namespace two {:app issue}\n"
        '    (issue first {:title "first" :status :open :process "research" :params {:question "q1"}})\n'
        '    (issue second {:title "second" :status :open :process "research" :params {:question "q2"}})\n'
        "    (depends-on second-needs-first second first)))\n"
    )
    w = Worker()
    ws = PB.Workspace.create(plan, tmp_path / "ws", process_dirs={"research": RESEARCH})
    assert list(ws.meta["processes"]) == ["research"]
    assert ws.run(w)["result"] == "completed"
    prov = {p["step"]: p for p in ws.provenance()}
    r1, r2 = prov["first"]["run"], prov["second"]["run"]
    assert prov["first"]["invocation"]["run"] == r1["id"] != r2["id"] == prov["second"]["invocation"]["run"]
    assert r1["process_node"] == r2["process_node"] and r1["definition_sha256"] == r2["definition_sha256"]
    occ1 = {o["occurrence"] for o in ws.run_show("research", r1["id"])["occurrences"]}
    occ2 = {o["occurrence"] for o in ws.run_show("research", r2["id"])["occurrences"]}
    assert occ1.isdisjoint(occ2)
    assert w.seen[:6] == [
        "first/retrieve",
        "first/assess",
        "first/synthesize",
        "first/critique",
        "first/package",
        "second/retrieve",
    ]
    q = [p["node"]["params"]["question"] for p in w.packets if p["node"]["id"].endswith("/retrieve")]
    assert q == ["q1", "q2"]


# ---------------------------------------------------------------------- error envelopes

BAD_PROCESS = (
    '(pim {:format :pim/document :version 1 :role :definition :id "bad"}\n'
    "  (namespace bad {:app process}\n"
    '    (process bad {:title "bad"}\n'
    '      (start s) (task a {:executor {:kind :agent :role "worker"}}) (end e)\n'
    "      (sequence-flow f1 s a) (sequence-flow f2 a a) (sequence-flow f3 a e))))\n"
)


def test_document_errors_surface_the_full_envelope(pim_binding, tmp_path):
    bad = tmp_path / "bad.edn"
    bad.write_text(BAD_PROCESS)
    with pytest.raises(MomoError) as ei:
        PB.validate(bad)
    e = ei.value
    assert e.code == "pim-invalid-args"
    info = e.detail["pim"]
    assert info["op"] == "validate" and info["code"] == "invalid_args" and info["exit_code"] == 2
    assert info["document_code"] == "invalid_process"
    assert info["rule"]
    rules = {d["rule"] for d in info["diagnostics"]}
    assert "process_cycle_unsupported" in rules
    assert any(line.startswith(f"{bad}:") and "invalid_process[" in line for line in info["summary"])
    assert e.to_json()["detail"]["pim"]["document_code"] == "invalid_process"


def test_conflict_and_unsupported_errors(pim_binding, tmp_path):
    ws = new_ws(tmp_path)
    out = ws.next_work("alice")
    f, _ = ws.process_file("research")
    with pytest.raises(MomoError) as ei:
        PB.doc("run-claim", f, out["packet"]["occurrence_ref"], by="bob")
    assert ei.value.code == "pim-conflict"
    assert ei.value.detail["pim"]["exit_code"] == 4
    assert ei.value.detail["pim"]["document_code"] == "conflict"
    with pytest.raises(MomoError) as ei:  # dependency readiness is not process activation
        PB.doc("ready", f)
    assert ei.value.code == "pim-invalid-args"
    gate = tmp_path / "gate.edn"
    gate.write_text(BAD_PROCESS.replace("(task a", "(gate a"))
    with pytest.raises(MomoError) as ei:
        PB.validate(gate)
    assert "unsupported_bpmn_construct" in {d["code"] for d in ei.value.detail["pim"]["diagnostics"]}


def test_invalid_params_fail_at_init(pim_binding, tmp_path):
    plan = tmp_path / "p.edn"
    plan.write_text(PLAN_EDN.read_text().replace(":min_sources 3", ':min_sources "three"'))
    with pytest.raises(MomoError, match="expected integer"):
        PB.Workspace.create(plan, tmp_path / "ws", process_dirs={"research": RESEARCH})
    assert not (tmp_path / "ws" / PB.WS_FILE).exists()


def test_missing_process_edn_is_reported(pim_binding, tmp_path):
    with pytest.raises(MomoError) as ei:
        PB.Workspace.create(PLAN_EDN, tmp_path / "ws", process_dirs={"research": tmp_path})
    assert ei.value.code == "pim-process-missing"


def test_unavailable_binding_is_a_clear_error(pim_binding, tmp_path, monkeypatch):
    monkeypatch.setattr(PB, "_binding", None)
    monkeypatch.setitem(sys.modules, "pim", None)  # import pim → ImportError
    monkeypatch.delenv("MOMOTRON_PIM_SITE", raising=False)
    monkeypatch.delenv("MOMOTRON_PIM_CHECKOUT", raising=False)
    with pytest.raises(MomoError) as ei:
        PB.binding()
    assert ei.value.code == "pim-unavailable" and "docs/pim-backend.md" in ei.value.message
    assert PB.available() is False


def test_binding_site_precedence(monkeypatch, tmp_path):
    monkeypatch.delenv("MOMOTRON_PIM_SITE", raising=False)
    monkeypatch.delenv("MOMOTRON_PIM_CHECKOUT", raising=False)
    assert PB.binding_site() is None
    assert PB.binding_site(cfg_values={"pim": {"checkout": str(tmp_path)}}) == tmp_path / "target/pim-py/site"
    assert PB.binding_site(cfg_values={"pim": {"site": str(tmp_path / "s")}}) == tmp_path / "s"
    monkeypatch.setenv("MOMOTRON_PIM_SITE", str(tmp_path / "env"))
    assert PB.binding_site(cfg_values={"pim": {"site": "x"}}) == tmp_path / "env"


# ------------------------------------------------------------------- configuration and CLI


def test_edn_workspace_commands_require_explicit_backend(run_cli, tmp_path):
    from momotron_lib import config as cfgmod

    proj = tmp_path / "proj"
    proj.mkdir()
    cfg = cfgmod.resolve(proj)
    assert "backend" not in cfg.values
    code, out = run_cli("pim", "validate", PLAN_EDN, "--project", proj)
    assert code == 2 and out["error"]["code"] == "backend-disabled"
    with pytest.raises(MomoError):
        cfgmod.resolve(proj, ["backend=sql"])


def test_cli_drives_a_workspace(pim_binding, run_cli, tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    on = ("--project", proj, "--set", "backend=pim")
    code, out = run_cli("pim", "validate", PLAN_EDN, *on)
    assert code == 0 and out["valid"] and out["app"] == "issue"
    ws = tmp_path / "ws"
    code, out = run_cli("pim", "init", PLAN_EDN, "--out", ws, "--process-dir", f"research={RESEARCH}", *on)
    assert code == 0 and out["ready"] == ["research"]
    w = Worker()
    seen = set()
    for _ in range(20):  # one CLI session: next -> submit -> next, never passing --claimant
        code, out = run_cli("pim", "next", ws, *on)
        assert out["claimant_source"] == "workspace-file"
        seen.add(out["claimant"])
        if code != 10:
            break
        packet = json.loads(Path(out["packet_path"]).read_text())
        assert packet["claimant"] == out["claimant"]
        Path(packet["result_path"]).write_text(json.dumps(w(packet)))
        code, sub = run_cli("pim", "submit", ws, "--attempt", out["attempt"], *on)
        assert code == 0 and sub["decision"] == "accept", sub
        assert (sub["claimant"], sub["claimant_source"]) == (out["claimant"], "workspace-file")
        assert "as_holder" not in sub
    (claimant,) = seen
    assert re.fullmatch(r"[^@]+@[^:]+:\d+:[0-9a-f]{6}", claimant)
    assert (ws / ".momotron-claimant").read_text().strip() == claimant
    assert ".momotron-claimant" in (ws / ".gitignore").read_text()
    assert (code, out["result"]) == (0, "completed")
    code, st = run_cli("pim", "status", ws, *on)
    assert {s["step"]: s["status"] for s in st["steps"]} == {"research": "closed", "decide": "closed"}
    code, prov = run_cli("pim", "provenance", ws, *on)
    assert prov["provenance"][0]["run"]["status"] == "completed"
    bad = tmp_path / "bad.edn"
    bad.write_text(BAD_PROCESS)
    code, out = run_cli("pim", "validate", bad, *on)
    assert code == 2 and out["error"]["code"] == "pim-invalid-args"
    assert out["error"]["detail"]["pim"]["document_code"] == "invalid_process"


def test_script_executor_runs_in_momotron(pim_binding, tmp_path):
    plan = tmp_path / "p" / "plan.edn"
    (tmp_path / "p" / "plan-assets").mkdir(parents=True)
    (tmp_path / "p" / "plan-assets" / "build.py").write_text(
        "import json, os, pathlib\n"
        "pathlib.Path(os.environ['MOMOTRON_ARTIFACTS'], 'out.txt').write_text('built')\n"
        "json.dump({'status': 'succeeded', 'outputs': {'file': 'out.txt'}}, open(os.environ['MOMOTRON_RESULT'], 'w'))\n"
    )
    plan.write_text(
        '(pim {:format :pim/document :version 1 :role :definition :id "s"}\n'
        "  (namespace s {:app issue}\n"
        '    (issue build {:title "build" :status :open\n'
        '                  :executor {:kind :script :argv ["{python}" "{bundle}/plan-assets/build.py"]}\n'
        '                  :checks [{:name "made" :argv ["test" "-f" "{artifacts}/out.txt"]}]})))\n'
    )
    ws = PB.Workspace.create(plan, tmp_path / "ws")
    out = ws.run()  # no worker: script work never needs one
    assert out["result"] == "completed" and out["steps"] == [{"attempt": "build#1", "decision": "accept"}]


@pytest.mark.parametrize(
    ("manifest", "needle"),
    [
        (["not", "a", "manifest"], "returned list"),
        ({"contract": {"name": "x"}, "build": "abc"}, "build is str"),
    ],
    ids=["non-dict-manifest", "non-dict-build"],
)
def test_binding_info_reports_a_malformed_manifest_without_failing(monkeypatch, manifest, needle):
    import types

    fake = types.SimpleNamespace(__file__="/fake/pim/__init__.py", capabilities=lambda: manifest)
    monkeypatch.setattr(PB, "binding", lambda *a, **k: fake)
    info = PB.binding_info()
    assert info["file"] == "/fake/pim/__init__.py" and needle in info["manifest_error"]
    if isinstance(manifest, dict):  # the rest of a dict manifest is still reported
        assert info["contract"] == {"name": "x"} and info["source_revision"] is None
