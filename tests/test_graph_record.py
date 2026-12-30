# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""momotron-graph-runtime `record`: publish a finished run (terminal record, export at a terminal
head, verified artifact index, result.edn last), move it to a fresh checkout, verify and trace it
offline, restore it under a fresh owner, detect missing artifacts. Real pim binding."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import unicodedata
import urllib.parse
from pathlib import Path
from typing import Any

import pytest
from momotron_lib import config as C
from momotron_lib import graph_execute as X
from momotron_lib import graph_layout as G
from momotron_lib import graph_paths as paths
from momotron_lib import graph_planning as P
from momotron_lib import graph_record as R
from momotron_lib import graph_rewrites as rewrites
from momotron_lib import skill_root
from momotron_lib.errors import MomoError
from test_graph_execute import DOCS_MAY, EPIC_ADR, Worker, _format_policy
from test_graph_execute import _x as _xcli
from test_graph_layout import _owners, no_leaked_owners  # noqa: F401 - owner hygiene
from test_graph_planning import AGENTS, RESEARCH_AGENTS, drive
from test_graph_policy import policy
from test_worktree_identity import linked  # noqa: F401

pytestmark = [pytest.mark.pim, pytest.mark.req("REQ-MOMO-019")]

TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


class LeakyWorker(Worker):
    """Puts a fake credential into its artifact and its attempt log."""

    def __call__(self, packet):
        out = super().__call__(packet)
        if not packet.get("hook") and out["status"] == "succeeded":
            ws = Path(packet["workspace"])
            with open(ws / f"{packet['owner']}.txt", "a") as fh:
                fh.write(f"deploy with token={TOKEN}\n")
            log = Path(packet["result_path"]).parent / "worker.log"
            log.write_text(f"worker used GITHUB_TOKEN {TOKEN}\n")
        return out


def _cli(tmp_path, pl, fake, verb, *args, env=None) -> tuple[int, Any]:
    return _xcli(tmp_path, pl, fake, verb, *args, env=env)


def _archive_cli(tmp_path, pl, verb, target: Path, *args) -> tuple[int, Any]:
    """`graph inspect|verify|restore <run dir>` in a new process, from an unrelated directory."""
    import sys

    from test_graph_layout import ENTRY, _env

    site = Path(pl.pim.__file__).resolve().parents[1]
    p = subprocess.run(
        [sys.executable, str(ENTRY), "graph", verb, str(target), *map(str, args)],
        capture_output=True,
        text=True,
        env=_env(tmp_path, site),
        cwd=str(tmp_path),
        timeout=600,
    )
    try:
        return p.returncode, json.loads(p.stdout)
    except ValueError:
        return p.returncode, {"stdout": p.stdout[-2000:], "stderr": p.stderr[-2000:]}


def _strip(trace: dict) -> list:
    return trace["epics"]


BACKENDS = pytest.mark.parametrize("backend", ["edn", "ladybug"])


def credential_worker(packet):
    result: dict[str, Any] = LeakyWorker()(packet)
    if packet.get("hook"):
        # Suspected credentials survive ingress so this evidence is rewritten at publish.
        result["outputs"]["evidence"] = ["password = example-only"]
    return result


@BACKENDS
def test_publish_verifies_rewritten_hook_evidence_before_result(setup, workspace, tmp_path, backend):
    pl = setup(backend=backend)
    assert X.Controller(pl, workspace, credential_worker).run_loop()["result"] == "completed"
    assert R.Recorder(pl, workspace).publish()["result"] == "ok"
    for trace in (
        R.verify(pl.run.path, offline_pim=pl.pim)["trace"],
        R.inspect(pl.run.path, pl.pim)["provenance"],
        R.restore(pl.run.path, tmp_path / "restore rewritten", pl.pim)["provenance"],
    ):
        evidence = [h["evidence"] for epic in trace["epics"] for h in epic["hooks"]]
        assert evidence and all(e["ok"] and e["rewritten"] for e in evidence)


@BACKENDS
def test_publication_retry_preserves_original_digests_and_snapshot_copies(
    setup, workspace, backend, monkeypatch
):
    pl = setup(backend=backend)
    ctl = X.Controller(pl, workspace, credential_worker)
    assert ctl.run_loop()["result"] == "completed"
    run = pl.run.path
    hook_files = {
        f.relative_to(run).as_posix(): G.sha256_file(f) for f in run.glob("artifacts/hooks/**/evidence.json")
    }
    assert hook_files
    recorder = R.Recorder(pl, workspace)

    def fail(snapshot):
        raise MomoError("evidence-ignored", "test failure after rewrites")

    with monkeypatch.context() as fault:
        fault.setattr(recorder, "_index", fail)
        with pytest.raises(MomoError, match="test failure after rewrites"):
            recorder.publish()
    assert (run / rewrites.STAGE).is_file()
    assert not recorder.terminal_nodes()
    snap = run / "artifacts/workspace/t1.txt"
    assert snap.is_file()
    post_rewrite = snap.read_bytes(), snap.stat().st_mtime_ns

    # Re-finishing a succeeded hook after a refused publish reuses its original reference.
    for sealed in ctl.pol.sealed_hooks("e1"):
        invocation = ctl.pol.hook_invocation(sealed)
        before = ctl.pl._h(ctl.pol.plan_ns).ref_list({"node": sealed["owner_id"]})
        assert invocation is not None
        ctl.pol.finish_hook(sealed, invocation)
        assert ctl.pl._h(ctl.pol.plan_ns).ref_list({"node": sealed["owner_id"]}) == before

    assert R.Recorder(pl).publish()["result"] == "ok"
    index = json.loads((run / R.INDEX_REL).read_text())
    result = R.read_edn((run / R.RESULT_FILE).read_text())
    assert index["redactions"] == result["redactions"]
    assert hook_files.items() <= {r["path"]: r["original_sha256"] for r in index["redactions"]}.items()
    assert any(
        e["path"] == "t1.txt" and e["copied"] == "artifacts/workspace/t1.txt" for e in index["workspace"]
    )
    assert (snap.read_bytes(), snap.stat().st_mtime_ns) == post_rewrite
    assert not (run / rewrites.STAGE).exists()
    assert not any(e["path"] == rewrites.STAGE for e in index["excluded"])


def test_provenance_verifies_a_rewritten_research_artifact(setup, workspace):
    pl = setup()
    pl.research("What latency budget is realistic?")

    def publish(packet):
        reply = RESEARCH_AGENTS["research:publish"](packet)
        reply["outputs"]["report"] += "\nSynthetic assignment: password = example-only"
        return reply

    assert drive(pl, {**AGENTS, **RESEARCH_AGENTS, "research:publish": publish})["state"] == "validated"
    assert X.Controller(pl, workspace, Worker()).run_loop()["result"] == "completed"
    assert R.Recorder(pl, workspace).publish()["result"] == "ok"
    report = next(e for e in pl.provenance()["revisions"][0]["evidence"] if e["file"].endswith("/report.md"))
    assert report["verified"] and report["rewritten"]


@BACKENDS
@pytest.mark.parametrize("mode", ["native", "agent"])
def test_publish_paths_from_copied_skill_and_acpx_logs(
    pim_binding, tmp_path, fake_acpx, monkeypatch, backend, mode
):
    import test_graph_execute as execute_tests
    from conftest import SKILL

    project = tmp_path / "portable-Élan project"
    home = tmp_path / "portable-unique-home"
    workspace = tmp_path / "portable-external-workspace"
    skill = tmp_path / "portable-unique-skill-parent" / "momotron"
    python = tmp_path / "portable-other-python"
    python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    python.chmod(0o755)
    for folder in (project, home, workspace):
        folder.mkdir()
    shutil.copytree(SKILL, skill, ignore=shutil.ignore_patterns("__pycache__", ".lsp", ".clj-kondo"))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(paths, "skill_root", lambda: skill)
    monkeypatch.setattr(G, "GRAPH_DIR", skill / "graph")
    monkeypatch.setattr(execute_tests, "ENTRY", skill / "scripts/momotron.py")
    (project / ".momotron").mkdir()
    (project / ".momotron/config.json").write_text(json.dumps({"plans_root": "docs/design/v2/plans"}))
    project_alias = tmp_path / "portable-project-alias"
    project_alias.symlink_to(project, target_is_directory=True)
    workspace_alias = tmp_path / "portable-workspace-alias"
    workspace_alias.symlink_to(workspace, target_is_directory=True)
    created = G.create_plan(project_alias, "portable")
    plan_alias = tmp_path / "portable-plan-alias"
    plan_alias.symlink_to(created.path, target_is_directory=True)
    pd = G.locate(project_alias, plan_alias)
    pd.plan_file.write_text(
        '(pim {:format :pim/document :version 1 :role :definition :id "portable"}'
        ' (namespace work {:app issue} (issue t1 {:title "Work"})))\n'
    )
    run = pd.run(G.start(pd, pim_binding, backend=backend)["run_id"])
    with G.open_run_store(pim_binding, run) as store:
        pl = P.Planner(run, pim_binding, store)
        assert drive(pl, AGENTS)["state"] == "validated"
        code, result = _cli(
            tmp_path,
            pl,
            fake_acpx,
            "execute",
            "--controller",
            mode,
            "--wait",
            "--workspace",
            workspace_alias,
            env={"FAKE_GRAPH_ECHO_PATHS": "1", "MOMOTRON_PYTHON": str(python)},
        )
        assert code == 0 and result["result"] == "completed", result
        if mode == "agent":
            acpx_log = next(run.path.glob("controller/*/acpx.log"))
            assert str(project) in acpx_log.read_text()
        else:
            assert result["receipt"]["mode"] == "native" and list(
                run.path.glob("attempts/*/worker-completion.json")
            )
            assert not (run.path / "sessions/controller.json").exists()
        worker_log = next(f for f in run.path.glob("attempts/*/worker.log") if f.is_file())
        samples = [str(home), str(skill), str(workspace), str(python), str(plan_alias), str(pd.state_base)]
        samples.extend((str(project_alias / pd.state_base.relative_to(project)), str(workspace_alias)))
        if platform.system() == "Darwin":
            samples.append(unicodedata.normalize("NFD", str(project).upper()))
        samples.extend(
            (json.dumps(str(project)).replace("/", r"\/"), urllib.parse.quote(str(project), safe=""))
        )
        with worker_log.open("a") as log:
            log.write("\n" + "\n".join(samples) + "\n")
        code, published = _cli(tmp_path, pl, fake_acpx, "publish")
        assert code == 0 and published["absolute_paths"] == [], published
        index = json.loads((run.path / R.INDEX_REL).read_text())
        assert any(e["tokens"].get("workspace") for e in index["redactions"] if e["kind"] == "path")
        assert any(e["tokens"].get("python") for e in index["redactions"] if e["kind"] == "path")
        names = (
            project.name,
            home.name,
            skill.parent.name,
            workspace.name,
            project_alias.name,
            plan_alias.name,
            workspace_alias.name,
            pd.state_base.name,
        )
        forbidden = set(names)
        for name in names:
            for form in ("NFC", "NFD"):
                spelling = unicodedata.normalize(form, name)
                forbidden.update(
                    (spelling, json.dumps(spelling)[1:-1], urllib.parse.quote(spelling, safe=""))
                )
        for rel in {f["dsn"][5:] for f in index["files"]} | {
            R.GRAPH_FILE,
            R.INDEX_REL,
            R.RESULT_FILE,
            R.ARCHIVE_FILE,
        }:
            text = (run.path / rel).read_text(errors="ignore").casefold()
            assert not any(name.casefold() in text for name in forbidden), rel

        moved = tmp_path / "copied portable record"
        shutil.copytree(run.path, moved, ignore=shutil.ignore_patterns("store"))
        for verb, options in (
            ("verify", ()),
            ("inspect", ()),
            ("restore", ("--dest", tmp_path / "restored")),
        ):
            code, record = _archive_cli(tmp_path, pl, verb, moved, *options)
            assert code == 0 and record["result"] == "ok", record


@BACKENDS
def test_publish_reports_journal_evidence_and_sibling_paths(setup, workspace, tmp_path, monkeypatch, backend):
    home = tmp_path / "other-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    formatter = (
        "from pathlib import Path; import sys; "
        "path = Path(sys.argv[1]); assert not path.is_absolute(); "
        "path.write_text(path.read_text() + 'formatted\\n')"
    )
    pol = _format_policy(tmp_path, command=[sys.executable, "-c", formatter], match=("t1.txt",))
    pl = setup(pol=pol, backend=backend)
    run, project = pl.run.path, pl.run.plan.path.parents[2]
    sibling = project.with_name(project.name + "-sibling")
    worker = Worker()

    def leak(packet):
        reply: dict[str, Any] = worker(packet)
        if packet["owner"] == "t1":
            artifact = Path(packet["workspace"]) / "t1.txt"
            artifact.write_text(f"artifact contains {project}/src\n")
            reply["summary"] = f"worked in {project}"
            reply["outputs"]["artifacts"] = [str(artifact)]
            Path(packet["result_path"]).with_name("worker.log").write_text(f"checked {sibling}/src\n")
        return reply

    assert X.Controller(pl, workspace, leak).run_loop()["result"] == "completed"
    evidence = run / "evidence" / "note.txt"
    evidence.parent.mkdir()
    evidence.write_text(f"operator file {home}/report.txt\n")
    out = R.Recorder(pl, workspace).publish()
    index = json.loads((run / R.INDEX_REL).read_text())
    result = R.read_edn((run / R.RESULT_FILE).read_text())
    assert result["absolute_paths"] == out["absolute_paths"]
    assert len([e for e in out["absolute_paths"] if e["path"] == R.GRAPH_FILE]) == 1
    assert all(e["path"] != R.GRAPH_FILE for e in index["absolute_paths"])
    assert {"path": "evidence/note.txt", "kind": "home", "count": 1} in index["absolute_paths"]
    assert evidence.read_text() == f"operator file {home}/report.txt\n"
    assert str(sibling) in next(run.glob("attempts/*/worker.log")).read_text()
    archived = run / "artifacts/workspace/t1.txt"
    assert archived.read_text() == "artifact contains {{momotron:project}}/src\nformatted\n"
    assert index["drift"] == []
    assert any(
        r["path"] == "artifacts/workspace/t1.txt" and r["kind"] == "path" for r in result["redactions"]
    )
    assert any(row["path"] == "t1.txt" for row in index["workspace"])
    assert str(workspace) not in (run / R.INDEX_REL).read_text()


@BACKENDS
def test_failed_exception_publish_can_dispatch_the_previously_claimed_packet(
    setup, workspace, tmp_path, fake_acpx, monkeypatch, backend
):
    pl = setup(backend=backend)
    run = pl.run.path
    ctl = X.Controller(pl, workspace, None)
    decision = ctl.controller_step()["decision"]
    ctl.release("test-pause")
    assert decision["action"] == "dispatch"
    packet = Path(decision["packet"])
    before = json.loads(packet.read_text())
    assert before["workspace"] == str(workspace)
    late_log = run / "sessions" / "late.log"
    late_log.parent.mkdir(exist_ok=True)
    earlier_workspace = tmp_path / "earlier workspace"
    (late_log.parent / "earlier.json").write_text(json.dumps({"cwd": str(earlier_workspace)}))
    recorder = R.Recorder(pl)

    def interrupt(snapshot):
        raise MomoError("store-busy", "simulated interruption after the rewrite pass")

    with monkeypatch.context() as fault:
        fault.setattr(recorder, "_index", interrupt)
        with pytest.raises(MomoError, match="simulated interruption"):
            recorder.publish(terminal="exception", reason="test stop")
    late_log.write_text(f"recorded {earlier_workspace}/t1.txt\n")
    assert "{{momotron:workspace}}" in packet.read_text()
    assert not recorder.terminal_nodes()
    code, dispatched = _cli(
        tmp_path, pl, fake_acpx, "dispatch", "--attempt", decision["attempt"], "--workspace", workspace
    )
    assert code == 0 and dispatched["result"] == "ok", dispatched
    assert json.loads(packet.read_text()) == before
    assert X.Controller(pl, workspace, Worker()).run_loop()["result"] == "completed"
    # The remaining log uses the persisted discovery even when publishing without a workspace.
    assert R.Recorder(pl).publish()["result"] == "ok"
    assert late_log.read_text() == "recorded {{momotron:workspace}}/t1.txt\n"


@BACKENDS
def test_exception_archive_rewrites_tool_traceback(setup, workspace, tmp_path, monkeypatch, backend):
    from momotron_lib import graph_tools as tools

    tool_root = tmp_path / "faulty tools"
    shutil.copytree(tools.REGISTRY_DIR, tool_root)
    registry = tools.load_registry(tool_root)
    script = tool_root / registry["md-link-check"]["script"]
    script.write_text('raise RuntimeError("test traceback")\n')
    pin = tools.pin_tools
    monkeypatch.setattr(tools, "pin_tools", lambda inputs: pin(inputs, tool_root))
    pl = setup(backend=backend)
    original = pl._disp

    def dispatch(*args, **kwargs):
        dispatcher = original(*args, **kwargs)
        dispatcher.registry_root = tool_root
        return dispatcher

    monkeypatch.setattr(pl, "_disp", dispatch)
    assert X.Controller(pl, workspace, Worker()).run_loop()["result"] != "completed"
    home = tmp_path / "traceback-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    failed = [f for f in pl.run.path.glob("attempts/*/stderr-*.txt") if "test traceback" in f.read_text()]
    assert failed
    assert (
        R.Recorder(pl, workspace).publish(terminal="exception", reason="test tool failure")["outcome"]
        == "exception"
    )
    for stderr in failed:
        for f in (stderr, stderr.with_name("attempt.json")):
            assert "{{momotron:run}}/inputs/tools/" in f.read_text()
            assert str(pl.run.path) not in f.read_text()


def test_publish_path_matching_ignores_underspecified_bases(tmp_path):
    bases = {}
    for name, value in (("python", "python3"), ("workspace", "/"), ("workspace", "/tmp")):
        paths.add_base(bases, name, value)
    assert bases == {}
    base = tmp_path / "data set"
    base.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(base, target_is_directory=True)
    paths.add_base(bases, "workspace", alias)
    match = paths.PathMatcher(bases)
    examples = [str(base), str(alias), str(base) + "-sibling", "python3 /tmp"]
    output, counts = match.replace("\n".join(examples))
    assert output.splitlines() == ["{{momotron:workspace}}", "{{momotron:workspace}}", *examples[2:]]
    assert counts == {"workspace": 2}
    (tmp_path / "report.txt").write_text("/Users/another/docs /home/any-user/results /root/bin")
    assert match.scan(tmp_path, ["report.txt"]) == [
        {"path": "report.txt", "kind": "home-pattern", "count": 3}
    ]


def test_policy_source_is_portable_in_the_export(setup, workspace, tmp_path, monkeypatch):
    home = tmp_path / "policy-export-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    pl = setup()
    assert X.Controller(pl, workspace, Worker()).run_loop()["result"] == "completed"
    assert R.Recorder(pl, workspace).publish()["outcome"] == "completed"
    graph = (pl.run.path / R.GRAPH_FILE).read_text()
    assert "{{momotron:project}}/.momotron/policy.json" in graph
    assert all(name not in graph for name in (pl.run.plan.path.parents[2].name, home.name, str(skill_root())))


@BACKENDS
def test_a_published_run_moves_verifies_traces_and_restores(
    setup, workspace, tmp_path, fake_acpx, backend, monkeypatch
):
    pl = setup(pol=policy(EPIC_ADR, DOCS_MAY), backend=backend, plans_root="docs/product/v2/plans")
    assert pl.run.backend == backend
    if backend == "ladybug":
        owner_id = G.owner_status(pl.pim, pl.run.store_dir)["store_uuid"]
        assert pl.store.store_identity()["store_id"] == owner_id == pl.run.meta["store"]["store_uuid"]
    for name in ("git", "ps", "uv"):
        executable = shutil.which(name)
        assert executable is not None
        (fake_acpx["bin"] / name).symlink_to(executable)
    monkeypatch.setenv("PATH", str(fake_acpx["bin"]))
    assert shutil.which("pim") is None
    assert X.Controller(pl, workspace, LeakyWorker()).run_loop()["result"] == "completed"
    run_dir = pl.run.path
    ws = ("--workspace", workspace, "--refuse-drift")

    # interrupted publishes: after the terminal record, then after the export; no result.edn yet
    code, out = _cli(tmp_path, pl, fake_acpx, "publish", *ws, env={R.CRASH_ENV: "after-terminal"})
    assert code == 71 and not (run_dir / R.RESULT_FILE).exists(), out
    code, out = _cli(tmp_path, pl, fake_acpx, "publish", *ws, env={R.CRASH_ENV: "after-export"})
    assert code == 71 and not (run_dir / R.RESULT_FILE).exists(), out
    archive_bytes = (run_dir / R.ARCHIVE_FILE).read_bytes()
    head = json.loads(archive_bytes)["head"]
    assert (run_dir / R.GRAPH_FILE).is_file()
    code, out = _cli(tmp_path, pl, fake_acpx, "publish", *ws)
    assert code == 0 and out["outcome"] == "completed", out
    assert (run_dir / R.ARCHIVE_FILE).read_bytes() == archive_bytes
    assert out["head"] == head  # the resumed export reached the same terminal head
    assert len(pl._nodes(R.RESULT_LABEL)) == 1  # one terminal record
    res = R.read_edn((run_dir / R.RESULT_FILE).read_text())
    assert res["graph"]["head"] == head and res["outcome"] == "completed"
    # the store is named relative to the run directory, with its backend; the archive holds
    # every command from genesis (Momotron never compresses a run store)
    assert res["store"] == {
        "dsn": "file:store",
        "backend": backend,
        "store_uuid": pl.run.meta["store"]["store_uuid"],
        "retained": True,
    }
    assert res["graph"]["from_genesis"] is True and res["graph"]["snapshot_seq"] is None
    assert res["graph"]["store_id"] and res["graph"]["journal_id"] and res["graph"]["commands"] > 0
    # the artifact index leaves out the store: its file, lock and any sidecar live in store/
    listed = [f["dsn"] for f in json.loads((run_dir / R.INDEX_REL).read_text())["files"]]
    assert listed and not any(d.startswith("file:store") for d in listed)
    if backend == "edn":
        assert sorted(p.name for p in (run_dir / "store").iterdir()) == ["store.edn", "store.edn.lock"]
    # result.edn is published last
    newest = max(
        (p.stat().st_mtime_ns for p in run_dir.rglob("*") if p.is_file() and "store" not in p.relative_to(run_dir).parts and p.name not in (R.RESULT_FILE, X.CONTROLLER_FILE)),
    )  # fmt: skip
    assert (run_dir / R.RESULT_FILE).stat().st_mtime_ns >= newest
    # session references and prompt events are part of the archive
    assert "prompts" in res["sessions"] and res["index"]["dsn"] == f"file:{R.INDEX_REL}"

    # credentials are not exported verbatim; each redaction is recorded without the value
    kinds = {(r["path"].split("/")[0], r["kind"]) for r in res["redactions"]}
    assert ("artifacts", "assigned-secret") in kinds or ("artifacts", "github-token") in kinds
    assert ("attempts", "github-token") in kinds
    for f in run_dir.rglob("*"):
        if f.is_file() and "store" not in f.relative_to(run_dir).parts:
            assert TOKEN not in f.read_text(errors="ignore"), f
    assert all(TOKEN not in json.dumps(r) for r in res["redactions"])

    project = pl.run.plan.project_root
    for extra in ((), ("--run", pl.run.run_id)):
        code, checked = _archive_cli(
            tmp_path, pl, "verify", Path(pl.run.plan.name), "--project", project, *extra
        )
        assert code == 0 and checked["run_dir"] == str(run_dir), checked
    code, checked = _archive_cli(tmp_path, pl, "verify", run_dir)
    assert code == 0 and checked["problems"] == [], checked

    # Copy only the run to an unrelated name. Its source and project settings are absent for offline verbs.
    moved = tmp_path / "elsewhere" / "renamed archive"
    shutil.copytree(run_dir, moved, ignore=shutil.ignore_patterns("store"))
    pl.run.plan.path.rename(tmp_path / "retired plan")
    for filename in ("config.json", "policy.json"):
        (project / ".momotron" / filename).rename(tmp_path / filename)
    scope = str(tmp_path.resolve())
    before = _owners(scope)
    code, seen = _archive_cli(tmp_path, pl, "verify", moved)
    assert code == 0 and seen["result"] == "ok" and seen["problems"] == [], seen
    code, seen = _archive_cli(tmp_path, pl, "inspect", moved)
    assert code == 0 and seen["result"] == "ok" and seen["problems"] == [], seen
    assert _owners(scope) == before  # offline: no owner was started, the original store untouched
    prov = seen["provenance"]
    assert prov["store"].startswith("offline:") and str(moved) in prov["store"]
    epics = {e["owner"]: e for e in prov["epics"]}
    assert set(epics) == {"e1", "e2", "e3"} and all(e["closed"] for e in epics.values())
    assert {h["hook"] for h in epics["e1"]["hooks"]} == {"adr-sync", "docs-sync"}
    adr = {o: next(h for h in e["hooks"] if h["hook"] == "adr-sync") for o, e in epics.items()}
    for o, h in adr.items():  # close -> seal -> hook run -> accepted attempts -> checked artifact
        assert epics[o]["seal"]["hooks"] and "adr-sync" in epics[o]["seal"]["hooks"]
        assert h["status"] == "satisfied" and h["outcome"] == "succeeded" and h["satisfies"]
        assert h["attempts"] and h["evidence"]["ok"] and h["evidence"]["path"].endswith("evidence.json")
    runs = {h["run"] for h in adr.values()}
    attempts = {a["attempt"] for h in adr.values() for a in h["attempts"]}
    files = {h["evidence"]["path"] for h in adr.values()}
    assert len(runs) == 3 and len(files) == 3  # each epic close traces to its own hook run and file
    assert len(attempts) == sum(len(h["attempts"]) for h in adr.values())  # distinct attempts
    assert seen["sessions"]["prompts"]["dsn"] in (None, "file:sessions/prompts.jsonl")

    # restore as a fork into a fresh store of the archive's backend: the same provenance answers
    code, restored = _archive_cli(tmp_path, pl, "restore", moved, "--dest", tmp_path / "restored here")
    assert code == 0, restored
    assert _strip(restored["provenance"]) == _strip(prov)
    assert restored["import"]["forked"] is True and restored["backend"] == backend
    assert G.backend_at(Path(restored["store"])) == backend
    assert G.store_identity(pl.pim, Path(restored["store"])) != pl.run.meta["store"]["store_uuid"]
    assert _owners(scope) == before  # a restored Ladybug owner was stopped again; EDN has none

    # an archive published before EDN run stores existed has no backend in result.edn: Ladybug
    doc = R.read_edn((moved / R.RESULT_FILE).read_text())
    if backend == "ladybug":
        del doc["store"]["backend"], doc["graph"]["from_genesis"], doc["graph"]["snapshot_seq"]
        (moved / R.RESULT_FILE).write_text(R.edn(doc) + "\n")
        code, old = _archive_cli(tmp_path, pl, "inspect", moved)
        assert code == 0 and old["result"] == "ok" and _strip(old["provenance"]) == _strip(prov), old
        code, old = _archive_cli(tmp_path, pl, "restore", moved, "--dest", tmp_path / "restored old")
        assert code == 0 and old["backend"] == "ladybug", old
    else:
        # an EDN archive needs a binding that offers the backend: gated before anything is read
        real = pl.pim.capabilities()
        older = {**real, "backends": {k: v for k, v in real["backends"].items() if k != "edn"}}
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(pl.pim, "capabilities", lambda **kw: older)
            mp.setattr(R, "trace", lambda *a, **kw: pytest.fail("the archive was read"))
            for verb in (
                lambda: R.verify(moved, offline_pim=pl.pim),
                lambda: R.inspect(moved, pl.pim),
                lambda: R.restore(moved, tmp_path / "never", pl.pim),
            ):
                with pytest.raises(MomoError) as ei:
                    verb()
                assert ei.value.code == "pim-capabilities-unsupported"
                assert ei.value.detail["missing"][0]["backend"] == "edn"
            assert not (tmp_path / "never").exists()
    # result.edn and run.json must name the same backend
    doc["store"]["backend"] = "ladybug" if backend == "edn" else "edn"
    (moved / R.RESULT_FILE).write_text(R.edn(doc) + "\n")
    code, bad = _archive_cli(tmp_path, pl, "inspect", moved)
    assert code == 2 and bad["error"]["code"] == "archive-invalid" and "run.json" in bad["error"]["message"]
    doc["store"]["backend"] = backend
    (moved / R.RESULT_FILE).write_text(R.edn(doc) + "\n")

    # An unsafe member reference is rejected before restore creates its destination.
    doc["artifacts"].append({"dsn": "file:../outside.edn", "sha256": "0" * 64})
    (moved / R.RESULT_FILE).write_text(R.edn(doc) + "\n")
    never = tmp_path / "invalid restore"
    code, bad = _archive_cli(tmp_path, pl, "restore", moved, "--dest", never)
    assert code == 2 and bad["error"]["code"] == "archive-invalid", bad
    assert not never.exists()
    doc["artifacts"].pop()
    (moved / R.RESULT_FILE).write_text(R.edn(doc) + "\n")

    # a missing (or altered) artifact in the copy fails verification, naming it
    ref = adr["e2"]["evidence"]["path"]
    prefix = f"run/{pl.run.run_id}/"
    assert ref.startswith(prefix)
    ev = moved / ref.removeprefix(prefix)
    ev.unlink()
    altered = next(p for p in (moved / "attempts").rglob("ack.json"))
    altered.write_text(altered.read_text() + " ")
    code, bad = _archive_cli(tmp_path, pl, "verify", moved)
    assert code == 2 and bad["error"]["code"] == "archive-invalid", bad
    probs = {p["dsn"]: p["problem"] for p in bad["error"]["detail"]["problems"]}
    rel_ev = ev.relative_to(moved).as_posix()
    assert probs[f"file:{rel_ev}"] == "missing"
    assert probs[f"file:{altered.relative_to(moved).as_posix()}"] == "digest-mismatch"
    assert rel_ev in bad["error"]["message"]


@pytest.mark.parametrize("prefix", ["run", "runs"])
def test_archive_evidence_uses_recorded_prefix_and_local_member(tmp_path, prefix):
    run = tmp_path / "independently named"
    run.mkdir()
    evidence = run / "proof#one.json"
    evidence.write_text("{}")
    namespace = (prefix, "example-id")
    digest = G.sha256_file(evidence)
    ref = f"file:{prefix}/example-id/{evidence.name}#sha256={digest}"
    assert R._archived_evidence(run, namespace, ref) == (
        evidence,
        f"{prefix}/example-id/{evidence.name}",
        digest,
    )
    wrong = "runs" if prefix == "run" else "run"
    for path in (
        f"{wrong}/example-id/proof.json",
        f"{prefix}/another-id/proof.json",
        f"{prefix}/example-id/../proof.json",
        f"/{prefix}/example-id/proof.json",
    ):
        with pytest.raises(MomoError) as exc:
            R._archived_evidence(run, namespace, f"file:{path}#sha256={digest}")
        assert exc.value.code == "archive-invalid"
    outside = tmp_path / "fixture outside the record.json"
    outside.write_text("{}")
    (run / "linked.json").symlink_to(outside)
    with pytest.raises(MomoError, match="unsafe archive reference"):
        R._archived_evidence(run, namespace, f"file:{prefix}/example-id/linked.json#sha256={digest}")


def test_published_worker_reply_replays_without_changing_the_record(setup, workspace, tmp_path, fake_acpx):
    text = (
        '(pim {:format :pim/document :version 1 :role :definition :id "archive-replay"}'
        ' (namespace work {:app issue} (issue task {:title "Work"})))\n'
    )
    pl = setup(text=text, plans_root="docs/projects/deep/plans")
    submitted = {}

    def worker(packet):
        reply = Worker()(packet)
        outputs = reply["outputs"]
        assert isinstance(outputs, dict)
        outputs["summary"] = f"Finished in {workspace}; state at {pl.run.plan.state_base}"
        submitted[packet["attempt"]] = reply
        return reply

    assert X.Controller(pl, workspace, worker).run_loop()["result"] == "completed"
    code, published = _cli(tmp_path, pl, fake_acpx, "publish", "--workspace", workspace, "--refuse-drift")
    assert code == 0, published
    [(attempt, reply)] = submitted.items()
    run = pl.run.path
    index = _index_doc(pl)
    proof = {entry["dsn"][5:]: entry["sha256"] for entry in index["files"]}
    attempt_dir = run / "attempts" / attempt
    assert "{{momotron:workspace}}" in (attempt_dir / "packet.json").read_text()
    assert "{{momotron:state}}" in (attempt_dir / "result.json").read_text()
    assert not (run / rewrites.STAGE).exists()
    workspace.rename(tmp_path / "former workspace")
    original_reply = tmp_path / "submit again.json"
    original_reply.write_text(json.dumps(reply))
    code, replay = _cli(
        tmp_path, pl, fake_acpx, "worker-reply", "--attempt", attempt, "--result", original_reply
    )
    assert code == 0 and replay["replayed"], replay
    code, replay = _cli(tmp_path, pl, fake_acpx, "worker-reply", "--attempt", attempt)
    assert code == 0 and replay["replayed"], replay
    original_reply.write_text(json.dumps({**reply, "outputs": {"summary": "Different result"}}))
    code, refused = _cli(
        tmp_path, pl, fake_acpx, "worker-reply", "--attempt", attempt, "--result", original_reply
    )
    assert code == 2 and refused["error"]["code"] == "pim-result-conflict", refused
    assert all(G.sha256_file(run / path) == digest for path, digest in proof.items())
    assert R.verify(run, offline_pim=pl.pim)["problems"] == []


@BACKENDS
def test_publish_refuses_unfinished_runs_live_controllers_and_a_moved_head(
    setup, workspace, tmp_path, fake_acpx, backend
):
    pl = setup(pol=policy(EPIC_ADR, DOCS_MAY), backend=backend)
    w = Worker(fail={"t2"})
    assert X.Controller(pl, workspace, w).run_loop()["result"] == "blocked-human"
    rec = R.Recorder(pl, workspace)
    with pytest.raises(MomoError) as ei:
        rec.publish()
    assert ei.value.code == "run-not-terminal" and "t2" in ei.value.message
    # a live controller prompt holds the run: no publish (no new claims race the record)
    doc = json.loads((pl.run.path / X.CONTROLLER_FILE).read_text())
    live = {
        **doc,
        "prompt": {"prompt_id": "prompt-001", "pid": os.getpid(), "host": platform.node(), "exit": None},
    }
    (pl.run.path / X.CONTROLLER_FILE).write_text(json.dumps(live))
    with pytest.raises(MomoError) as ei:
        rec.publish(terminal="exception", reason="operator stopped")
    assert ei.value.code == "controller-busy"
    (pl.run.path / X.CONTROLLER_FILE).write_text(json.dumps(doc))
    # an explicit terminal exception, interrupted after the export ...
    code, out = _cli(
        tmp_path, pl, fake_acpx, "publish", "--workspace", workspace, "--terminal", "exception", "--reason", "stop",
        env={R.CRASH_ENV: "after-export"},
    )  # fmt: skip
    assert code == 71, out
    # ... cannot resume once the store moved past the recorded terminal head
    pl._call(
        "node-create", pl._h(pl.pns).node_create, {"kind": "task", "by": "operator", "prop": ['title="late"']}
    )
    with pytest.raises(MomoError) as ei:
        rec.publish(terminal="exception", reason="stop")
    assert ei.value.code == "head-moved"
    assert not (pl.run.path / R.RESULT_FILE).exists()


# ------------------------------------------------------------ what the artifact index lists


def _publish(pl, workspace, **kw) -> dict:
    return R.Recorder(pl, workspace).publish(**kw)


def _index_doc(pl) -> dict:
    return json.loads((pl.run.path / R.INDEX_REL).read_text())


def _listed(pl) -> set[str]:
    return {f["dsn"].removeprefix("file:") for f in _index_doc(pl)["files"]}


def _walk(run_dir: Path) -> set[str]:
    """Every file of a run directory that publish indexed before the exclusion rules existed."""
    return {
        f.relative_to(run_dir).as_posix()
        for f in run_dir.rglob("*")
        if f.is_file()
        and f.relative_to(run_dir).parts[0] not in R.EXCLUDE_TOP
        and f.relative_to(run_dir).as_posix() != R.INDEX_REL
    }


def _clone(pl, tmp_path, leave_out: set[str]) -> Path:
    """Copy an archive to another directory, leaving out the live store and requested files."""
    dest = tmp_path / "clone" / pl.run.plan.name / pl.run.path.relative_to(pl.run.plan.state_base)

    def ignore(d, names):
        base = Path(d)
        return [
            n
            for n in names
            if (base == pl.run.path and n == "store")
            or (base / n).relative_to(pl.run.path).as_posix() in leave_out
        ]

    shutil.copytree(pl.run.path, dest, ignore=ignore)
    return dest


@pytest.fixture
def git_project(monkeypatch):
    """Make a scratch project a Git repository, isolated from user and system configuration."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)

    def init(project: Path, ignore: str) -> None:
        subprocess.run(["git", "init", "-q", str(project)], check=True, capture_output=True)
        (project / ".gitignore").write_text(ignore)

    return init


def _git_add(project: Path, *paths: Path) -> None:
    subprocess.run(
        ["git", "-C", str(project), "add", "--", *map(str, paths)], check=True, capture_output=True
    )


def test_a_clean_run_publishes_every_file_and_excludes_nothing(setup, workspace, tmp_path):
    pl = setup(pol=policy(EPIC_ADR, DOCS_MAY))
    assert X.Controller(pl, workspace, Worker()).run_loop()["result"] == "completed"
    before = _walk(pl.run.path)
    out = _publish(pl, workspace)
    idx = _index_doc(pl)
    assert idx["schema"] == "momotron-artifact-index/1"
    assert idx["excluded"] == [] and out["excluded"] == {}
    # no Git work tree around a scratch project: only the first two rules apply
    assert idx["exclusion"] == {"rules": ["cache", "unpinned-input"], "git": "not-a-work-tree"}
    assert out["exclusion"] == idx["exclusion"]
    # the same files as before the rules existed, plus the snapshot copies publish made
    listed = _listed(pl)
    assert before <= listed and all(k.startswith("artifacts/workspace/") for k in listed - before)
    inputs = {k for k in listed if k.startswith("inputs/")}
    assert {
        "inputs/manifest.json",
        "inputs/plan.edn",
        "inputs/planning.edn",
        "inputs/tools/registry.json",
    } <= inputs
    assert any(k.startswith("inputs/tools/scripts/") for k in inputs)
    assert any(k.startswith("inputs/processes/plan-task/") for k in inputs)
    assert inputs == {k for k in _walk(pl.run.path) if k.startswith("inputs/")}  # every pinned input


def test_cache_and_unpinned_files_are_left_out_and_a_clone_without_them_verifies(setup, workspace, tmp_path):
    pl = setup(pol=policy(DOCS_MAY))

    def worker(packet):
        reply: dict[str, Any] = Worker()(packet)
        if packet["owner"] == "t1" and not packet.get("hook"):
            # a declared artifact whose path has a cache component is named by the record
            ws = Path(packet["workspace"])
            (ws / ".lsp").mkdir(exist_ok=True)
            (ws / ".lsp" / "settings.json").write_text("{}\n")
            reply["outputs"]["artifacts"].append(".lsp/settings.json")
        return reply

    assert X.Controller(pl, workspace, worker).run_loop()["result"] == "completed"
    run = pl.run.path
    attempt = next(p.name for p in (run / "attempts").iterdir() if p.is_dir())
    stray = {
        "inputs/.clj-kondo/.cache/v1/lock": "cache",
        "inputs/revisions/.lsp/.cache/db.transit.json": "cache",
        ".lsp/.cache/db.transit.json": "cache",
        ".DS_Store": "cache",
        ".intervention-answer.lock": "cache",
        f"attempts/{attempt}/.result.json.x1y2z3.tmp": "cache",
        f"attempts/{attempt}/.result.json.tmp-4711-ab12": "cache",
        f"attempts/{attempt}/.result.edn.fmt-tmp-4711-ab12": "cache",
        f"attempts/{attempt}/result.edn.lock": "cache",
        f"attempts/{attempt}/.attempt.lock": "cache",
        f"attempts/{attempt}/__pycache__/sentinel.txt": "cache",
        f"attempts/{attempt}/m.cpython-314.pyc": "cache",
        "inputs/notes.txt": "unpinned-input",
        "inputs/revisions/draft.edn": "unpinned-input",
        "inputs/processes/plan-task/extra.md": "unpinned-input",
    }
    for rel in stray:
        (run / rel).parent.mkdir(parents=True, exist_ok=True)
        (run / rel).write_text("x")
    revision = f"inputs/revisions/{'ab' * 32}.edn"  # a mounted revision is a record file
    (run / revision).write_text("(pim {})\n")
    out = _publish(pl, workspace)
    idx = _index_doc(pl)
    assert {e["path"]: e["rule"] for e in idx["excluded"]} == stray
    assert idx["excluded"] == sorted(idx["excluded"], key=lambda e: e["path"])
    assert out["excluded"] == {"cache": 12, "unpinned-input": 3}
    listed = _listed(pl)
    assert not listed & set(stray) and revision in listed
    assert "artifacts/workspace/.lsp/settings.json" in listed  # a named file is never cache
    moved = _clone(pl, tmp_path, set(stray))
    assert not any((moved / rel).exists() for rel in stray)
    assert R.verify(moved, offline_pim=pl.pim)["problems"] == []
    seen = R.inspect(moved, pl.pim)
    assert seen["result"] == "ok" and seen["problems"] == [], seen


def test_git_ignored_files_are_left_out_and_an_ignored_record_file_is_refused(
    setup, workspace, tmp_path, git_project
):
    pl = setup(pol=policy(DOCS_MAY))

    def worker(packet):
        reply: dict[str, Any] = Worker()(packet)
        if packet["owner"] == "t1" and not packet.get("hook"):
            ws = Path(packet["workspace"])
            (ws / "build").mkdir(exist_ok=True)
            (ws / "build" / "out.txt").write_text("built\n")
            reply["outputs"]["artifacts"].append("build/out.txt")
        return reply

    assert X.Controller(pl, workspace, worker).run_loop()["result"] == "completed"
    run, project = pl.run.path, pl.run.plan.path.parents[2]
    # Projects without the managed block still use their root ignore rules.
    git_project(project, "")
    (run / "evidence").mkdir()
    for name in ("a.scratch", "keep.scratch", "tracked.scratch"):
        (run / "evidence" / name).write_text(name)
    _git_add(project, run / "evidence" / "tracked.scratch")
    ignore = project / ".gitignore"
    ignore.write_text("*.scratch\n!keep.scratch\n**/attempts/*/result.json\nbuild/\n")

    with pytest.raises(MomoError) as ei:
        _publish(pl, workspace)
    assert ei.value.code == "evidence-ignored"
    refused = {f["path"]: f for f in ei.value.detail["files"]}
    results = sorted(p.relative_to(run).as_posix() for p in run.glob("attempts/*/result.json"))
    assert results and sorted(refused) == sorted([*results, "artifacts/workspace/build/out.txt"])
    assert refused[results[0]]["pattern"] == "**/attempts/*/result.json"
    assert refused[results[0]]["source"].endswith(".gitignore") and refused[results[0]]["line"] == 3
    assert refused["artifacts/workspace/build/out.txt"]["pattern"] == "build/"  # a copy inherits the rule
    assert "Ignore the entire local run directory" in ei.value.message
    assert ei.value.detail["remedies"] == [
        "ignore the entire run directory",
        "narrow the conflicting ignore rule",
    ]
    for name in (R.INDEX_REL, R.GRAPH_FILE, R.RESULT_FILE):
        assert not (run / name).exists()
    assert pl._nodes(R.RESULT_LABEL) == []

    # Scope project rules to their actual targets; the previously tracked file stays tracked.
    ignore.write_text("*.scratch\n!keep.scratch\n/tests/**/attempts/*/result.json\n/build/\n")
    out = _publish(pl, workspace)
    idx = _index_doc(pl)
    assert idx["exclusion"] == {"rules": ["cache", "unpinned-input", "git-ignored"], "git": "consulted"}
    assert idx["excluded"] == [{"path": "evidence/a.scratch", "rule": "git-ignored"}]
    assert out["excluded"] == {"git-ignored": 1}
    listed = _listed(pl)
    assert {"evidence/keep.scratch", "evidence/tracked.scratch", *refused} <= listed
    assert "evidence/a.scratch" not in listed
    moved = _clone(pl, tmp_path, {"evidence/a.scratch"})
    assert R.verify(moved, offline_pim=pl.pim)["problems"] == []


def test_custom_state_publication_preserves_locally_ignored_snapshot_artifacts(setup, workspace, git_project):
    pl = setup(pol=policy(DOCS_MAY), plans_root="docs/design/v2/plans")
    run, project = pl.run.path, pl.run.plan.project_root
    git_project(project, "dist/\n")
    C.init_project(project)

    def worker(packet):
        reply: dict[str, Any] = Worker()(packet)
        if packet["owner"] == "t1" and not packet.get("hook"):
            ws = Path(packet["workspace"])
            (ws / "dist").mkdir()
            (ws / "dist/app.js").write_text("ready\n")
            (ws / ".gitignore").write_text("dist/\n")
            (ws / ".declared.lock").write_text("named artifact\n")
            reply["outputs"]["artifacts"].extend([".gitignore", "dist/app.js", ".declared.lock"])
        return reply

    assert X.Controller(pl, workspace, worker).run_loop()["result"] == "completed"
    outcome = _publish(pl, workspace)
    assert outcome["outcome"] == "completed" and outcome["exclusion"]["git"] == "run-ignored"
    snapshot = "artifacts/workspace"
    assert {f"{snapshot}/{path}" for path in ("dist/app.js", ".declared.lock", ".gitignore")} <= _listed(pl)
    subprocess.run(["git", "-C", str(project), "add", "-A"], check=True)
    tracked = subprocess.run(
        ["git", "-C", str(project), "ls-files"], check=True, capture_output=True, text=True
    ).stdout
    assert "docs/design/v2/plans/exec/plan.edn\n" in tracked
    assert ".momotron/state/" not in tracked
    assert R.verify(run, offline_pim=pl.pim)["problems"] == []


def test_an_ignore_rule_for_a_file_publish_writes_later_is_refused(setup, workspace, git_project):
    pl = setup(pol=policy(DOCS_MAY))
    assert X.Controller(pl, workspace, Worker()).run_loop()["result"] == "completed"
    git_project(pl.run.plan.path.parents[2], "graph.edn\n")
    with pytest.raises(MomoError) as ei:
        _publish(pl, workspace)
    assert ei.value.code == "evidence-ignored"
    assert [(f["path"], f["pattern"]) for f in ei.value.detail["files"]] == [("graph.edn", "graph.edn")]
    assert not (pl.run.path / R.INDEX_REL).exists() and not (pl.run.path / R.GRAPH_FILE).exists()


def test_a_project_that_ignores_its_runs_publishes_without_the_git_rule(
    setup, workspace, tmp_path, git_project
):
    pl = setup(pol=policy(DOCS_MAY))
    assert X.Controller(pl, workspace, Worker()).run_loop()["result"] == "completed"
    project = pl.run.plan.project_root
    git_project(project, "")
    _git_add(project, pl.run.path / "run.json")
    (project / ".gitignore").write_text(".momotron/plans/*/run/\n")
    out = _publish(pl, workspace)
    idx = _index_doc(pl)
    assert out["outcome"] == "completed"
    assert idx["exclusion"] == {"rules": ["cache", "unpinned-input"], "git": "run-ignored"}
    assert idx["excluded"] == []
    listed = _listed(pl)
    assert "run.json" in listed and "inputs/manifest.json" in listed
    assert any(k.startswith("attempts/") for k in listed)
    assert R.verify(_clone(pl, tmp_path, set()), offline_pim=pl.pim)["problems"] == []


def test_a_git_failure_fails_the_publish_and_a_missing_git_does_not(setup, workspace, monkeypatch):
    pl = setup(pol=policy(DOCS_MAY))
    assert X.Controller(pl, workspace, Worker()).run_loop()["result"] == "completed"
    real = R._git

    def dubious(cwd, *args, stdin=None):
        return subprocess.CompletedProcess(
            ["git", *args], 128, "", "fatal: detected dubious ownership in repository"
        )

    monkeypatch.setattr(R, "_git", dubious)
    with pytest.raises(MomoError) as ei:
        _publish(pl, workspace)
    assert ei.value.code == "git-check-failed" and "dubious ownership" in ei.value.message
    assert not (pl.run.path / R.INDEX_REL).exists() and not (pl.run.path / R.GRAPH_FILE).exists()

    # inside a .git directory rev-parse succeeds and prints false: that is not a work tree
    monkeypatch.setattr(
        R, "_git", lambda cwd, *a, stdin=None: subprocess.CompletedProcess(["git"], 0, "false\n", "")
    )
    assert R.git_ignored(pl.run.path, ["run.json"]) == ("not-a-work-tree", set())
    # no git executable: the first two rules apply and publish succeeds
    monkeypatch.setattr(R, "_git", lambda cwd, *a, stdin=None: None)
    assert _publish(pl, workspace)["outcome"] == "completed"
    assert _index_doc(pl)["exclusion"] == {"rules": ["cache", "unpinned-input"], "git": "no-git"}
    monkeypatch.setattr(R, "_git", real)
    # variables that point git at another repository are not passed on
    monkeypatch.setenv("GIT_DIR", str(pl.run.path / "elsewhere.git"))
    assert R.git_ignored(pl.run.path, ["run.json"]) == ("not-a-work-tree", set())


def test_a_resumed_publish_keeps_the_stored_index(setup, workspace, tmp_path, fake_acpx):
    pl = setup(pol=policy(DOCS_MAY))
    assert X.Controller(pl, workspace, Worker()).run_loop()["result"] == "completed"
    run = pl.run.path
    code, out = _cli(
        tmp_path, pl, fake_acpx, "publish", "--workspace", workspace, env={R.CRASH_ENV: "after-terminal"}
    )
    assert code == 71 and not (run / R.RESULT_FILE).exists(), out
    stored = (run / R.INDEX_REL).read_bytes()
    # files that appear after the terminal record are not re-evaluated: the index stands
    (run / ".DS_Store").write_text("x")
    (run / "inputs" / "late.txt").write_text("x")
    code, out = _cli(tmp_path, pl, fake_acpx, "publish", "--workspace", workspace)
    assert code == 0 and out["outcome"] == "completed", out
    assert (run / R.INDEX_REL).read_bytes() == stored
    assert out["excluded"] == {} and out["findings"] == []
    assert R.verify(run, offline_pim=pl.pim)["problems"] == []


@BACKENDS
def test_publish_secret_findings_survive_an_interrupted_allowed_publication(
    setup, workspace, tmp_path, fake_acpx, monkeypatch, backend
):
    from momotron_lib import graph_secrets as secrets

    pl = setup(backend=backend)
    token = "ghp_" + "q" * 36

    def worker(packet):
        result: dict[str, Any] = Worker()(packet)
        if packet.get("hook"):
            return result
        if packet["owner"] == "t1":
            (workspace / "binary.bin").write_bytes(b"\xff" + token.encode())
            result["outputs"]["artifacts"].append("binary.bin")
        return {**result, "summary": token}

    with monkeypatch.context() as patch:
        patch.setattr(secrets, "scan_value", lambda value: (value, []))
        assert X.Controller(pl, workspace, worker).run_loop()["result"] == "completed"
    run = pl.run.path
    for name in ("evidence/proof.txt", "custom/proof.txt", "inputs/local.txt", ".DS_Store"):
        file = run / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(token)
    args = ("--workspace", workspace)
    code, refused = _cli(tmp_path, pl, fake_acpx, "publish", *args)
    assert code != 0 and refused["error"]["code"] == "secret-in-record", refused
    findings = refused["error"]["detail"]["findings"]
    assert {row["path"] for row in findings if row["class"] == "token"} == {
        "artifacts/workspace/binary.bin",
        R.GRAPH_FILE,
        "evidence/proof.txt",
        "custom/proof.txt",
    }
    assert token not in json.dumps(refused)
    assert ("graph sanitize" in json.dumps(refused)) == (backend == "edn")
    assert all(not (run / name).exists() for name in (R.GRAPH_FILE, R.INDEX_REL, "artifacts/workspace"))
    assert not pl._nodes(R.RESULT_LABEL) and not list(run.parent.glob("momotron-secret-scan-*"))

    code, _ = _cli(
        tmp_path, pl, fake_acpx, "publish", *args, "--allow-secrets", env={R.CRASH_ENV: "after-terminal"}
    )
    assert code == 71 and _index_doc(pl)["findings"] == findings
    index = (run / R.INDEX_REL).read_bytes()
    code, out = _cli(tmp_path, pl, fake_acpx, "publish", *args)
    assert code == 0 and out["outcome"] == "completed" and out["findings"] == findings, out
    assert (run / R.INDEX_REL).read_bytes() == index
    assert R.read_edn((run / R.RESULT_FILE).read_text())["findings"] == findings
    assert (run / "evidence/proof.txt").read_text() == token
    assert (run / "artifacts/workspace/binary.bin").read_bytes() == b"\xff" + token.encode()
    assert (run / "custom/proof.txt").read_text() == token
    assert (run / ".DS_Store").read_text() == token
    assert not list(run.parent.glob("momotron-secret-scan-*"))
    assert R.verify(run, offline_pim=pl.pim)["problems"] == []


def test_sanitize_published_edn_archive_and_verify_the_source_relation(
    setup, workspace, tmp_path, monkeypatch
):
    from momotron_lib import graph_secrets as secrets

    pl = setup(backend="edn", plans_root="docs/product/v2/plans")
    literal = 'example "quoted" \\ café'
    token = "ghp_" + "q" * 36
    boundary = " PRIVATE KEY-----"
    pem = "-----BEGIN TEST" + boundary + "\nSYNTHETIC-TEST\n-----END TEST" + boundary

    def worker(packet):
        reply = Worker()(packet)
        return {**reply, "summary": f"{literal} {token}\n{pem}"} if not packet.get("hook") else reply

    with monkeypatch.context() as patch:
        patch.setattr(secrets, "scan_value", lambda value: (value, []))
        assert X.Controller(pl, workspace, worker).run_loop()["result"] == "completed"
    source = pl.run.path
    evidence = source / "evidence"
    evidence.mkdir()
    raw = json.dumps({"example": literal, "password": "example-only"})
    (evidence / "literal.txt").write_text(f"{literal}\n{raw}\n{json.dumps(raw)}\npassword = example-only")
    (evidence / "token.txt").write_text(token)
    assert _publish(pl, workspace, allow_secrets=True)["outcome"] == "completed"
    detached = tmp_path / "archive source in another location"
    shutil.copytree(source, detached, ignore=shutil.ignore_patterns("store"))
    source = detached
    before = {p.relative_to(source): G.sha256_file(p) for p in source.rglob("*") if p.is_file()}
    assert token in (source / R.GRAPH_FILE).read_text()
    assert "café" in (source / R.GRAPH_FILE).read_text()
    values = tmp_path / "values.txt"
    values.write_bytes(("\ufeff\r\n\r\n" + literal + "\r\n").encode())
    dest = tmp_path / "sanitized copy"
    code, out = _archive_cli(tmp_path, pl, "sanitize", source, "--dest", dest, "--values-file", values)
    assert code == 0 and out["sanitized"], out
    report = out["relation"]
    assert report["literals"] == 1 and report["snapshot_seq"] > 0
    assert report["graph_replacements"] == {"unit": "values", "marker": "[pim:redacted]"}
    assert {row["path"] for row in report["replacements"] if row.get("literal") == 1} >= {
        "evidence/literal.txt",
        R.GRAPH_FILE,
    }
    assert {row.get("kind") for row in report["replacements"] if row["path"] == R.GRAPH_FILE} >= {
        "github-token",
        "private-key",
    }
    assert any(row["path"] == "evidence/literal.txt" for row in report["suspected"])
    assert (dest / "evidence" / "literal.txt").read_text().count("[REDACTED:literal-1]") == 3
    assert "password = example-only" in (dest / "evidence" / "literal.txt").read_text()
    assert "[pim:redacted]" in (dest / R.GRAPH_FILE).read_text()
    assert not (dest / R.RESULT_FILE).exists() and not (dest / R.ARCHIVE_FILE).exists()
    encoded = json.dumps(literal)[1:-1]
    forms = (literal, encoded, json.dumps(encoded)[1:-1], token, "SYNTHETIC-TEST")
    for file in dest.rglob("*"):
        if file.is_file():
            assert all(form not in file.read_text() for form in forms), file.name
    assert before == {p.relative_to(source): G.sha256_file(p) for p in source.rglob("*") if p.is_file()}
    assert not list(tmp_path.glob("momotron-sanitize*-*"))

    code, verified = _archive_cli(tmp_path, pl, "verify", dest, "--against", source)
    assert code == 0 and verified["sanitized"] and verified["problems"] == [], verified
    assert verified["relation"] == report
    code, inspected = _archive_cli(tmp_path, pl, "inspect", dest)
    assert code == 0 and inspected["index_summary"]["files"] and inspected["relation"] == report, inspected
    code, refused = _archive_cli(tmp_path, pl, "restore", dest)
    assert code != 0 and refused["error"]["code"] == "sanitized-archive", refused
    alternate = _clone(pl, tmp_path, {"store"})
    (alternate / R.ARCHIVE_FILE).write_text("{}")
    code, invalid = _archive_cli(tmp_path, pl, "verify", dest, "--against", alternate)
    assert code != 0 and {p["problem"] for p in invalid["error"]["detail"]["problems"]} >= {"digest-mismatch"}

    for name in (R.GRAPH_FILE, R.INDEX_REL):
        file = dest / name
        original = file.read_bytes()
        file.write_bytes(original + b"\n")
        assert {p["dsn"] for p in R.verify(dest)["problems"]} == {f"file:{name}"}
        file.write_bytes(original)


def test_sanitize_refusals_preserve_destination_and_clean_scratch(setup, workspace, tmp_path, monkeypatch):
    from momotron_lib import graph_sanitize as S

    pl = setup(backend="edn")
    source = pl.run.path
    dest = tmp_path / "empty"
    dest.mkdir()
    values = tmp_path / "values.txt"
    label = "synthetic-protected-label"
    values.write_text(f"\n{label}\n")
    with pytest.raises(MomoError, match="published") as error:
        S.sanitize(source, dest, values, pl.pim)
    assert error.value.code == "archive-unpublished"
    pl._h(pl.pns).label_add({"id": pl.latest()["id"], "label": label, "by": P.MOMOTRON})
    assert X.Controller(pl, workspace, Worker()).run_loop()["result"] == "completed"
    binary = source / "binary.bin"
    binary.write_bytes(b"\xffsynthetic-binary-literal")
    assert _publish(pl, workspace)["outcome"] == "completed"

    with pytest.raises(MomoError) as error:
        S.sanitize(source, dest, values, pl.pim)
    assert error.value.code == "sanitize-refused" and error.value.detail["pim_literal"] == 1
    assert label not in str(error.value)
    assert not list(dest.iterdir()) and not list(tmp_path.glob("momotron-sanitize*-*"))

    values.write_text("synthetic-binary-literal\n")
    with pytest.raises(MomoError) as error:
        S.sanitize(source, dest, values, pl.pim)
    assert error.value.code == "sanitize-incomplete" and error.value.detail == {
        "path": "binary.bin",
        "literal": 1,
    }
    assert not list(dest.iterdir()) and not list(tmp_path.glob("momotron-sanitize*-*"))

    def interrupted(*_args):
        raise RuntimeError("injected compression error")

    monkeypatch.setattr(S, "_compress", interrupted)
    with pytest.raises(RuntimeError, match="injected compression error"):
        S.sanitize(source, dest, values, pl.pim)
    assert not list(dest.iterdir()) and not list(tmp_path.glob("momotron-sanitize*-*"))
    marker = dest / "keep"
    marker.write_text("unchanged")
    with pytest.raises(MomoError) as error:
        S.sanitize(source, dest, values, pl.pim)
    assert error.value.code == "dest-not-empty" and marker.read_text() == "unchanged"


def test_sanitize_ladybug_is_unsupported(setup, workspace, tmp_path):
    from momotron_lib import graph_sanitize as S

    pl = setup(backend="ladybug")
    assert X.Controller(pl, workspace, Worker()).run_loop()["result"] == "completed"
    assert _publish(pl, workspace)["outcome"] == "completed"
    dest = tmp_path / "unused"
    with pytest.raises(MomoError, match="dixson3/pim#119") as error:
        S.sanitize(pl.run.path, dest, tmp_path / "values.txt", pl.pim)
    assert error.value.code == "sanitize-unsupported" and not dest.exists()


ROOT = Path(__file__).resolve().parents[1]


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)


def test_committed_run_archives_verify_from_tracked_files(tmp_path, pim_binding):
    """Every published run committed under ``.momotron/plans`` verifies from the files Git tracks.

    The plan directory is extracted with ``git archive``, so an untracked local file cannot make
    the check pass: an index that lists a file the repository does not track fails here. The run
    time grows with each committed archive."""
    inside = _git("rev-parse", "--is-inside-work-tree")
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        pytest.skip("not a Git checkout: committed run archives cannot be listed")
    listed = _git("ls-files", "-z", "--", ".momotron/plans/*/runs/*/result.edn")
    assert listed.returncode == 0, listed.stderr
    results = [Path(p) for p in listed.stdout.split("\0") if p]
    assert results, "the repository tracks at least one published run (edn-run-stores)"
    for i, plan_dir in enumerate(sorted({r.parents[2] for r in results})):
        tar = tmp_path / f"plan-{i}.tar"
        made = _git("archive", "--format=tar", "-o", str(tar), "HEAD", "--", plan_dir.as_posix())
        assert made.returncode == 0, made.stderr
        dest = tmp_path / f"clone-{i}"
        dest.mkdir()
        subprocess.run(["tar", "-xf", str(tar), "-C", str(dest)], check=True)
        for r in sorted(r for r in results if r.parents[2] == plan_dir):
            report = R.verify(dest / r.parent, offline_pim=pim_binding)
            assert report["problems"] == [], (r.parent.as_posix(), report["problems"])


# ------------------------------------------------------------ drift since acceptance


class SharingWorker(Worker):
    """Every task also rewrites and declares ``shared.txt``, so the path has several accepted
    digests and only the last one describes the workspace."""

    def __call__(self, packet):
        out: dict[str, Any] = super().__call__(packet)
        if not packet.get("hook") and out["status"] == "succeeded":
            (Path(packet["workspace"]) / "shared.txt").write_text(f"last written by {packet['owner']}\n")
            out["outputs"]["artifacts"].append("shared.txt")
        return out


def test_publish_reports_artifacts_that_changed_since_their_last_acceptance(setup, workspace):
    pl = setup(pol=policy(DOCS_MAY))
    assert X.Controller(pl, workspace, SharingWorker()).run_loop()["result"] == "completed"
    run = pl.run.path
    accepted = {}
    for pf in run.glob("attempts/*/pending.json"):
        doc = json.loads(pf.read_text())
        for rel, digest in ((doc.get("result") or {}).get("artifacts") or {}).items():
            accepted.setdefault(rel, {})[doc["accepted_seq"]] = (doc["attempt"], digest)
    assert len(accepted["shared.txt"]) == 3  # declared by three attempts, each with its own digest
    assert len({d for _, d in accepted["shared.txt"].values()}) == 3
    (workspace / "t1.txt").write_text("rewritten by a formatter\n")  # changed after acceptance
    (workspace / "t3.txt").unlink()  # gone
    expected = [
        {
            "path": "t1.txt",
            "attempt": next(iter(accepted["t1.txt"].values()))[0],
            "accepted_sha256": next(iter(accepted["t1.txt"].values()))[1],
            "observed_sha256": hashlib.sha256(b"rewritten by a formatter\n").hexdigest(),
        },
        {
            "path": "t3.txt",
            "attempt": next(iter(accepted["t3.txt"].values()))[0],
            "accepted_sha256": next(iter(accepted["t3.txt"].values()))[1],
            "observed_sha256": None,
        },
    ]
    rec = R.Recorder(pl, workspace)
    with pytest.raises(MomoError) as ei:
        rec.publish(refuse_drift=True)
    assert ei.value.code == "artifacts-drifted" and ei.value.detail["drift"] == expected
    assert "Restore the accepted bytes" in ei.value.message and "without --refuse-drift" in ei.value.message
    for name in (R.INDEX_REL, R.GRAPH_FILE, R.RESULT_FILE):
        assert not (run / name).exists()
    assert not (run / "artifacts" / "workspace").exists() and pl._nodes(R.RESULT_LABEL) == []
    # without the option the report is recorded with the run
    out = rec.publish()
    idx = json.loads((run / R.INDEX_REL).read_text())
    assert out["drift"] == expected and idx["drift"] == expected
    # shared.txt differs from two earlier digests and matches the last: that is not drift
    copies = {(e["path"], e["sha256"]): e["copied"] for e in idx["workspace"]}
    last = accepted["shared.txt"][max(accepted["shared.txt"])][1]
    assert copies[("shared.txt", last)] == "artifacts/workspace/shared.txt"
    assert [c for (path, d), c in copies.items() if path == "shared.txt" and d != last] == [None, None]
    # a drifted file is not copied
    assert copies[("t1.txt", expected[0]["accepted_sha256"])] is None
    assert not (run / "artifacts" / "workspace" / "t1.txt").exists()
    assert R.verify(run, offline_pim=pl.pim)["problems"] == []
    # a second publish returns the stored report
    again = rec.publish()
    assert again["existing"] is True and again["drift"] == expected


def test_an_unchanged_run_reports_no_drift(setup, workspace, tmp_path, fake_acpx):
    pl = setup(pol=policy(DOCS_MAY))
    assert X.Controller(pl, workspace, SharingWorker()).run_loop()["result"] == "completed"
    code, out = _cli(tmp_path, pl, fake_acpx, "publish", "--workspace", workspace, "--refuse-drift")
    assert code == 0 and out["outcome"] == "completed" and out["drift"] == [], out
    assert json.loads((pl.run.path / R.INDEX_REL).read_text())["drift"] == []


def test_publish_without_a_workspace_reports_no_comparison(setup, workspace):
    pl = setup(pol=policy(DOCS_MAY))
    assert X.Controller(pl, workspace, Worker()).run_loop()["result"] == "completed"
    with pytest.raises(MomoError) as ei:
        R.Recorder(pl, None).publish(refuse_drift=True)
    assert ei.value.code == "usage" and "--workspace" in ei.value.message
    out = R.Recorder(pl, None).publish()
    assert out["drift"] is None  # not an empty list: nothing was compared
    assert json.loads((pl.run.path / R.INDEX_REL).read_text())["drift"] is None


@pytest.mark.parametrize("mode", ["native", "agent", None])
def test_portable_checkout_receipt(setup, linked, tmp_path, fake_acpx, mode):  # noqa: F811
    pl = setup(backend="edn")
    flags = ["--require-linked-worktree"] if mode else []
    code, out = _cli(
        tmp_path,
        pl,
        fake_acpx,
        "execute",
        "--workspace",
        linked,
        "--controller",
        mode or "native",
        "--wait",
        *flags,
    )
    assert code in (0, 12), out
    if code == 12:
        assert X.Controller(pl, linked, LeakyWorker()).run_loop()["result"] == "completed"
    run = pl.run.path
    live = X._controller_doc(pl.run).get("worktree", {}).get("receipt")
    assert bool(live) == bool(mode)
    assert R.Recorder(pl, linked).publish()["result"] == "ok"
    index = json.loads((run / R.INDEX_REL).read_bytes())
    files = [item["dsn"].removeprefix("file:") for item in index["files"]]
    receipt = next(
        name for name in files if name.endswith("/receipt.json") and name.startswith("controller/")
    )
    assert json.loads((run / receipt).read_bytes()).get("worktree") == live
    moved = tmp_path / "offline copy"
    for name in [*files, *R.RECORD_TOP]:
        target = moved / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(run / name, target)
        for marker in (linked.name, str(tmp_path / "primary"), str(linked)):
            assert marker.encode() not in target.read_bytes(), name
    linked.rename(tmp_path / "retired checkout")
    code, report = _archive_cli(tmp_path, pl, "verify", moved)
    assert code == 0 and report["problems"] == [], report
    evidence = moved / receipt
    evidence.write_text("{}")
    assert _archive_cli(tmp_path, pl, "verify", moved)[0] != 0
    evidence.unlink()
    assert _archive_cli(tmp_path, pl, "verify", moved)[0] != 0
