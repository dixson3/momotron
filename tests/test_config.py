"""Graph configuration precedence and validation (REQ-MOMO-003)."""

import json
import subprocess

import pytest
from momotron_lib import config as cfg
from momotron_lib.errors import MomoError

pytestmark = pytest.mark.req("REQ-MOMO-003")


def write_config(path, values):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(values))


def test_config_precedence_and_edn_discovery(tmp_path, monkeypatch):
    user = tmp_path / "xdg" / "momotron"
    project = tmp_path / "project"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(user.parent))
    write_config(user / "config.json", {"pim": {"site": "user"}, "acpx": {"agent": "user"}})
    write_config(project / ".momotron/config.json", {"pim": {"site": "project"}})
    native = project / ".momotron/processes/native/process.edn"
    native.parent.mkdir(parents=True)
    native.touch()
    archived = project / ".momotron/processes/archived/process.yaml"
    archived.parent.mkdir()
    archived.touch()
    resolved = cfg.resolve(project, ['acpx={"agent":"cli"}'])
    assert resolved.to_json()["values"]["acpx"] == {"value": {"agent": "cli"}, "source": "cli"}
    assert resolved.to_json()["values"]["pim"] == {"value": {"site": "project"}, "source": "project"}
    assert resolved.plans_root == project / ".momotron/plans"
    assert resolved.processes["native"].ref == native.parent
    assert resolved.processes["plan-task"].tier == "builtin"
    assert "archived" not in resolved.processes


@pytest.mark.parametrize(
    "option", ["engine=yaml", "backend=yaml", "plans_root=History", 'processes={"a":{}}']
)
def test_yaml_configuration_is_rejected(tmp_path, run_cli, option):
    code, out = run_cli("init", "--project", tmp_path, "--set", option)
    assert code == 2 and out["error"]["code"] == "schema-invalid"
    assert not (tmp_path / ".momotron").exists()


def test_config_rejects_duplicate_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    path = tmp_path / ".momotron/config.json"
    path.parent.mkdir()
    path.write_text('{"engine":"graph","engine":"graph"}')
    with pytest.raises(MomoError, match="duplicate key"):
        cfg.resolve(tmp_path)


def test_init_is_idempotent_from_git_subdirectory(tmp_path, run_cli, monkeypatch):
    project = tmp_path.resolve()
    subdir = project / "subdir"
    subdir.mkdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    monkeypatch.chdir(subdir)
    code, out = run_cli("init")
    assert code == 0 and out["project_root"] == str(project)
    assert (project / ".momotron/plans").is_dir()
    assert (project / ".momotron/processes").is_dir()
    assert "cache/" in (project / ".momotron/.gitignore").read_text()
    assert run_cli("init")[1]["created"] == []
