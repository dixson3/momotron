"""Layered configuration with provenance (REQ-MOMO-003).

Tiers, lowest to highest: builtin → user → project → cli. Scalars take the highest tier
that sets them; ``processes`` entries replace whole entries by process ID. Process bundles
found in ``<user-config>/processes/<id>/`` and ``<project>/.momotron/processes/<id>/`` join
the user and project tiers respectively.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import skill_root
from .errors import MomoError
from .schema import validate_config

BUILTIN: dict[str, Any] = {
    "schema_version": 1,
    "plans_root": "Momotron",
    "review_process": "planning-review",
    "default_adapter": "current",
    "controller": "rules",
    "command_adapter": None,
    "acpx": {"agent": "claude", "timeout": 1800, "permission": "approve-all"},
    "max_review_cycles": 5,
    "planning_process": "planning",
    "revision_process": "planning-revision",
    "max_revision_rounds": 3,
    "backend": "yaml",
}
TIERS = ("builtin", "user", "project", "cli")


@dataclass
class ProcessEntry:
    id: str
    tier: str
    kind: str  # catalog | path | inline
    ref: Any  # Path for catalog/path; dict for inline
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
        root = Path(self.values["plans_root"]).expanduser()
        return root if root.is_absolute() else self.project_root / root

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


def catalog_dir() -> Path:
    return skill_root() / "processes"


def _discover_dir(base: Path, tier: str) -> dict[str, ProcessEntry]:
    out: dict[str, ProcessEntry] = {}
    if base.is_dir():
        for d in sorted(base.iterdir()):
            if (d / "process.yaml").is_file():
                if tier == "builtin":
                    out[d.name] = ProcessEntry(d.name, tier, "catalog", d, f"catalog:{d.name}")
                else:
                    out[d.name] = ProcessEntry(d.name, tier, "path", d, str(d))
    return out


def _entry_from_ref(pid: str, ref: Any, tier: str, base: Path) -> ProcessEntry:
    if isinstance(ref, dict):
        if ref["id"] != pid:
            raise MomoError("config-invalid", f"inline process under key {pid!r} declares id {ref['id']!r}")
        return ProcessEntry(pid, tier, "inline", ref, f"inline in {tier} config")
    if "/" in ref or ref.startswith(".") or ref.startswith("~"):
        p = Path(ref).expanduser()
        p = p if p.is_absolute() else (base / p)
        return ProcessEntry(pid, tier, "path", p.resolve(), str(p.resolve()))
    cat = catalog_dir() / ref
    if not (cat / "process.yaml").is_file():
        raise MomoError("process-not-found", f"{tier} config maps {pid!r} to unknown catalog id {ref!r}")
    return ProcessEntry(pid, tier, "catalog", cat, f"catalog:{ref}")


def resolve(
    project: str | os.PathLike | None = None, overrides: list[str] | None = None, cwd: Path | None = None
) -> Config:
    root = find_project_root(project, cwd)
    values = {k: v for k, v in BUILTIN.items()}
    prov = {k: "builtin" for k in values}
    processes = _discover_dir(catalog_dir(), "builtin")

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
                    processes[pid] = _entry_from_ref(pid, ref, tier, base)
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
                    processes[pid] = _entry_from_ref(pid, ref, "cli", Path.cwd())
            else:
                values[k] = v
                prov[k] = "cli"

    return Config(root, values, prov, processes, files)


def resolve_for_bundle(bundle_path: Path) -> Config:
    """Config for a bundle when no CLI context exists: the nearest ancestor with ``.momotron/``,
    else the bundle's Git top-level, else its parent. Used to validate staged candidates."""
    p = Path(bundle_path).resolve()
    for anc in p.parents:
        if (anc / ".momotron").is_dir():
            return resolve(anc)
    return resolve(None, cwd=p)


GITIGNORE = "# momotron: the cache is disposable; never store state here\ncache/\n"


def init_project(project: str | os.PathLike | None = None, engine: str = "graph") -> dict:
    """Create the project support tree (REQ-MOMO-003.e). Idempotent; never overwrites. A fresh
    project records its engine: ``graph`` (plans under ``.momotron/plans/``) or ``yaml`` (bundles
    under ``plans_root``, the legacy layout)."""
    root = find_project_root(project)
    mdir = root / ".momotron"
    created = []
    for sub in ("processes", "templates", "cache"):
        d = mdir / sub
        if not d.exists():
            d.mkdir(parents=True)
            created.append(str(d.relative_to(root)))
    cfg = mdir / "config.json"
    if not cfg.exists():
        doc: dict[str, Any] = {"schema_version": 1, "engine": engine}
        if engine == "yaml":
            doc["plans_root"] = "Momotron"
        cfg.write_text(json.dumps(doc, indent=2) + "\n")
        created.append(str(cfg.relative_to(root)))
    gi = mdir / ".gitignore"
    if not gi.exists():
        gi.write_text(GITIGNORE)
        created.append(str(gi.relative_to(root)))
    return {"project_root": str(root), "created": created}


def find_template(config: Config, name: str) -> tuple[Path, str]:
    """Locate template directory ``name``: project > user > bundled. Returns (path, tier)."""
    for tier, base in (
        ("project", config.momotron_dir / "templates"),
        ("user", user_config_dir() / "templates"),
        ("builtin", skill_root() / "templates"),
    ):
        cand = base / name
        if cand.is_dir():
            return cand, tier
    raise MomoError("template-not-found", f"no template named {name!r}")
