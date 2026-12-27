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
from momotron_lib import graph_layout as G
from test_graph_layout import ENTRY, _env, no_leaked_owners  # noqa: F401 - owner hygiene
from test_graph_planning import FAST, SLOW, red_team, reviewer

pytestmark = [pytest.mark.pim, pytest.mark.graph_default_gate, pytest.mark.req("REQ-MOMO-012")]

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


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_fresh_plans_use_the_graph_runtime_end_to_end(pim_binding, tmp_path, fake_acpx, backend):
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
    if backend == "ladybug":  # EDN is the default; a project opts into Ladybug run stores
        cfg_file = project / ".momotron" / "config.json"
        cfg_file.write_text(json.dumps({**json.loads(cfg_file.read_text()), "pim": {"store": "ladybug"}}))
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
    run_meta = json.loads((plan_file.parent / "runs" / out["run_id"] / "run.json").read_text())
    assert run_meta["store"]["dsn"].startswith(f"{backend}:")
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
    code, out = momo("run", "svc", "--controller", "agent", "--workspace", ws,
                     env={**fail_docs, "FAKE_CONTROLLER_CRASH": "dispatch=after-submit:do:t1"})  # fmt: skip
    assert code == 1 and out.get("receipt", {}).get("exit") == 70, out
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


# ------------------------------------------------------------ what Git tracks of a run


@pytest.fixture
def git_env(monkeypatch):
    """Git isolated from the user's and the system's configuration, with a commit identity."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Test Operator")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "operator@example.invalid")


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    assert proc.returncode == 0, (args, proc.stderr)
    return proc.stdout


def _git_project(tmp_path: Path, pim_binding, fake_acpx, backend: str) -> tuple[Path, Momo]:
    project = tmp_path / "git project"
    project.mkdir()
    _git(project, "init", "-q")
    (project / ".gitignore").write_text("dist/\n__pycache__/\n*.log\n")  # rules a project often has
    momo = Momo(project, tmp_path, _site(pim_binding), fake_acpx)
    code, out = momo("init")
    assert code == 0 and ".momotron/.gitignore" in out["created"], out
    if backend == "ladybug":
        cfg_file = project / ".momotron" / "config.json"
        cfg_file.write_text(json.dumps({**json.loads(cfg_file.read_text()), "pim": {"store": "ladybug"}}))
    return project, momo


@pytest.mark.req("REQ-MOMO-003")
@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_a_published_run_in_a_git_project_is_tracked_and_its_clone_verifies(
    pim_binding, tmp_path, fake_acpx, backend, git_env
):
    project, momo = _git_project(tmp_path, pim_binding, fake_acpx, backend)
    ws = tmp_path / "target repo"
    ws.mkdir()
    assert momo("new", "svc", "--title", "Service", "--objective", "Ship it")[0] == 0
    code, out = momo("plan", "start", "svc", "--actor", "alice")
    assert code == 10 and "warnings" not in out, out  # the block is current: nothing to warn about
    assert _plan_loop(momo)["state"] == "validated"
    assert momo("render", "svc")[0] == 0  # leaves the review page lock beside plan.html
    code, out = momo("run", "svc", "--workspace", ws)
    assert code == 0 and out["result"] == "completed", out
    plan_dir = project / ".momotron" / "plans" / "svc"
    run_dir = next((plan_dir / "runs").iterdir())
    run_rel = run_dir.relative_to(project).as_posix()
    attempt = next(p for p in (run_dir / "attempts").iterdir() if p.is_dir())
    # one machine-local file per pattern of the block, planted before publish
    planted = [
        run_dir / ".intervention-answer.lock",
        attempt / ".result.json.k3j2h1.tmp",
        attempt / ".result.json.tmp-4711-ab12",
        attempt / ".result.edn.fmt-tmp-4711-ab12",
        attempt / "result.edn.lock",
        attempt / "__pycache__" / "sentinel.txt",
        attempt / "m.cpython-314.pyc",
        attempt / ".DS_Store",
        attempt / ".lsp" / ".cache" / "db.transit.json",
        attempt / ".clj-kondo" / ".cache" / "v1" / "lock",
    ]
    for f in planted:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x")
    code, pub = momo("graph", "publish", "svc", "--workspace", ws)
    assert code == 0 and pub["outcome"] == "completed", pub

    listed = {
        f["dsn"].removeprefix("file:")
        for f in json.loads((run_dir / "artifacts/index.json").read_text())["files"]
    }
    status = _git(project, "status", "--porcelain", "-z", "--untracked-files=all").split("\0")[:-1]
    assert all(line.startswith("?? ") for line in status), status
    untracked = {line.removeprefix("?? ") for line in status}
    for f in planted:  # each is ignored by Git and absent from the index
        assert f.relative_to(run_dir).as_posix() not in listed, f
        assert f.relative_to(project).as_posix() not in untracked, f
    local = {
        f"{run_rel}/controller.json",
        f"{run_rel}/graph.partial.edn",
        ".momotron/plans/svc/.plan.html.lock",
    }
    assert not untracked & local and not any(p.startswith(f"{run_rel}/store/") for p in untracked)
    assert (run_dir / "store").is_dir() and (plan_dir / ".plan.html.lock").is_file()  # present, and ignored
    for name in (
        "run.json",
        "graph.edn",
        "result.edn",
        "archive.json",
        "inputs/manifest.json",
        "artifacts/index.json",
    ):
        assert f"{run_rel}/{name}" in untracked, name
    assert any(p.startswith(f"{run_rel}/attempts/") for p in untracked)
    logs = [p for p in untracked if p.endswith(".log")]
    assert logs and all(p.startswith(run_rel) for p in logs)  # kept despite the project's *.log rule
    # every listed file is one Git will track
    assert {f"{run_rel}/{k}" for k in listed} <= untracked
    plan_rel = plan_dir.relative_to(project).as_posix()
    plan_files = {".gitignore", ".momotron/.gitignore", ".momotron/config.json"} | {
        f"{plan_rel}/{name}" for name in ("plan.edn", "plan.html")
    }
    tracked_run_files = {"run.json", "graph.edn", "result.edn", "archive.json"}
    tracked_run_dirs = ("inputs/", "attempts/", "artifacts/", "sessions/", "controller/", "evidence/")
    run_paths = {p.removeprefix(f"{run_rel}/") for p in untracked if p.startswith(f"{run_rel}/")}
    assert {p for p in run_paths - tracked_run_files if not p.startswith(tracked_run_dirs)} == set()
    revision_files = {p for p in untracked if p.startswith(f"{plan_rel}/revisions/")}
    assert revision_files and all(p.endswith((".edn", ".notes.json")) for p in revision_files)
    assert untracked == plan_files | revision_files | {f"{run_rel}/{p}" for p in run_paths}

    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "record the run")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(project), str(clone))
    cloned = Momo(clone, tmp_path, _site(pim_binding), fake_acpx)
    assert not (clone / run_rel / "store").exists()
    code, ver = cloned("graph", "verify", "svc")
    assert code == 0 and ver["result"] == "ok" and ver["problems"] == [], ver
    code, res = cloned("graph", "restore", clone / run_rel, "--dest", tmp_path / "restored")
    assert code == 0 and res["import"]["forked"], res


@pytest.mark.req("REQ-MOMO-003")
def test_run_creating_verbs_warn_until_init_writes_the_ignore_rules(
    pim_binding, tmp_path, fake_acpx, git_env
):
    project, momo = _git_project(tmp_path, pim_binding, fake_acpx, "edn")
    gi = project / ".momotron" / ".gitignore"
    gi.write_text("cache/\n")  # a project initialised before the block existed
    assert momo("new", "fresh")[0] == 0
    code, out = momo("graph", "start", "fresh")
    assert code == 0 and len(out["warnings"]) == 1 and "momotron init" in out["warnings"][0], out
    assert momo("new", "svc")[0] == 0
    code, out = momo("plan", "start", "svc", "--actor", "alice")
    assert code == 10 and len(out["warnings"]) == 1 and "momotron init" in out["warnings"][0], out
    assert gi.read_text() == "cache/\n"  # a warning changes nothing
    code, out = momo("graph", "rerun", "svc")
    assert code == 0 and "momotron init" in out["warnings"][0], out
    code, out = momo("init")
    assert out["updated"] == [".momotron/.gitignore"]
    code, out = momo("graph", "rerun", "svc")
    assert code == 0 and "warnings" not in out, out


@pytest.mark.req("REQ-MOMO-003")
def test_run_creation_warns_when_git_excludes_a_parent(pim_binding, tmp_path, fake_acpx, git_env):
    project, momo = _git_project(tmp_path, pim_binding, fake_acpx, "edn")
    root_ignore = project / ".gitignore"
    root_ignore.write_text("runs/\n")
    assert momo("new", "svc")[0] == 0
    code, out = momo("graph", "start", "svc")
    assert code == 0 and len(out["warnings"]) == 1, out
    assert "Git ignores the run directory" in out["warnings"][0] and out["run_dir"] in out["warnings"][0]
    assert root_ignore.read_text() == "runs/\n"
    assert momo("init")[1]["updated"] == []  # the managed block was already current
    root_ignore.write_text("runs/\n!runs/\n")
    code, out = momo("graph", "rerun", "svc")
    assert code == 0 and "warnings" not in out, out
