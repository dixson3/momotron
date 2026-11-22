"""Configuration precedence, roots and provenance (REQ-MOMO-003)."""
import json
import subprocess

import pytest
from helpers import process_doc, write_json, write_process
from momotron_lib import config as cfg
from momotron_lib.errors import MomoError

pytestmark = pytest.mark.req("REQ-MOMO-003")


@pytest.fixture
def env(tmp_path, monkeypatch):
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    proj = tmp_path / "proj"
    proj.mkdir()
    return xdg / "momotron", proj


def test_builtin_defaults_and_catalog_discovery(env, tmp_path, monkeypatch):
    _, proj = env
    cat = tmp_path / "catalog"
    write_process(cat / "alpha", process_doc("alpha"))
    (cat / "not-a-process").mkdir()
    monkeypatch.setattr(cfg, "catalog_dir", lambda: cat)
    c = cfg.resolve(proj)
    assert c.values["plans_root"] == "Momotron" and c.provenance["plans_root"] == "builtin"
    assert c.plans_root == proj.resolve() / "Momotron"
    assert set(c.processes) == {"alpha"}
    assert (c.processes["alpha"].tier, c.processes["alpha"].kind) == ("builtin", "catalog")


def test_precedence_user_project_cli(env):
    udir, proj = env
    write_json(udir / "config.json", {"plans_root": "UserPlans", "default_adapter": "command",
                                      "controller": "agent"})
    write_json(proj / ".momotron/config.json", {"plans_root": "ProjPlans", "default_adapter": "acpx"})
    c = cfg.resolve(proj, ["default_adapter=current"])
    assert (c.values["controller"], c.provenance["controller"]) == ("agent", "user")
    assert (c.values["plans_root"], c.provenance["plans_root"]) == ("ProjPlans", "project")
    assert (c.values["default_adapter"], c.provenance["default_adapter"]) == ("current", "cli")
    shown = c.to_json()
    assert shown["values"]["plans_root"] == {"value": "ProjPlans", "source": "project"}


def test_xdg_and_home_fallback(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert cfg.user_config_dir() == tmp_path / ".config" / "momotron"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "x"))
    assert cfg.user_config_dir() == tmp_path / "x" / "momotron"


def test_process_entries_replace_by_id_with_provenance(env):
    udir, proj = env
    write_process(udir / "procs/myreview", process_doc("myreview"))
    write_json(udir / "config.json", {"processes": {"planning-review": "./procs/myreview",
                                                    "inline-one": process_doc("inline-one")}})
    write_process(proj / ".momotron/processes/research", process_doc("research"))
    c = cfg.resolve(proj)
    pr = c.processes["planning-review"]
    assert (pr.tier, pr.kind) == ("user", "path") and pr.ref == (udir / "procs/myreview").resolve()
    assert c.processes["inline-one"].kind == "inline"
    assert (c.processes["research"].tier, c.processes["research"].kind) == ("project", "path")
    assert c.to_json()["processes"]["planning-review"]["tier"] == "user"


def test_project_overrides_user_process(env):
    udir, proj = env
    write_json(udir / "config.json", {"processes": {"x": process_doc("x")}})
    write_json(proj / ".momotron/config.json", {"processes": {"x": process_doc("x", title="proj")}})
    c = cfg.resolve(proj)
    assert c.processes["x"].tier == "project" and c.processes["x"].ref["title"] == "proj"


def test_project_root_detection(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    assert cfg.find_project_root(None, repo / "sub") == repo.resolve()
    plain = tmp_path / "plain"
    plain.mkdir()
    assert cfg.find_project_root(None, plain) == plain.resolve()
    assert cfg.find_project_root(plain) == plain.resolve()


def test_absolute_plans_root_honoured(env, tmp_path):
    _, proj = env
    target = tmp_path / "elsewhere"
    write_json(proj / ".momotron/config.json", {"plans_root": str(target)})
    assert cfg.resolve(proj).plans_root == target


@pytest.mark.parametrize("doc,needle", [
    ({"bogus": 1}, "bogus: unknown key"),
    ({"plans_root": 3}, "plans_root: expected string"),
    ({"schema_version": 2}, "schema_version: expected 1"),
    ({"default_adapter": "herdr"}, "default_adapter: expected one of"),
    ({"processes": {"r": "https://example.com/r"}}, "is a URL"),
])
def test_invalid_config_names_file_and_key(env, doc, needle):
    _, proj = env
    path = write_json(proj / ".momotron/config.json", doc)
    with pytest.raises(MomoError) as ei:
        cfg.resolve(proj)
    assert needle in ei.value.message and str(path) in ei.value.message


def test_duplicate_json_key_rejected(env):
    _, proj = env
    p = proj / ".momotron/config.json"
    p.parent.mkdir(parents=True)
    p.write_text('{"plans_root": "a", "plans_root": "b"}')
    with pytest.raises(MomoError, match="duplicate key"):
        cfg.resolve(proj)


def test_unknown_catalog_id_rejected(env):
    _, proj = env
    write_json(proj / ".momotron/config.json", {"processes": {"x": "no-such-process"}})
    with pytest.raises(MomoError, match="unknown catalog id"):
        cfg.resolve(proj)


def test_init_creates_support_tree_and_ignored_cache(env, run_cli):
    _, proj = env
    code, out = run_cli("init", "--project", proj)
    assert code == 0
    m = proj / ".momotron"
    assert (m / "config.json").is_file() and (m / "processes").is_dir() and (m / "templates").is_dir()
    assert "cache/" in (m / ".gitignore").read_text()
    # the graph runtime is the default: fresh plans live under .momotron/plans/, no YAML plans root
    assert (m / "plans").is_dir() and not (proj / "Momotron").exists()
    assert out["engine"]["engine"] == "graph"
    assert json.loads((m / "config.json").read_text()) == {"schema_version": 1, "engine": "graph"}
    subprocess.run(["git", "init", "-q", str(proj)], check=True)
    (m / "cache" / "x").write_text("junk")
    ignored = subprocess.run(["git", "-C", str(proj), "check-ignore", ".momotron/cache/x"],
                             capture_output=True, text=True)
    assert ignored.returncode == 0
    code2, out2 = run_cli("init", "--project", proj)
    assert out2["created"] == []


def test_config_show_cli_envelope(env, run_cli):
    _, proj = env
    code, out = run_cli("config", "--project", proj, "--set", "plans_root=Elsewhere")
    assert code == 0 and out["values"]["plans_root"] == {"value": "Elsewhere", "source": "cli"}


def test_bad_override_is_error_envelope(env, run_cli):
    _, proj = env
    code, out = run_cli("config", "--project", proj, "--set", "nope=1")
    assert code == 2 and out["error"]["code"] == "schema-invalid"


def test_template_discovery_precedence(env):
    udir, proj = env
    c = cfg.resolve(proj)
    path, tier = cfg.find_template(c, "plan")
    assert tier == "builtin" and (path / "context.md").is_file()
    (udir / "templates/plan").mkdir(parents=True)
    assert cfg.find_template(cfg.resolve(proj), "plan")[1] == "user"
    (proj / ".momotron/templates/plan").mkdir(parents=True)
    assert cfg.find_template(cfg.resolve(proj), "plan")[1] == "project"
    with pytest.raises(MomoError, match="no template"):
        cfg.find_template(c, "nope")


def test_init_with_the_yaml_engine_keeps_the_legacy_layout(env, run_cli):
    _, proj = env
    code, out = run_cli("init", "--project", proj, "--engine", "yaml")
    assert code == 0 and out["engine"]["engine"] == "yaml"
    assert (proj / "Momotron").is_dir()
    cfg = json.loads((proj / ".momotron" / "config.json").read_text())
    assert cfg == {"schema_version": 1, "engine": "yaml", "plans_root": "Momotron"}
