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
import re
import shlex
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest
from conftest import ROOT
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
    """The normal CLI in a new process per call, with an explicit project."""

    def __init__(
        self, project: Path, tmp: Path, site: Path, fake: dict | None = None, *, cwd: Path | None = None
    ):
        self.project, self.tmp, self.site, self.fake = project, tmp, site, fake
        self.cwd = cwd or project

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
            cwd=self.cwd,
            timeout=600,
        )
        try:
            return p.returncode, json.loads(p.stdout)
        except ValueError:
            return p.returncode, {"stdout": p.stdout[-2000:], "stderr": p.stderr[-2000:]}


def _site(pim) -> Path:
    return Path(pim.__file__).resolve().parents[1]


def _plan_loop(momo: Momo, limit: int = 20, *, plan: str = "svc") -> dict:
    """The foreground planning loop through `graph plan-next` / `plan-submit` with review doubles."""
    agents = {"validation:review": reviewer, "validation:red-team": red_team}
    for _ in range(limit):
        code, out = momo("graph", "plan-next", plan)
        if out.get("result") != "work-ready" or out.get("kind") == "revision":
            return out
        result = Path(out["packet"]["result_path"])
        result.write_text(json.dumps(agents[out["kind"]](out["packet"])))
        code, sub = momo("graph", "plan-submit", plan, "--attempt", out["attempt"])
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
    foreign = tmp_path / "foreign cwd"
    foreign.mkdir()
    momo = Momo(project, tmp_path, _site(pim_binding), fake_acpx, cwd=foreign)

    code, out = momo("init", "--set", "plans_root=docs/product/v2/plans")
    assert code == 0 and out["engine"]["engine"] == "graph", out
    collection = "docs/product/v2/plans"
    cfg_file = project / ".momotron/config.json"
    cfg_values = {**json.loads(cfg_file.read_text()), "plans_root": collection, "pim": {"store": backend}}
    cfg_file.write_text(json.dumps(cfg_values))
    code, out = momo("new", "svc", "--title", "Service", "--objective", "Ship it")
    assert code == 0 and out["engine"] == "graph", out
    plan_file = project / collection / "svc/plan.edn"
    assert Path(out["plan_file"]) == plan_file and not (project / "Momotron").exists()
    assert not list(project.rglob("plan.yaml"))
    plan_file.write_text(PLAN % (FAST, SLOW))  # contradictory criteria: the first round fails
    (project / ".momotron" / "policy.json").write_text(json.dumps(POLICY))

    # normal planning entry: start the run and get the first review packet
    code, out = momo("plan", "start", "svc", "--actor", "alice")
    assert code == 10 and out["engine"] == "graph" and out["kind"] == "validation:review", out
    run = G.locate(project, "svc").run(out["run_id"])
    run_dir, run_meta = run.path, run.meta
    store_suffix = "/store.edn" if backend == "edn" else ""
    assert run_meta["store"]["dsn"] == f"{backend}:run/{run.run_id}/store{store_suffix}"
    assert run_meta["plan"]["inputs"] == f"file:run/{run.run_id}/inputs/plan.edn"
    assert run_meta["plan"]["revision"].startswith("file:run/.plan/revisions/")
    assert G.sha256_file(run.inputs_dir / "manifest.json") == run_meta["inputs_manifest_sha256"]
    assert G.sha256_file(run.inputs_dir / G.PLAN_FILE) == run_meta["plan"]["source_sha256"]
    code, reopened = momo("graph", "resume", "svc")
    assert code == 0 and reopened["store"]["store_uuid"] == run_meta["store"]["store_uuid"], reopened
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
    code, mounted = momo("graph", "mount", "svc")
    assert code == 0 and mounted["mount"]["digest"] == done["subject"], mounted
    mount_ref = mounted["mount"]["file"]
    assert mount_ref == f"file:run/{run.run_id}/inputs/revisions/{done['subject']}.edn"
    assert run.plan.resolve(mount_ref).read_bytes() == plan_file.read_bytes()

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
    packet = json.loads(Path(out["receipt"]["packet"]).read_text())
    assert packet["project"] == str(project) and packet["plan_dir"] == str(plan_file.parent)
    assert packet["run_dir"] == str(run_dir) and packet["heartbeat"] == str(run_dir / "controller.json")
    assert packet["workspace"] == str(ws)
    assert str(plan_file.parent) in packet["verbs"]["step"]
    cfg_file.write_text(json.dumps({**cfg_values, "plans_root": "docs/replacement"}))
    source = plan_file.parent
    t1_attempt = next(
        p.parent.name
        for p in (run_dir / "attempts").glob("*/packet.json")
        if json.loads(p.read_text()).get("owner") == "t1" and json.loads(p.read_text()).get("kind") == "agent"
    )
    assert not (run_dir / "attempts" / t1_attempt / "ack.json").exists()
    # ... a restarted controller resumes; the human gate and the failed hook pause their owners only
    code, out = momo("run", source, "--workspace", ws, env=fail_docs)
    assert code == 11 and out["result"] == "blocked-human", out
    assert json.loads((run_dir / "attempts" / t1_attempt / "ack.json").read_text())["replayed"] is True
    ivs = {i["hook"]: i for i in out["observe"]["interventions"]}
    assert ivs["decision"]["owner"] == "t2" and ivs["exhausted"]["owner"] == "e1", ivs
    graph = out["observe"]["graph"]
    assert graph["t1"]["closed"] and not graph["e1"]["closed"] and not graph["t2"]["closed"]

    # replay a worker result: acknowledged without a second write
    code, rep = momo("graph", "worker-reply", source, "--attempt", t1_attempt)
    assert code == 0 and rep["replayed"] is True, rep

    # the configured human decision: approve t2; unrelated work proceeds while e1 stays paused
    code, ans = momo("graph", "answer", source, "--request", ivs["decision"]["request_id"], "--generation",
                     ivs["decision"]["generation"], "--choice", "approve", "--actor", "operator")  # fmt: skip
    assert code == 0, ans
    code, out = momo("run", source, "--workspace", ws, env=fail_docs)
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
    code, ans = momo("graph", "answer", source, "--request", ivs["exhausted"]["request_id"], "--generation",
                     ivs["exhausted"]["generation"], "--choice", "retry", "--actor", "operator")  # fmt: skip
    assert code == 0, ans
    code, out = momo("run", source, "--workspace", ws, env=fail_docs)
    assert code == 0 and out["result"] == "completed", out
    stale = tmp_path / "stale.json"
    stale.write_text(
        json.dumps(
            {"status": "succeeded", "outputs": {"route": "no-change", "decision": "x", "evidence": []}}
        )
    )
    code, ref = momo("graph", "worker-reply", source, "--attempt", failed_compare, "--result", stale)
    assert code == 2 and ref["error"]["code"] == "pim-result-conflict", ref

    # publish, then restore the archive under a fresh owner and trace both epic closures
    code, pub = momo("graph", "publish", source, "--workspace", ws)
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
def test_a_published_run_stays_local_and_the_copied_archive_verifies(
    pim_binding, tmp_path, fake_acpx, backend, git_env
):
    project, momo = _git_project(tmp_path, pim_binding, fake_acpx, backend)
    ws = tmp_path / "target repo"
    ws.mkdir()
    assert momo("new", "svc", "--title", "Service", "--objective", "Ship it")[0] == 0
    code, out = momo("plan", "start", "svc", "--actor", "alice")
    assert code == 10 and "warnings" not in out, out  # the block is current: nothing to warn about
    assert _plan_loop(momo)["state"] == "validated"
    for name in ("run", "runs"):
        assert momo("graph", "new", name)[0] == 0
        assert momo("validate", name)[0] == 0
        (project / ".momotron/plans" / name / "plan.md").write_text(f"# {name}\n")
    code, out = momo("run", "svc", "--workspace", ws)
    assert code == 0 and out["result"] == "completed", out
    plan_dir = project / ".momotron" / "plans" / "svc"
    run_dir = next((plan_dir / "run").iterdir())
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
    proof = run_dir / "evidence/nested/dist/proof.json"
    proof.parent.mkdir(parents=True)
    proof.write_text("{}\n")
    lock = plan_dir / ".plan.html.lock"
    lock.touch()
    before = [str(f) for f in (*planted, lock, proof, run_dir / "result.edn")]
    assert set(_git(project, "check-ignore", "--", *before).splitlines()) == set(before)
    _git(project, "add", "-A")
    trackable_before = set(_git(project, "ls-files").splitlines())
    code, pub = momo("graph", "publish", "svc", "--workspace", ws)
    assert code == 0 and pub["outcome"] == "completed", pub

    index = json.loads((run_dir / "artifacts/index.json").read_text())
    assert index["exclusion"]["git"] == "run-ignored"
    listed = {f["dsn"].removeprefix("file:") for f in index["files"]}
    assert all(f.relative_to(run_dir).as_posix() not in listed for f in planted)
    assert not {"controller.json", "graph.partial.edn"} & listed
    assert not any(name.startswith("store/") for name in listed)
    assert "evidence/nested/dist/proof.json" in listed and any(name.endswith(".log") for name in listed)
    finished = ("run.json", "graph.edn", "result.edn", "archive.json", "artifacts/index.json")
    paths = [f"{run_rel}/{name}" for name in finished]
    assert set(_git(project, "check-ignore", "--", *paths).splitlines()) == set(paths)
    _git(project, "add", "-A")
    assert set(_git(project, "ls-files").splitlines()) == trackable_before
    status = _git(project, "status", "--porcelain", "--untracked-files=all")
    assert run_rel not in status
    for name in ("svc", "run", "runs"):
        prefix = f".momotron/plans/{name}/"
        assert prefix + "plan.edn" in trackable_before
        assert any(p.startswith(prefix + "revisions/") and p.endswith(".edn") for p in trackable_before)
        if name != "svc":
            assert prefix + "plan.md" in trackable_before
    assert not any(p.endswith(".notes.json") for p in trackable_before)

    _git(project, "commit", "-q", "-m", "record plan definitions")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(project), str(clone))
    assert set(_git(clone, "ls-files").splitlines()) == trackable_before
    assert not (clone / run_rel).exists()
    copied = tmp_path / "copied run archive"
    shutil.copytree(run_dir, copied, ignore=shutil.ignore_patterns("store"))
    cloned = Momo(clone, tmp_path, _site(pim_binding), fake_acpx)
    code, ver = cloned("graph", "verify", copied)
    assert code == 0 and ver["problems"] == [], ver
    code, res = cloned("graph", "restore", copied, "--dest", tmp_path / "restored")
    assert code == 0 and res["import"]["forked"], res


def test_docs_plans_public_lifecycle_and_explicit_reopen(pim_binding, tmp_path, fake_acpx, git_env):
    project = tmp_path / "checkout"
    project.mkdir()
    _git(project, "init", "-q")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    support = project / ".momotron"
    support.mkdir()
    config = support / "config.json"
    config.write_text(json.dumps({"plans_root": "docs/plans"}))
    momo = Momo(project, tmp_path, _site(pim_binding), fake_acpx, cwd=workspace)

    def ok(*args):
        code, out = momo(*args)
        assert code == 0, out
        return out

    assert ok("init")["plans_root"] == str(project / "docs/plans")
    source = Path(ok("new", "svc")["path"])
    sibling = Path(ok("graph", "new", "other")["path"])
    markdown = source.parent / "notes"
    markdown.mkdir()
    (markdown / "plan.md").write_text("# Planning notes\n")
    expected = [str(sibling), str(source)]
    for args in (("graph", "list"), ("status",)):
        assert [item["path"] for item in ok(*args)["plans"]] == expected
    snapshot = Path(ok("validate", "svc")["revision"])
    assert snapshot.is_relative_to(support / "state")
    code, out = momo("plan", "start", "svc", "--actor", "alice")
    assert code == 10 and out["kind"] == "validation:review" and "warnings" not in out, out
    assert _plan_loop(momo)["state"] == "validated"
    run = ok("resume", "svc")
    run_dir = Path(run["run_dir"])
    assert run_dir.is_relative_to(support / "state")
    assert ok("run", "svc", "--workspace", workspace)["result"] == "completed"
    assert ok("graph", "observe", "svc", "--compact")["all_owners_closed"]
    assert ok("graph", "publish", "svc", "--workspace", workspace, "--refuse-drift")["outcome"] == "completed"
    assert ok("graph", "verify", "svc", "--run", run["run_id"])["problems"] == []
    assert sorted(p.name for p in source.iterdir()) == ["plan.edn"]
    assert sorted(p.name for p in sibling.iterdir()) == ["plan.edn"]
    assert sorted(p.name for p in markdown.iterdir()) == ["plan.md"]
    members = [str(path.relative_to(project)) for path in run_dir.rglob("*") if path.is_file()]
    assert members and set(_git(project, "check-ignore", "--no-index", "--", *members).splitlines()) == set(
        members
    )
    assert not _git(project, "ls-files", "--", str(run_dir))

    config.write_text(json.dumps({"plans_root": "docs/replacement/deep/plans"}))
    ok("init")
    namesake = ok("graph", "new", "svc")["path"]
    assert namesake != str(source) and ok("graph", "show", "svc")["path"] == namesake
    reopened = ok("graph", "resume", source, "--run", run["run_id"])
    assert (
        reopened["run_dir"] == str(run_dir) and reopened["store"]["store_uuid"] == run["store"]["store_uuid"]
    )
    assert ok("graph", "verify", source)["run_dir"] == str(run_dir)


NAME_TEMPLATE = "mplan-{seq}-{hash}-{name}"


def _creation_source(reply, collection, requested, *, generated, seq=None):
    name = reply["plan"]
    if generated:
        match = re.fullmatch(rf"mplan-([0-9]{{3,}})-[a-z0-9]{{5}}-{re.escape(requested)}", name)
        assert match is not None
        if seq is not None:
            assert int(match[1]) == seq
    else:
        assert name == requested
    source = collection / name
    assert Path(reply["path"]) == source and source.is_absolute()
    assert Path(reply["plan_file"]) == source / "plan.edn"
    return source


@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("generated", [False, True])
def test_all_plan_creators_report_the_actual_source(pim_binding, tmp_path, git_env, configured, generated):
    project = tmp_path / "checkout with spaces"
    project.mkdir()
    _git(project, "init", "-q")
    config = project / ".momotron/config.json"
    config.parent.mkdir()
    settings = {"plans_root": "docs/plans"} if configured else {}
    if generated:
        settings["plan_name_template"] = NAME_TEMPLATE
    config.write_text(json.dumps(settings))
    collection = project / settings.get("plans_root", ".momotron/plans")
    momo = Momo(project, tmp_path, _site(pim_binding))
    assert momo("init")[0] == 0

    def create(argv, requested, seq, exit_code):
        code, reply = momo(*argv)
        assert code == exit_code, reply
        source = _creation_source(reply, collection, requested, generated=generated, seq=seq)
        assert shlex.quote(str(source)) in reply["next"]
        return reply, source / "plan.edn"

    repeat = "same.7-plan"
    ordinary, ordinary_file = create(
        ("new", repeat, "--title", "First line\nSecond line", "--objective", "Ship it"), repeat, 1, 0
    )
    ordinary_bytes = ordinary_file.read_bytes()
    assert ordinary_bytes.startswith(b"; title: First line\n; Second line\n; objective: Ship it\n")
    assert f':id "{ordinary["plan"]}"'.encode() in ordinary_bytes

    supplied = tmp_path / "other content.edn"
    custom_bytes = G.EXAMPLE.read_bytes().replace(b"\n", b"\r\n")
    supplied.write_bytes(custom_bytes)
    graph_name = repeat if generated else "graph.2"
    graph, graph_file = create(("graph", "new", graph_name, "--template", supplied), graph_name, 2, 0)
    assert graph_file.read_bytes() == custom_bytes

    start_name = repeat if generated else "start.3"
    start, start_file = create(
        (
            "plan",
            "start",
            start_name,
            "--actor",
            "alice",
            "--title",
            "Start title",
            "--objective",
            "Start goal",
        ),
        start_name,
        3,
        10,
    )
    assert start["started"] == start["run_id"] and start["packet"]["result_path"]
    assert start["attempt"] in start["next"] and start["run_id"] in start["next"]
    assert start_file.read_text().startswith("; title: Start title\n; objective: Start goal\n")
    assert f':id "{start["plan"]}"' in start_file.read_text()
    assert len({ordinary_file, graph_file, start_file}) == 3

    for args in (("graph", "list"), ("status",)):
        code, found = momo(*args)
        assert code == 0 and {p["plan"] for p in found["plans"]} == {
            ordinary["plan"],
            graph["plan"],
            start["plan"],
        }
    if not generated:
        for args in (("new", repeat), ("graph", "new", repeat)):
            code, out = momo(*args)
            assert code == 2 and out["error"]["code"] == "plan-exists", out
    for target in ("./missing", collection / "does-not-exist"):
        code, out = momo("plan", "start", target, "--actor", "alice")
        assert code == 2 and out["error"]["code"] == "plan-not-found", out
    assert ordinary_file.read_bytes() == ordinary_bytes
    assert sorted(path.name for path in collection.iterdir()) == sorted(
        {ordinary["plan"], graph["plan"], start["plan"]}
    )
    counters = list((project / ".git/momotron/allocations").glob("*.seq"))
    assert [path.read_text() for path in counters] == (["3\n"] if generated else [])


def test_generated_plan_reopens_and_completes_through_public_commands(
    pim_binding, tmp_path, fake_acpx, git_env
):
    project = tmp_path / "source"
    project.mkdir()
    _git(project, "init", "-q")
    workspace = tmp_path / "target"
    workspace.mkdir()
    momo = Momo(project, tmp_path, _site(pim_binding), fake_acpx)
    assert momo("init")[0] == 0
    config = project / ".momotron/config.json"
    settings = {"plans_root": "docs/plans"}
    config.write_text(json.dumps(settings))

    def ok(*args):
        code, reply = momo(*args)
        assert code == 0, reply
        return reply

    ok("init")
    plain = ok("new", "plain")
    settings["plan_name_template"] = NAME_TEMPLATE
    config.write_text(json.dumps(settings))
    created = ok("new", "svc")
    plan = created["plan"]
    source = _creation_source(created, project / "docs/plans", "svc", generated=True, seq=1)
    assert f':id "{plan}"' in (source / "plan.edn").read_text()
    (counter,) = (project / ".git/momotron/allocations").glob("*.seq")
    for target in (plan, source):
        assert ok("graph", "show", target)["path"] == str(source)
        assert ok("status", target)["path"] == str(source)
        validated = ok("graph", "validate", target)
        assert validated["plan"] == plan and validated["revision"] == ok("validate", target)["revision"]
    assert ok("status", "plain")["path"] == plain["path"]
    code, legacy = momo("plan", "start", "plain", "--actor", "alice")
    assert code == 10 and legacy["plan"] == "plain" and legacy["plan_file"] == plain["plan_file"]

    code, started = momo("plan", "start", plan, "--actor", "alice")
    assert code == 10 and started["started"] == started["run_id"]
    code, ongoing = momo("plan", "start", source, "--actor", "alice", "--title", "Ignored for existing plan")
    assert code == 10 and ongoing["started"] is None and ongoing["run_id"] == started["run_id"]
    assert ongoing["attempt"] == started["attempt"] and ongoing["plan_file"] == started["plan_file"]
    assert "Ignored for existing plan" not in (source / "plan.edn").read_text()
    packet = ongoing["packet"]
    Path(packet["result_path"]).write_text(json.dumps(reviewer(packet)))
    submit = shlex.split(ongoing["next"].split("`")[1])
    assert submit[0] == "momotron"
    ok(*submit[1:])
    assert _plan_loop(momo, plan=plan)["state"] == "validated"
    resume = ok("resume", plan)
    run_dir = Path(resume["run_dir"])
    assert run_dir.is_relative_to(project / ".momotron/state")
    assert ok("run", plan, "--workspace", workspace)["result"] == "completed"
    assert ok("graph", "publish", plan, "--workspace", workspace, "--refuse-drift")["outcome"] == "completed"
    assert ok("graph", "verify", run_dir)["problems"] == []

    settings["plans_root"] = "elsewhere/plans"
    config.write_text(json.dumps(settings))
    ok("init")
    assert momo("status", plan)[1]["error"]["code"] == "plan-not-found"
    assert ok("graph", "show", source)["path"] == str(source)
    assert ok("resume", source)["run_dir"] == str(run_dir)
    _, reopened = momo("plan", "start", source, "--actor", "alice")
    assert reopened["started"] is None and reopened["run_id"] == started["run_id"]
    assert reopened["plan_file"] == created["plan_file"]
    assert counter.read_text() == "1\n"
    assert list(counter.parent.glob("*.seq")) == [counter]
    assert _git(project, "check-ignore", "--no-index", str(run_dir / "run.json")).strip()
    assert not _git(project, "ls-files", "--", str(run_dir))


def test_linked_worktrees_coordinate_all_public_creators(pim_binding, tmp_path, git_env):
    primary = tmp_path / "primary"
    primary.mkdir()
    linked = tmp_path / "linked checkout"
    _git(primary, "init", "-q")
    _git(primary, "commit", "--allow-empty", "-qm", "base")
    _git(primary, "worktree", "add", "--detach", str(linked), "HEAD")
    roots = [primary, linked]
    clients = []
    for project in roots:
        momo = Momo(project, tmp_path, _site(pim_binding))
        assert momo("init")[0] == 0
        (project / ".momotron/config.json").write_text(json.dumps({"plan_name_template": NAME_TEMPLATE}))
        clients.append(momo)

    args = [("new", "shared"), ("graph", "new", "shared"), ("plan", "start", "shared", "--actor", "alice")]
    start = Barrier(len(roots) * len(args))

    def create(momo, argv):
        start.wait(timeout=20)
        return momo(*argv)

    with ThreadPoolExecutor(max_workers=start.parties) as pool:
        pending = [(momo.project, pool.submit(create, momo, argv), argv) for momo in clients for argv in args]
        names = []
        for project, task, argv in pending:
            code, out = task.result(timeout=90)
            assert code == (10 if argv[0] == "plan" else 0), out
            source = _creation_source(out, project / ".momotron/plans", "shared", generated=True)
            names.append(source.name)
            assert (source / "plan.edn").is_file()
            if argv[0] == "plan":
                assert (source / "run" / out["run_id"] / "run.json").is_file()
    assert {int(name.split("-")[1]) for name in names} == set(range(1, len(names) + 1))
    (counter,) = (primary / ".git/momotron/allocations").glob("*.seq")
    assert counter.read_text() == f"{len(names)}\n"


def test_retains_historical_archive_in_primary_linked_checkout(pim_binding, tmp_path, fake_acpx, git_env):
    primary, momo = _git_project(tmp_path, pim_binding, fake_acpx, "edn")
    _git(primary, "add", "--", ".gitignore", ".momotron/.gitignore", ".momotron/config.json")
    _git(primary, "commit", "-qm", "shared project settings")
    delivery = tmp_path / "delivery"
    _git(primary, "worktree", "add", "--detach", str(delivery), "HEAD")
    relative = Path(".momotron/plans/archive-index/runs/20261216-01")
    source = delivery / relative
    shutil.copytree(ROOT / relative, source, ignore=shutil.ignore_patterns("store"))
    delivery_cli = Momo(delivery, tmp_path, _site(pim_binding), fake_acpx)
    code, verified = delivery_cli("graph", "verify", source)
    assert code == 0 and verified["problems"] == [], verified
    target = primary / relative.parent.parent / "run" / relative.name
    original = {p.relative_to(source): G.sha256_file(p) for p in source.rglob("*") if p.is_file()}
    assert original and ":runs/" in (source / "run.json").read_text()

    def check_ignored(paths):
        assert not _git(primary, "ls-files", "--", str(target))
        assert set(_git(primary, "check-ignore", "--no-index", "--", *paths).splitlines()) == set(paths)

    def retain():
        check_ignored([str(target) + "/"])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target)  # Exclusive destination, including on a retry.
        check_ignored([str(target / p) for p in original])
        code, result = momo("graph", "verify", target)
        assert code == 0 and result["problems"] == [], result

    retain()
    with pytest.raises(FileExistsError):
        retain()
    for directory in (source, target):
        assert {
            p.relative_to(directory): G.sha256_file(p) for p in directory.rglob("*") if p.is_file()
        } == original
    _git(primary, "worktree", "remove", str(delivery))
    assert not delivery.exists() and not _git(primary, "ls-files", "--", str(target))
    assert momo("graph", "verify", target)[0] == 0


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
def test_run_creation_warns_when_an_authored_negation_exposes_state(
    pim_binding, tmp_path, fake_acpx, git_env
):
    project, momo = _git_project(tmp_path, pim_binding, fake_acpx, "edn")
    root_ignore = project / ".gitignore"
    root_ignore.write_text("run/\n")
    assert momo("new", "svc")[0] == 0
    code, out = momo("graph", "start", "svc")
    assert code == 0 and "warnings" not in out, out
    assert root_ignore.read_text() == "run/\n"
    root_ignore.write_text("# authored\n")
    internal = project / ".momotron/.gitignore"
    protected = internal.read_text()
    authored = "!/plans/svc/run/\n"
    internal.write_text(protected + authored)
    code, out = momo("graph", "rerun", "svc")
    assert code == 0 and len(out["warnings"]) == 1, out
    assert "Git can see local run state" in out["warnings"][0] and out["run_dir"] in out["warnings"][0]
    assert momo("init")[1]["updated"] == [] and internal.read_text() == protected + authored
    internal.write_text(protected)
    code, out = momo("graph", "rerun", "svc")
    assert code == 0 and "warnings" not in out, out
