"""Durable sequence reservations for named plan collections."""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import stat
import subprocess
from contextlib import contextmanager
from pathlib import Path

from . import config, ledger
from .errors import MomoError
from .plan_names import PLAN_NAME_LIMIT, SUFFIX_LENGTH, PlanNameTemplate

COLLISION_RETRIES = 8
_COUNTER = re.compile(rb"[1-9][0-9]{0,%d}\n" % (PLAN_NAME_LIMIT - 1))


def _git(project: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    env = os.environ.copy()
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
        env.pop(name, None)
    env["LC_ALL"] = "C"
    try:
        return subprocess.run(["git", "-C", str(project), *args], capture_output=True, timeout=10, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MomoError(
            "allocation-git", f"cannot locate Git allocation state from {project}: {exc}"
        ) from exc


def _git_failure(project: Path, result: subprocess.CompletedProcess[bytes]) -> MomoError:
    return MomoError(
        "allocation-git", f"Git discovery from {project} failed: {os.fsdecode(result.stderr).strip()}"
    )


def _has_git_marker(start: Path) -> bool:
    ceilings = {Path(p).resolve() for p in os.getenv("GIT_CEILING_DIRECTORIES", "").split(os.pathsep) if p}
    for parent in (start, *start.parents):
        if parent != start and parent in ceilings:
            break
        try:
            (parent / ".git").lstat()
        except FileNotFoundError:
            continue
        return True
    return False


def _repository(project: Path) -> tuple[Path, Path] | None:
    start = next((p for p in (project, *project.parents) if p.exists()), project)
    result = _git(start, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if result.returncode:
        if result.stderr.startswith(b"fatal: not a git repository ") and not _has_git_marker(start):
            return None
        raise _git_failure(start, result)
    top = _git(start, "rev-parse", "--show-toplevel")
    if top.returncode:
        raise _git_failure(start, top)
    common = Path(os.fsdecode(result.stdout.removesuffix(b"\n")))
    worktree = Path(os.fsdecode(top.stdout.removesuffix(b"\n")))
    if not common.is_absolute() or not common.is_dir() or not worktree.is_absolute():
        raise MomoError("allocation-git", f"Git returned invalid allocation paths for {project}")
    return common.resolve(), worktree.resolve()


def _counter_path(directory: Path, relative: Path) -> Path:
    # The Git key is repository-relative. The local key is relative to the selected project.
    key = hashlib.sha256(os.fsencode(relative.as_posix())).hexdigest()
    return directory / f"{key}.seq"


def _read_counter(path: Path) -> int:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return 0
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise MomoError("allocation-state", f"allocation counter must be a regular file: {path}")
        data = stream.read(PLAN_NAME_LIMIT + 2)
    if not _COUNTER.fullmatch(data):
        raise MomoError("allocation-state", f"invalid allocation counter: {path}")
    return int(data)


def _check_metadata(directory: Path) -> None:
    for path in (directory.parent, directory):
        if path.is_symlink():
            raise MomoError("allocation-state", f"allocation metadata must be in a real directory: {path}")


@contextmanager
def _locked(counter: Path):
    directory = counter.parent
    _check_metadata(directory)
    directory.mkdir(parents=True, exist_ok=True)
    lock = counter.with_suffix(".lock")
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise MomoError("allocation-state", f"allocation lock must be a regular file: {lock}")
        fcntl.flock(fd, fcntl.LOCK_EX)
        # Flush directory links for a counter whose support directories were just created.
        for parent in (directory.parent, directory.parent.parent):
            ledger.fsync_dir(parent)
        yield
    finally:
        os.close(fd)


def _collection_paths(cfg: config.Config, worktree: Path, relative: Path) -> list[Path]:
    result = _git(worktree, "worktree", "list", "--porcelain", "-z")
    if result.returncode:
        raise _git_failure(worktree, result)
    roots = {cfg.plans_root}
    for field in result.stdout.split(b"\0"):
        if not field.startswith(b"worktree "):
            continue
        sibling = Path(os.fsdecode(field.removeprefix(b"worktree "))).resolve()
        collection = sibling / relative
        if collection.resolve() == collection:
            roots.add(collection)
    return sorted(roots)


def _seed(root: Path, naming: PlanNameTemplate) -> int:
    try:
        entries = os.scandir(root)
    except FileNotFoundError:
        return 0
    with entries:
        return max(
            (naming.match_seed(entry.name) or 0 for entry in entries if entry.is_dir(follow_symlinks=False)),
            default=0,
        )


def allocate_plan_dir(cfg: config.Config, naming: PlanNameTemplate, name: str, plan_file: str) -> Path:
    """Reserve a number and exclusively create a directory, keeping consumed numbers on failure."""
    naming.format(1, "0" * SUFFIX_LENGTH, name)
    try:
        local = _counter_path(cfg.momotron_dir / "allocations", cfg.plans_root.relative_to(cfg.project_root))
        repo = _repository(cfg.project_root)
        if repo is None:
            config.ensure_local_allocation_ignore(cfg)
            counter = local
        else:
            common, worktree = repo
            relative = cfg.plans_root.relative_to(worktree)
            counter = _counter_path(common / "momotron" / "allocations", relative)
        with _locked(counter):
            roots = [cfg.plans_root]
            high_water = _read_counter(counter)
            if repo is not None:
                # A completed pre-Git reservation may exceed an existing shared counter.
                _check_metadata(local.parent)
                high_water = max(high_water, _read_counter(local))
                roots = _collection_paths(cfg, repo[1], cfg.plans_root.relative_to(repo[1]))
            sequence = max(high_water, *(_seed(root, naming) for root in roots))
            for _ in range(COLLISION_RETRIES):
                sequence += 1
                target = cfg.plans_root / naming.candidate(sequence, name)
                config.check_plan_trackable(cfg, target / plan_file)
                ledger.atomic_write(counter, f"{sequence}\n".encode("ascii"), durable=True)
                cfg.plans_root.mkdir(parents=True, exist_ok=True)
                try:
                    target.mkdir()
                except FileExistsError:
                    continue
                return target
    except (OSError, ValueError) as exc:
        raise MomoError("allocation-state", f"cannot allocate a plan in {cfg.plans_root}: {exc}") from exc
    raise MomoError(
        "allocation-collision", f"could not create a unique plan directory after {COLLISION_RETRIES} attempts"
    )
