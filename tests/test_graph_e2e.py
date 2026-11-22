# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""momotron-graph-runtime `cutover`: the normal entry points (`init`, `new`, `plan start`,
`status`, `render`, `run`, `resume`) use the graph runtime for fresh plans, while legacy YAML
bundles resume in place with their own engine. The end-to-end scenario is the gate for the new
default: it requires the real pim binding (MOMOTRON_PIM_REQUIRE=1 makes a missing binding a
failure) and drives a failed review round, ADR hooks on two epics and docs on one, a failed hook,
a controller restart, a replayed worker result, a configured human decision, a stale result
refused, publish and a restore traced to distinct hook attempts and checked artifacts."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import approve_plan, make_bundle, make_project, plan_doc
from momotron_lib import bundle as bmod
from momotron_lib import graph_layout as G
from test_graph_layout import ENTRY, _env, no_leaked_owners  # noqa: F401 - owner hygiene
from test_graph_planning import FAST, SLOW, red_team, reviewer

pytestmark = [pytest.mark.pim, pytest.mark.graph_default_gate]

PLAN = """(pim {:format :pim/document :version 1 :role :definition :id "svc"}
  (namespace work {:app issue}
    (epic e1 {:title "Storage engine" :hooks {:docs-sync "include"}})
    (epic e2 {:title "Query API"})
    (issue t1 {:title "Write the engine" :acceptance "%s"})
    (issue t2 {:title "Write the API" :acceptance "%s"})
    (contains c1 e1 t1) (contains c2 e2 t2)))
"""
POLICY = {
    "schema": "momotron-policy/1",
    "rules": [
        {"id": "adr-epics", "hook": "adr-sync", "strength": "should", "scope": "repo", "select": {"kind": "epic"},
         "params": {"index": "docs/adr/README.md", "adr_dir": "docs/adr"}},
        {"id": "docs-optional", "hook": "docs-sync", "strength": "may", "scope": "repo", "select": {"kind": "epic"},
         "params": {"index": "docs/guides/INDEX.md", "root": "docs/guides"}},
    ],
    "gates": [{"id": "start-api", "select": {"alias": "t2"}, "at": "start", "question": "Start the API work?"}],
}  # fmt: skip


class Momo:
    """The normal CLI in a new process per call, in the project directory."""

    def __init__(self, project: Path, tmp: Path, site: Path, fake: dict | None = None):
        self.project, self.tmp, self.site, self.fake = project, tmp, site, fake

    def __call__(self, *args, env: dict | None = None) -> tuple[int, Any]:
        e = _env(self.tmp, self.site)
        if self.fake:
            e["PATH"] = f"{self.fake['bin']}{os.pathsep}{e['PATH']}"
            e["FAKE_ACPX_LOG"] = str(self.fake["log"])
        e.update(env or {})
        p = subprocess.run(
            [sys.executable, str(ENTRY), *map(str, args), "--project", str(self.project)],
            capture_output=True,
            text=True,
            env=e,
            cwd=str(self.project),
            timeout=600,
        )
        try:
            return p.returncode, json.loads(p.stdout)
        except ValueError:
            return p.returncode, {"stdout": p.stdout[-2000:], "stderr": p.stderr[-2000:]}


def _site(pim) -> Path:
    return Path(pim.__file__).resolve().parents[1]


def _plan_loop(momo: Momo, limit: int = 20) -> dict:
    """The foreground planning loop through `graph plan-next` / `plan-submit` with review doubles."""
    agents = {"validation:review": reviewer, "validation:red-team": red_team}
    for _ in range(limit):
        code, out = momo("graph", "plan-next", "svc")
        if out.get("result") != "work-ready" or out.get("kind") == "revision":
            return out
        result = Path(out["packet"]["result_path"])
        result.write_text(json.dumps(agents[out["kind"]](out["packet"])))
        code, sub = momo("graph", "plan-submit", "svc", "--attempt", out["attempt"])
        assert code == 0, sub
    raise AssertionError("planning did not settle")


def test_fresh_plans_use_the_graph_runtime_end_to_end(pim_binding, tmp_path, fake_acpx):
    project = tmp_path / "fresh project"
    project.mkdir()
    ws = tmp_path / "target repo"
    (ws / "docs" / "adr").mkdir(parents=True)
    (ws / "docs" / "guides").mkdir(parents=True)
    (ws / "docs/adr/0001-first.md").write_text("# 0001 First\n\nStatus: accepted\n")
    (ws / "docs/adr/README.md").write_text("# ADRs\n\n- [0001](0001-first.md)\n")
    (ws / "docs/guides/INDEX.md").write_text("# Guides\n\n- [Start](start.md)\n")
    (ws / "docs/guides/start.md").write_text("# Start\n")
    momo = Momo(project, tmp_path, _site(pim_binding), fake_acpx)

    # fresh project: EDN plan under .momotron/plans/, no YAML bundle anywhere
    code, out = momo("init")
    assert code == 0 and out["engine"]["engine"] == "graph", out
    code, out = momo("new", "svc", "--title", "Service", "--objective", "Ship it")
    assert code == 0 and out["engine"] == "graph", out
    plan_file = project / ".momotron" / "plans" / "svc" / "plan.edn"
    assert Path(out["plan_file"]) == plan_file and not (project / "Momotron").exists()
    assert not list(project.rglob("plan.yaml"))
    plan_file.write_text(PLAN % (FAST, SLOW))  # contradictory criteria: the first round fails
    (project / ".momotron" / "policy.json").write_text(json.dumps(POLICY))

    # normal planning entry: start the run and get the first review packet
    code, out = momo("plan", "start", "svc", "--actor", "alice")
    assert code == 10 and out["engine"] == "graph" and out["kind"] == "validation:review", out
    rev = _plan_loop(momo)
    assert rev["kind"] == "revision" and rev["findings"]  # the failed review round
    plan_file.write_text(PLAN % (FAST, FAST))
    disp = tmp_path / "dispositions.json"
    disp.write_text(json.dumps({f["id"]: "fixed" for f in rev["findings"]}))
    code, out = momo("graph", "plan-revise", "svc", "--dispositions", disp)
    assert code == 0, out
    done = _plan_loop(momo)
    assert done["result"] == "completed" and done["state"] == "validated", done
    code, st = momo("graph", "plan-status", "svc")
    assert [r["n"] for r in st["revisions"]] == [1, 2]

    # status and render for an EDN plan through the normal verbs
    code, st = momo("status", "svc")
    assert code == 0 and st["engine"] == "graph" and st["validated"] and "problem" not in st, st
    code, html = momo("render", "svc")
    assert code == 0 and Path(html["html"]).is_file() and html["nodes"] >= 4
    code, listing = momo("status")
    assert [(p["plan"], p["engine"]) for p in listing["plans"]] == [("svc", "graph")]

    # normal execution entry: the controller session dies mid-dispatch (t1's result accepted,
    # its acknowledgement not recorded) ...
    fail_docs = {"FAKE_GRAPH_HOOK_UPDATE": "e1:docs-sync"}  # e1's docs hook links a missing guide
    code, out = momo("run", "svc", "--workspace", ws,
                     env={**fail_docs, "FAKE_CONTROLLER_CRASH": "dispatch=after-submit:do:t1"})  # fmt: skip
    assert code == 1 and out["receipt"]["exit"] == 70, out
    run_dir = next((project / ".momotron" / "plans" / "svc" / "runs").iterdir())
    t1_attempt = next(
        p.parent.name
        for p in (run_dir / "attempts").glob("*/packet.json")
        if json.loads(p.read_text()).get("owner") == "t1" and json.loads(p.read_text()).get("kind") == "agent"
    )
    assert not (run_dir / "attempts" / t1_attempt / "ack.json").exists()
    # ... a restarted controller resumes; the human gate and the failed hook pause their owners only
    code, out = momo("run", "svc", "--workspace", ws, env=fail_docs)
    assert code == 11 and out["result"] == "blocked-human", out
    assert json.loads((run_dir / "attempts" / t1_attempt / "ack.json").read_text())["replayed"] is True
    ivs = {i["hook"]: i for i in out["observe"]["interventions"]}
    assert ivs["decision"]["owner"] == "t2" and ivs["exhausted"]["owner"] == "e1", ivs
    graph = out["observe"]["graph"]
    assert graph["t1"]["closed"] and not graph["e1"]["closed"] and not graph["t2"]["closed"]

    # replay a worker result: acknowledged without a second write
    code, rep = momo("graph", "worker-reply", "svc", "--attempt", t1_attempt)
    assert code == 0 and rep["replayed"] is True, rep

    # the configured human decision: approve t2; unrelated work proceeds while e1 stays paused
    code, ans = momo("graph", "answer", "svc", "--request", ivs["decision"]["request_id"], "--generation",
                     ivs["decision"]["generation"], "--choice", "approve", "--actor", "operator")  # fmt: skip
    assert code == 0, ans
    code, out = momo("run", "svc", "--workspace", ws, env=fail_docs)
    assert code == 11, out
    graph = out["observe"]["graph"]
    assert graph["e2"]["closed"] and graph["t2"]["closed"] and not graph["e1"]["closed"]

    # revise e1's evidence (add the missing guide) and retry its hook; the superseded run's
    # result can no longer be changed
    failed_compare = next(
        p.parent.name
        for p in (run_dir / "attempts").glob("*/packet.json")
        if json.loads(p.read_text()).get("owner") == "e1"
        and json.loads(p.read_text()).get("hook") == "docs-sync"
    )
    (ws / "docs/guides/missing-e1.md").write_text("# e1 changes\n")
    code, ans = momo("graph", "answer", "svc", "--request", ivs["exhausted"]["request_id"], "--generation",
                     ivs["exhausted"]["generation"], "--choice", "retry", "--actor", "operator")  # fmt: skip
    assert code == 0, ans
    code, out = momo("run", "svc", "--workspace", ws, env=fail_docs)
    assert code == 0 and out["result"] == "completed", out
    stale = tmp_path / "stale.json"
    stale.write_text(
        json.dumps(
            {"status": "succeeded", "outputs": {"route": "no-change", "decision": "x", "evidence": []}}
        )
    )
    code, ref = momo("graph", "worker-reply", "svc", "--attempt", failed_compare, "--result", stale)
    assert code == 2 and ref["error"]["code"] == "pim-result-conflict", ref

    # publish, then restore the archive under a fresh owner and trace both epic closures
    code, pub = momo("graph", "publish", "svc", "--workspace", ws)
    assert code == 0 and pub["outcome"] == "completed", pub
    code, res = momo("graph", "restore", run_dir, "--dest", tmp_path / "restored")
    assert code == 0 and res["import"]["forked"], res
    epics = {e["owner"]: e for e in res["provenance"]["epics"]}
    assert set(epics) == {"e1", "e2"} and all(e["closed"] for e in epics.values())
    adr = {o: next(h for h in e["hooks"] if h["hook"] == "adr-sync") for o, e in epics.items()}
    assert adr["e1"]["run"] != adr["e2"]["run"]
    assert {a["attempt"] for a in adr["e1"]["attempts"]}.isdisjoint(
        a["attempt"] for a in adr["e2"]["attempts"]
    )
    assert all(h["evidence"]["ok"] for h in adr.values())
    assert adr["e1"]["evidence"]["path"] != adr["e2"]["evidence"]["path"]
    docs = [h for h in epics["e1"]["hooks"] if h["hook"] == "docs-sync"]
    assert [h["outcome"] for h in docs] == ["exhausted", "succeeded"] and docs[-1]["evidence"]["ok"]
    db = json.loads(fake_acpx["db"].read_text())
    ctl = [p for p in db["prompts"] if p["role"] == "controller"]
    assert len(ctl) == 4 and len({p["session"] for p in ctl}) == 1  # one controller session, resumed


def test_a_legacy_yaml_bundle_resumes_in_place_with_its_own_engine(tmp_path, monkeypatch):
    """A project that pins plans_root (as the old `momotron init` wrote) with an interrupted YAML
    bundle: normal `status` lists it as legacy/yaml; normal `resume` and `run` continue it in place."""
    from helpers import write_json

    proj = make_project(tmp_path, monkeypatch)
    write_json(proj / ".momotron/config.json", {"schema_version": 1, "plans_root": "Momotron",
                                                 "review_process": "test-review"})  # fmt: skip
    agent = {"kind": "agent", "role": "worker"}
    doc = plan_doc(steps=[{"id": "s1", "title": "one", "type": "task", "executor": agent},
                          {"id": "s2", "title": "two", "type": "task", "executor": agent, "depends_on": ["s1"]}])  # fmt: skip
    b, cfg = make_bundle(proj, doc, plan_id="current")
    bmod.freeze(b, cfg)
    approve_plan(b)
    from test_graph_layout import _env as env_of

    def momo(*args):
        p = subprocess.run([sys.executable, str(ENTRY), *map(str, args), "--project", str(proj)],
                           capture_output=True, text=True, env=env_of(tmp_path, None), cwd=str(proj), timeout=300)  # fmt: skip
        return p.returncode, json.loads(p.stdout)

    code, claimed = momo("claim", "current")  # an attempt is claimed, then the session stops
    assert code == 0 and claimed["attempt"] == "product:s1#1", claimed
    before = sorted(str(p.relative_to(proj)) for p in proj.rglob("*") if p.is_file())
    code, st = momo("status")
    assert code == 0 and st["default"]["engine"] == "yaml", st
    assert [(p["plan"], p["engine"], p["legacy"]) for p in st["plans"]] == [("current", "yaml", True)]
    code, st = momo("status", "current")
    assert st["engine"] == "yaml" and st["plan_id"] == "current"
    code, res = momo("resume", "current")
    assert code in (0, 10, 11, 12), res
    rev = json.loads((b.path / "execution" / "state.json").read_text())["revision"]
    assert res["interrupted"] if "interrupted" in res else True
    # the YAML engine's own recovery: the interrupted attempt is retried by the operator
    code, rec = momo("recover", "current", "--attempt", claimed["attempt"], "--action", "retry",
                     "--actor", "james", "--evidence", "the session stopped")  # fmt: skip
    assert code == 0, rec
    code, nxt = momo("run", "current")
    assert nxt.get("engine") is None or nxt["engine"] == "yaml"
    assert nxt["result"] in ("work-ready", "completed", "in-progress"), nxt
    state = json.loads((b.path / "execution" / "state.json").read_text())
    assert state["revision"] > rev  # the bundle advanced in place with the YAML engine
    after = {str(p.relative_to(proj)) for p in proj.rglob("*") if p.is_file()}
    assert set(before) <= after  # nothing moved or removed
    assert not (proj / ".momotron" / "plans").exists()  # no graph plan was created
    assert yaml.safe_load((b.path / "plan.yaml").read_text())["id"] == "current"


def test_runs_without_the_pinned_controller_role_report_the_rerun_hint(pim_binding, tmp_path, monkeypatch):
    project = tmp_path / "old run project"
    project.mkdir()
    momo = Momo(project, tmp_path, _site(pim_binding))
    assert momo("init")[0] == 0
    assert momo("new", "old")[0] == 0
    pd = G.locate(project, "old")
    monkeypatch.setattr(
        G, "BUNDLED_PROCESSES", tuple(p for p in G.BUNDLED_PROCESSES if p != "plan-controller")
    )
    G.start(pd, pim_binding)  # as a run created before the controller role was pinned
    monkeypatch.undo()
    for verb in ("status", "resume"):
        code, out = momo(verb, "old")
        assert code == 0, out
        assert out["problem"]["code"] == "process-not-pinned" and "graph rerun old" in out["problem"]["hint"]
    code, out = momo("run", "old")
    assert code == 2 and out["error"]["code"] == "process-not-pinned"
    assert "graph rerun" in out["error"]["detail"]["hint"]


def test_convert_a_yaml_bundle_with_a_loss_report_keeping_the_original(tmp_path, monkeypatch):
    proj = make_project(tmp_path, monkeypatch)
    doc = plan_doc(
        steps=[
            {"id": "s1", "title": "one", "type": "task", "executor": {"kind": "agent", "role": "worker"}},
            {"id": "ok", "title": "approve", "type": "gate", "depends_on": ["s1"]},
        ]
    )
    b, _ = make_bundle(proj, doc, plan_id="legacy")
    before = {p: p.read_bytes() for p in b.path.rglob("*") if p.is_file()}
    from test_graph_layout import _env as env_of

    p = subprocess.run([sys.executable, str(ENTRY), "convert", "legacy", "--name", "converted", "--project", str(proj)],
                       capture_output=True, text=True, env=env_of(tmp_path, None), cwd=str(proj), timeout=300)  # fmt: skip
    out = json.loads(p.stdout)
    if out.get("error", {}).get("code", "").startswith("pim-binding"):
        pytest.skip("conversion validation needs the pim binding")
    assert "source_sha256" in out, out
    assert out["source_sha256"] == G.sha256_file(b.path / "plan.yaml")
    assert [g["field"] for g in out["unsupported"]] == ["type"] and "gate" in out["unsupported"][0]["reason"]
    target = proj / ".momotron" / "plans" / "converted"
    assert (target / "plan.edn").is_file() and (target / "conversion.json").is_file()
    assert {p: p.read_bytes() for p in b.path.rglob("*") if p.is_file()} == before  # original untouched
