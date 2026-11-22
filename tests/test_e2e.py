"""End-to-end certification through the CLI as separate processes (REQ-MOMO-012).

One plan exercises: catalog review with a rejection → revision → fresh review → approval;
a research subprocess with a citation check; a script step in a bound target checkout; a
session that dies holding a claim (fresh-session resume); an interrupted background acpx run;
and offline relocation of the bundle with the original project, config and cache gone.
"""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml
from conftest import SKILL, Momo, record_evidence

pytestmark = [pytest.mark.req("REQ-MOMO-012"), pytest.mark.slow]
FIX = Path(__file__).parent / "fixtures"
BUILD = """import json, os, pathlib
pathlib.Path("BUILT.txt").write_text("built by momotron\\n")
json.dump({"status": "succeeded", "summary": "built", "outputs": {"file": "BUILT.txt"}},
          open(os.environ["MOMOTRON_RESULT"], "w"))
"""


def plan_yaml(pid):
    return {
        "schema_version": 1,
        "id": pid,
        "type": "Plan",
        "okf_spec": "MOMOTRON-PLAN",
        "title": "End-to-end",
        "objective": "Research, build in the target, write up, release.",
        "motivation": "certify momotron",
        "review_process": "planning-review",
        "bindings": {"repo": {"description": "target checkout"}},
        "epics": [{"id": "e1", "title": "Deliver"}],
        "steps": [
            {
                "id": "research",
                "epic": "e1",
                "title": "Research",
                "type": "process",
                "process": "research",
                "params": {"question": "Which approach?", "min_sources": 2},
            },
            {
                "id": "build",
                "epic": "e1",
                "title": "Build",
                "type": "task",
                "depends_on": ["research"],
                "description": "Build in the target.",
                "executor": {
                    "kind": "script",
                    "argv": ["{python}", "{bundle}/plan-assets/build.py"],
                    "cwd": "repo",
                },
                "checks": [{"name": "built", "argv": ["test", "-f", "BUILT.txt"]}],
            },
            {
                "id": "write-up",
                "epic": "e1",
                "title": "Write up",
                "type": "task",
                "depends_on": ["build"],
                "description": "Summarize.",
                "executor": {"kind": "agent", "role": "worker", "adapter": "acpx"},
                "checks": [{"name": "summary", "argv": ["test", "-s", "{artifacts}/summary.md"]}],
            },
            {"id": "release", "epic": "e1", "title": "Release", "type": "gate", "depends_on": ["write-up"]},
        ],
        "criteria": [{"id": "c1", "text": "Write-up exists", "verified_by": ["write-up"]}],
    }


class Worker:
    """The 'agent' doing current-session nodes, from the packet alone."""

    def __init__(self):
        self.verdict = "revise"
        self.seen = []

    def __call__(self, p):
        nid = p["node"]["id"]
        self.seen.append(nid)
        art = Path(p["artifact_dir"])
        bundle = Path(p["bundle"])
        if nid == "review/red-team":
            rel = f"reviews/red-team-{len(self.seen)}.md"
            (bundle / rel).write_text(
                "---\ntype: Review\nokf_spec: MOMOTRON-PLAN\ndescription: r\n---\n# Red team\n"
            )
            return {"status": "succeeded", "outputs": {"route": self.verdict, "review": rel}}
        if nid == "research/retrieve":
            (art / "sources.json").write_text(
                json.dumps([{"id": 1, "locator": "a"}, {"id": 2, "locator": "b"}])
            )
        if nid == "research/critique":
            return {"status": "succeeded", "outputs": {"route": "accept"}}
        if nid == "research/package":
            assert p["dependency_outputs"]["research/retrieve"]["artifact_dir"]
            (art / "report.md").write_text("Answer [1] and [2].\n\n## Sources\n- [1] a\n- [2] b\n")
            return {"status": "succeeded", "outputs": {"report": "report.md"}, "artifacts": ["report.md"]}
        return {"status": "succeeded", "summary": f"did {nid}"}


def work_loop(momo, plan, worker, *extra, stop_at=None):
    """Run; satisfy every current-session handoff; return the first non-handoff envelope."""
    while True:
        code, out = momo("run", plan, *extra)
        if code != 10 or not out.get("attempt"):
            return code, out
        packet = json.loads(Path(out["packet_path"]).read_text())
        if stop_at and packet["node"]["id"] == stop_at:
            return code, out
        Path(packet["result_path"]).write_text(json.dumps(worker(packet)))
        momo("submit", plan, "--attempt", out["attempt"], expect=0)


def wait_for(pred, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.1)
    return False


def test_full_lifecycle(tmp_path):
    proj, repo, bin_dir = tmp_path / "proj", tmp_path / "repo", tmp_path / "bin"
    for d in (proj, repo, bin_dir):
        d.mkdir()
    for d in (proj, repo):
        subprocess.run(["git", "init", "-q", str(d)], check=True)
    acpx = bin_dir / "acpx"
    acpx.write_text(
        f"#!{sys.executable}\nimport runpy\nrunpy.run_path({str(FIX / 'fake_acpx.py')!r}, run_name='__main__')\n"
    )
    acpx.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONPATH")}
    env.update(
        XDG_CONFIG_HOME=str(tmp_path / "xdg"),
        PATH=f"{bin_dir}:{env['PATH']}",
        FAKE_ACPX_LOG=str(tmp_path / "acpx.log"),
        FAKE_ACPX_MODE="crash",
    )
    momo = Momo(SKILL / "scripts" / "momotron.py", proj, env)
    worker = Worker()
    evidence = {}

    # ---- scope + draft + freeze
    momo("init", "--engine", "yaml", expect=0)
    momo("new", "e2e", "--title", "End-to-end", "--objective", "x", expect=0)
    b = proj / "Momotron" / "e2e"
    (b / "plan.yaml").write_text(yaml.safe_dump(plan_yaml("e2e"), sort_keys=False))
    (b / "plan-assets/build.py").write_text(BUILD)
    momo("freeze", "e2e", expect=0)
    momo("validate", "e2e", expect=0)

    # ---- review 1: rejected via red-team "revise"
    momo("review", "start", "e2e", "--actor", "alice", expect=0)
    code, out = work_loop(momo, "e2e", worker)
    assert code == 11 and out["review_outcome"] == "revision-required", out
    assert worker.seen == ["review/red-team", "review/revise"]
    assert momo("claim", "e2e", "--node", "build")[1]["error"]["code"] == "not-approved"

    # ---- revise → new candidate → review 2 → approval
    (b / "references/request.md").write_text("Research, build, write up, release.\n")
    doc = yaml.safe_load((b / "plan.yaml").read_text())
    doc["steps"][2]["description"] = "Summarize the build for the release notes."
    (b / "plan.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    momo("freeze", "e2e", expect=0)
    worker.verdict = "pass"
    momo("review", "start", "e2e", "--actor", "alice", expect=0)
    code, out = work_loop(momo, "e2e", worker)
    assert code == 11 and out["gates"] == ["review/approval"], out
    momo("approve", "e2e", "--actor", "alice", "--evidence", "review-2 passed", expect=0)
    _, st = momo("status", "e2e", expect=0)
    assert st["approval"]["state"] == "current" and st["approval"]["approval"]["review_run"] == "review-2"
    evidence["review_runs"] = 2

    # ---- a session dies holding a claim; a fresh session resumes
    code, out = momo("run", "e2e", "--bind", f"repo={repo}")
    assert code == 10 and out["node"] == "research/retrieve"
    dead_attempt = out["attempt"]
    code, out = momo("resume", "e2e")  # new process, no memory of the dead session
    assert code == 11 and out["actions"][0] == {
        "attempt": dead_attempt,
        "action": "interrupted",
        "reason": "no result and no live dispatch after interruption",
    }
    momo(
        "recover",
        "e2e",
        "--attempt",
        dead_attempt,
        "--action",
        "retry",
        "--actor",
        "alice",
        "--evidence",
        "session crashed before doing anything",
        expect=0,
    )

    # ---- research subprocess + script in the bound target; background acpx run crashes
    code, out = work_loop(momo, "e2e", worker)
    assert code == 12 and out["node"] == "write-up", out
    assert (repo / "BUILT.txt").read_text() == "built by momotron\n"
    state = json.loads((b / "execution/state.json").read_text())
    assert state["bindings"] == {"repo": str(repo.resolve())}
    assert str(repo) not in (b / "plan.yaml").read_text()
    pkg = state["runs"]["product"]["nodes"]["research/package"]
    assert (
        pkg["state"] == "succeeded"
        and state["runs"]["product"]["nodes"]["research/refine"]["state"] == "skipped"
    )
    pkg_attempt = state["attempts"][pkg["attempts"][-1]]
    assert pkg_attempt["checks"][0]["passed"] and "ok: 2 sources" in pkg_attempt["checks"][0]["output"]
    pid = state["attempts"]["product:write-up#1"]["receipt"]["pid"]
    assert wait_for(lambda: subprocess.run(["kill", "-0", str(pid)], capture_output=True).returncode != 0)
    code, out = momo("run", "e2e")
    assert code == 11 and out["blocked"] == ["write-up"], out
    prompts = [ln for ln in (tmp_path / "acpx.log").read_text().splitlines() if '"prompt"' in ln]
    assert len(prompts) == 1  # never auto-retried
    momo(
        "recover",
        "e2e",
        "--attempt",
        "product:write-up#1",
        "--action",
        "retry",
        "--actor",
        "alice",
        "--evidence",
        "acpx session crashed; no side effects",
        expect=0,
    )
    momo.env = dict(env, FAKE_ACPX_MODE="succeed")
    code, out = momo("run", "e2e")
    assert code == 12 and out["attempt"] == "product:write-up#2"
    assert wait_for(lambda: (b / "execution/attempts/product@write-up#2/result.json").is_file())
    time.sleep(0.3)
    code, out = momo("run", "e2e")
    assert code == 11 and out["gates"] == ["release"], out

    # ---- relocate: original project, config, cache and source tree are gone; run offline
    moved = tmp_path / "elsewhere" / "e2e"
    shutil.copytree(b, moved)
    digest = st["digest"]
    shutil.rmtree(proj)
    shutil.rmtree(tmp_path / "xdg", ignore_errors=True)
    off = Momo(
        SKILL / "scripts" / "momotron.py",
        moved.parent,
        dict(env, XDG_CONFIG_HOME=str(tmp_path / "fresh-xdg")),
        offline=True,
    )
    _, st2 = off("status", moved, expect=0)
    assert st2["digest"] == digest and st2["approval"]["state"] == "current"
    off("validate", moved, expect=0)
    off(
        "gate",
        moved,
        "--node",
        "release",
        "--outcome",
        "approve",
        "--actor",
        "alice",
        "--evidence",
        "ready to ship",
        expect=0,
    )
    code, out = off("run", moved)
    assert code == 0 and out["result"] == "completed", out
    _, rendered = off("render", moved, expect=0)
    assert Path(rendered["html"]).is_file()
    final = json.loads((moved / "execution/state.json").read_text())
    evidence.update(
        cli_calls=momo.calls + off.calls,
        attempts=len(final["attempts"]),
        product_nodes={k: v["state"] for k, v in final["runs"]["product"]["nodes"].items()},
        relocated_offline=True,
    )
    record_evidence("e2e", evidence)


def test_planning_lifecycle_through_the_cli(tmp_path):
    """REQ-MOMO-014 via separate CLI processes: objective-only start, a durable question, scope
    gate, staged draft, runner publication, human review start, revision round, authorized
    review, designated approval, product completion and a relocated status check."""
    proj = tmp_path / "proj"
    proj.mkdir()
    subprocess.run(["git", "init", "-q", str(proj)], check=True)
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONPATH")}
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")
    momo = Momo(SKILL / "scripts" / "momotron.py", proj, env)
    state = {"verdict": "revise", "asked": False}

    def agent(p):
        nid = p["node"]["id"]
        if nid == "planning/scope/scope" and not state["asked"]:
            state["asked"] = True
            return {"status": "succeeded", "outputs": {"questions": ["Which platform?"]}}
        if p.get("candidate_dir"):
            d = Path(p["candidate_dir"])
            doc = yaml.safe_load((d / "plan.yaml").read_text())
            n = 1 if nid.startswith("planning/") else 2
            doc["steps"] = [
                {
                    "id": f"s{i}",
                    "title": f"step {i}",
                    "type": "task",
                    "executor": {"kind": "agent", "role": "worker"},
                    "checks": [{"argv": ["true"]}],
                }
                for i in range(1, n + 1)
            ]
            (d / "plan.yaml").write_text(yaml.safe_dump(doc))
        if nid == "review/red-team":
            return {"status": "succeeded", "outputs": {"route": state["verdict"]}}
        return {"status": "succeeded", "summary": f"did {nid}"}

    momo("init", "--engine", "yaml", expect=0)
    _, out = momo(
        "plan",
        "start",
        "pl",
        "--objective",
        "Plan from an objective",
        "--request",
        "Please plan this.",
        "--actor",
        "alice",
        expect=0,
    )
    assert out["phase"] == "planning" and out["run"] == "planning-1"
    b = proj / "Momotron" / "pl"
    assert (b / "references/request.md").read_text() == "Please plan this."  # verbatim
    code, out = work_loop(momo, "pl", agent)
    assert code == 11 and out["questions"] == [
        {"id": "q1", "node": "planning/scope/scope", "text": "Which platform?"}
    ], out
    momo("plan", "answer", "pl", "--question", "q1", "--text", "Linux", "--actor", "agent", expect=2)
    momo("plan", "answer", "pl", "--question", "q1", "--text", "Linux", "--actor", "alice", expect=0)
    code, out = work_loop(momo, "pl", agent)
    assert code == 11 and out["gates"] == ["planning/scope/scope-approval"], out
    momo(
        "gate",
        "pl",
        "--node",
        "planning/scope/scope-approval",
        "--outcome",
        "approve",
        "--actor",
        "alice",
        "--evidence",
        "scope ok",
        expect=0,
    )
    code, out = work_loop(momo, "pl", agent)
    assert code == 11 and out["review_handoff"] == ["planning/review/review"], out
    _, st = momo("status", "pl", expect=0)
    assert st["approval"]["state"] == "none" and st["planning"]["candidate"]["revision"] == 1
    momo("review", "start", "pl", "--actor", "alice", expect=0)
    code, out = work_loop(momo, "pl", agent)  # review 1: red-team says revise → revision round
    _, ps = momo("plan", "status", "pl", expect=0)
    assert ps["planning"]["rounds"][0]["outcome"] == "revision-requested", ps
    assert ps["planning"]["remaining_revision_rounds"] == 2
    momo("plan", "authorize", "pl", "--actor", "alice", "--evidence", "review rounds may start", expect=0)
    state["verdict"] = "pass"
    code, out = work_loop(momo, "pl", agent)
    assert code == 11 and out["phase"] == "review" and out["gates"] == ["review/approval"], out
    momo("approve", "pl", "--actor", "alice", "--evidence", "revision 2 is good", expect=0)
    _, st = momo("status", "pl", expect=0)
    assert st["approval"]["approval"]["candidate_revision"] == 2
    assert (
        st["planning"]["status"] == "approved"
        and len(yaml.safe_load((b / "plan.yaml").read_text())["steps"]) == 2
    )
    code, out = work_loop(momo, "pl", agent)
    assert code == 0 and out["phase"] == "product", out
    _, rendered = momo("render", "pl", expect=0)
    html = Path(rendered["html"]).read_text()
    assert 'id="graph-planning"' in html and 'id="graph-revision"' in html
    moved = tmp_path / "moved" / "pl"
    shutil.copytree(b, moved)
    shutil.rmtree(proj)
    off = Momo(
        SKILL / "scripts" / "momotron.py", moved.parent, dict(env, XDG_CONFIG_HOME=str(tmp_path / "x2"))
    )
    off("validate", moved, expect=0)
    _, st2 = off("status", moved, expect=0)
    assert st2["planning"]["workflow_intact"] and st2["approval"]["state"] == "current"
    record_evidence(
        "e2e-planning",
        {
            "cli_calls": momo.calls + off.calls,
            "rounds": [r["outcome"] for r in st2["planning"]["rounds"]],
            "candidate_revisions": st2["planning"]["candidate_revisions"],
        },
    )
