"""Real installation: Vercel skills CLI into a sandbox, uv/uvx parity (REQ-MOMO-002, REQ-MOMO-012)."""

import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
from conftest import ROOT, SKILL, Momo, record_evidence

pytestmark = [pytest.mark.slow]
SKILLS_CLI = "skills@1.8.1"
PREVIOUS_RELEASE = "c0cbd98"
# npm >= 12 `npx` no longer resolves a versioned package spec as the binary name; name both.
NPX = ["npx", "-y", f"--package={SKILLS_CLI}", "skills"]


def clean_env(home, xdg):
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("VIRTUAL_ENV", "PYTHONPATH", "CLAUDE_CONFIG_DIR", "AGENTS_HOME")
        and not k.startswith("MOMOTRON_")
    }
    npm_cache = (
        subprocess.run(
            ["npm", "config", "get", "cache"], capture_output=True, text=True, timeout=20
        ).stdout.strip()
        if shutil.which("npm")
        else str(home / ".npm")
    )
    uv_cache = subprocess.check_output(["uv", "cache", "dir"], text=True, timeout=20).strip()
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(xdg),
        XDG_DATA_HOME=str(home / ".local/share"),
        XDG_STATE_HOME=str(home / ".local/state"),
        XDG_CACHE_HOME=str(home / ".cache"),
        XDG_BIN_HOME=str(home / ".local/bin"),
        DO_NOT_TRACK="1",
        DISABLE_TELEMETRY="1",
        npm_config_cache=npm_cache,
        UV_CACHE_DIR=uv_cache,
        UV_PYTHON=str(Path(sys.executable).resolve()),
        UV_PYTHON_INSTALL_DIR=str(home / ".local/share/uv/python"),
        UV_TOOL_DIR=str(home / ".local/share/uv/tools"),
        UV_TOOL_BIN_DIR=str(home / ".local/bin"),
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
        [*NPX, "add", str(ROOT), "--skill", "momotron", "momorun", "-y", "--agent", "claude-code", "--copy"],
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
    assert "momorun" in installed["listing"].stdout


@pytest.mark.req("REQ-MOMO-012")
def check_model_catalog(selector, launcher, env, catalog, lookups, dispatch, astra, sol):
    rows = [astra, "magpie codex/gpt-6.9-sol", sol, "magpie codex/gpt-7.99-astra"]
    for family in ("astra", "sol"):
        rows.extend(
            [
                f"other codex/gpt-99-{family}",
                f"magpie other/gpt-99-{family}",
                f"magpie codex/gpt-99-{family}-preview",
                f"magpie codex/gpt-99x-{family}",
            ]
        )

    def reject(command, diagnostic):
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30)
        assert result.returncode and not result.stdout and diagnostic in result.stderr
        assert not dispatch.exists()

    for arguments in ([], ["other"], ["sol", "astra"]):
        reject([selector, *arguments], "Usage")
    assert not lookups.exists()
    for contents, status in [(astra, "0"), (sol, "0"), ("", "0"), (astra + "\n" + sol, "7")]:
        catalog.write_text(contents + "\n")
        env["CATALOG_STATUS"] = status
        for family in ("astra", "sol"):
            if status != "0" or not contents.endswith(family):
                reject([selector, family], "--list-models" if status != "0" else family)
        if status != "0" or not contents.endswith("sol"):
            reject(launcher, "--list-models" if status != "0" else "sol")
    env["CATALOG_STATUS"] = "0"
    for table in (rows, rows[::-1]):
        catalog.write_text("provider model context\n" + "".join(f"{row} 1000\n" for row in table))
        for family, winner in [("astra", astra), ("sol", sol)]:
            assert subprocess.check_output([selector, family], env=env, text=True, timeout=30) == (
                winner.replace(" ", "/") + "\n"
            )


def test_installed_momorun_helpers(installed, tmp_path):
    helpers = installed["dest"].parent / "momorun" / "scripts"
    env = installed["env"].copy()
    proj = installed["proj"]
    execute = [helpers / "execute", "demo", proj]
    refused = subprocess.run(execute, env=env, capture_output=True, text=True, timeout=30)
    assert refused.returncode == 2 and "linked worktree" in refused.stderr

    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "commit",
            "--allow-empty",
            "-m",
            "init",
        ],
        cwd=proj,
        env=env,
        check=True,
    )
    delivery = tmp_path / "delivery tree"
    subprocess.run(["git", "worktree", "add", "-b", "delivery", delivery], cwd=proj, env=env, check=True)
    selector = helpers / "select-model"
    assert os.access(selector, os.X_OK)
    catalog = tmp_path / "catalog"
    lookups = tmp_path / "lookups"
    dispatch = tmp_path / "dispatch"
    pi = tmp_path / "pi"
    pi.write_text(
        '#!/bin/sh\n[ "$#" = 1 ] && [ "$1" = --list-models ] || exit 64\n'
        'echo lookup >> "$LOOKUPS"\ncat "$CATALOG"\nexit "$CATALOG_STATUS"\n'
    )
    pi.chmod(0o755)
    env.update(CATALOG=str(catalog), LOOKUPS=str(lookups), DISPATCH=str(dispatch), CATALOG_STATUS="0")
    acpx = tmp_path / "acpx"
    acpx.write_text(
        '#!/bin/sh\necho transport >> "$DISPATCH"\necho "raw output"\necho "raw diagnostic" >&2\nexit 17\n'
    )
    acpx.chmod(0o755)
    cli = tmp_path / "fixture.py"
    cli.write_text(
        "import json, os, subprocess, sys\n"
        'if sys.argv[2] == "worktree-check":\n'
        '    assert sys.argv[3:] == ["--workspace", os.environ["DELIVERY"]]\n'
        '    root = os.environ["DELIVERY"]\n'
        '    admin = subprocess.check_output(["git", "-C", root, "rev-parse", "--absolute-git-dir"], text=True).strip()\n'
        '    print(json.dumps(dict(result="ok", root=root, git_dir=admin, ref="refs/heads/demo")))\n'
        "    sys.exit(0)\n"
        'if sys.argv[2] == "observe":\n'
        '    assert sys.argv[3:6] == ["demo", "--compact", "--expect-run"]\n'
        "    expected = sys.argv[6]\n"
        '    if expected == "error":\n'
        '        print(json.dumps({"result":"error", "error":{"code":"store-open"}}))\n'
        "        sys.exit(2)\n"
        '    if expected != "r1":\n'
        '        print(json.dumps({"result":"superseded", "expected_run_id":expected, "actual_run_id":"r1"}))\n'
        "        sys.exit(13)\n"
        '    print(json.dumps({"result":"blocked-human", "plan":"demo", "run_id":"r1", '
        '"closed_tasks":0, "total_tasks":1, "interventions":[{"request_id":"gate"}]}))\n'
        "    sys.exit(11)\n"
        'open(os.environ["DISPATCH"], "a").write("cli\\n")\n'
        'p = subprocess.run(["acpx", "pi", "prompt"], capture_output=True, text=True)\n'
        's = subprocess.run(["acpx", "pi", "sessions", "show"], capture_output=True, text=True)\n'
        "print(json.dumps([sys.argv[1:], os.getcwd(), p.stdout, p.stderr, p.returncode, s.stdout]))\n"
    )
    env.update(DELIVERY=str(delivery), MOMOTRON_CLI=str(cli), PATH=f"{tmp_path}:{env['PATH']}")
    launcher = [helpers / "execute", "demo", delivery]
    astra = "magpie codex/gpt-8-astra"
    sol = "magpie codex/gpt-6.10-sol"
    check_model_catalog(selector, launcher, env, catalog, lookups, dispatch, astra, sol)
    lookups.write_text("")
    out = subprocess.check_output(launcher, env=env, text=True, timeout=30)
    assert lookups.read_text() == "lookup\n"
    args, cwd, stdout, stderr, exit_code, session = json.loads(out)
    assert args == [
        "graph",
        "execute",
        "demo",
        "--workspace",
        str(delivery),
        "--require-linked-worktree",
        "--acpx-agent",
        "pi",
        "--model",
        sol.replace(" ", "/"),
        "--controller",
        "agent",
        "--timeout",
        "3600",
        "--controller-timeout",
        "3600",
    ]
    assert cwd == str(delivery)
    assert (stdout, stderr, exit_code, session) == ("acpx prompt exit 17\n", "", 17, "raw output\n")
    catalog.write_text("magpie codex/gpt-9-astra\nmagpie codex/gpt-10-sol\n")
    assert subprocess.check_output(launcher, env=env, text=True, timeout=30) == out
    assert lookups.read_text() == "lookup\n"
    assert (
        subprocess.check_output([selector, "astra"], env=env, text=True, timeout=30)
        == "magpie/codex/gpt-9-astra\n"
    )
    next_args = json.loads(
        subprocess.check_output([helpers / "execute", "next", delivery], env=env, text=True, timeout=30)
    )[0]
    expected = args.copy()
    expected[2] = "next"
    expected[args.index("--model") + 1] = "magpie/codex/gpt-10-sol"
    assert next_args == expected
    assert lookups.read_text() == "lookup\n" * 3
    progress = [helpers / "progress", delivery, "demo"]
    status = json.loads(subprocess.check_output([*progress, "r1"], env=env, text=True, timeout=30))
    assert status["interventions"] == [{"request_id": "gate"}] and status["result"] == "blocked-human"
    stale = subprocess.run([*progress, "old"], env=env, capture_output=True, text=True, timeout=30)
    assert stale.returncode == 13 and json.loads(stale.stdout)["actual_run_id"] == "r1"
    failed = subprocess.run([*progress, "error"], env=env, capture_output=True, text=True, timeout=30)
    assert failed.returncode == 2 and json.loads(failed.stdout)["error"]["code"] == "store-open"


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
        "selftest/fake_acpx_graph.py",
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
    for name, data in approved_okf_files().items():
        assert (dest / name).read_bytes() == data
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
@pytest.mark.req("REQ-MOMO-020")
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
    for module in ("okf_sync", "okf_review", "okf_finish", "okf_proposal", "okf_stage", "okf_draft"):
        assert "momotron_lib/" + module + ".py" in wheel_paths
        assert any(name.endswith("/scripts/momotron_lib/" + module + ".py") for name in source_paths)
    assert "momotron_lib/cli.py" in wheel_paths
    assert "momotron_lib/__main__.py" in wheel_paths
    assert "momotron_lib/_skill/selftest/fake_acpx_graph.py" in wheel_paths
    assert any(p.endswith("/selftest/fake_acpx_graph.py") for p in source_paths)
    assert b"Requires-Dist: pydantic<3,>=2\n" in metadata
    assert "momotron_lib/_skill/examples/graph-plan/plan.edn" in wheel_paths
    assert not any(
        p.endswith((".yaml", ".yml", "/yamlio.py", "/pim_convert.py")) for p in source_paths + wheel_paths
    )
    assert not any("/.momotron/plans/" in p for p in source_paths + wheel_paths)
    assert b"pyyaml" not in metadata.lower()
    with (
        tarfile.open(next(tmp_path.glob("*.tar.gz"))) as source,
        zipfile.ZipFile(next(tmp_path.glob("*.whl"))) as wheel,
    ):
        for rel, data in approved_okf_files().items():
            member = next(name for name in source_paths if name.endswith("/skills/momotron/" + rel))
            stream = source.extractfile(member)
            assert stream is not None and stream.read() == data
            assert wheel.read("momotron_lib/_skill/" + rel) == data
    for names in (source_paths, wheel_paths):
        assert not any(name.endswith("/SKILL.md") and "/tools/" in name for name in names)
        assert not any("/yaml/" in name for name in names)


def _scratch_tool_env(tmp_path, pim_binding):
    home = tmp_path / "home"
    config = home / ".config" / "momotron"
    config.mkdir(parents=True)
    site = Path(pim_binding.__file__).parents[1]
    (config / "config.json").write_text(json.dumps({"schema_version": 1, "pim": {"site": str(site)}}))
    env = clean_env(home, config.parent)
    env["TMPDIR"] = str(tmp_path)
    env["PATH"] = os.pathsep.join(
        entry
        for entry in env["PATH"].split(os.pathsep)
        if entry and not Path(entry).resolve().is_relative_to(ROOT)
    )
    return home, env


@pytest.mark.req("REQ-MOMO-012")
def test_built_wheel_runs_controller(tmp_path, pim_binding):
    home, env = _scratch_tool_env(tmp_path, pim_binding)
    built = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path), str(ROOT)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    wheel = next(tmp_path.glob("*.whl"))
    installed = subprocess.run(
        ["uv", "tool", "install", "--from", str(wheel), "momotron"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    proc = subprocess.run(
        [home / ".local/bin/momotron", "selftest", "--backend", "edn"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert Path(report["skill_root"]).is_relative_to(home)
    assert any(check["name"] == "edn: run" and check["ok"] for check in report["checks"])
    assert any(check["name"] == "edn: native controller" and check["ok"] for check in report["checks"])


@pytest.mark.req("REQ-MOMO-012")
def test_global_installs_run_selftest_and_continue(tmp_path, request):
    from momotron_lib.verbs_selftest import _owners

    if not shutil.which("npx"):
        pytest.skip("npx (Node.js) is required for the scratch-home global skill install")
    pim_binding = request.getfixturevalue("pim_binding")
    base_has_release = (
        subprocess.run(
            ["git", "rev-parse", "--verify", f"{PREVIOUS_RELEASE}^{{commit}}"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=20,
        ).returncode
        == 0
    )
    home, env = _scratch_tool_env(tmp_path, pim_binding)
    skill = home / ".claude/skills/momotron/scripts/momotron.py"
    cli = home / ".local/bin/momotron"
    reports = {}
    try:
        for cmd in (
            [
                *NPX,
                "add",
                str(ROOT),
                "--skill",
                "momotron",
                "momorun",
                "--agent",
                "claude-code",
                "--copy",
                "-y",
                "--global",
            ],
            ["uv", "tool", "install", "--from", str(ROOT), "momotron"],
        ):
            proc = subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=300)
            assert proc.returncode == 0, proc.stdout + proc.stderr
        assert skill.is_file() and cli.is_file()
        companion = skill.parent.parent.parent / "momorun"
        assert (companion / "SKILL.md").is_file()
        for helper in ("execute", "select-model", "progress", "transport/acpx"):
            assert os.access(companion / "scripts" / helper, os.X_OK)
        previous = ["--continue-from", PREVIOUS_RELEASE, "--checkout", str(ROOT)] if base_has_release else []
        for name, cmd in (
            ("skill", ["uv", "run", "--no-project", "--quiet", str(skill), "selftest"]),
            ("wheel", [str(cli), "selftest", *previous]),
        ):
            proc = subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=600)
            assert proc.returncode == 0, proc.stdout + proc.stderr
            report = json.loads(proc.stdout)
            assert report["result"] == "ok" and all(c["ok"] for c in report["checks"])
            assert Path(report["skill_root"]).is_relative_to(home)
            assert {"edn", "ladybug"} <= report["backend_seconds"].keys()
            assert report["source_revision"] == pim_binding.capabilities()["build"]["source_revision"]
            reports[name] = report
        if base_has_release:
            continuation = reports["wheel"]["continuation"]
            assert continuation["revision"].startswith(PREVIOUS_RELEASE)
            assert continuation["backend"] == "edn"
            assert continuation["archive_checks_skipped"] == ["absolute_paths", "findings"]
            checks = {c["name"] for c in reports["wheel"]["checks"]}
            assert {
                "continued: resume",
                "continued: run",
                "continued: publish",
                "continued: verify",
                "continued: store retained",
            } <= checks
    finally:
        assert _owners(tmp_path.resolve()) == []
        assert not list(tmp_path.glob("momotron-selftest-*"))
    (tmp_path / "selftest-reports.json").write_text(json.dumps(reports, indent=2))
    if not base_has_release:
        pytest.skip(
            f"scratch-home installs passed; continuation needs {PREVIOUS_RELEASE} in the checkout history"
        )


def approved_okf_files():
    import hashlib

    root = SKILL / "tools/okf"
    manifest = json.loads((root / "manifest.json").read_bytes())
    names = [
        "tools/okf/manifest.json",
        "tools/okf_adapter.py",
        "tools/okf_adapter.py.lock",
        "tools/registry.json",
    ]
    names.extend(
        [
            "tools/scripts/okf_sync.py",
            "graph/processes/okf-sync/process.edn",
            "graph/processes/okf-sync/agents/generator.md",
            "graph/examples/okf-sync/plan.edn",
            "graph/examples/okf-sync/proposal.json",
            "graph/examples/okf-sync/README.md",
            "graph/examples/okf-sync/workspace/bundle/change.md",
            "graph/examples/okf-sync/workspace/bundle/index.md",
            "graph/examples/okf-sync/workspace/bundle/notes.txt",
            "graph/examples/okf-sync/workspace/evidence/change.md",
            "graph/examples/okf-sync/workspace/evidence/choice.json",
        ]
    )
    for row in manifest["files"].values():
        assert hashlib.sha256((root / row["path"]).read_bytes()).hexdigest() == row["sha256"]
        names.append("tools/okf/" + row["path"])
    return {name: (SKILL / name).read_bytes() for name in names}


@pytest.mark.req("REQ-MOMO-012")
@pytest.mark.req("REQ-MOMO-020")
def test_okf_clean_install_parity(tmp_path, pim_binding):
    import hashlib

    home, env = _scratch_tool_env(tmp_path, pim_binding)

    def launch(argv, cwd, environment, expected=0):
        proc = subprocess.run(argv, cwd=cwd, env=environment, capture_output=True, text=True, timeout=180)
        assert proc.returncode in (expected if isinstance(expected, tuple) else (expected,)), (
            argv,
            proc.stdout,
            proc.stderr,
        )
        return proc.stdout

    launch(["uv", "build", "--wheel", "--out-dir", tmp_path, ROOT], tmp_path, env)
    launch(["uv", "tool", "install", "--from", next(tmp_path.glob("*.whl")), "momotron"], tmp_path, env)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env.pop("VIRTUAL_ENV", None)
    env["PYTHONSAFEPATH"] = "1"
    standalone = home / "skills/momotron"
    shutil.copytree(
        SKILL, standalone, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".lsp", ".clj-kondo")
    )
    forms = {
        "wheel": [home / ".local/bin/momotron"],
        "skill": [sys.executable, "-I", standalone / "scripts/momotron.py"],
    }
    decisions = []
    for label, command in forms.items():
        project = tmp_path / label
        project.mkdir()
        offline = dict(
            env,
            UV_CACHE_DIR=str(project / "empty-cache"),
            UV_OFFLINE="1",
            UV_PYTHON_DOWNLOADS="never",
            PYTHONNOUSERSITE="1",
            PYTHONDONTWRITEBYTECODE="1",
        )

        def cli(*args, expected=0, command=command, project=project, offline=offline):
            return json.loads(launch([*command, *args], project, offline, expected))

        root = Path(cli("version")["skill_root"])
        assert root.resolve().is_relative_to(home)
        assert (root.resolve() == standalone.resolve()) == (label == "skill")
        assert not root.resolve().is_relative_to(SKILL.resolve())
        assert not offline.get("PYTHONPATH") and not offline.get("VIRTUAL_ENV")
        assert [p.relative_to(root).as_posix() for p in root.rglob("SKILL.md")] == ["SKILL.md"]
        assert not (home / ".agents/skills").exists()
        for name, data in approved_okf_files().items():
            assert (root / name).read_bytes() == data
        cli("init")
        cli("new", "basic", "--objective", "Basic planning")
        cli("status", "basic")
        cli("graph", "start", "basic")
        assert not (project / ".okf").exists()
        assert not Path(offline["UV_CACHE_DIR"]).exists()
        assert cli("okf", "preflight", expected=2)["code"] == "setup-required"
        bundle = project / ".okf"
        bundle.mkdir()
        (bundle / "index.md").write_text('---\nokf_version: "0.3"\n---\n# Index\n')
        cold = cli(
            "graph",
            "research",
            "basic",
            "--question",
            "Cold?",
            "--okf-root",
            ".okf",
            "--okf-validation",
            "required",
            expected=2,
        )
        assert cold["error"]["code"] == "okf-blocked"
        sync = installed_okf_example(project, root, cli)
        baseline = sync.bundle.joinpath("change.md").read_bytes()
        blocked = sync.cli("controller-step", codes=(2,))
        assert blocked["result"] == "error" and blocked["error"]["code"].startswith("okf-")
        assert sync.bundle.joinpath("change.md").read_bytes() == baseline
        assert not list(sync.bundle.glob(".okf-*")) and not list(sync.root.rglob("*.receipt.json"))
        # Only this explicit setup phase can populate the optional dependency cache.
        setup_env = dict(offline)
        setup_env.pop("UV_OFFLINE")
        assert json.loads(launch([*command, "okf", "setup"], project, setup_env))["available"]
        assert cli("okf", "preflight")["version"] == "6.0.5"
        sync.cli("resume")
        installed_okf_finish(sync)
        assert not (home / ".agents/skills").exists()
        (bundle / "page.md").write_text(
            "---\ntype: concept\ntitle: Page\ndescription: Example\n---\n# Page\n"
        )
        result = cli(
            "graph",
            "research",
            "basic",
            "--question",
            "What is indexed?",
            "--okf-root",
            ".okf",
            "--okf-now",
            "2026-12-26T00:00:00Z",
            "--okf-validation",
            "required",
        )
        registry = hashlib.sha256((root / "tools/registry.json").read_bytes()).hexdigest()
        for report in result["reports"].values():
            assert report["verdict"] == "pass" and report["registry_sha256"] == registry
            assert report["provider"]["source"] == "packaged"
        assert result["reports"]["okf-scan"]["counts"]["concepts"] == 1
        decisions.append(result["reports"])
    assert decisions[0] == decisions[1]


def installed_okf_example(project, root, invoke):
    """Planning actors supply JSON only. Each command runs under the selected installation."""
    from test_graph_planning import AGENTS
    from test_okf_sync_e2e import Session

    example = root / "graph/examples/okf-sync"

    class Installed(Session):
        def __init__(self):
            self.base = project
            self.ws = shutil.copytree(example / "workspace", project / "checkout")
            self.bundle = self.ws / "bundle"
            self.example = example
            invoke("graph", "new", "sync-example", "--template", example / "plan.edn")
            info = invoke("graph", "start", "sync-example")
            self.run_id = info["run_id"]
            self.root = Path(info["run_dir"])
            assert self.root.resolve().is_relative_to(project.resolve())

        def cli(self, verb, *args, codes=(0,), env=None, archive=None, inject=None):
            assert env is None and archive is None and inject is None
            if verb in {"controller-step", "observe", "okf-context", "worker-reply", "close", "publish"}:
                args = ("--workspace", self.ws, *args)
            return invoke("graph", verb, "sync-example", "--run", self.run_id, *args, expected=codes)

    case = Installed()
    ready = case.cli("plan-next", codes=(10,))
    for _ in range(12):
        answer = AGENTS[ready["kind"]](ready["packet"])
        case.cli("plan-submit", "--attempt", ready["attempt"], "--result", case.packet(answer))
        ready = case.cli("plan-next", codes=(0, 10))
        if ready.get("state") == "validated":
            return case
    pytest.fail("installed example did not validate")


def installed_okf_finish(case):
    from test_okf_sync_e2e import check_update, providers, reviewed, sha

    assert providers(case) == {"consume": "packaged", "generate": "packaged"}
    manifest = reviewed(case)
    case.finish()
    receipt = check_update(case, manifest)
    assert set(providers(case).values()) == {"packaged"}
    assert manifest["validation"]["verdict"] == "pass"
    payload = json.loads(receipt.read_bytes())
    assert all(sha(case.ws / name) == want for name, want in payload["artifacts"].items())
    case.cli("publish", "--refuse-drift")
    assert case.cli("verify")["problems"] == []
