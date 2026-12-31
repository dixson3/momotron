"""Persistence and process coordination for generated plan identifiers."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from momotron_lib import config, graph_layout, plan_allocation, plan_names
from momotron_lib.errors import MomoError

pytestmark = pytest.mark.req("REQ-MOMO-030")

TEMPLATE = "mplan-{seq}-{hash}-{name}"


def resolve(project, root="docs/plans", template=TEMPLATE, width=3):
    return config.resolve(
        project,
        [f"plans_root={root}", f"plan_name_template={template}", f"plan_sequence_width={width}"],
    )


def git(project, *args):
    return subprocess.run(
        ["git", "-C", str(project), *args], check=True, capture_output=True, text=True
    ).stdout


def linked_checkout(project, sibling):
    git(project, "init", "-q")
    git(
        project,
        "-c",
        "user.name=Momotron",
        "-c",
        "user.email=tests@example.org",
        "commit",
        "--allow-empty",
        "-qm",
        "base",
    )
    git(project, "worktree", "add", "--detach", str(sibling), "HEAD")


def create(cfg, name="sample"):
    plan = graph_layout.create_plan(cfg, name)
    assert f':id "{plan.name}"' in plan.plan_file.read_text()
    return plan


def sequence(cfg, plan):
    assert cfg.plan_naming is not None
    return cfg.plan_naming.match_seed(plan.name)


def only_counter(directory):
    (counter,) = directory.glob("*.seq")
    return counter


def test_seed_growth_and_persistence_across_settings(tmp_path):
    cfg = resolve(tmp_path)
    cfg.plans_root.mkdir(parents=True)
    (cfg.plans_root / "mplan-999-abc12-deleted-later").mkdir()
    (cfg.plans_root / "mplan-2000-abc12-a-file").touch()
    (cfg.plans_root / "mplan-3000-abc12-link").symlink_to(cfg.plans_root, target_is_directory=True)
    (cfg.plans_root / "mplan-4000-ABC12-unrelated").mkdir()
    plan = create(cfg)
    assert sequence(cfg, plan) == 1000
    (cfg.plans_root / "mplan-1329-bbc34-imported").mkdir()
    imported = create(cfg)
    assert sequence(cfg, imported) == 1330
    shutil.rmtree(cfg.plans_root)

    alias = tmp_path / "alias"
    (tmp_path / "docs").mkdir(exist_ok=True)
    alias.symlink_to(tmp_path / "docs", target_is_directory=True)
    changed = resolve(tmp_path, "alias/plans", "{name}.{seq}-{hash}", 5)
    assert sequence(changed, create(changed, "other")) == 1331
    separate = resolve(tmp_path, "elsewhere/plans")
    assert sequence(separate, create(separate)) == 1


def test_failed_content_write_consumes_reservation_and_lock_reopens(tmp_path, monkeypatch):
    cfg = resolve(tmp_path)
    atomic_write = plan_allocation.ledger.atomic_write

    def fail_definition(path, content, **kwargs):
        if path.name == "plan.edn":
            raise PermissionError("forced content write failure")
        return atomic_write(path, content, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(plan_allocation.ledger, "atomic_write", fail_definition)
        with pytest.raises(PermissionError, match="forced content"):
            create(cfg)
    assert only_counter(cfg.momotron_dir / "allocations").read_text() == "1\n"
    shutil.rmtree(cfg.plans_root)
    reopened = resolve(tmp_path)
    assert sequence(reopened, create(reopened)) == 2


def test_invalid_output_has_no_filesystem_effects(tmp_path):
    cfg = resolve(tmp_path)
    with pytest.raises(MomoError, match="generated plan name"):
        create(cfg, "x" * 63)
    assert list(tmp_path.iterdir()) == []


def test_corrupt_or_unwritable_counter_fails_closed(tmp_path, monkeypatch):
    cfg = resolve(tmp_path)
    create(cfg)
    counter = only_counter(cfg.momotron_dir / "allocations")
    counter.write_text("12\n19\n")
    with pytest.raises(MomoError, match="invalid allocation counter"):
        create(cfg)
    assert counter.read_text() == "12\n19\n"

    counter.write_text("1\n")
    atomic_write = plan_allocation.ledger.atomic_write

    def fail_counter(path, content, **kwargs):
        if path == counter:
            raise PermissionError("forced counter write failure")
        return atomic_write(path, content, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(plan_allocation.ledger, "atomic_write", fail_counter)
        with pytest.raises(MomoError, match="forced counter write failure"):
            create(cfg)
    assert len(list(cfg.plans_root.iterdir())) == 1
    assert sequence(cfg, create(cfg)) == 2


def test_counter_directory_flush_failure_leaves_consumed_reservation(tmp_path, monkeypatch):
    cfg = resolve(tmp_path)
    create(cfg)
    counter = only_counter(cfg.momotron_dir / "allocations")
    fsync = plan_allocation.ledger.fsync_dir

    def fail_flush(path):
        if path == counter.parent:
            raise OSError("forced flush failure")
        return fsync(path)

    with monkeypatch.context() as patch:
        patch.setattr(plan_allocation.ledger, "fsync_dir", fail_flush)
        with pytest.raises(MomoError, match="forced flush failure"):
            create(cfg)
    assert counter.read_text() == "2\n"
    assert len(list(cfg.plans_root.iterdir())) == 1
    assert sequence(cfg, create(cfg)) == 3


def test_damaged_git_does_not_fall_back_to_local_state(tmp_path):
    (tmp_path / ".git").mkdir()
    cfg = resolve(tmp_path)
    with pytest.raises(MomoError) as caught:
        create(cfg)
    assert caught.value.code == "allocation-git"
    assert not cfg.momotron_dir.exists()


@pytest.mark.parametrize("always_collide", [False, True])
def test_collision_preserves_sentinel_and_uses_new_entropy(tmp_path, monkeypatch, always_collide):
    cfg = resolve(tmp_path)
    create(cfg)
    counter = only_counter(cfg.momotron_dir / "allocations")
    mkdir = Path.mkdir
    collisions = []
    attempts = []
    samples = iter("aaaaabbbbbccccc")
    monkeypatch.setattr(plan_allocation, "COLLISION_RETRIES", 3)
    monkeypatch.setattr(plan_names.secrets, "choice", lambda alphabet: next(samples))

    def collide(path, *args, **kwargs):
        if path.parent == cfg.plans_root and not kwargs.get("exist_ok"):
            attempts.append(path.name)
            assert counter.read_text() == f"{len(attempts) + 1}\n"
            if always_collide or not collisions:
                mkdir(path)
                sentinel = path / "keep"
                sentinel.write_bytes(b"other creator")
                collisions.append(sentinel)
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", collide)
    if always_collide:
        with pytest.raises(MomoError) as caught:
            create(cfg)
        assert caught.value.code == "allocation-collision"
        assert attempts == ["mplan-002-aaaaa-sample", "mplan-003-bbbbb-sample", "mplan-004-ccccc-sample"]
        assert counter.read_text() == "4\n"
    else:
        assert create(cfg).name == "mplan-003-bbbbb-sample"
        assert attempts == ["mplan-002-aaaaa-sample", "mplan-003-bbbbb-sample"]
    assert all(path.read_bytes() == b"other creator" for path in collisions)


@pytest.mark.parametrize("failed_creation", [False, True])
def test_git_init_imports_local_counter_after_directory_is_removed(tmp_path, monkeypatch, failed_creation):
    cfg = resolve(tmp_path)
    if failed_creation:
        atomic_write = plan_allocation.ledger.atomic_write

        def fail_definition(path, content, **kwargs):
            if path.name == "plan.edn":
                raise OSError("forced definition failure")
            return atomic_write(path, content, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(plan_allocation.ledger, "atomic_write", fail_definition)
            with pytest.raises(OSError, match="forced definition failure"):
                create(cfg)
    else:
        assert sequence(cfg, create(cfg)) == 1
    shutil.rmtree(cfg.plans_root)
    git(tmp_path, "init", "-q")
    assert sequence(cfg, create(cfg)) == 2
    counter = only_counter(cfg.momotron_dir / "allocations")
    for file in (counter, counter.with_suffix(".lock")):
        assert git(tmp_path, "check-ignore", "--no-index", str(file)).strip()
        assert not git(tmp_path, "ls-files", "--", str(file))


@pytest.mark.parametrize(("local_max", "shared_max"), [(5, 1), (1, 5)])
def test_existing_shared_counter_is_combined_with_local_counter(tmp_path, local_max, shared_max):
    origin, sibling = tmp_path / "origin", tmp_path / "linked"
    project = origin / "nested"
    project.mkdir(parents=True)
    cfg = resolve(project)
    for _ in range(local_max):
        create(cfg)
    shutil.rmtree(cfg.plans_root)
    linked_checkout(origin, sibling)
    sibling_project = sibling / "nested"
    sibling_project.mkdir()
    shared = resolve(sibling_project)
    for expected in range(1, shared_max + 1):
        assert sequence(shared, create(shared)) == expected
    assert sequence(cfg, create(cfg)) == max(local_max, shared_max) + 1
    counter = only_counter(cfg.momotron_dir / "allocations")
    counter.write_bytes(b"corrupt")
    with pytest.raises(MomoError, match="invalid allocation counter"):
        create(cfg)


_WORKER = """
import sys
from pathlib import Path
from momotron_lib import config, graph_layout
project, root, template = sys.argv[1:]
cfg = config.resolve(project, [f'plans_root={root}', f'plan_name_template={template}'])
print('ready', flush=True)
assert sys.stdin.readline() == 'go\\n'
plan = graph_layout.create_plan(cfg, 'concurrent')
plan.runs_dir.mkdir(parents=True)
(plan.runs_dir / 'local').write_text(project)
print(plan.plan_file)
"""


def concurrent_creators(cfgs):
    jobs = []
    try:
        for cfg in cfgs:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    _WORKER,
                    str(cfg.project_root),
                    str(cfg.plans_root.relative_to(cfg.project_root)),
                    TEMPLATE,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            jobs.append(proc)
        for proc in jobs:
            assert proc.stdout and proc.stdout.readline() == "ready\n"
        for proc in jobs:
            assert proc.stdin
            proc.stdin.write("go\n")
            proc.stdin.flush()
        paths = []
        for proc in jobs:
            out, err = proc.communicate(timeout=20)
            assert proc.returncode == 0, err
            paths.append(Path(out.strip()))
        return paths
    finally:
        for proc in jobs:
            if proc.poll() is None:
                proc.kill()
            proc.communicate()


@pytest.mark.parametrize("linked", [False, True])
def test_simultaneous_creators_share_first_counter(tmp_path, linked):
    origin, sibling = tmp_path / "primary", tmp_path / "linked tree"
    origin.mkdir()
    cfg = resolve(origin)
    if linked:
        linked_checkout(origin, sibling)
        peer = resolve(sibling)
        peer.plans_root.mkdir(parents=True)
        (peer.plans_root / "mplan-052-abc34-sibling-only").mkdir()
        first = 53
    else:
        git(origin, "init", "-q")
        peer = cfg
        first = 1
    config.init_project(cfg)
    if linked:
        config.init_project(peer)
    cfgs = [cfg, peer] * 3
    paths = concurrent_creators(cfgs)
    plans = [
        graph_layout.PlanDir(file.parent, project_root=cfg.project_root)
        for file, cfg in zip(paths, cfgs, strict=True)
    ]
    assert {sequence(cfg, plan) for plan in plans} == set(range(first, first + len(cfgs)))
    assert all(plan.plan_file.is_file() for plan in plans)
    for plan in plans:
        marker = plan.runs_dir / "local"
        assert marker.read_text() == str(plan.project_root)
        assert git(plan.project_root, "check-ignore", "--no-index", str(marker)).strip()
    common = Path(git(origin, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    assert only_counter(common / "momotron" / "allocations").read_text() == f"{first + len(plans) - 1}\n"
    assert not (origin / ".momotron/allocations").exists()


def test_project_subpath_separates_logical_roots(tmp_path):
    git(tmp_path, "init", "-q")
    first = resolve(tmp_path / "first")
    second = resolve(tmp_path / "second")
    assert sequence(first, create(first)) == 1
    assert sequence(second, create(second)) == 1
