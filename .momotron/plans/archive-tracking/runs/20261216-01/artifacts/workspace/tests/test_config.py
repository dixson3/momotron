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


# ------------------------------------------------------------ the managed ignore block


def _block() -> str:
    return "\n".join(cfg.gitignore_block()) + "\n"


def test_init_writes_and_maintains_the_managed_ignore_block(tmp_path, run_cli, monkeypatch):
    project = tmp_path.resolve()
    monkeypatch.chdir(project)
    gi = project / ".momotron" / ".gitignore"
    # missing: created with the block
    code, out = run_cli("init")
    assert code == 0 and ".momotron/.gitignore" in out["created"] and out["updated"] == []
    assert gi.read_text() == _block()
    lines = cfg.gitignore_block()
    assert lines[1:-1] == [
        "/cache/",
        "!plans/*/runs/*/**",
        "plans/*/runs/*/store/",
        "plans/*/runs/*/controller.json",
        "plans/*/runs/*/graph.partial.edn",
        "plans/**/*.edn.lock",
        "plans/**/.*.lock",
        "plans/**/.*.tmp",
        "plans/**/.*.tmp-*",
        "plans/**/.*.fmt-tmp-*",
        "plans/**/.clj-kondo/",
        "plans/**/.lsp/",
        "plans/**/__pycache__/",
        "plans/**/*.pyc",
        "plans/**/.DS_Store",
    ]
    # a second run reports nothing and leaves the bytes alone
    before = gi.read_bytes()
    code, out = run_cli("init")
    assert out["created"] == [] and out["updated"] == [] and gi.read_bytes() == before

    # the file earlier versions wrote is replaced by the block
    gi.write_text(cfg.LEGACY_GITIGNORE)
    code, out = run_cli("init")
    assert out["created"] == [] and out["updated"] == [".momotron/.gitignore"]
    assert gi.read_text() == _block()

    # present without the block (and without a final newline): appended, every line kept
    gi.write_text("# mine\ncache/\nplans/*/notes.txt")
    code, out = run_cli("init")
    assert out["updated"] == [".momotron/.gitignore"]
    assert gi.read_text() == "# mine\ncache/\nplans/*/notes.txt\n" + _block()

    # an outdated block: only the text between the markers is replaced
    gi.write_text(f"# mine\n{cfg.GITIGNORE_BEGIN}\nold-rule/\n{cfg.GITIGNORE_END}\nplans/*/after.txt\n")
    code, out = run_cli("init")
    assert out["updated"] == [".momotron/.gitignore"]
    assert gi.read_text() == "# mine\n" + _block() + "plans/*/after.txt\n"
    assert run_cli("init")[1]["updated"] == []

    # CRLF line endings are kept
    gi.write_bytes(b"# mine\r\ncache/\r\n")
    code, out = run_cli("init")
    raw = gi.read_bytes()
    assert out["updated"] == [".momotron/.gitignore"] and b"\n" not in raw.replace(b"\r\n", b"")
    assert raw.startswith(b"# mine\r\ncache/\r\n") and raw.endswith(cfg.GITIGNORE_END.encode() + b"\r\n")
    assert run_cli("init")[1]["updated"] == [] and gi.read_bytes() == raw
    assert not (project / ".gitignore").exists()  # the root ignore file is never touched


@pytest.mark.parametrize(
    ("text", "line", "problem"),
    [
        (f"a\n{cfg.GITIGNORE_BEGIN}\n/cache/\n", 2, "no end marker"),
        (f"a\r\nb\n{cfg.GITIGNORE_END}\r\n", 3, "end marker comes before"),
        (f"{cfg.GITIGNORE_END}\n{cfg.GITIGNORE_BEGIN}\n", 1, "end marker comes before"),
        (
            f"{cfg.GITIGNORE_BEGIN}\n{cfg.GITIGNORE_END}\nx\n{cfg.GITIGNORE_BEGIN}\n{cfg.GITIGNORE_END}\n",
            4,
            "more than once",
        ),
        (f"{cfg.GITIGNORE_BEGIN}\n{cfg.GITIGNORE_BEGIN}\n{cfg.GITIGNORE_END}\n", 2, "more than once"),
    ],
)
def test_malformed_markers_fail_init_and_nothing_is_written(
    tmp_path, run_cli, monkeypatch, text, line, problem
):
    project = tmp_path.resolve()
    monkeypatch.chdir(project)
    gi = project / ".momotron" / ".gitignore"
    gi.parent.mkdir()
    gi.write_bytes(text.encode())
    code, out = run_cli("init")
    assert code != 0 and out["error"]["code"] == "gitignore-malformed", out
    assert out["error"]["detail"] == {"file": str(gi), "line": line}
    assert problem in out["error"]["message"]
    assert gi.read_bytes() == text.encode()
    assert sorted(p.name for p in gi.parent.iterdir()) == [".gitignore"]  # nothing else was created


@pytest.mark.parametrize("kind", ["directory", "symlink", "non-utf8"])
def test_init_refuses_an_unreadable_ignore_file(tmp_path, run_cli, monkeypatch, kind):
    project = tmp_path.resolve()
    monkeypatch.chdir(project)
    gi = project / ".momotron" / ".gitignore"
    gi.parent.mkdir()
    target = project / "target"
    target.write_text("keep me")
    if kind == "directory":
        gi.mkdir()
    elif kind == "symlink":
        gi.symlink_to(target)
    else:
        gi.write_bytes(b"\xff")
    code, out = run_cli("init")
    assert code != 0 and out["error"]["code"] == "gitignore-unreadable", out
    assert list(gi.parent.iterdir()) == [gi] and target.read_text() == "keep me"


def test_init_preserves_mixed_line_endings_outside_the_block(tmp_path, run_cli, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert run_cli("init")[0] == 0
    gi = tmp_path / ".momotron" / ".gitignore"
    before = f"# keep LF\n# keep CRLF\r\n{cfg.GITIGNORE_BEGIN}\r\n".encode()
    after = f"{cfg.GITIGNORE_END}\n# no newline".encode()
    gi.write_bytes(before + b"outdated/\n" + after)
    assert run_cli("init")[1]["updated"] == [".momotron/.gitignore"]
    expected = before + ("\r\n".join(cfg.gitignore_block()[1:-1]) + "\r\n").encode() + after
    assert gi.read_bytes() == expected
    assert run_cli("init")[1]["updated"] == [] and gi.read_bytes() == expected


@pytest.fixture
def git_repo(tmp_path, monkeypatch):
    """A scratch Git repository isolated from the user's and the system's configuration."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)
    project = tmp_path.resolve() / "repo"
    project.mkdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    return project


def _ignored(project, *paths) -> set[str]:
    proc = subprocess.run(
        ["git", "-C", str(project), "check-ignore", "--", *paths], capture_output=True, text=True
    )
    assert proc.returncode in (0, 1), proc.stderr
    return set(proc.stdout.split())


def test_the_block_ignores_machine_local_files_and_keeps_run_records_tracked(git_repo, run_cli, monkeypatch):
    project = git_repo
    monkeypatch.chdir(project)
    (project / ".gitignore").write_text("dist/\n__pycache__/\n*.log\n")
    warning = cfg.gitignore_warning(project)
    assert warning is not None and "momotron init" in warning
    assert run_cli("init")[0] == 0
    assert cfg.gitignore_warning(project) is None
    run = ".momotron/plans/p/runs/20260101-01"
    local = [
        ".momotron/cache/tool.bin",
        f"{run}/store/store.edn",
        f"{run}/store/store.edn.lock",
        f"{run}/controller.json",
        f"{run}/graph.partial.edn",
        f"{run}/.intervention-answer.lock",
        f"{run}/attempts/a1/.result.json.k3j2h1.tmp",
        f"{run}/.graph.partial.edn.tmp-4711-ab12",
        f"{run}/inputs/.plan.edn.fmt-tmp-4711-ab12",
        f"{run}/inputs/plan.edn.lock",
        f"{run}/attempts/a1/__pycache__/sentinel.txt",
        f"{run}/attempts/a1/m.cpython-314.pyc",
        f"{run}/artifacts/.DS_Store",
        f"{run}/inputs/.lsp/.cache/db.transit.json",
        f"{run}/inputs/revisions/.clj-kondo/.cache/v1/lock",
        ".momotron/plans/p/.plan.html.lock",
        ".momotron/plans/p/plan.edn.lock",
    ]
    record = [
        f"{run}/run.json",
        f"{run}/graph.edn",
        f"{run}/result.edn",
        f"{run}/archive.json",
        f"{run}/inputs/manifest.json",
        f"{run}/attempts/a1/worker.log",  # the project ignores *.log
        f"{run}/artifacts/workspace/dist/app.js",  # ... and dist/
        f"{run}/artifacts/workspace/src/cache/lru.py",  # a directory named cache is not the cache
        f"{run}/artifacts/index.json",
        ".momotron/plans/p/plan.edn",
        ".momotron/config.json",
    ]
    for rel in (*local, *record):
        path = project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    assert _ignored(project, *local, *record) == set(local)
    # outside a run directory the project's own rules still apply
    (project / "dist").mkdir()
    (project / "dist" / "app.js").write_text("x")
    assert _ignored(project, "dist/app.js") == {"dist/app.js"}
    # Existing rules for run paths take precedence when placed after the managed block.
    gi = project / ".momotron" / ".gitignore"
    worker_log = "plans/*/runs/*/attempts/*/worker.log\n"
    gi.write_text(worker_log + _block())
    assert _ignored(project, f"{run}/attempts/a1/worker.log") == set()
    gi.write_text(worker_log + _block().replace("/cache/", "obsolete/", 1) + worker_log)
    assert run_cli("init")[1]["updated"] == [".momotron/.gitignore"]
    assert gi.read_text() == worker_log + _block() + worker_log
    assert _ignored(project, f"{run}/attempts/a1/worker.log") == {f"{run}/attempts/a1/worker.log"}
    # a file state that predates the block warns again
    gi.write_text(cfg.LEGACY_GITIGNORE)
    assert cfg.gitignore_warning(project)


def test_no_warning_outside_a_git_work_tree(tmp_path):
    assert cfg.gitignore_warning(tmp_path.resolve()) is None
