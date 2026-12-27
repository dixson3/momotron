"""Distribution basics (REQ-MOMO-002)."""

import json
import re
import subprocess
from pathlib import Path

import pytest
from conftest import ROOT, SKILL, run_entry

FORBIDDEN = re.compile(r"\b(cargo|rustc|bd\s|beads|yoshiko|yf\s)", re.I)


@pytest.mark.req("REQ-MOMO-002")
def test_version_in_process(run_cli):
    code, out = run_cli("version")
    assert code == 0 and out["version"] == "0.1.0"
    assert Path(out["skill_root"]) == SKILL


@pytest.mark.req("REQ-MOMO-002")
def test_entry_script_runs_from_foreign_cwd(tmp_path):
    proc = run_entry(["version"], cwd=tmp_path, tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert '"version": "0.1.0"' in proc.stdout


@pytest.mark.req("REQ-MOMO-002")
def test_plan_commands_share_project_collection(tmp_path, monkeypatch, run_cli):
    project = tmp_path / "repo"
    subdir = project / "src/component"
    subdir.mkdir(parents=True)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    subprocess.run(["git", "init", "--quiet", str(project)], check=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(foreign)

    def ok(*args):
        code, out = run_cli(*args)
        assert code == 0, out
        return out

    default = ok("new", "same", "--project", project)
    assert Path(default["path"]) == project / ".momotron/plans/same"
    config = project / ".momotron/config.json"
    config.write_text(json.dumps({"plans_root": "docs/plans"}))
    collection = project / "docs/plans"
    assert ok("init", "--project", project)["plans_root"] == str(collection)
    monkeypatch.chdir(subdir)
    assert ok("config", "show")["plans_root"] == str(collection)
    ordinary = ok("new", "same")
    assert Path(ordinary["plan_file"]) == collection / "same/plan.edn"
    graph = ok("graph", "new", "other")
    assert Path(graph["plan_file"]) == collection / "other/plan.edn"
    for args in (("graph", "list"), ("status",)):
        report = ok(*args)
        assert report["plans_root"] == str(collection)
        assert [p["path"] for p in report["plans"]] == [graph["path"], ordinary["path"]]
    assert ok("plan", "status", "same")["path"] == ordinary["path"]
    assert ok("status", "../../.momotron/plans/same")["path"] == default["path"]

    monkeypatch.chdir(foreign)
    override = ("--project", project, "--set", "plans_root=manual/drafts/team/plans")
    deeper = project / "manual/drafts/team/plans"
    assert ok("config", "show", *override)["plans_root"] == str(deeper)
    deep_plan = ok("graph", "new", "same", *override)
    assert Path(deep_plan["path"]) == deeper / "same"
    assert ok("graph", "show", "same", *override)["path"] == deep_plan["path"]
    assert ok("graph", "show", ordinary["path"], *override)["path"] == ordinary["path"]
    assert ok("status", default["path"], *override)["path"] == default["path"]
    assert ok("graph", "list", *override)["plans"][0]["path"] == deep_plan["path"]
    assert ok("status", *override)["plans_root"] == str(deeper)


def test_entry_script_declares_pep723_dependencies():
    text = (SKILL / "scripts" / "momotron.py").read_text()
    assert "# /// script" in text and 'dependencies = ["pydantic>=2,<3"]' in text


@pytest.mark.parametrize(
    "argv",
    [
        ["convert"],
        ["pim", "convert"],
        ["ready"],
        ["next"],
        ["claim"],
        ["submit"],
        ["freeze"],
        ["review"],
        ["approve"],
        ["progress"],
        ["supervise"],
        ["advise"],
        ["trial"],
        ["adapter"],
        ["diagrams"],
        ["successor"],
        ["gate"],
        ["decide"],
        ["recover"],
        ["plan", "cancel", "demo"],
        ["new", "demo", "--engine", "yaml"],
    ],
)
def test_yaml_commands_are_absent_from_parser(argv):
    from momotron_lib.cli import build_parser

    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(argv)
    assert exc.value.code == 2


def test_archived_bundle_is_untouched_and_excluded_from_graph_commands(tmp_path, run_cli):
    archive = tmp_path / ".momotron" / "plans" / "demo"
    archive.mkdir(parents=True)
    evidence = archive / "plan.yaml"
    evidence.write_bytes(b"schema_version: 1\nid: demo\n")
    evidence_before = evidence.read_bytes()
    assert run_cli("status", "--project", tmp_path)[1]["plans"] == []
    for command in ("status", "validate", "resume", "run", "render", "serve"):
        code, out = run_cli(command, archive, "--project", tmp_path)
        assert code == 2 and out["error"]["code"] == "plan-not-found"
    code, out = run_cli("new", "demo", "--project", tmp_path)
    assert code == 2 and out["error"]["code"] == "plan-exists"
    code, reply = run_cli("new", "active", "--project", tmp_path)
    assert code == 0 and Path(reply["plan_file"]).is_file()
    assert [plan["plan"] for plan in run_cli("status", "--project", tmp_path)[1]["plans"]] == ["active"]
    assert evidence.read_bytes() == evidence_before


@pytest.mark.req("REQ-MOMO-002")
def test_license_is_mit_2026_james_dixson():
    text = (ROOT / "LICENSE").read_text()
    assert text.startswith("MIT License") and "Copyright (c) 2026 James Dixson" in text


@pytest.mark.req("REQ-MOMO-002")
def test_runtime_tree_has_no_rust_or_beads_dependency():
    offenders = []
    for path in SKILL.rglob("*"):
        if path.is_file() and path.suffix in {".py", ".yaml", ".toml", ".sh", ".js"}:
            for i, line in enumerate(path.read_text().splitlines(), 1):
                if FORBIDDEN.search(line):
                    offenders.append(f"{path.relative_to(ROOT)}:{i}: {line.strip()}")
    assert not offenders, offenders
    assert not list(ROOT.glob("**/Cargo.toml"))


def runtime_package_dirs(root: Path) -> list[Path]:
    """Every ``momotron_lib`` directory under ``root``. Plan bundles (``.momotron``) are data: a
    published run archive holds copies of the files its workers changed."""
    skip = {".venv", ".momotron"}
    return sorted(p for p in root.rglob("momotron_lib") if not skip & set(p.relative_to(root).parts))


@pytest.mark.req("REQ-MOMO-002")
def test_no_runtime_file_outside_skill_tree():
    assert runtime_package_dirs(ROOT) == [SKILL / "scripts" / "momotron_lib"]


@pytest.mark.req("REQ-MOMO-002")
def test_a_stray_runtime_package_is_found_outside_plan_bundles(tmp_path):
    archived = tmp_path / ".momotron" / "plans" / "p" / "runs" / "r" / "artifacts" / "workspace"
    (archived / "skills" / "momotron" / "scripts" / "momotron_lib").mkdir(parents=True)
    assert runtime_package_dirs(tmp_path) == []
    stray = tmp_path / "tools" / "momotron_lib"
    stray.mkdir(parents=True)
    assert runtime_package_dirs(tmp_path) == [stray]


@pytest.mark.req("REQ-MOMO-002")
def test_ruff_clean():
    proc = subprocess.run(["uv", "run", "ruff", "check", "."], cwd=ROOT, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def _ruff_format_check(root: Path) -> subprocess.CompletedProcess:
    """``ruff format --check`` with the repository's configuration (``.momotron`` stays excluded)."""
    return subprocess.run(
        [
            "uv",
            "run",
            "--project",
            str(ROOT),
            "ruff",
            "format",
            "--check",
            "--config",
            str(ROOT / "pyproject.toml"),
            ".",
        ],
        cwd=root,
        capture_output=True,
        text=True,
    )


@pytest.mark.req("REQ-MOMO-002")
def test_ruff_format_clean():
    proc = _ruff_format_check(ROOT)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.req("REQ-MOMO-002")
def test_ruff_format_check_fails_on_an_unformatted_source_file(tmp_path):
    (tmp_path / "skills").mkdir()
    (tmp_path / "skills" / "bad.py").write_text("x = {  'a':1 }\n")
    (tmp_path / ".momotron" / "plans").mkdir(parents=True)
    (tmp_path / ".momotron" / "plans" / "data.py").write_text("y = {  'b':2 }\n")
    proc = _ruff_format_check(tmp_path)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "bad.py" in proc.stdout and "data.py" not in proc.stdout
