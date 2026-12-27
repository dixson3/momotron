"""Layered configuration with provenance (REQ-MOMO-003).

Tiers, lowest to highest: builtin → user → project → cli. Scalars take the highest tier
that sets them. Process entries replace whole entries by process ID. A directory with
``process.edn`` under ``<user-config>/processes/`` or ``<project>/.momotron/processes/``
joins the user or project tier respectively.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import skill_root
from .errors import MomoError
from .ledger import atomic_write
from .plan_names import DEFAULT_SEQUENCE_WIDTH, PlanNameTemplate
from .schema import validate_config

DEFAULT_PLANS_ROOT = ".momotron/plans"

BUILTIN: dict[str, Any] = {
    "schema_version": 1,
    "acpx": {"agent": "claude"},
    "engine": "graph",
    "plans_root": DEFAULT_PLANS_ROOT,
    "plan_sequence_width": DEFAULT_SEQUENCE_WIDTH,
}


@dataclass
class ProcessEntry:
    id: str
    tier: str
    kind: str  # catalog | path
    ref: Path
    origin: str  # human-readable provenance

    def to_json(self) -> dict:
        return {"id": self.id, "tier": self.tier, "kind": self.kind, "origin": self.origin}


@dataclass
class Config:
    project_root: Path
    values: dict[str, Any]
    provenance: dict[str, str]
    processes: dict[str, ProcessEntry]
    files: dict[str, str | None] = field(default_factory=dict)
    given_project_root: Path | None = None
    plans_root: Path = field(init=False)
    plan_naming: PlanNameTemplate | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        self.plans_root = _resolve_plans_root(self.project_root, self.values["plans_root"])
        if "plan_name_template" in self.values:
            try:
                self.plan_naming = PlanNameTemplate(
                    self.values["plan_name_template"], self.values["plan_sequence_width"]
                )
            except ValueError as exc:
                raise MomoError(
                    "schema-invalid", f"plan_name_template: {exc}", path="plan_name_template"
                ) from exc

    @property
    def momotron_dir(self) -> Path:
        return self.project_root / ".momotron"

    @property
    def cache_dir(self) -> Path:
        return self.momotron_dir / "cache"

    def to_json(self) -> dict:
        return {
            "project_root": str(self.project_root),
            "plans_root": str(self.plans_root),
            "files": self.files,
            "values": {k: {"value": v, "source": self.provenance[k]} for k, v in self.values.items()},
            "processes": {k: e.to_json() for k, e in sorted(self.processes.items())},
        }


def user_config_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "momotron"


def find_project_root(explicit: str | os.PathLike | None = None, cwd: Path | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    cwd = (cwd or Path.cwd()).resolve()
    try:
        out = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip()).resolve()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return cwd


def _project_directory(project: Path, relative: Path) -> Path:
    """Check each resolved parent so a missing leaf cannot hide an ancestor escape."""
    current = project
    for part in relative.parts:
        current = (current / part).resolve()
        if not current.is_relative_to(project):
            raise ValueError("a symbolic link leaves the project")
        try:
            mode = current.stat().st_mode
        except FileNotFoundError:
            # Creation may supply this component later.
            continue
        if not stat.S_ISDIR(mode):
            raise ValueError(f"{current} is not a directory")
    return current


def _overlaps(first: Path, second: Path) -> bool:
    """Check reserved paths even when the filesystem accepts different casing."""
    first = Path(str(first).casefold())
    second = Path(str(second).casefold())
    return first.is_relative_to(second) or second.is_relative_to(first)


def _check_support_overlap(project: Path, spelling: Path, root: Path) -> None:
    support = project / ".momotron"
    physical_support = _project_directory(project, Path(".momotron"))
    if physical_support == project:
        raise ValueError(".momotron resolves to the project root")
    reserved = ("allocations", "cache", "config.json", "policy.json", "processes", "state", ".gitignore")
    for directory in (support, physical_support):
        if any(_overlaps(candidate, directory / name) for candidate in (spelling, root) for name in reserved):
            raise ValueError("the collection overlaps Momotron support files or plan state")
        # The default collection itself is allowed. Its descendants include plan state.
        default = directory / "plans"
        if any(candidate != default and _overlaps(candidate, default) for candidate in (spelling, root)):
            raise ValueError("the collection overlaps the default plan collection")
    if any(_overlaps(root, (physical_support / name).resolve()) for name in reserved):
        raise ValueError("the collection overlaps a redirected Momotron support path")


def _check_git_overlap(project: Path, relative: Path, root: Path) -> None:
    if any(
        part.casefold() == ".git" for path in (relative, root.relative_to(project)) for part in path.parts
    ):
        raise ValueError("the collection overlaps Git metadata")
    git_dirs = _git(project, "rev-parse", "--git-dir", "--git-common-dir")
    if git_dirs is not None and git_dirs.returncode == 0:
        for path in git_dirs.stdout.splitlines():
            if _overlaps(root, (project / path).resolve()):
                raise ValueError("the collection overlaps Git metadata")


def _resolve_plans_root(project: Path, setting: str) -> Path:
    relative = Path(setting)
    try:
        root = _project_directory(project, relative)
        if root == project:
            raise ValueError("the collection must be below the project root")
        _check_support_overlap(project, project / relative, root)
        _check_git_overlap(project, relative, root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise MomoError(
            "plans-root-invalid",
            f"plans_root {setting!r}: {exc}",
            plans_root=setting,
            project_root=str(project),
        ) from exc
    return root


def _read_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_dupes(path))
    except json.JSONDecodeError as e:
        raise MomoError("config-invalid", f"{path}: invalid JSON: {e}") from None
    return validate_config(raw, str(path))


def _no_dupes(path: Path):
    def hook(pairs):
        keys = [k for k, _ in pairs]
        dup = {k for k in keys if keys.count(k) > 1}
        if dup:
            raise MomoError("duplicate-key", f"{path}: duplicate key(s) {sorted(dup)}")
        return dict(pairs)

    return hook


def _parse_override(item: str) -> tuple[str, Any]:
    if "=" not in item:
        raise MomoError("config-invalid", f"--set expects key=value, got {item!r}")
    key, raw = item.split("=", 1)
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = raw
    return key.strip(), value


def _discover_dir(base: Path, tier: str) -> dict[str, ProcessEntry]:
    out: dict[str, ProcessEntry] = {}
    if base.is_dir():
        for d in sorted(base.iterdir()):
            if (d / "process.edn").is_file():
                if tier == "builtin":
                    out[d.name] = ProcessEntry(d.name, tier, "catalog", d, f"catalog:{d.name}")
                else:
                    out[d.name] = ProcessEntry(d.name, tier, "path", d, str(d))
    return out


def _entry_from_ref(pid: str, ref: str, tier: str, base: Path, catalog: Path) -> ProcessEntry:
    if "/" in ref or ref.startswith(".") or ref.startswith("~"):
        p = Path(ref).expanduser()
        p = p if p.is_absolute() else (base / p)
        return ProcessEntry(pid, tier, "path", p.resolve(), str(p.resolve()))
    cat = catalog / ref
    if not (cat / "process.edn").is_file():
        raise MomoError("process-not-found", f"{tier} config maps {pid!r} to unknown catalog id {ref!r}")
    return ProcessEntry(pid, tier, "catalog", cat, f"catalog:{ref}")


def resolve(
    project: str | os.PathLike | None = None,
    overrides: list[str] | None = None,
    cwd: Path | None = None,
) -> Config:
    root = find_project_root(project, cwd)
    catalog = skill_root() / "graph" / "processes"
    values = dict(BUILTIN)
    prov = dict.fromkeys(values, "builtin")
    processes = _discover_dir(catalog, "builtin")

    ucfg_dir = user_config_dir()
    ucfg_path = ucfg_dir / "config.json"
    pcfg_path = root / ".momotron" / "config.json"
    files = {
        "user": str(ucfg_path) if ucfg_path.is_file() else None,
        "project": str(pcfg_path) if pcfg_path.is_file() else None,
    }

    layers = [
        ("user", _read_json(ucfg_path), ucfg_dir, ucfg_dir / "processes"),
        ("project", _read_json(pcfg_path), root, root / ".momotron" / "processes"),
    ]
    for tier, doc, base, pdir in layers:
        processes.update(_discover_dir(pdir, tier))
        if not doc:
            continue
        for k, v in doc.items():
            if k == "processes":
                for pid, ref in v.items():
                    processes[pid] = _entry_from_ref(pid, ref, tier, base, catalog)
            else:
                values[k] = v
                prov[k] = tier

    if overrides:
        cli_doc: dict[str, Any] = {}
        for item in overrides:
            k, v = _parse_override(item)
            cli_doc[k] = v
        cli_doc = validate_config(cli_doc, "--set")
        for k, v in cli_doc.items():
            if k == "processes":
                for pid, ref in v.items():
                    processes[pid] = _entry_from_ref(pid, ref, "cli", Path.cwd(), catalog)
            else:
                values[k] = v
                prov[k] = "cli"

    given_root = Path(project).expanduser().absolute() if project else root
    return Config(root, values, prov, processes, files, given_project_root=given_root)


# The file earlier versions of `init` wrote. It is replaced by the managed block.
LEGACY_GITIGNORE = "# momotron: the cache is disposable; never store state here\ncache/\n"

# Machine-local names inside a plan directory, as (name, is a directory), in the order the
# ignore block lists them. One table feeds the ignore rules `init` writes and the artifact
# index's `cache` rule (graph_record), so the two cannot diverge: a file Git ignores under this
# table is also a file the published record does not list.
PLAN_TRANSIENT: tuple[tuple[str, bool], ...] = (
    ("*.edn.lock", False),  # pim store and document locks
    (".*.lock", False),  # .intervention-answer.lock, the review page lock .plan.html.lock
    (".*.tmp", False),  # Momotron atomic-write temporaries: .<name>.<random>.tmp
    (".*.tmp-*", False),  # pim temporaries: .<name>.tmp-<pid>-<hex>
    (".*.fmt-tmp-*", False),  # pim temporaries: .<name>.fmt-tmp-<pid>-<hex>
)
MACHINE_LOCAL: tuple[tuple[str, bool], ...] = (
    *PLAN_TRANSIENT,
    (".clj-kondo", True),  # editor and interpreter caches
    (".lsp", True),
    ("__pycache__", True),
    ("*.pyc", False),
    (".DS_Store", False),
)
MACHINE_LOCAL_DIRS = frozenset(name for name, is_dir in MACHINE_LOCAL if is_dir)
MACHINE_LOCAL_FILES = tuple(name for name, is_dir in MACHINE_LOCAL if not is_dir)
GITIGNORE_BEGIN = (
    "# >>> momotron managed block: written by `momotron init`, edits between the markers are replaced"
)
GITIGNORE_END = "# <<< momotron managed block"
COLLECTION_IGNORE_BEGIN = "# >>> momotron plan collection: written by `momotron init`"
COLLECTION_IGNORE_END = "# <<< momotron plan collection"


def _literal_pattern(path: Path) -> str:
    return "/" + re.sub(r"([\\\[\]*? ])", r"\\\1", path.as_posix())


def _transient_patterns(collection: Path, names: tuple[tuple[str, bool], ...] = MACHINE_LOCAL) -> list[str]:
    prefix = _literal_pattern(collection) + "/*/**/"
    return [prefix + name + ("/" if is_dir else "") for name, is_dir in names]


def gitignore_block(collection: Path = Path("plans")) -> list[str]:
    """Return anchored rules relative to ``.momotron/``."""
    return [
        GITIGNORE_BEGIN,
        "/cache/",
        "/allocations/",
        "/plans/*/run/",
        "/plans/*/runs/",
        "/state/*/run/",
        *_transient_patterns(Path("plans")),
        *(_transient_patterns(collection) if collection != Path("plans") else []),
        GITIGNORE_END,
    ]


def _ignore_files(cfg: Config):
    under_support = cfg.plans_root.is_relative_to(cfg.momotron_dir)
    collection = cfg.plans_root.relative_to(cfg.momotron_dir if under_support else cfg.project_root)
    yield cfg.momotron_dir / ".gitignore", gitignore_block(collection if under_support else Path("plans"))
    root_rules = [COLLECTION_IGNORE_BEGIN, COLLECTION_IGNORE_END]
    if not under_support:
        root_rules[1:1] = _transient_patterns(collection, PLAN_TRANSIENT)
    yield cfg.project_root / ".gitignore", root_rules


def merge_gitignore(
    existing: str | None, where: Path | str = ".momotron/.gitignore", *, block: list[str] | None = None
) -> str | None:
    """Maintain managed rules and preserve surrounding bytes and line endings."""
    block = gitignore_block() if block is None else block
    markers = (block[0], block[-1])
    if existing is None or (markers[0] == GITIGNORE_BEGIN and existing == LEGACY_GITIGNORE):
        return "\n".join(block) + "\n" if len(block) > 2 else existing
    lines = re.findall(r"[^\n]*\n|[^\n]+", existing)
    marks = [(i, line.strip()) for i, line in enumerate(lines) if line.strip() in markers]
    if [marker for _, marker in marks] == list(markers):
        (begin, _), (end, _) = marks
        if len(block) == 2:
            return "".join(lines[:begin] + lines[end + 1 :])
        eol = "\r\n" if lines[begin].endswith("\r\n") else "\n"
        return "".join(lines[: begin + 1]) + eol.join(block[1:-1]) + eol + "".join(lines[end:])
    if marks:
        line, problem = marks[0][0], "the begin marker has no end marker"
        for n, (at, marker) in enumerate(marks):
            if n >= len(markers) or marker != markers[n]:
                line = at
                problem = (
                    "an end marker comes before a begin marker"
                    if n == 0
                    else "the markers appear more than once or out of order"
                )
                break
        raise MomoError(
            "gitignore-malformed",
            f"{where}:{line + 1}: {problem}. Nothing was written. Repair or remove the managed block "
            "(the two marker lines and the lines between them) and run `momotron init` again.",
            file=str(where),
            line=line + 1,
        )
    if len(block) == 2:
        return existing
    first_break = existing.find("\n")
    eol = "\r\n" if first_break > 0 and existing[first_break - 1] == "\r" else "\n"
    body = existing + eol if existing and not existing.endswith("\n") else existing
    return body + eol.join(block) + eol


def _git(root: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess | None:
    """Run Git in ``root`` (None: Git is unavailable or did not answer in time)."""
    try:
        env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
        return subprocess.run(
            ["git", "-C", str(root), *args], input=stdin, capture_output=True, text=True, timeout=10, env=env
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _read_exact(path: Path) -> str | None:
    """Read a regular UTF-8 ignore file with its original line endings, if it exists."""
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise MomoError("gitignore-unreadable", f"{path} must be a regular file", file=str(path))
        with path.open(encoding="utf-8", newline="") as fh:
            return fh.read()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        raise MomoError("gitignore-unreadable", f"cannot read {path}: {e}", file=str(path)) from e


def _git_top(root: Path) -> Path | None:
    if not root.is_dir():
        return None
    result = _git(root, "rev-parse", "--show-toplevel")
    if result is None:
        return None
    if result.returncode == 0:
        return Path(result.stdout.rstrip("\n")).resolve()
    if any(
        message in result.stderr.lower() for message in ("not a git repository", "must be run in a work tree")
    ):
        return None
    raise MomoError(
        "git-ignore-check-failed", f"Git could not locate the work tree for {root}", path=str(root)
    )


def _ignore_match(root: Path, path: Path) -> tuple[str, str, str] | None:
    result = _git(root, "check-ignore", "-v", "-z", "--no-index", "--stdin", stdin=f"{path}\0")
    if result is None or result.returncode not in (0, 1):
        raise MomoError(
            "git-ignore-check-failed", f"Git could not check ignore rules for {path}", path=str(path)
        )
    if not result.stdout:
        return None
    source, line, pattern, _, _ = result.stdout.split("\0")
    return source, line, pattern


def check_plan_trackable(cfg: Config, definition: Path) -> None:
    """Refuse a definition hidden by effective Git rules before creating its directory."""
    top = _git_top(cfg.project_root)
    if top is None:
        return
    matched = _ignore_match(top, definition)
    if not matched or matched[2].startswith("!"):
        return
    source, line, pattern = matched
    source_file = top / source
    scope = (
        source_file.parent
        if not Path(source).is_absolute()
        and source_file.name == ".gitignore"
        and definition.is_relative_to(source_file.parent)
        else top
    )
    relative = definition.relative_to(scope)
    ancestors = ["!" + _literal_pattern(p) + "/" for p in reversed(relative.parents) if p.parts]
    plan = _literal_pattern(relative.parent)
    exceptions = [*ancestors, f"!{plan}/{relative.name}", f"!{plan}/revisions/", f"!{plan}/revisions/*.edn"]
    exception_file = scope / ".gitignore"
    placement = " after the conflicting rule" if exception_file == source_file else ""
    raise MomoError(
        "plan-ignored",
        f"{source_file}:{line} ignores {definition} with pattern {pattern!r}. "
        "Narrow the rule to run state directories, or add these anchored exceptions to "
        f"{exception_file}{placement} while retaining the run exclusions:\n" + "\n".join(exceptions),
        path=str(definition),
        file=str(source_file),
        line=int(line),
        pattern=pattern,
        exception_file=str(exception_file),
        exceptions=exceptions,
    )


def gitignore_warning(cfg: Config, run_dir: Path | str | None = None) -> str | None:
    """Report stale protection or an effective rule exposing newly created local state."""
    try:
        top = _git_top(cfg.project_root)
    except MomoError as exc:
        return str(exc)
    if top is None:
        return None
    for file, block in _ignore_files(cfg):
        try:
            text = _read_exact(file)
            current = merge_gitignore(text, file, block=block) == text
        except MomoError:
            current = False
        if not current:
            return f"{file} needs the current Momotron ignore rules. Run `momotron init` to protect local run state."
    if run_dir is None:
        return None
    try:
        matched = _ignore_match(top, Path(run_dir))
    except MomoError as exc:
        return str(exc)
    if matched and not matched[2].startswith("!"):
        return None
    source = f" ({matched[0]}:{matched[1]} matches {matched[2]!r})" if matched else ""
    return f"Git can see local run state at {run_dir}{source}. Adjust the effective ignore rules to exclude this run directory."


def ensure_local_allocation_ignore(cfg: Config) -> None:
    """Protect counters created before Git or `init` is run."""
    if cfg.momotron_dir.is_symlink():
        raise MomoError("gitignore-unreadable", f"{cfg.momotron_dir} must be a real directory")
    file, block = next(_ignore_files(cfg))
    before = _read_exact(file)
    after = merge_gitignore(before, file, block=block)
    if after is not None and after != before:
        atomic_write(file, after.encode("utf-8"), durable=True)


def init_project(project: Config | str | os.PathLike | None = None) -> dict:
    """Prepare the selected collection and support files, preserving authored ignore rules."""
    cfg = project if isinstance(project, Config) else resolve(project)
    root, mdir = cfg.project_root, cfg.momotron_dir
    if mdir.is_symlink():
        raise MomoError("gitignore-unreadable", f"{mdir} must be a real directory", file=str(mdir))
    edits = []
    for file, block in _ignore_files(cfg):
        before = _read_exact(file)
        after = merge_gitignore(before, file, block=block)
        if after is not None and after != before:
            parent = next(directory for directory in file.parents if directory.exists())
            if not os.access(parent, os.W_OK | os.X_OK):
                raise MomoError("gitignore-unwritable", f"cannot write {file} in {parent}", file=str(file))
            edits.append((file, before, after))
    created, updated = [], []
    for file, before, after in edits:
        try:
            atomic_write(file, after.encode("utf-8"))
        except OSError as e:
            raise MomoError("gitignore-unwritable", f"cannot write {file}: {e}", file=str(file)) from e
        (created if before is None else updated).append(str(file.relative_to(root)))
    for sub in ("processes", "cache"):
        d = mdir / sub
        if not d.exists():
            d.mkdir(parents=True)
            created.append(str(d.relative_to(root)))
    config_file = mdir / "config.json"
    if not config_file.exists():
        doc = {"schema_version": 1, "engine": "graph"}
        atomic_write(config_file, (json.dumps(doc, indent=2) + "\n").encode())
        created.append(str(config_file.relative_to(root)))
    if not cfg.plans_root.is_dir():
        cfg.plans_root.mkdir(parents=True, exist_ok=True)
        created.append(cfg.plans_root.relative_to(root).as_posix())
    return {
        "project_root": str(root),
        "plans_root": str(cfg.plans_root),
        "created": created,
        "updated": updated,
    }
