"""Real PIM graph commands, deterministic foreground answers and the bundled fake controller."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from momotron_lib import skill_root
from test_graph_layout import ENTRY, _env
from test_graph_planning import AGENTS, RESEARCH_AGENTS, _run, plan_text

from tests.test_okf_env import CACHE

pytestmark = [pytest.mark.pim, pytest.mark.slow, pytest.mark.req("REQ-MOMO-020")]
QUESTION = "Which latency budget is supported?"
NOW = "2026-12-26T00:00:00Z"


def install(home, mode):
    root = skill_root() / "tools/okf"
    manifest = json.loads((root / "manifest.json").read_bytes())
    for logical, item in manifest["files"].items():
        capability = logical.split("/")[0].removeprefix("okf-")
        if capability not in mode:
            continue
        dest = home / ".agents/skills" / logical
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((root / item["path"]).read_bytes())
        if "wrong" in mode and dest.name == "SKILL.md":
            dest.write_bytes(dest.read_bytes() + b" ")


def fixture(project):
    root = project / ".okf"
    root.mkdir()
    (root / "index.md").write_text('---\nokf_version: "0.3"\n---\n# Index\n')
    cases = {
        "stable": ('verified: [{by: "human:lee", at: "2026-12-01T00:00:00Z"}]', "100 ms"),
        "draft": ('status: draft\nverified: [{by: bot, at: "2026-12-01T00:00:00Z"}]', "200 ms"),
        "stale": ('stale_after: "2026-12-25"', "300 ms"),
        "old": ("status: deprecated\nsuperseded_by: stable.md", "400 ms"),
    }
    for key, (fields, value) in cases.items():
        (root / (key + ".md")).write_text(
            f'---\ntype: concept\ntitle: {key}\ndescription: Budget\ngenerated: {{at: "2026-12-01T00:00:00Z"}}\n'
            f'{fields}\nsources: [{{id: x, title: Measurement, resource: "doi:budget"}}]\n---\n'
            f"# Budget\n{value} [^x]\n[^x]: Original measurement.\n"
        )
    return list(cases)


def scenario(base, pim, fake, workspace, mode, move=False, publish=False):
    base.mkdir()
    home = base / "home"
    home.mkdir()
    project = base / "checkout"
    project.mkdir()
    names = fixture(project)
    install(home, mode)
    env = _env(base, Path(pim.__file__).resolve().parents[1])
    env.update(
        HOME=str(home),
        UV_OFFLINE="1",
        UV_PYTHON_DOWNLOADS="never",
        UV_CACHE_DIR=str(CACHE),
        PATH=str(fake["bin"]) + os.pathsep + env["PATH"],
        FAKE_ACPX_LOG=str(fake["log"]),
        TZ="UTC",
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HOME", str(home))
        run = _run(pim, project, plan_text())
    plan = run.plan.path.relative_to(project)
    rel = run.path.relative_to(project)

    def cli(verb, *args, code=0, archive=None):
        target = [archive] if archive else [project / plan, "--run", run.run_id, "--project", project]
        proc = subprocess.run(
            [sys.executable, ENTRY, "graph", verb, *target, *args],
            cwd=base,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc.returncode == code, (verb, proc.stdout[-1200:], proc.stderr[-500:])
        return json.loads(proc.stdout)

    result = cli(
        "research", "--question", QUESTION, "--name", "budget", "--okf-root", ".okf", "--okf-now", NOW
    )
    ready = cli("plan-next", code=10)
    assert ready["kind"] == "research:retrieve"
    attempt = ready["attempt"]
    if move:
        other = base / "another home"
        other.mkdir()
        shutil.rmtree(home)
        project = project.rename(base / "moved checkout")
        cache = base / "independent-cache"
        shutil.copytree(CACHE, cache, symlinks=True)
        env.update(HOME=str(other), UV_CACHE_DIR=str(cache), TZ="Pacific/Honolulu")
        page = project / ".okf/stable.md"
        original = page.read_bytes()
        page.write_bytes(original + b"!")
        assert cli("plan-next", code=2)["error"]["code"] == "okf-drift"
        page.write_bytes(original)
        lock = project / rel / "inputs/okf/adapter/okf_adapter.py.lock"
        approved = lock.read_bytes()
        lock.write_bytes(b"changed")
        assert cli("plan-next", code=2)["error"]["code"] == "inputs-tampered"
        lock.write_bytes(approved)
        again = cli("plan-next", code=10)
        assert again["attempt"] == attempt
        assert again["packet"]["okf"] == ready["packet"]["okf"]
        assert not (other / ".agents/skills").exists()
        replay = cli("research", "--question", QUESTION, "--name", "budget", "--okf-root", ".okf")
        assert replay["run"] == result["run"] and replay["okf"] == result["okf"]
    sources = []
    for i, key in enumerate(names, 1):
        page = cli("research-read", "--attempt", attempt, "--member", key + ".md")
        assert page["okf"]["footnotes"][0]["resource"] == "doi:budget"
        sources.append(dict(id=i, title=key, locator=key + ".md", okf=page["okf"]))
    assert sources[2]["okf"]["freshness"] == "stale"
    assert sources[3]["okf"]["superseded_by"] == "stable.md"
    decision = (
        "Choose 100 ms [1] over the draft 200 ms [2] because human review outranks machine confirmation. "
        "The 300 ms source [3] is stale and [4] is superseded by [1]. Throughput remains unknown."
    )
    actors = {**AGENTS, **RESEARCH_AGENTS}
    actors["research:retrieve"] = lambda p: {"status": "succeeded", "outputs": {"sources": sources}}
    actors["research:synthesize"] = lambda p: {"status": "succeeded", "outputs": {"draft": decision}}
    for _ in range(12):
        reply = actors[ready["kind"]](ready["packet"])
        output = base / "answer.json"
        output.write_text(json.dumps(reply))
        cli("plan-submit", "--attempt", ready["attempt"], "--result", output)
        if ready["kind"] == "validation:red-team":
            break
        ready = cli("plan-next", code=10)
    assert cli("plan-next")["state"] == "validated"
    references = cli("provenance")["revisions"][0]["evidence"]
    assert sorted(Path(r["file"]).name for r in references) == ["report.md", "sources.json"]
    assert all(r["verified"] and r["run"] == result["run"] for r in references)
    run_dir = project / rel
    files = [next(run_dir.rglob(name)) for name in ("report.md", "sources.json")]
    assert json.loads(files[1].read_text()) == sources and decision in files[0].read_text()
    digests = [hashlib.sha256(path.read_bytes()).hexdigest() for path in files]
    if publish:
        cli("execute", "--workspace", workspace, "--wait")
        cli("publish", "--workspace", workspace)
        archive = base / "archive alone"
        shutil.copytree(run_dir, archive, ignore=shutil.ignore_patterns("store"))
        shutil.rmtree(project)
        env.update(UV_CACHE_DIR=str(base / "empty"), HOME=str(base / "empty-home"))
        assert cli("verify", archive=archive)["problems"] == []
        dep = archive / "inputs/okf/adapter/okf_adapter.py.lock"
        dep.write_bytes(b"corrupt")
        assert cli("verify", archive=archive, code=2)["error"]["detail"]["problems"]
        dep.unlink()
        assert cli("verify", archive=archive, code=2)["error"]["detail"]["problems"]
    reports = result["reports"]
    return (
        sources,
        digests,
        result["okf"]["membership"],
        {k: v["counts"] for k, v in reports.items()},
        {k: v["provider"]["source"] for k, v in reports.items()},
    )


def test_provider_recovery_and_archive(tmp_path, pim_binding, fake_acpx, workspace):
    if not CACHE.is_dir():
        message = "Prepare offline optional cache with uv run --no-project -m tests.test_okf_env"
        if os.environ.get("MOMOTRON_PIM_REQUIRE") == "1":
            pytest.fail(message)
        pytest.skip(message)
    modes = ["none", "consume generate", "consume", "generate", "wrong consume generate"]
    control = None
    for i, mode in enumerate(modes):
        result = scenario(
            tmp_path / str(i), pim_binding, fake_acpx, workspace, mode, move=i == 1, publish=i == 1
        )
        if not i:
            control = result[:-1]
        assert result[:-1] == control
        for tool, capability in [("okf-scan", "consume"), ("okf-validate", "generate")]:
            assert result[-1][tool] == ("user" if capability in mode and "wrong" not in mode else "packaged")
