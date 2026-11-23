"""Real installation: Vercel skills CLI into a sandbox, uv/uvx parity (REQ-MOMO-002, REQ-MOMO-012)."""

import json
import os
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest
from conftest import ROOT, SKILL, Momo, record_evidence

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
        "scripts/momotron_lib/graph_execute.py",
        "scripts/momotron_lib/graph_layout.py",
        "scripts/momotron_lib/graph_planning.py",
        "scripts/momotron_lib/verbs_plan.py",
        "assets/render.js",
        "schemas/config.schema.json",
        "examples/graph-plan/plan.edn",
        "tools/registry.json",
        "tools/scripts/adr_index_check.py",
        "tools/scripts/index_entry.py",
        "graph/planning.edn",
        "graph/processes/plan-validation/process.edn",
        "graph/processes/plan-task/process.edn",
    ):
        assert (dest / rel).is_file(), rel
    assert not list(dest.rglob("*.yaml"))
    assert not list(dest.rglob("*.yml"))
    assert not [p for p in dest.rglob("*") if p.is_symlink()]
    for f in dest.rglob("*.py"):
        assert str(ROOT) not in f.read_text()


@pytest.mark.req("REQ-MOMO-012")
def test_installed_copy_creates_a_graph_plan_without_the_checkout(installed):
    dest, proj, env = installed["dest"], installed["proj"], installed["env"]
    env = dict(env, PATH=":".join(p for p in env["PATH"].split(":") if str(ROOT) not in p))
    momo = Momo(dest / "scripts" / "momotron.py", proj, env)
    _, out = momo("version", expect=0)
    assert out["skill_root"] == str(dest)
    momo("init", expect=0)
    _, out = momo("new", "inst", "--title", "Installed", "--objective", "prove the installed copy", expect=0)
    plan = proj / ".momotron/plans/inst/plan.edn"
    assert Path(out["plan_file"]) == plan
    assert ':id "inst"' in plan.read_text()
    _, out = momo("status", "inst", expect=0)
    assert out["engine"] == "graph"


@pytest.mark.req("REQ-MOMO-012")
def test_uvx_and_uv_run_parity(tmp_path):
    env = clean_env(tmp_path / "home", tmp_path / "xdg")
    (tmp_path / "home").mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    run_uv = Momo(SKILL / "scripts" / "momotron.py", proj, env)
    run_uv("init", expect=0)
    run_uv("new", "par", "--title", "Parity", "--objective", "same bytes", expect=0)
    outs = {}
    for label, cmd in (
        ("uv", ["uv", "run", "--no-project", "--quiet", str(SKILL / "scripts/momotron.py")]),
        ("uvx", ["uvx", "--quiet", "--no-cache", "--from", str(ROOT), "momotron"]),
    ):
        res = {}
        for args in (["version"], ["status", "par"], ["config"]):
            p = subprocess.run(cmd + args, cwd=proj, env=env, capture_output=True, text=True, timeout=600)
            assert p.returncode == 0, (label, args, p.stderr)
            d = json.loads(p.stdout)
            d.pop("skill_root", None)
            res[args[0]] = d
        outs[label] = res
    assert outs["uv"] == outs["uvx"]
    # The wheel includes the EDN template used to create new plans.
    uvx = ["uvx", "--quiet", "--no-cache", "--from", str(ROOT), "momotron"]
    p = subprocess.run(
        [*uvx, "new", "wheel", "--objective", "via the wheel"],
        cwd=proj,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    out = json.loads(p.stdout)
    assert out["engine"] == "graph"
    assert ':id "wheel"' in Path(out["plan_file"]).read_text()
    record_evidence("uvx-parity", {"commands": list(outs["uv"]), "identical": True, "wheel_planning": True})


@pytest.mark.req("REQ-MOMO-002")
def test_source_and_wheel_ship_only_graph_runtime(tmp_path):
    proc = subprocess.run(
        ["uv", "build", "--out-dir", str(tmp_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    with tarfile.open(next(tmp_path.glob("*.tar.gz"))) as source:
        source_paths = source.getnames()
    with zipfile.ZipFile(next(tmp_path.glob("*.whl"))) as wheel:
        wheel_paths = wheel.namelist()
        metadata = wheel.read(next(p for p in wheel_paths if p.endswith("/METADATA")))
    assert "momotron_lib/cli.py" in wheel_paths
    assert "momotron_lib/_skill/examples/graph-plan/plan.edn" in wheel_paths
    assert not any(
        p.endswith((".yaml", ".yml", "/yamlio.py", "/pim_convert.py")) for p in source_paths + wheel_paths
    )
    assert not any("/.momotron/plans/" in p for p in source_paths + wheel_paths)
    assert b"pyyaml" not in metadata.lower()
