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
    assert resolved.to_json()["values"]["plans_root"] == {"value": ".momotron/plans", "source": "builtin"}
    assert resolved.processes["native"].ref == native.parent
    assert resolved.processes["plan-task"].tier == "builtin"
    assert "archived" not in resolved.processes


def test_absent_naming_settings_preserve_requested_identifier(tmp_path, run_cli):
    resolved = cfg.resolve(tmp_path)
    assert resolved.plan_naming is None
    values = resolved.to_json()["values"]
    assert "plan_name_template" not in values
    assert values["plan_sequence_width"] == {"value": 3, "source": "builtin"}

    code, out = run_cli("new", "plain-7.name", "--project", tmp_path)
    assert code == 0 and out["plan"] == "plain-7.name"
    assert (tmp_path / ".momotron/plans/plain-7.name/plan.edn").is_file()


def test_plan_naming_settings_merge_across_layers(tmp_path, monkeypatch):
    user = tmp_path / "xdg/momotron/config.json"
    project = tmp_path / "project"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(user.parent.parent))
    write_config(user, {"plan_name_template": "mplan-{seq}-{hash}-{name}", "plan_sequence_width": 2})
    write_config(project / ".momotron/config.json", {"plan_sequence_width": 4})

    resolved = cfg.resolve(project, ['plan_name_template="{name}-{seq}-{hash}"'])
    values = resolved.to_json()["values"]
    assert values["plan_name_template"] == {"value": "{name}-{seq}-{hash}", "source": "cli"}
    assert values["plan_sequence_width"] == {"value": 4, "source": "project"}
    naming = resolved.plan_naming
    assert naming is not None
    assert naming.format(19, "30abc", "work") == "work-0019-30abc"


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("plan_name_template", None),
        ("plan_name_template", 10),
        ("plan_name_template", True),
        ("plan_name_template", ["{name}"]),
        ("plan_name_template", "a-{seq}-{missing}-{name}"),
        ("plan_sequence_width", 0),
        ("plan_sequence_width", -1),
        ("plan_sequence_width", 64),
        ("plan_sequence_width", 2.5),
        ("plan_sequence_width", True),
        ("plan_sequence_width", "3"),
    ],
)
def test_invalid_plan_naming_config_fails_before_creation(tmp_path, run_cli, setting, value):
    override = f"{setting}={json.dumps(value)}"
    code, out = run_cli("new", "sample", "--project", tmp_path, "--set", override)
    assert code == 2 and out["error"]["code"] == "schema-invalid"
    assert out["error"]["detail"]["path"] == setting
    assert not (tmp_path / ".momotron").exists()


def test_combined_plan_naming_config_must_fit_alias_length(tmp_path, run_cli):
    code, out = run_cli(
        "init",
        "--project",
        tmp_path,
        "--set",
        'plan_name_template="mplan-{seq}-{hash}-{name}"',
        "--set",
        "plan_sequence_width=63",
    )
    assert code == 2 and out["error"]["code"] == "schema-invalid"
    assert out["error"]["detail"]["path"] == "plan_name_template"
    assert not (tmp_path / ".momotron").exists()


@pytest.mark.parametrize("option", ["engine=yaml", "backend=yaml", 'processes={"a":{}}'])
def test_yaml_configuration_is_rejected(tmp_path, run_cli, option):
    code, out = run_cli("init", "--project", tmp_path, "--set", option)
    assert code == 2 and out["error"]["code"] == "schema-invalid"
    assert not (tmp_path / ".momotron").exists()


def test_plans_root_uses_project_for_every_layer(tmp_path, monkeypatch):
    user = tmp_path / "xdg/momotron/config.json"
    project = tmp_path / "project"
    pcfg = project / ".momotron/config.json"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(user.parent.parent))
    monkeypatch.chdir(tmp_path)
    write_config(user, {"plans_root": "docs/plans"})
    write_config(pcfg, {"plans_root": "docs/product/v2/plans"})

    for overrides, value, source in (
        (None, "docs/product/v2/plans", "project"),
        (["plans_root=plans team"], "plans team", "cli"),
    ):
        resolved = cfg.resolve(project, overrides)
        assert resolved.plans_root == project / value
        assert resolved.to_json()["values"]["plans_root"] == {"value": value, "source": source}
    pcfg.unlink()
    resolved = cfg.resolve(project)
    assert resolved.plans_root == project / "docs/plans"
    assert resolved.to_json()["values"]["plans_root"]["source"] == "user"


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        7,
        [],
        {},
        "",
        "   ",
        ".",
        "./",
        "a/./plans",
        "..",
        "a/../plans",
        "/var/tmp/plans",
        "//host/share",
        "C:/plans",
        "D:plans",
        "a\\plans",
        "a/\x00",
        "a/\n",
        "a/\x85",
    ],
)
def test_plans_root_rejects_invalid_values_before_init(tmp_path, run_cli, value):
    code, out = run_cli("init", "--project", tmp_path, "--set", f"plans_root={json.dumps(value)}")
    assert code == 2 and out["error"]["code"] == "schema-invalid"
    assert out["error"]["detail"]["path"] == "plans_root"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "setting",
    [
        "file/plans",
        "redirect",
        "redirect/missing",
        "loop/plans",
        "project-link",
        ".git",
        ".GIT/objects",
        "nested/.git/plans",
        ".momotron",
        ".momotron/state/custom",
        ".momotron/allocations/plans",
        ".momotron/CACHE/plans",
        ".momotron/processes",
        ".momotron/plans/existing/runs",
    ],
)
def test_plans_root_rejects_unsafe_locations_before_writes(tmp_path, run_cli, setting):
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (project / "file").touch()
    (project / "redirect").symlink_to(outside, target_is_directory=True)
    (project / "loop").symlink_to("loop")
    (project / "project-link").symlink_to(project, target_is_directory=True)
    for command in (("init",), ("new", "demo"), ("graph", "new", "demo")):
        code, out = run_cli(*command, "--project", project, "--set", f"plans_root={setting}")
        assert code == 2 and out["error"]["code"] == "plans-root-invalid"
        assert out["error"]["detail"]["plans_root"] == setting
    assert {item.name for item in project.iterdir()} == {"file", "redirect", "loop", "project-link"}
    assert list(outside.iterdir()) == []


def test_plans_root_rejects_redirected_support_and_git_metadata(tmp_path, run_cli):
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(
        ["git", "init", "--quiet", "--separate-git-dir", str(project / "metadata"), str(project)], check=True
    )
    support = project / ".momotron"
    support.mkdir()
    (support / "state").symlink_to(project / "local-state", target_is_directory=True)
    for setting in ("metadata", "metadata/plans", "local-state", "local-state/plans"):
        code, out = run_cli("graph", "new", "demo", "--project", project, "--set", f"plans_root={setting}")
        assert code == 2 and out["error"]["code"] == "plans-root-invalid"
    assert not (project / "local-state").exists()
    assert not (project / "metadata/plans").exists()
    assert not (support / "plans").exists()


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
    assert lines[1:6] == ["/cache/", "/allocations/", "/plans/*/run/", "/plans/*/runs/", "/state/*/run/"]
    assert set(lines[6:-1]) == {
        f"/plans/*/**/{name}" + ("/" if is_dir else "") for name, is_dir in cfg.MACHINE_LOCAL
    }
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
        ["git", "-C", str(project), "check-ignore", "-z", "--stdin", "--no-index"],
        input="\0".join(paths) + "\0",
        capture_output=True,
        text=True,
    )
    assert proc.returncode in (0, 1), proc.stderr
    return set(proc.stdout.rstrip("\0").split("\0")) if proc.stdout else set()


def _git(project, *args) -> bytes:
    return subprocess.run(["git", "-C", str(project), *args], check=True, capture_output=True).stdout


def test_the_block_keeps_run_state_local_and_preserves_tracked_history(git_repo, run_cli):
    project = git_repo
    project_arg = ("--project", project)
    mo = project / ".momotron"
    old_run = ".momotron/plans/p/runs/20260101-01"
    tracked = f"{old_run}/run.json"
    files = project / tracked
    files.parent.mkdir(parents=True)
    files.write_text("old history\n")
    _git(project, "add", "--", tracked)
    index_before = _git(project, "ls-files", "--stage", "--", tracked)
    authored = "\n# Project-specific rules\n/plans/*/run/\n/state/*/run/\n!plans/p/plan.md\n"
    (mo / ".gitignore").write_text(
        f"{cfg.GITIGNORE_BEGIN}\n!plans/*/runs/*/**\n{cfg.GITIGNORE_END}\n" + authored
    )
    assert cfg.gitignore_warning(cfg.resolve(project))
    code, out = run_cli("init", *project_arg)
    assert code == 0 and out["plans_root"] == str(mo / "plans")
    assert (mo / ".gitignore").read_text() == _block() + authored
    assert cfg.gitignore_warning(cfg.resolve(project)) is None

    run_members = (
        "run.json",
        "archive.json",
        "graph.edn",
        "result.edn",
        "controller.json",
        "graph.partial.edn",
        "store/store.edn",
        "attempts/a/worker.log",
        "evidence/nested/proof.json",
        "revisions/accepted.notes.json",
        "inputs/.plan.edn.fmt-tmp-123-test",
    )
    roots = (
        old_run,
        ".momotron/plans/p/run/new",
        ".momotron/state/key/run/new",
        ".momotron/state/key/run/.plan",
    )
    local = [f"{base}/{name}" for base in roots for name in run_members]
    local += [
        ".momotron/cache/tool.bin",
        ".momotron/allocations/counter.seq",
        ".momotron/allocations/counter.lock",
        ".momotron/plans/p/.plan.html.lock",
        ".momotron/plans/p/plan.edn.lock",
    ]
    trackable = [
        ".momotron/plans/p/plan.edn",
        ".momotron/plans/p/revisions/revision.edn",
        ".momotron/plans/p/plan.md",
    ]
    for name in (*local, *trackable):
        file = project / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    assert _ignored(project, *local, *trackable) == set(local)
    _git(project, "add", "-A")
    assert _git(project, "ls-files", "--stage", "--", tracked) == index_before
    assert set(_git(project, "ls-files", "-z").decode().rstrip("\0").split("\0")) & set(
        local + trackable
    ) == {tracked, *trackable}


def test_custom_collection_ignore_rules_escape_paths_and_follow_root_changes(git_repo, run_cli):
    project = git_repo
    gi = project / ".gitignore"
    authored = b"# authored\r\n*.scratch\r\n!keep.scratch\r\n"
    gi.write_bytes(authored)
    root = "docs/[team]* ?/plans"
    options = ("--project", project, "--set", f"plans_root={root}")
    code, out = run_cli("init", *options)
    assert code == 0 and out["plans_root"] == str(project / root)
    assert not list((project / root).iterdir())
    after = gi.read_bytes()
    assert after.startswith(authored) and b"\n" not in after.replace(b"\r\n", b"")
    assert run_cli("init", *options)[1]["updated"] == []
    assert gi.read_bytes() == after
    assert run_cli("graph", "new", "run", *options)[0] == 0
    paths = [f"{root}/run/{f}" for f in ("plan.edn.lock", ".plan.html.tmp", "plan.edn", "plan.md")]
    paths.extend(("docs/tElse Q/plans/run/plan.edn.lock", f"{root}/run/__pycache__/notes.md"))
    for name in paths:
        file = project / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    assert _ignored(project, *paths) == set(paths[:2])
    other = "docs/other/plans"
    assert run_cli("init", "--project", project, "--set", f"plans_root={other}")[1]["plans_root"] == str(
        project / other
    )
    assert _ignored(project, *paths) == set()
    assert run_cli("init", "--project", project)[0] == 0
    assert gi.read_bytes() == authored


@pytest.mark.parametrize("problem", ["markers", "redirect"])
def test_init_preflights_root_ignore_before_writing_support(git_repo, run_cli, problem):
    project = git_repo
    root_ignore = project / ".gitignore"
    support = project / ".momotron/.gitignore"
    support.parent.mkdir()
    support.write_bytes(cfg.LEGACY_GITIGNORE.encode())
    if problem == "markers":
        root_ignore.write_text(cfg.COLLECTION_IGNORE_BEGIN + "\n")
    else:
        root_ignore.symlink_to(support)
    code, out = run_cli("init", "--project", project, "--set", "plans_root=docs/plans")
    assert code == 2 and out["error"]["detail"]["file"] == str(root_ignore)
    assert support.read_bytes() == cfg.LEGACY_GITIGNORE.encode()
    assert list(support.parent.iterdir()) == [support] and not (project / "docs").exists()


@pytest.mark.parametrize("upgraded", [False, True])
def test_conflicting_rules_refuse_definitions_and_report_targeted_exceptions(git_repo, run_cli, upgraded):
    project = git_repo
    args = ("--project", project)
    if upgraded:
        gi = project / ".momotron/.gitignore"
        gi.parent.mkdir()
        gi.write_text(f"{cfg.GITIGNORE_BEGIN}\n!plans/*/runs/*/**\n{cfg.GITIGNORE_END}\n/plans/*/runs/\n")
    assert run_cli("init", *args)[0] == 0
    root_ignore = project / ".gitignore"
    authored = "**/run/\n**/runs/\n"
    root_ignore.write_text(authored)
    exceptions = []
    for line, name in enumerate(("run", "runs"), 1):
        command = ("new",) if name == "run" else ("graph", "new")
        code, out = run_cli(*command, name, *args)
        assert code == 2 and out["error"]["code"] == "plan-ignored", out
        details = out["error"]["detail"]
        assert (details["file"], details["line"], details["pattern"]) == (
            str(root_ignore),
            line,
            f"**/{name}/",
        )
        assert details["exception_file"] == str(root_ignore)
        assert not (project / ".momotron/plans" / name).exists()
        assert root_ignore.read_text() == authored
        exceptions.extend(details["exceptions"])
    root_ignore.write_text(authored + "\n".join(dict.fromkeys(exceptions)) + "\n")
    for name in ("run", "runs"):
        assert run_cli("graph", "new", name, *args)[0] == 0
        base = f".momotron/plans/{name}"
        assert not _ignored(project, f"{base}/plan.edn", f"{base}/revisions/example.edn")
        local = f"{base}/run/new/result.edn"
        assert _ignored(project, local) == {local}
    _git(project, "add", "-A")
    assert {".momotron/plans/run/plan.edn", ".momotron/plans/runs/plan.edn"} <= set(
        _git(project, "ls-files").decode().splitlines()
    )


def test_no_warning_outside_a_git_work_tree(tmp_path):
    assert cfg.gitignore_warning(cfg.resolve(tmp_path.resolve())) is None
