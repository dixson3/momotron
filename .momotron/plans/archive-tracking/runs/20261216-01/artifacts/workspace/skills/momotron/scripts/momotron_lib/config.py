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
from .schema import validate_config

BUILTIN: dict[str, Any] = {
    "schema_version": 1,
    "acpx": {"agent": "claude"},
    "engine": "graph",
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

    @property
    def plans_root(self) -> Path:
        return self.momotron_dir / "plans"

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

    return Config(root, values, prov, processes, files)


# The file earlier versions of `init` wrote. It is replaced by the managed block.
LEGACY_GITIGNORE = "# momotron: the cache is disposable; never store state here\ncache/\n"

# Machine-local names inside a plan directory, as (name, is a directory), in the order the
# ignore block lists them. One table feeds the ignore rules `init` writes and the artifact
# index's `cache` rule (graph_record), so the two cannot diverge: a file Git ignores under this
# table is also a file the published record does not list.
MACHINE_LOCAL: tuple[tuple[str, bool], ...] = (
    ("*.edn.lock", False),  # pim store and document locks
    (".*.lock", False),  # .intervention-answer.lock, the review page lock .plan.html.lock
    (".*.tmp", False),  # Momotron atomic-write temporaries: .<name>.<random>.tmp
    (".*.tmp-*", False),  # pim temporaries: .<name>.tmp-<pid>-<hex>
    (".*.fmt-tmp-*", False),  # pim temporaries: .<name>.fmt-tmp-<pid>-<hex>
    (".clj-kondo", True),  # editor and interpreter caches
    (".lsp", True),
    ("__pycache__", True),
    ("*.pyc", False),
    (".DS_Store", False),
)
MACHINE_LOCAL_DIRS = frozenset(name for name, is_dir in MACHINE_LOCAL if is_dir)
MACHINE_LOCAL_FILES = tuple(name for name, is_dir in MACHINE_LOCAL if not is_dir)
# Files of a run directory that are machine-local or rebuilt from the record.
RUN_LOCAL = ("store/", "controller.json", "graph.partial.edn")

GITIGNORE_BEGIN = (
    "# >>> momotron managed block: written by `momotron init`, edits between the markers are replaced"
)
GITIGNORE_END = "# <<< momotron managed block"


def gitignore_block() -> list[str]:
    """Return the managed rules in Git precedence order, relative to ``.momotron/``."""
    return [
        GITIGNORE_BEGIN,
        "/cache/",
        "!plans/*/runs/*/**",
        *(f"plans/*/runs/*/{name}" for name in RUN_LOCAL),
        *(f"plans/**/{name}/" if is_dir else f"plans/**/{name}" for name, is_dir in MACHINE_LOCAL),
        GITIGNORE_END,
    ]


def merge_gitignore(existing: str | None, where: Path | str = ".momotron/.gitignore") -> str:
    """Maintain the managed rules while preserving the marker lines and all surrounding bytes.

    For mixed line endings, follow the begin marker's ending when replacing a block,
    or the first existing line ending when appending one.
    """
    block = gitignore_block()
    if existing is None or existing == LEGACY_GITIGNORE:
        return "\n".join(block) + "\n"
    lines = re.findall(r"[^\n]*\n|[^\n]+", existing)
    markers = (GITIGNORE_BEGIN, GITIGNORE_END)
    marks = [(i, line.strip()) for i, line in enumerate(lines) if line.strip() in markers]
    if [marker for _, marker in marks] == list(markers):
        (begin, _), (end, _) = marks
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
    first_break = existing.find("\n")
    eol = "\r\n" if first_break > 0 and existing[first_break - 1] == "\r" else "\n"
    body = existing + eol if existing and not existing.endswith("\n") else existing
    return body + eol.join(block) + eol


def _git(root: Path, *args: str) -> subprocess.CompletedProcess | None:
    """Run Git in ``root`` (None: Git is unavailable or did not answer in time)."""
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=10)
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


def gitignore_current(root: Path) -> bool:
    """Whether the project's ``.momotron/.gitignore`` holds the current managed block."""
    gi = root / ".momotron" / ".gitignore"
    try:
        text = _read_exact(gi)
        return text is not None and merge_gitignore(text, gi) == text
    except MomoError:
        return False


def gitignore_warning(root: Path) -> str | None:
    """A warning for verbs that create a run: the project is in a Git work tree and its ignore
    rules are missing or out of date, so a run store would show as untracked."""
    inside = _git(root, "rev-parse", "--is-inside-work-tree")
    if inside is None or inside.returncode != 0 or inside.stdout.strip() != "true":
        return None
    if gitignore_current(root):
        return None
    return (
        f"{root / '.momotron' / '.gitignore'} does not hold the current Momotron ignore rules. "
        "Run `momotron init` to make Git ignore the run store and other machine-local files."
    )


def run_ignored_warning(root: Path, run_dir: Path | str) -> str | None:
    """A warning for verbs that create a run: a rule of the project excludes the run directory or
    one of its parents. Git does not re-include below an excluded directory, so the managed block's
    re-include line cannot reach the run and the whole record stays untracked."""
    found = _git(root, "check-ignore", "-q", "--", str(run_dir))
    if found is None or found.returncode != 0:
        return None
    return (
        f"Git ignores the run directory {run_dir}. Momotron's ignore rules cannot re-include a path "
        "below an excluded directory. Narrow the rule, or track the record with `git add -f` after publish."
    )


def init_project(project: str | os.PathLike | None = None) -> dict:
    """Create the project support tree (REQ-MOMO-003.e). Idempotent. It creates what is missing
    and maintains one thing in an existing file: the managed block of ``.momotron/.gitignore``."""
    root = find_project_root(project)
    mdir = root / ".momotron"
    gi = mdir / ".gitignore"
    before = _read_exact(gi)
    after = merge_gitignore(before, gi)  # raises before anything is created
    created, updated = [], []
    if after != before:
        try:
            atomic_write(gi, after.encode("utf-8"))
        except OSError as e:
            raise MomoError("gitignore-unwritable", f"cannot write {gi}: {e}", file=str(gi)) from e
        (created if before is None else updated).append(str(gi.relative_to(root)))
    for sub in ("processes", "cache"):
        d = mdir / sub
        if not d.exists():
            d.mkdir(parents=True)
            created.append(str(d.relative_to(root)))
    cfg = mdir / "config.json"
    if not cfg.exists():
        doc = {"schema_version": 1, "engine": "graph"}
        cfg.write_text(json.dumps(doc, indent=2) + "\n")
        created.append(str(cfg.relative_to(root)))
    return {"project_root": str(root), "created": created, "updated": updated}
