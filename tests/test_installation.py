"""Real installation: Vercel skills CLI into a sandbox, uv/uvx parity (REQ-MOMO-002, REQ-MOMO-012)."""

import json
import os
import shutil
import subprocess

import pytest
from conftest import ROOT, SKILL, Momo, record_evidence
from momotron_lib import diagram_backend

pytestmark = [pytest.mark.slow]
SKILLS_CLI = "skills@1.8.1"
# npm >= 12 `npx` no longer resolves a versioned package spec as the binary name; name both.
NPX = ["npx", "-y", f"--package={SKILLS_CLI}", "skills"]


def clean_env(home, xdg):
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONPATH")}
    npm_cache = subprocess.run(
        ["npm", "config", "get", "cache"], capture_output=True, text=True
    ).stdout.strip()
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(xdg),
        DO_NOT_TRACK="1",
        DISABLE_TELEMETRY="1",
        npm_config_cache=npm_cache,
        UV_CACHE_DIR=os.environ.get("UV_CACHE_DIR", str(os.path.expanduser("~/.cache/uv"))),
        # Renderer dependencies are build-machine tools, not source-checkout assets.
        MOMOTRON_DIAGRAM_CACHE=str(diagram_backend._cache().parent),
    )
    return env


@pytest.fixture(scope="module")
def installed(tmp_path_factory):
    if not shutil.which("npx"):
        pytest.skip("npx (Node.js) not available: install Node.js to certify `npx skills add`")
    base = tmp_path_factory.mktemp("sandbox")
    home, proj, xdg = base / "home", base / "proj", base / "xdg"
    home.mkdir()
    proj.mkdir()
    subprocess.run(["git", "init", "-q", str(proj)], check=True)
    env = clean_env(home, xdg)
    listing = subprocess.run(
        [*NPX, "add", str(ROOT), "--list"], cwd=proj, env=env, capture_output=True, text=True, timeout=300
    )
    add = subprocess.run(
        [*NPX, "add", str(ROOT), "--skill", "momotron", "-y", "--agent", "claude-code", "--copy"],
        cwd=proj,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    version = subprocess.run(
        [*NPX, "--version"], cwd=proj, env=env, capture_output=True, text=True, timeout=120
    ).stdout.strip()
    dest = proj / ".claude" / "skills" / "momotron"
    tree = sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file()) if dest.exists() else []
    record_evidence(
        "installation",
        {
            "cli": SKILLS_CLI,
            "cli_version": version,
            "list_exit": listing.returncode,
            "add_exit": add.returncode,
            "destination": ".claude/skills/momotron",
            "files": len(tree),
            "tree": tree,
        },
    )
    assert add.returncode == 0, add.stdout + add.stderr
    return {"listing": listing, "dest": dest, "proj": proj, "env": env, "tree": tree, "base": base}


@pytest.mark.req("REQ-MOMO-012")
def test_skills_cli_discovers_the_skill(installed):
    assert installed["listing"].returncode == 0
    assert "momotron" in installed["listing"].stdout


@pytest.mark.req("REQ-MOMO-002")
def test_installed_tree_is_complete_and_independent(installed):
    dest = installed["dest"]
    for rel in (
        "SKILL.md",
        "scripts/momotron.py",
        "scripts/momotron_lib/runner.py",
        "scripts/momotron_lib/diagram_backend.py",
        "scripts/momotron_lib/diagram_sources.py",
        "scripts/momotron_lib/diagram_views.py",
        "scripts/momotron_lib/diagrams.py",
        "references/diagrams.md",
        "agents/worker.md",
        "processes/planning-review/process.yaml",
        "processes/research/scripts/check_citations.py",
        "assets/render.js",
        "templates/plan/context.md",
        "schemas/plan.schema.json",
        "agents/reviewer.md",
        "scripts/momotron_lib/planning.py",
        "scripts/momotron_lib/verbs_plan.py",
        "processes/planning/process.yaml",
        "processes/planning-revision/agents/reviser.md",
        "processes/planning-draft/agents/drafter.md",
        "processes/planning-scope/agents/scoper.md",
        "processes/planning-investigate/agents/investigator.md",
        "processes/planning-review-handoff/process.yaml",
        "processes/planning-with-research/process.yaml",
        "examples/planning-assessed/process.yaml",
        "examples/planning-draft/process.yaml",
        "tools/registry.json",
        "tools/scripts/adr_index_check.py",
        "tools/scripts/index_entry.py",
        "graph/planning.edn",
        "graph/processes/plan-validation/process.edn",
        "graph/processes/plan-task/process.edn",
    ):
        assert (dest / rel).is_file(), rel
    assert not [p for p in dest.rglob("*") if p.is_symlink()]
    for f in dest.rglob("*.py"):
        assert str(ROOT) not in f.read_text()


@pytest.mark.req("REQ-MOMO-012")
def test_installed_copy_runs_a_plan_without_the_checkout(installed):
    dest, proj, env = installed["dest"], installed["proj"], installed["env"]
    env = dict(env, PATH=":".join(p for p in env["PATH"].split(":") if str(ROOT) not in p))
    momo = Momo(dest / "scripts" / "momotron.py", proj, env)
    _, out = momo("version", expect=0)
    assert out["skill_root"] == str(dest)
    momo("init", "--engine", "yaml", expect=0)
    momo("new", "inst", "--title", "Installed", "--objective", "prove the installed copy", expect=0)
    plan = proj / "Momotron/inst/plan.yaml"
    import yaml

    doc = yaml.safe_load(plan.read_text())
    doc["steps"] = [
        {
            "id": "r",
            "title": "research",
            "type": "process",
            "process": "research",
            "params": {"question": "q"},
        }
    ]
    plan.write_text(yaml.safe_dump(doc))
    _, out = momo("freeze", "inst", expect=0)
    assert out["processes"] == ["planning-review", "research"]
    closure = yaml.safe_load((proj / "Momotron/inst/processes/closure.yaml").read_text())
    assert closure["processes"]["research"]["source"]["origin"] == "catalog:research"
    momo("validate", "inst", expect=0)
    momo("render", "inst", expect=0)
    # planning runs from the installed catalog alone (frozen into the bundle's planning/workflow/)
    code, out = momo(
        "plan", "start", "boot", "--objective", "plan from the installed copy", "--actor", "alice"
    )
    assert code == 0 and out["phase"] == "planning", out
    code, out = momo("run", "boot")
    assert code == 10 and out["node"] == "planning/scope/capture", out
    wf = yaml.safe_load((proj / "Momotron/boot/planning/workflow/closure.yaml").read_text())
    assert wf["processes"]["planning"]["source"]["origin"] == "catalog:planning"


@pytest.mark.req("REQ-MOMO-012")
def test_uvx_and_uv_run_parity(tmp_path):
    env = clean_env(tmp_path / "home", tmp_path / "xdg")
    (tmp_path / "home").mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    run_uv = Momo(SKILL / "scripts" / "momotron.py", proj, env)
    run_uv("init", "--engine", "yaml", expect=0)
    run_uv("new", "par", "--title", "Parity", "--objective", "same bytes", expect=0)
    run_uv("freeze", "par", expect=0)
    outs = {}
    for label, cmd in (
        ("uv", ["uv", "run", "--no-project", "--quiet", str(SKILL / "scripts/momotron.py")]),
        ("uvx", ["uvx", "--quiet", "--no-cache", "--from", str(ROOT), "momotron"]),
    ):
        res = {}
        for args in (["version"], ["validate", "par"], ["status", "par"], ["config"]):
            p = subprocess.run(cmd + args, cwd=proj, env=env, capture_output=True, text=True, timeout=600)
            assert p.returncode == 0, (label, args, p.stderr)
            d = json.loads(p.stdout)
            d.pop("skill_root", None)
            res[args[0]] = d
        outs[label] = res
    assert outs["uv"] == outs["uvx"]
    # the uvx-built wheel carries the planning catalog: start planning through it, no checkout paths
    uvx = ["uvx", "--quiet", "--no-cache", "--from", str(ROOT), "momotron"]
    p = subprocess.run(
        [*uvx, "plan", "start", "wheel", "--objective", "via the wheel", "--actor", "alice"],
        cwd=proj,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    p = subprocess.run(
        [*uvx, "next", "wheel"], cwd=proj, env=env, capture_output=True, text=True, timeout=600
    )
    nxt = json.loads(p.stdout)
    assert nxt["node"] == "planning/scope/capture" and "/_skill/" not in json.dumps(nxt["packet"]["role"])
    assert nxt["packet"]["role"]["text"].startswith("# Request capture")
    record_evidence("uvx-parity", {"commands": list(outs["uv"]), "identical": True, "wheel_planning": True})
