# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Portable graph-runtime plan directories and runs (momotron-graph-runtime: ``layout``).

An issue-app plan lives in a directory under the configured collection, which defaults to
``<project>/.momotron/plans/``::

    plan.edn                      current issue-app definition (editable during planning)
    revisions/<digest>.edn        snapshot of every validated revision (pim semantic sha256)
    run/<run-id>/                 new runs (historical runs/ remains readable)
      run.json                    Momotron's run record, written last (a run without it is
                                  incomplete and is never reopened)
      inputs/                     pinned plan.edn, process definitions (roles, scripts), the
                                  guidance snapshot and manifest.json (digests, tool versions)
      store/                      the run's single store, every namespace of the run: an EDN
                                  file store (``edn:run/<id>/store/store.edn``, no owner
                                  process) or a Ladybug store (``ladybug:run/<id>/store``,
                                  served by its pim store owner)
      attempts/  artifacts/       reserved for execution (later items)

Ownership: pim owns the graph. The plan revision is *instantiated* by mounting the pinned
definition into the run store (``Pim.graph_mount``, ADR 0015); process definitions the plan
invokes are mounted next to it. Momotron owns only the directory layout, the pinned inputs and
``run.json``. Every operation that opens or creates a store first checks the published pim
capability manifest (ADR 0020) and the binding features this runtime calls, and refuses, creating
nothing, when the contract, a capability or a binding feature is missing or too old.

Lifecycle: ``start`` creates the first run of a plan (one unique store, created at planning time);
``resume`` reopens a run's same store (the latest run by default); ``rerun`` is the only way to get
another run: a fresh run id and store that records the source run and its plan revision digest.

Relative ``file:``, ``edn:`` and ``ladybug:`` DSNs resolve against the state base. For a
source under the default collection this is the plan directory. Other sources use a project-local
state directory keyed by their canonical source.

Store backends: ``start`` and ``rerun`` take the backend from config ``pim.store``; every other
verb takes it from the store DSN recorded in ``run.json`` (:class:`StoreBackend`).

The pim binding has no owner lifecycle operation, so stopping a Ladybug store owner this process
started uses the binding's own bundled, verified ``pim-owner`` executable
(``native_identity()``).
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import hashlib
import inspect
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import __version__, skill_root
from . import config as cfgmod
from . import graph_paths as paths
from . import ledger as L
from . import pim_backend as PB
from .errors import MomoError
from .plan_allocation import allocate_plan_dir
from .plan_names import PLAN_NAME_RE as _NAME

PLAN_FILE = "plan.edn"
RUN_FILE = "run.json"
RUN_SCHEMA = "momotron-graph-run/1"
INPUTS_SCHEMA = "momotron-graph-inputs/1"
ACTOR = "momotron"
PLAN_MOUNT = "plan"

CONTRACT_NAME = "pim-plan-contract"
SUPPORTED_CONTRACT_VERSIONS = (3,)
#: Capabilities this runtime uses, with the minimum version (ADR 0020: a capability's version
#: only rises for additive changes, so a higher version still satisfies the requirement).
REQUIRED_CAPABILITIES: dict[str, int] = {
    "graph_mount": 1,
    "invoke": 2,
    "run_outcomes": 1,
    "attempt_identity": 2,
    "guarded_close": 2,
    "repeat_rounds": 1,
    "export_restore": 1,
    "offline_inspection": 1,
}
#: Calls this runtime makes on the Python binding that no capability manifest describes (ADR 0020
#: covers the engine's contract, not the binding's surface), so the gate detects them on the
#: loaded module. They arrived together in PIM b1ad0f6.
REQUIRED_PIM_METHODS = ("read_session", "store_identity")
REQUIRED_MODULE_FUNCTIONS = ("graph_export", "graph_import", "graph_fork")
REQUIRED_PIM_INIT_PARAMETERS = ("lock_timeout_ms",)
#: Every required binding feature by the name the gate reports, in the order it checks them.
REQUIRED_BINDING_FEATURES: tuple[str, ...] = (
    *(f"Pim.{n}" for n in REQUIRED_PIM_METHODS),
    *REQUIRED_MODULE_FUNCTIONS,
    *(f"Pim({n}=)" for n in REQUIRED_PIM_INIT_PARAMETERS),
)

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
EXAMPLE = skill_root() / "examples" / "graph-plan" / PLAN_FILE
EXAMPLE_ID = "example-graph-plan"
#: Bundled planning definitions pinned and mounted into every run store (planning item).
GRAPH_DIR = skill_root() / "graph"
PLANNING_FILE = "planning.edn"
PLANNING_MOUNT = "planning"
#: Native buffer pool of owners Momotron starts (override: MOMOTRON_PIM_BUFFER_POOL_BYTES).
OWNER_BUFFER_POOL_BYTES = 512 * 1024 * 1024
#: Run store backends, by the scheme of the store DSN recorded in ``run.json``.
STORE_BACKENDS = ("edn", "ladybug")
#: The backend of a new run when config ``pim.store`` does not name one.
DEFAULT_STORE_BACKEND = "edn"
STORE_DIRNAME = "store"
EDN_STORE_FILE = "store.edn"
#: What ``backends.edn`` of the capability manifest must offer for EDN run stores.
EDN_BACKEND_REQUIRES = ("writable", "runs", "graph_export")
#: The header form of a pim EDN store file (pim ADR 0021): its ``:id`` is the store identity.
BUNDLED_PROCESSES = (
    "plan-validation",
    "plan-research",
    "plan-experiment",
    "plan-adr-sync",
    "plan-docs-sync",
    "plan-task",
    "plan-controller",
    "plan-observer",
)


# --------------------------------------------------------------------------- helpers


def sha256_file(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _write_json(path: Path, doc: dict) -> None:
    L.atomic_write(path, (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode())


# editor and interpreter caches in a process source directory are not pinned as inputs
PIN_IGNORE = ("__pycache__", "*.pyc", ".clj-kondo", ".lsp", ".DS_Store")


def _git(cwd: Path, *args: str) -> str | None:
    try:
        PB.discard_read_view()
        p = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout.strip() or None if p.returncode == 0 else None


def resolve_dsn(base: Path, dsn: str) -> Path:
    """The local path of a ``file:``, ``edn:`` or ``ladybug:`` DSN (or a bare path); relative
    paths resolve against ``base`` — the plan directory — never the current directory."""
    scheme, sep, rest = dsn.partition(":")
    if sep and scheme in ("file", *STORE_BACKENDS):
        target = rest
    elif sep and len(scheme) > 1:  # not a Windows drive letter
        raise MomoError("dsn-unsupported", f"{dsn!r}: only local file:, edn: and ladybug: DSNs resolve here")
    else:
        target = dsn
    p = Path(target).expanduser()
    return p if p.is_absolute() else (Path(base) / p)


# ------------------------------------------------------------------ capability gate


def check_capabilities(manifest: dict) -> list[dict]:
    """Problems with a pim capability manifest for this runtime (empty when it is supported)."""
    problems: list[dict] = []
    contract = manifest.get("contract") or {}
    compatible = contract.get("compatible") or ([contract["version"]] if "version" in contract else [])
    if contract.get("name") != CONTRACT_NAME or not any(v in compatible for v in SUPPORTED_CONTRACT_VERSIONS):
        problems.append(
            {
                "contract": CONTRACT_NAME,
                "required": list(SUPPORTED_CONTRACT_VERSIONS),
                "observed": {"name": contract.get("name"), "compatible": compatible},
                "problem": "contract-unsupported",
            }
        )
    caps = manifest.get("capabilities") or {}
    for name, need in REQUIRED_CAPABILITIES.items():
        have = (caps.get(name) or {}).get("version")
        if have is None:
            problems.append({"capability": name, "required": need, "observed": None, "problem": "missing"})
        elif not isinstance(have, int) or have < need:
            problems.append({"capability": name, "required": need, "observed": have, "problem": "too-old"})
    return problems


def _accepts_keyword(fn: Any, name: str) -> bool:
    """Whether ``fn`` takes a keyword argument ``name``. An unreadable signature is not evidence
    that the keyword is absent, so it counts as accepted."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return True
    p = params.get(name)
    if p is not None:
        return p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    return any(q.kind is inspect.Parameter.VAR_KEYWORD for q in params.values())


def binding_features(pim: Any) -> list[dict]:
    """What the loaded pim binding lacks of the calls this runtime makes that the capability
    manifest does not describe (empty when it offers them all). Each problem names one feature."""
    problems: list[dict] = []
    cls = getattr(pim, "Pim", None)

    def miss(feature: str, required: str) -> None:
        problems.append(
            {"feature": feature, "required": required, "observed": None, "problem": "binding-feature-missing"}
        )

    for name in REQUIRED_PIM_METHODS:
        if not callable(getattr(cls, name, None)):
            miss(f"Pim.{name}", "method")
    for name in REQUIRED_MODULE_FUNCTIONS:
        if not callable(getattr(pim, name, None)):
            miss(name, "module function")
    for name in REQUIRED_PIM_INIT_PARAMETERS:
        if cls is None or not _accepts_keyword(cls.__init__, name):
            miss(f"Pim({name}=)", "keyword parameter")
    return problems


def problem_name(problem: dict) -> str:
    """The name the gate reports a problem under: a capability, the contract, a binding feature
    or a store backend."""
    for key in ("capability", "contract", "feature"):
        if problem.get(key):
            return str(problem[key])
    return "backends." + problem["backend"]


def backend_problems(manifest: dict, backend: str | None) -> list[dict]:
    """What a pim capability manifest lacks for run stores on ``backend``. An EDN run store
    needs ``backends.edn`` to be writable, to run processes and to export its graph (pim
    ADR 0021; export arrived with pim-plan-contract 3). Ladybug needs nothing beyond the
    runtime's contract and capabilities."""
    if backend != "edn":
        return []
    entry = (manifest.get("backends") or {}).get("edn")
    observed = {k: entry.get(k) for k in EDN_BACKEND_REQUIRES} if isinstance(entry, dict) else None
    if observed is not None and all(v is True for v in observed.values()):
        return []
    return [
        {
            "backend": "edn",
            "required": dict.fromkeys(EDN_BACKEND_REQUIRES, True),
            "observed": observed,
            "problem": "backend-unsupported",
        }
    ]


def require_capabilities(pim: Any, backend: str | None = None, *, creating: bool = False) -> dict:
    """Read the binding's published manifest and refuse (``pim-capabilities-unsupported``) unless
    it serves this runtime's contract and capabilities, offers the binding features this runtime
    calls (:data:`REQUIRED_BINDING_FEATURES`) and, when ``backend`` is given, run stores on that
    backend (``creating``: for a new run, so the refusal names the alternative).
    Returns the pinned manifest summary."""
    try:
        manifest = pim.capabilities()
    except AttributeError:
        raise MomoError(
            "pim-capabilities-unsupported",
            "the pim binding publishes no capability manifest (ADR 0020); install a contract release",
            missing=[{"contract": CONTRACT_NAME, "problem": "no-manifest"}],
        ) from None
    except Exception as e:  # noqa: BLE001 - a binding that cannot describe itself is unsupported
        raise MomoError("pim-capabilities-unsupported", f"pim capabilities() failed: {e}") from None
    problems = check_capabilities(manifest) + binding_features(pim) + backend_problems(manifest, backend)
    build = manifest.get("build") or {}
    summary = {
        "contract": manifest.get("contract"),
        "manifest_sha256": manifest.get("sha256"),
        "source_revision": build.get("source_revision"),
        "source_dirty": build.get("source_dirty"),
        "pim_version": build.get("pim_version"),
        "capabilities": {
            k: (manifest.get("capabilities") or {}).get(k, {}).get("version") for k in REQUIRED_CAPABILITIES
        },
        "apps": {k: v.get("hash") for k, v in (manifest.get("apps") or {}).items()},
    }
    if problems:
        names = ", ".join(
            f"{problem_name(p)} "
            f"({p['problem']}: need {p['required']}, "
            f"have {p['observed'] if p['observed'] is not None else 'none'})"
            for p in problems
        )
        edn_only = [p for p in problems if p.get("backend") == "edn"]
        hint = ""
        if edn_only:
            hint = (
                "; an EDN run store needs a pim release whose backends.edn is writable with runs "
                "and graph_export (pim-plan-contract 3)"
            )
            # Ladybug is an alternative only when the EDN backend is the sole thing the binding
            # lacks: a missing capability or binding feature stops Ladybug runs too.
            if creating and len(edn_only) == len(problems):
                hint += '. Set config pim.store to "ladybug" to create Ladybug runs with this binding'
        required: dict[str, Any] = {
            "contract": {CONTRACT_NAME: list(SUPPORTED_CONTRACT_VERSIONS)},
            "capabilities": REQUIRED_CAPABILITIES,
            "features": list(REQUIRED_BINDING_FEATURES),
        }
        if backend == "edn":
            required["backends"] = {"edn": dict.fromkeys(EDN_BACKEND_REQUIRES, True)}
        raise MomoError(
            "pim-capabilities-unsupported",
            f"the installed pim does not support this runtime: {names}{hint}",
            missing=problems,
            required=required,
            manifest_sha256=summary["manifest_sha256"],
            source_revision=summary["source_revision"],
        )
    return summary


def binding(cfg_values: dict | None) -> Any:
    """The pim binding, resolved exactly like ``momotron pim`` (``MOMOTRON_PIM_SITE``, config
    ``pim.site`` — the supported way to select an installed release —, an importable ``pim``,
    config ``pim.checkout``)."""
    return PB.binding(cfg_values=cfg_values)


def binding_report(cfg_values: dict | None) -> dict:
    pim = binding(cfg_values)
    site = PB.binding_site(cfg_values=cfg_values)
    out = {"site": str(site) if site else None, **PB.binding_info()}
    try:
        require_capabilities(pim)
        out["supported"] = True
    except MomoError as e:
        out.update(supported=False, problems=e.detail.get("missing"))
    out["stores"] = {}  # which run store backends this binding can create and open
    for name in STORE_BACKENDS:
        try:
            require_capabilities(pim, name)
            out["stores"][name] = True
        except MomoError as e:
            out["stores"][name] = False
            out.setdefault("store_problems", {})[name] = e.detail["missing"]
    return out


def run_backend(pim: Any, run_dir: Path) -> str:
    """The store backend of the run in ``run_dir`` (the scheme of the store DSN its ``run.json``
    records), after checking that the binding serves run stores on it. Every verb that opens a
    run store goes through this before the store is opened."""
    meta = read_run_meta(Path(run_dir))
    try:
        dsn = meta["store"]["dsn"]
    except (KeyError, TypeError):
        raise MomoError("run-not-found", f"{run_dir / RUN_FILE} records no store", run=run_dir.name) from None
    backend = dsn_backend(dsn)
    require_capabilities(pim, backend)
    return backend


# ------------------------------------------------------------------------ owners


# Each disposable observation process verifies its bundled owner once. Other
# invocations continue to resolve it at every use.
_probe_pid: int | None = None
_probe_owner: tuple[Any, Path] | None = None
_probe_processes: list[subprocess.Popen] = []


@contextlib.contextmanager
def _probe_session() -> Iterator[None]:
    """Configure the disposable child and reap idle owners after it drops its handles."""
    global _probe_pid, _probe_owner
    _probe_pid, _probe_owner = os.getpid(), None
    # Both `serve` and a binding auto-start (if an owner disappears during
    # open) honor this. Only the owner can retire safely after the last client.
    os.environ["PIM_OWNER_IDLE_TIMEOUT_MS"] = "150"
    try:
        yield
    finally:
        # A shared owner can outlive the probe. Never stop it by store path,
        # which may even point at a different generation by now.
        for proc in _probe_processes:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=0.3)


def _owner_exe(pim: Any) -> Path:
    global _probe_owner
    if _probe_pid == os.getpid() and _probe_owner and _probe_owner[0] is pim:
        return _probe_owner[1]
    ident = pim.native_identity()
    owner = ident.get("owner") or {}
    if not owner.get("ok") or not owner.get("path"):
        raise MomoError(
            "pim-owner-unavailable", "the binding's bundled pim-owner is not verified", owner=owner
        )
    path = Path(owner["path"])
    if _probe_pid == os.getpid():
        _probe_owner = (pim, path)
    return path


def _no_owner_for_edn(store_dir: Path, action: str) -> None:
    """The owner entry points refuse an EDN run store: it has no owner process."""
    if (store_dir / EDN_STORE_FILE).is_file():
        raise MomoError(
            "owner-not-applicable",
            f"{store_dir} is an EDN file store; there is no pim-owner to {action} for it",
            store=str(store_dir),
        )


def _owner(pim: Any, action: str, store_dir: Path, *extra: str, timeout: int = 60) -> dict:
    _no_owner_for_edn(store_dir, action)
    p = subprocess.run(
        [str(_owner_exe(pim)), action, "--store-dir", str(store_dir), *extra],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    try:
        env = json.loads(p.stdout)
    except ValueError:
        raise MomoError(
            "pim-owner-failed", f"pim-owner {action}: {(p.stdout + p.stderr).strip()[-500:]}"
        ) from None
    if not env.get("ok"):
        err = env.get("error") or {}
        raise MomoError("pim-owner-failed", f"pim-owner {action}: {err.get('message')}", owner_error=err)
    return env.get("data") or {}


def owner_status(pim: Any, store_dir: Path) -> dict:
    """``state`` (running/stopped…) and ``store_uuid`` of a store; never starts an owner."""
    return _owner(pim, "status", store_dir)


def owner_stop(pim: Any, store_dir: Path) -> dict:
    return _owner(pim, "stop", store_dir, "--wait-ms", "20000")


def binding_drift(pim: Any, run_dir: Path | None) -> dict | None:
    """The pim build ``run.json`` recorded when the run in ``run_dir`` was created and the build
    of the binding in use, when they differ (None when they match, when neither is known, or
    when the store belongs to no run: a restored store)."""
    if run_dir is None:
        return None
    try:
        meta = json.loads((run_dir / RUN_FILE).read_text(encoding="utf-8"))
        manifest = pim.capabilities()
    except Exception:  # noqa: BLE001 - drift is a diagnostic; never mask the original failure
        return None
    current = {
        "manifest_sha256": manifest.get("sha256"),
        "source_revision": (manifest.get("build") or {}).get("source_revision"),
    }
    recorded = {k: (meta.get("pim") or {}).get(k) for k in current}
    if not recorded["manifest_sha256"] or recorded == current:
        return None
    return {"recorded": recorded, "current": current}


def _store_error(
    pim: Any, plan: PlanDir, store_dir: Path, e: Exception, run_dir: Path | None = None
) -> MomoError:
    """A pim refusal while a run store is open. A store whose native graph the binding cannot
    read (pim ``rebuild_required``, e.g. after a store schema change) becomes
    ``store-rebuild-required`` naming the store and the rebuild command; that and an internal
    error (an older binding on a newer store) carry the recorded and current pim builds of the
    run in ``run_dir``."""
    err = PB.pim_error(e, "store")
    code = getattr(e, "code", None)
    if code not in ("rebuild_required", "internal_error"):
        return err
    drift = binding_drift(pim, run_dir)
    if drift:
        err.detail["binding_drift"] = drift
    if code != "rebuild_required":
        return err
    remedy = f"momotron graph rebuild {plan.name}" + (f" --run {run_dir.name}" if run_dir else "")
    built = (
        f" (created by pim {str(drift['recorded']['source_revision'])[:12]}, "
        f"now pim {str(drift['current']['source_revision'])[:12]})"
        if drift
        else ""
    )
    return MomoError(
        "store-rebuild-required",
        f"the run store {store_dir} cannot be read by this pim binding{built}; rebuild its native "
        f"graph from the journal with `{remedy}`. An older pim cannot read the store afterwards.",
        store=str(store_dir),
        remedy=remedy,
        **err.detail,
    )


# ------------------------------------------------------------------- plan dirs


def _project_config(project: cfgmod.Config | Path) -> cfgmod.Config:
    return project if isinstance(project, cfgmod.Config) else cfgmod.resolve(project)


def _collection_plan(cfg: cfgmod.Config, entry: Path) -> PlanDir | None:
    # A collection entry can only select a source directly in the same collection.
    # Explicit paths can intentionally select sources elsewhere.
    try:
        given_root = cfg.given_project_root or cfg.project_root
        given_path = given_root / cfg.values["plans_root"] / entry.name
        plan = PlanDir(
            entry, project_root=cfg.project_root, given_path=given_path, given_project_root=given_root
        )
        if plan.path.parent == cfg.plans_root:
            definition = plan.plan_file.resolve()
            if definition.parent == plan.path and definition.is_file():
                return plan
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def discover(project: cfgmod.Config | Path) -> list[dict]:
    """List the immediate entries with a plan.edn in the configured collection."""
    cfg = _project_config(project)
    if not cfg.plans_root.is_dir():
        return []
    out = []
    for entry in sorted(cfg.plans_root.iterdir()):
        pd = _collection_plan(cfg, entry)
        if pd is not None:
            out.append(
                {
                    "plan": entry.name,
                    "path": str(pd.path),
                    "runs": [r["run_id"] for r in pd.runs() if r["status"] == "ready"],
                    "latest": pd.latest_run_id(),
                }
            )
    return out


def is_plan_identifier(plan: str) -> bool:
    return plan not in ("", ".", "..") and not plan.startswith("~") and Path(plan).name == plan


def locate(project: cfgmod.Config | Path, plan: str | os.PathLike) -> PlanDir:
    """Resolve a bare identifier in the collection or a directory path from the caller's cwd."""
    cfg = _project_config(project)
    value = os.fspath(plan)
    if not value:
        raise MomoError("plan-not-found", "a plan identifier or directory is required", path=value)
    if is_plan_identifier(value):
        path = cfg.plans_root / value
        pd = _collection_plan(cfg, path)
        if pd is not None:
            return pd
    else:
        path = Path(value).expanduser().absolute()
        if (path / PLAN_FILE).is_file():
            return PlanDir(path, project_root=cfg.project_root, given_project_root=cfg.given_project_root)
    raise MomoError("plan-not-found", f"no {PLAN_FILE} in {path}", path=str(path))


def create_plan(
    project: cfgmod.Config | Path,
    name: str,
    template: Path | None = None,
    *,
    title: str | None = None,
    objective: str | None = None,
) -> PlanDir:
    """Create a plan directory with a starting plan.edn in the configured collection."""
    cfg = _project_config(project)
    if not _NAME.fullmatch(name):
        raise MomoError("usage", f"plan name {name!r} must match {_NAME.pattern}")
    d = cfg.plans_root / name
    naming = cfg.plan_naming
    if naming is None:
        if d.exists() or d.is_symlink():
            raise MomoError("plan-exists", f"{d} already exists", path=str(d))
        cfgmod.check_plan_trackable(cfg, d / PLAN_FILE)
    src = Path(template) if template else EXAMPLE
    content = src.read_bytes()
    if naming is None:
        try:
            d.mkdir(parents=True)
        except FileExistsError as exc:
            raise MomoError("plan-exists", f"{d} already exists", path=str(d)) from exc
    else:
        d = allocate_plan_dir(cfg, naming, name, PLAN_FILE)
    if template is None:
        content = content.replace(f':id "{EXAMPLE_ID}"'.encode(), f':id "{d.name}"'.encode(), 1)
    if title or objective:
        comments = []
        for key, value in (("title", title), ("objective", objective)):
            if value:
                first, *rest = value.splitlines()
                comments.append(f"; {key}: {first}\n")
                comments.extend(f"; {line}\n" for line in rest)
        content = "".join(comments).encode() + content
    L.atomic_write(d / PLAN_FILE, content)
    return PlanDir(d, project_root=cfg.project_root, given_project_root=cfg.given_project_root)


@dataclass
class Validated:
    revision: Path  # revisions/<digest>.edn
    digest: str  # pim semantic sha256 of the definition
    source_sha256: str
    info: dict  # doc validate's reply


class PlanDir:
    """One plan directory (see the module docstring for the layout)."""

    def __init__(
        self,
        path: Path,
        *,
        project_root: Path | None = None,
        given_path: Path | None = None,
        given_project_root: Path | None = None,
    ):
        self.given_path = Path(given_path if given_path is not None else path).absolute()
        self.path = Path(path).resolve()
        self.name = self.path.name
        if project_root is None:
            # Direct callers handling the historical layout may only have the source path.
            if self.path.parent.parts[-2:] == (".momotron", "plans"):
                project_root = self.path.parents[2]
            else:
                project_root = cfgmod.find_project_root(cwd=self.path)
        self.project_root = Path(project_root).resolve()
        self.given_project_root = Path(given_project_root or project_root).absolute()

    def run_bases(self, run_dir: Path) -> dict[str, Path]:
        return paths.run_bases(self.path, run_dir, project=self.project_root, state=self.state_base)

    @property
    def is_default_source(self) -> bool:
        return self.path.parent == self.project_root / cfgmod.DEFAULT_PLANS_ROOT

    @property
    def state_base(self) -> Path:
        if self.is_default_source:
            return self.path
        if self.path.is_relative_to(self.project_root):
            identity = os.fsencode(self.path.relative_to(self.project_root).as_posix())
        else:
            identity = b"external\0" + os.fsencode(self.path)
        key = hashlib.sha256(identity).hexdigest()
        return state_path(self.project_root, Path(".momotron/state") / key)

    @property
    def review_dir(self) -> Path:
        return self.state_base if self.is_default_source else state_path(self.state_base, Path("run/.plan"))

    @property
    def cache_dir(self) -> Path:
        return state_path(self.project_root, Path(".momotron/cache"))

    @property
    def plan_file(self) -> Path:
        return self.path / PLAN_FILE

    @property
    def runs_dir(self) -> Path:
        return state_path(self.state_base, Path("run"))

    @property
    def legacy_runs_dir(self) -> Path | None:
        return state_path(self.state_base, Path("runs")) if self.is_default_source else None

    @property
    def revisions_dir(self) -> Path:
        return state_path(self.review_dir, Path("revisions"))

    def resolve(self, dsn: str) -> Path:
        relative = resolve_dsn(Path(), dsn)
        return self._reference_path(relative)

    def _reference_path(self, relative: Path) -> Path:
        base = self.state_base
        if relative.is_absolute() or not relative.parts or ".." in relative.parts:
            raise MomoError("state-path-invalid", f"invalid plan state reference: {relative}")
        path = base / relative
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise MomoError(
                "state-path-invalid", f"cannot resolve plan state reference {relative}: {exc}"
            ) from exc
        if not resolved.is_relative_to(base):
            raise MomoError("state-path-invalid", f"redirected plan state reference: {relative}")
        return path

    def reference(self, path: Path, scheme: str = "file") -> str:
        """Encode a path under the state base for a PIM mount, store or evidence reference."""
        base = self.state_base
        if not path.is_relative_to(base):
            raise MomoError("state-path-invalid", f"reference outside plan state: {path}")
        relative = path.relative_to(base)
        self._reference_path(relative)
        return f"{scheme}:{relative.as_posix()}"

    # -- validation and revisions ---------------------------------------------------

    def validate(self, source: Path | None = None) -> Validated:
        """Validate an issue-app definition (``plan.edn`` by default) with pim and snapshot it as
        ``revisions/<digest>.edn``. An invalid definition raises pim's diagnostics and writes
        nothing."""
        src = Path(source) if source else self.plan_file
        info = PB.doc("validate", src.resolve())
        if info.get("role") != "definition" or info.get("app") != "issue":
            raise MomoError(
                "plan-invalid",
                f"{src}: a graph plan must be an issue-app definition "
                f"(got role {info.get('role')!r}, app {info.get('app')!r})",
                validate=info,
            )
        digest = info["semantic_sha256"]
        rev = state_path(self.revisions_dir, Path(f"{digest}.edn"), file=True)
        if not rev.is_file():  # first validated bytes of a revision win; same semantics either way
            L.atomic_write(rev, src.read_bytes())
        return Validated(rev, digest, sha256_file(rev), info)

    def revision(self, digest: str) -> Validated:
        if not _DIGEST.fullmatch(digest or ""):
            raise MomoError("usage", f"--revision expects a plan digest (64 hex), got {digest!r}")
        rev = state_path(self.revisions_dir, Path(f"{digest}.edn"), file=True)
        if not rev.is_file():
            raise MomoError("revision-not-found", f"no validated revision {digest} in {self.revisions_dir}")
        v = self.validate(rev)
        if v.digest != digest:
            raise MomoError("revision-mismatch", f"{rev} now has digest {v.digest}, not {digest}")
        return v

    def revisions(self) -> list[str]:
        return sorted(p.stem for p in self.revisions_dir.glob("*.edn")) if self.revisions_dir.is_dir() else []

    # -- runs ---------------------------------------------------------------------------

    def run_path(self, run_id: str) -> Path:
        if not _safe_run_id(run_id):
            raise MomoError("run-id-invalid", f"unsafe run ID {run_id!r}", run=run_id)
        current = self.runs_dir / run_id
        legacy_root = self.legacy_runs_dir
        legacy = legacy_root / run_id if legacy_root else None
        if legacy is not None and os.path.lexists(legacy):
            if os.path.lexists(current):
                raise MomoError("run-ambiguous", f"run {run_id} exists at {current} and {legacy}", run=run_id)
            return state_path(legacy.parent, Path(run_id))
        return state_path(current.parent, Path(run_id))

    def runs(self) -> list[dict]:
        names = set()
        for root in (self.runs_dir, self.legacy_runs_dir):
            if root is not None and root.is_dir():
                names.update(
                    d.name for d in root.iterdir() if _safe_run_id(d.name) and (d.is_dir() or d.is_symlink())
                )
        out = []
        for run_id in sorted(names):
            try:
                meta = read_run_meta(self.run_path(run_id))
            except MomoError as exc:
                if exc.code != "run-not-found":
                    raise
                out.append({"run_id": run_id, "status": "unrecognized"})
            else:
                out.append({"run_id": run_id, "status": "ready", **_run_summary(meta)})
        return out

    def latest_run_id(self) -> str | None:
        ready = [r["run_id"] for r in self.runs() if r["status"] == "ready"]

        def sort_key(rid: str) -> str:
            # Allocated IDs have up to three sequence digits. Other discovered run
            # names retain their lexical key, including names without a numeric suffix.
            match = re.fullmatch(r"([0-9]{8})-([0-9]{2,3})", rid)
            return f"{match[1]}-{match[2].zfill(3)}" if match else rid

        return max(ready, key=sort_key) if ready else None

    def run(self, run_id: str | None = None) -> Run:
        rid = self.latest_run_id() if run_id is None else run_id
        if rid is None:
            raise MomoError("no-run", f"{self.name} has no run yet; start one with `momotron graph start`")
        return Run(self, rid)

    def _allocate_run_dir(self) -> Path:
        """Claim an ID with exclusive mkdir, also reserving IDs occupied in the legacy tree."""
        root, legacy = self.runs_dir, self.legacy_runs_dir
        root.mkdir(parents=True, exist_ok=True)
        day = _dt.datetime.now(_dt.UTC).strftime("%Y%m%d")
        for n in range(1, 1000):
            run_id = f"{day}-{n:02d}"
            if legacy is not None and os.path.lexists(legacy / run_id):
                continue
            d = root / run_id
            try:
                d.mkdir()
            except FileExistsError:
                continue
            return d
        raise MomoError("run-id-exhausted", f"no free run id for {day} in {self.runs_dir}")


def _safe_run_id(value: str) -> bool:
    return (
        bool(value)
        and not value.startswith(".")
        and not any(c in value for c in "/\\:#")
        and not any(unicodedata.category(c) in ("Cc", "Cs") for c in value)
    )


def state_path(base: Path, relative: Path, *, file: bool = False) -> Path:
    """Check a generated state path without following redirects, including dangling links."""
    if relative.is_absolute() or ".." in relative.parts:
        raise MomoError("state-path-invalid", f"invalid state path {relative}", path=str(relative))
    current = base
    for i, part in enumerate(relative.parts, 1):
        current /= part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise MomoError(
                "state-path-invalid", f"cannot inspect {current}: {exc}", path=str(current)
            ) from exc
        expected = stat.S_ISREG if file and i == len(relative.parts) else stat.S_ISDIR
        if not expected(mode):
            raise MomoError(
                "state-path-invalid", f"unexpected file type or redirect at {current}", path=str(current)
            )
    return current


def read_run_meta(run_dir: Path) -> dict:
    f = state_path(run_dir, Path(RUN_FILE), file=True)
    try:
        meta = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MomoError("run-not-found", f"cannot read {f}: {exc}", run=run_dir.name) from exc
    if not isinstance(meta, dict) or meta.get("schema") != RUN_SCHEMA:
        raise MomoError("run-not-found", f"{f}: unknown run schema", run=run_dir.name)
    return meta


def _run_summary(meta: dict) -> dict:
    return {
        "created_at": meta.get("created_at"),
        "plan_digest": (meta.get("plan") or {}).get("digest"),
        "store": (meta.get("store") or {}).get("dsn"),
        "store_uuid": (meta.get("store") or {}).get("store_uuid"),
        "rerun_of": meta.get("rerun_of"),
    }


class Run:
    """A run directory with its record and its single store."""

    def __init__(self, plan: PlanDir, run_id: str):
        self.plan = plan
        self.run_id = run_id
        self.path = plan.run_path(run_id)
        self.meta = read_run_meta(self.path)

    @property
    def historical(self) -> bool:
        return self.path.parent.name == "runs"

    def notes_file(self, digest: str) -> Path:
        if not _DIGEST.fullmatch(digest):
            raise MomoError("revision-invalid", f"invalid revision digest {digest!r}")
        return state_path(self.path, Path("revisions") / f"{digest}.notes.json", file=True)

    @property
    def backend(self) -> str:
        """The store backend this run was created on: the scheme of its recorded store DSN."""
        return dsn_backend(self.meta["store"]["dsn"])

    @property
    def store_dir(self) -> Path:
        """The directory holding the run's store, whatever its backend."""
        backend = BACKENDS[self.backend]
        dsn = self.meta["store"]["dsn"]
        expected = backend.dsn(self.plan, self.path)
        if dsn != expected:
            raise MomoError("state-path-invalid", f"unexpected store reference {dsn!r}", expected=expected)
        target = self.plan.resolve(dsn)
        store = backend.store_dir(target)
        state_path(self.path, target.relative_to(self.path), file=target != store)
        return store

    @property
    def inputs_dir(self) -> Path:
        return state_path(self.path, Path("inputs"))

    def summary(self) -> dict:
        return {
            "run_id": self.run_id,
            "run_dir": str(self.path),
            "store": {**self.meta["store"], "backend": self.backend, "path": str(self.store_dir)},
            "pinned_plan": self.meta["plan"],
            "rerun_of": self.meta.get("rerun_of"),
            "created_at": self.meta.get("created_at"),
        }


# ---------------------------------------------------------------------- the store


def _buffer_pool_bytes() -> int:
    v = os.environ.get("MOMOTRON_PIM_BUFFER_POOL_BYTES")
    return int(v) if v else OWNER_BUFFER_POOL_BYTES


def serve_owner(pim: Any, store_dir: Path) -> subprocess.Popen | None:
    """Start the store's owner ourselves, with a larger native buffer pool than an auto-started
    owner gets (pim's default 64 MiB is exhausted by a run store holding the plan and the bundled
    planning and hook definitions). Returns the process, or None if another owner won the race."""
    _no_owner_for_edn(store_dir, "serve")
    exe = _owner_exe(pim)
    proc = subprocess.Popen(
        [str(exe), "serve", "--store-dir", str(store_dir), "--buffer-pool-bytes", str(_buffer_pool_bytes())],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        # Other clients may attach as soon as the owner starts listening.
        # Keep it outside the probe's cancellation group even during startup.
        start_new_session=True,
    )
    if _probe_pid == os.getpid():
        _probe_processes.append(proc)
    for _ in range(200):
        if owner_status(pim, store_dir).get("state") == "running":
            return proc
        if proc.poll() is not None:  # lost a race to another owner: use that one
            return None
        time.sleep(0.05)
    if _probe_pid != os.getpid():
        proc.kill()
        proc.wait()
    raise MomoError("pim-owner-failed", f"the owner of {store_dir} did not start")


class StoreBackend:
    """What differs between run store backends: the recorded DSN, the pim store URI, creation,
    whatever must run around an open store, and cleanup after a failed start. Every
    backend keeps its files in the run's ``store/`` directory."""

    name: str
    #: Whether a handle opened with ``create`` writes the store (else ``session`` created it).
    creates_on_open: bool = False

    def dsn(self, plan: PlanDir, run_dir: Path) -> str:
        """The state-relative store DSN recorded in ``run.json``."""
        return plan.reference(self.store_path(run_dir / STORE_DIRNAME), self.name)

    def store_path(self, store_dir: Path) -> Path:
        """The backend's store file or directory."""
        return store_dir

    def store_dir(self, path: Path) -> Path:
        """The store directory, given the local path of the recorded DSN."""
        raise NotImplementedError

    def uri(self, store_dir: Path) -> str:
        """The pim store URI of the store in ``store_dir``."""
        return f"{self.name}:{self.store_path(store_dir)}"

    def exists(self, store_dir: Path) -> bool:
        raise NotImplementedError

    def session(self, pim: Any, store_dir: Path, create: bool) -> contextlib.AbstractContextManager:
        """Entered before a handle is opened and left after it is dropped; with ``create`` it
        first prepares the new, empty store location."""
        raise NotImplementedError

    def discard(self, pim: Any, store_dir: Path) -> None:
        """Release whatever a failed ``start`` left running; the caller removes the files."""


class LadybugBackend(StoreBackend):
    """A Ladybug store directory served by a per-store ``pim-owner`` process."""

    name = "ladybug"
    creates_on_open = False  # ``pim-owner init`` creates the store

    def store_dir(self, path: Path) -> Path:
        return path

    def exists(self, store_dir: Path) -> bool:
        return store_dir.is_dir()

    @contextlib.contextmanager
    def session(self, pim: Any, store_dir: Path, create: bool) -> Iterator[None]:
        """Start an absent owner and stop it on exit. A disposable observation
        leaves retirement to the owner's idle timer, even on a successful read."""
        if create:
            _owner(pim, "init", store_dir)
            was_running = False
        else:
            was_running = owner_status(pim, store_dir).get("state") == "running"
        proc = None if was_running else serve_owner(pim, store_dir)
        if proc is None or _probe_pid == os.getpid():
            yield
            return
        try:
            yield
        finally:
            if proc.poll() is None and store_dir.is_dir():
                with contextlib.suppress(MomoError):
                    owner_stop(pim, store_dir)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    def discard(self, pim: Any, store_dir: Path) -> None:
        if store_dir.is_dir():
            with contextlib.suppress(MomoError):
                owner_stop(pim, store_dir)


class EdnBackend(StoreBackend):
    """A pim EDN file store (pim ADR 0021): ``store/store.edn`` with an inline log, opened per
    call under an advisory lock (``store.edn.lock``). No owner process."""

    name = "edn"
    creates_on_open = True  # the first write of a handle opened with ``create`` writes the file

    def store_path(self, store_dir: Path) -> Path:
        return store_dir / EDN_STORE_FILE

    def store_dir(self, path: Path) -> Path:
        return path.parent

    def exists(self, store_dir: Path) -> bool:
        return (store_dir / EDN_STORE_FILE).is_file()

    @contextlib.contextmanager
    def session(self, pim: Any, store_dir: Path, create: bool) -> Iterator[None]:
        if create:
            store_dir.mkdir(parents=True)
        yield


BACKENDS: dict[str, StoreBackend] = {b.name: b for b in (EdnBackend(), LadybugBackend())}


def store_backend(cfg_values: dict | None) -> str:
    """The backend of a new run: config ``pim.store``, else the default."""
    name = ((cfg_values or {}).get("pim") or {}).get("store") or DEFAULT_STORE_BACKEND
    if name not in BACKENDS:
        raise MomoError("config-invalid", f"pim.store must be one of {list(STORE_BACKENDS)}, got {name!r}")
    return name


def dsn_backend(dsn: str) -> str:
    """The backend named by the scheme of a recorded store DSN."""
    scheme = dsn.partition(":")[0] if isinstance(dsn, str) else None
    if scheme not in BACKENDS:
        raise MomoError("dsn-unsupported", f"{dsn!r}: a run store is one of {list(STORE_BACKENDS)}")
    return scheme


def backend_at(store_dir: Path) -> str:
    """The backend of an existing store directory that has no run record (a restored store)."""
    return "edn" if BACKENDS["edn"].exists(store_dir) else "ladybug"


def pim_handle(
    pim: Any, uri: str, namespace: str | None, cwd: Path, actor: str = ACTOR, *, source: Any = None
) -> Any:
    """A ``pim.Pim`` handle; a store error raised while constructing it is reported like one
    raised by a call."""
    try:
        return PB.store_handle(pim, uri, namespace, cwd=cwd, actor=actor, source=source)
    except pim.PimError as e:
        raise PB.pim_error(e, "open") from None


@contextlib.contextmanager
def open_store(
    pim: Any,
    plan: PlanDir | None,
    store_dir: Path,
    *,
    create: bool = False,
    backend: str | None = None,
    run_dir: Path | None = None,
    cwd: Path | None = None,
) -> Iterator[Any]:
    """A ``pim.Pim`` handle on a run store (no namespace; pass ``namespace`` per call through
    :func:`ns_handle`). Relative ``file:`` DSNs resolve against the plan state base for live runs.
    ``backend`` is the run's (:attr:`Run.backend`); without it a new store uses the default and
    an existing one is recognised by its files. ``run_dir`` lets a refusal name the run."""
    if cwd is None:
        if plan is None:
            raise ValueError("an offline store needs a working directory")
        cwd = plan.state_base
    b = BACKENDS[backend or (DEFAULT_STORE_BACKEND if create else backend_at(store_dir))]
    if create:
        if store_dir.exists():
            raise MomoError("store-exists", f"{store_dir} already exists")
    elif not b.exists(store_dir):
        raise MomoError("store-missing", f"the run store {store_dir} does not exist")
    with b.session(pim, store_dir, create):
        handle = None
        try:
            handle = PB.store_handle(
                pim, b.uri(store_dir), None, cwd=cwd, create=create and b.creates_on_open
            )
            yield handle
        except pim.PimError as e:
            error = (
                PB.pim_error(e, "store") if plan is None else _store_error(pim, plan, store_dir, e, run_dir)
            )
            raise error from None
        finally:
            del handle


def open_run_store(pim: Any, run: Run) -> contextlib.AbstractContextManager:
    """:func:`open_store` on a run's store, on the backend its ``run.json`` records. Refused
    (``pim-capabilities-unsupported``) before the store is opened when the binding does not
    serve run stores on that backend."""
    return open_store(pim, run.plan, run.store_dir, backend=run_backend(pim, run.path), run_dir=run.path)


def ns_handle(pim: Any, store: Any, plan: PlanDir, namespace: str) -> Any:
    return pim_handle(pim, store.store_uri, namespace, plan.state_base, source=store)


def _alias(node: dict, mount: str) -> str | None:
    for label in node.get("labels") or []:
        if label.startswith("pim-alias:"):
            a = label.split(":", 1)[1]
            return a.split("#", 1)[1] if a.startswith(mount + "#") else a
    return None


def ready_nodes(pim: Any, store: Any, plan: PlanDir, namespace: str) -> list[dict]:
    """Issue-app readiness of the plan namespace in the run store, with plan aliases."""
    h = ns_handle(pim, store, plan, namespace)
    try:
        ready = h.builtin("readiness", {})["ready"]
        nodes = {n["id"]: n for n in h.node_list()["nodes"]}
    except pim.PimError as e:
        raise PB.pim_error(e, "readiness") from None
    out = [
        {"alias": _alias(nodes.get(r["id"], {}), PLAN_MOUNT), "kind": r["kind"], "id": r["id"]}
        for r in ready
        if r.get("ready")
    ]
    return sorted(out, key=lambda r: (r["alias"] or "", r["id"]))


def store_identity(pim: Any, store_dir: Path, backend: str | None = None) -> str:
    b = BACKENDS[backend or backend_at(store_dir)]
    with b.session(pim, store_dir, create=False):
        return pim_handle(pim, b.uri(store_dir), None, store_dir.parent).store_identity()["store_id"]


# ------------------------------------------------------------------- inputs


def _guidance_entry(path: Path, rationale: str | None) -> dict:
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise MomoError("guidance-missing", f"guidance file {path} does not exist")
    top = _git(path.parent, "rev-parse", "--show-toplevel")
    revision = _git(path.parent, "log", "-1", "--format=%H", "--", path.name) if top else None
    return {
        "source": str(path),
        "repository": top,
        "revision": revision,
        "sha256": sha256_file(path),
        "rationale": rationale or "selected explicitly when the run was created",
    }


def _tool_versions(pim: Any, caps: dict) -> dict:
    ident = pim.native_identity()
    root = skill_root()
    return {
        "pim": {
            **{
                k: caps[k]
                for k in ("contract", "manifest_sha256", "source_revision", "source_dirty", "pim_version")
            },
            "library_sha256": ident.get("library_sha256"),
            "owner_sha256": (ident.get("owner") or {}).get("sha256"),
        },
        "momotron": {"version": __version__, "source_revision": _git(root, "rev-parse", "HEAD")},
        "python": sys.version.split()[0],
    }


def _files(d: Path) -> dict[str, str]:
    return {
        str(f.relative_to(d)): sha256_file(f)
        for f in sorted(d.rglob("*"))
        if f.is_file() and "__pycache__" not in f.parts
    }


def _pin_processes(
    plan_nodes: list[dict], inputs: Path, cfg, process_dirs: dict | None, bases: dict[str, Path]
) -> dict:
    """Copy and validate every process the plan invokes (``:process`` on a task) into
    ``inputs/processes/<pid>/``; roles and scripts travel with their process directory."""
    out: dict[str, dict] = {}
    for n in plan_nodes:
        pid = (n.get("props") or {}).get("process")
        if not pid or pid in out:
            continue
        if pid == "okf-sync":
            src = GRAPH_DIR / "processes" / pid
            # The CLI resolves the built-in catalog as well as project/user overrides.
            # Permit only the catalog's own entry, and always copy from the skill root.
            entry = cfg.processes.get(pid) if cfg is not None else None
            if pid in (process_dirs or {}) or (
                entry is not None and (getattr(entry, "tier", None) != "builtin" or entry.ref != src)
            ):
                raise MomoError("pim-process-shadow", "okf-sync requires the bundled process")
        else:
            src = PB._process_source(pid, process_dirs, cfg)
        dest = inputs / "processes" / pid
        shutil.copytree(src, dest, ignore=shutil.ignore_patterns(*PIN_IGNORE))
        info = PB.doc("validate", dest / "process.edn")
        if info.get("app") != "process":
            raise MomoError(
                "pim-gap", f"{dest / 'process.edn'}: expected the process app, got {info.get('app')!r}"
            )
        files = _files(dest)
        out[pid] = {
            "dir": f"processes/{pid}",
            "source": paths.record_path(src.resolve(), bases),
            "digest": info["semantic_sha256"],
            "namespace": info.get("namespace"),
            "files": files,
            "roles": {k: v for k, v in files.items() if k.split("/", 1)[0] in ("agents", "roles")},
        }
    return out


def _pin_tools(inputs: Path) -> dict:
    """Copy Momotron's bundled tool registry and scripts into ``inputs/tools/`` with digests."""
    from . import graph_tools  # graph_tools builds on this module

    return graph_tools.pin_tools(inputs)


# ------------------------------------------------------------------- operations


@PB.read_scope()
def start(
    plan: PlanDir,
    pim: Any,
    *,
    cfg=None,
    revision: str | None = None,
    guidance: list[tuple[Path, str | None]] | None = None,
    process_dirs: dict | None = None,
    rerun_of: Run | None = None,
    backend: str | None = None,
) -> dict:
    """Create a run: capability gate, validated revision, one fresh store holding the mounted plan
    (and the processes it invokes), pinned inputs; ``run.json`` last. Nothing remains on failure.
    The store backend is ``backend``, else config ``pim.store``, else the default."""
    cfg = cfg if cfg is not None else cfgmod.resolve(plan.project_root)
    b = BACKENDS[backend or store_backend(cfg.values)]
    caps = require_capabilities(pim, b.name, creating=True)
    if rerun_of is None and plan.latest_run_id() is not None:
        raise MomoError(
            "run-exists",
            f"{plan.name} already has run {plan.latest_run_id()}; `graph resume` reopens it and "
            "`graph rerun` allocates a new run and store",
            run=plan.latest_run_id(),
        )
    if revision in (None, "current"):
        v = plan.validate()
    elif revision == "source":
        if rerun_of is None:
            raise MomoError("usage", "--revision source is only meaningful for `graph rerun`")
        src = rerun_of.inputs_dir / PLAN_FILE
        v = plan.validate(src)
        if v.digest != rerun_of.meta["plan"]["digest"]:
            raise MomoError("revision-mismatch", f"{src} no longer matches its pinned digest")
    else:
        v = plan.revision(revision)
    guidance_entries = [
        _guidance_entry(plan.project_root / Path(path).expanduser(), rationale)
        for path, rationale in (guidance or [])
    ]

    run_dir = plan._allocate_run_dir()
    run_id = run_dir.name
    store_dir = run_dir / STORE_DIRNAME
    bases = plan.run_bases(run_dir)
    try:
        inputs = run_dir / "inputs"
        inputs.mkdir()
        (run_dir / "attempts").mkdir()
        (run_dir / "artifacts").mkdir()
        shutil.copyfile(v.revision, inputs / PLAN_FILE)
        gdir = inputs / "guidance"
        for i, g in enumerate(guidance_entries, 1):
            gdir.mkdir(exist_ok=True)
            name = f"{i:02d}-{Path(g['source']).name}"
            shutil.copyfile(g["source"], gdir / name)
            g["source"] = paths.record_path(g["source"], bases)
            if g["repository"]:
                g["repository"] = paths.record_path(Path(g["repository"]).resolve(), bases)
            g["file"] = f"guidance/{name}"
        rel_plan = plan.reference(inputs / PLAN_FILE)
        with open_store(pim, plan, store_dir, create=True, backend=b.name, run_dir=run_dir) as store:
            mounted = store.graph_mount({"file": rel_plan, "as": PLAN_MOUNT})
            ns = mounted["namespace"]
            h = ns_handle(pim, store, plan, ns)
            plan_nodes = [n for n in h.node_list()["nodes"] if n.get("kind") == "task"]
            processes = _pin_processes(plan_nodes, inputs, cfg, process_dirs, bases)
            clash = sorted(set(processes) & set(BUNDLED_PROCESSES))
            if clash:
                raise MomoError("process-id-reserved", f"process ids {clash} are reserved for planning")
            bundled = [{"props": {"process": pid}} for pid in BUNDLED_PROCESSES]
            processes.update(
                _pin_processes(
                    bundled, inputs, None, {p: GRAPH_DIR / "processes" / p for p in BUNDLED_PROCESSES}, bases
                )
            )
            shutil.copyfile(GRAPH_DIR / PLANNING_FILE, inputs / PLANNING_FILE)
            planning = store.graph_mount(
                {"file": plan.reference(inputs / PLANNING_FILE), "as": PLANNING_MOUNT}
            )
            for pid, entry in processes.items():
                pm = store.graph_mount(
                    {"file": plan.reference(inputs / entry["dir"] / "process.edn"), "as": pid}
                )
                entry.update(mount=pid, mount_sha256=pm["sha256"], namespace=pm["namespace"])
            ready = ready_nodes(pim, store, plan, ns)
            mounts = store.graph_mounts()["mounts"]
            store_uuid = store.store_identity()["store_id"]
        manifest = {
            "schema": INPUTS_SCHEMA,
            "plan": {
                "file": PLAN_FILE,
                "digest": v.digest,
                "source_sha256": v.source_sha256,
                "definition_id": mounted.get("definition_id"),
                "namespace": ns,
                "app": mounted.get("app"),
                "app_hash": mounted.get("app_hash"),
                "mount": PLAN_MOUNT,
                "mount_sha256": mounted["sha256"],
            },
            "processes": processes,
            "planning": {
                "file": PLANNING_FILE,
                "mount": PLANNING_MOUNT,
                "mount_sha256": planning["sha256"],
                "namespace": planning["namespace"],
                "sha256": sha256_file(inputs / PLANNING_FILE),
            },
            "bundled_tools": _pin_tools(inputs),
            "guidance": guidance_entries,
            "policy": {"status": "snapshot-only", "note": "hook resolution is the policy item"},
            "tools": _tool_versions(pim, caps),
            "capabilities": caps,
        }
        _write_json(inputs / "manifest.json", manifest)
        meta = {
            "schema": RUN_SCHEMA,
            "run_id": run_id,
            "plan_name": plan.name,
            "created_at": _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds"),
            "plan": {
                "digest": v.digest,
                "source_sha256": v.source_sha256,
                "revision": plan.reference(v.revision),
                "inputs": rel_plan,
                "namespace": ns,
                "mount": PLAN_MOUNT,
                "mount_sha256": mounted["sha256"],
            },
            "store": {
                "dsn": b.dsn(plan, run_dir),
                "store_uuid": store_uuid,
            },
            "inputs_manifest_sha256": sha256_file(inputs / "manifest.json"),
            "pim": {k: caps[k] for k in ("contract", "manifest_sha256", "source_revision")},
            "rerun_of": None
            if rerun_of is None
            else {
                "run_id": rerun_of.run_id,
                "plan_digest": rerun_of.meta["plan"]["digest"],
                "store_uuid": rerun_of.meta["store"]["store_uuid"],
            },
        }
        meta["control_version"] = 1
        project_stat, run_stat = plan.project_root.stat(), run_dir.stat()
        control = {
            "directory_identity": [
                project_stat.st_dev,
                project_stat.st_ino,
                run_stat.st_dev,
                run_stat.st_ino,
            ],
            "generation": 1,
            "run_path": str(run_dir.resolve()),
            "run_id": run_id,
            "plan_name": plan.name,
            "plan_digest": v.digest,
            "inputs_manifest_sha256": meta["inputs_manifest_sha256"],
            "project": str(plan.project_root),
            "backend": b.name,
            **meta["store"],
        }
        L.atomic_write(
            run_dir / "control.json",
            (json.dumps(control, sort_keys=True) + "\n").encode(),
            durable=True,
        )
        _write_json(run_dir / RUN_FILE, meta)  # last: the run exists only once this is published
    except BaseException:
        b.discard(pim, store_dir)
        shutil.rmtree(run_dir, ignore_errors=True)
        raise
    run = Run(plan, run_id)
    return {
        "action": "rerun" if rerun_of else "start",
        **run.summary(),
        "mounts": mounts,
        "ready": ready,
        "inputs": {
            "manifest": str(inputs / "manifest.json"),
            "processes": sorted(processes),
            "guidance": len(guidance_entries),
        },
        "capabilities": {k: caps[k] for k in ("contract", "manifest_sha256", "source_revision")},
    }


@PB.read_scope()
def resume(plan: PlanDir, pim: Any, run_id: str | None = None, workspace=None) -> dict:
    """Reopen a run's same store (the latest run by default); verify its identity and that the
    pinned plan revision is still mounted; report readiness. Never creates a store."""
    caps = require_capabilities(pim)
    run = plan.run(run_id)
    from . import okf_pins

    okf_pins.verify(run.inputs_dir.parent)
    store_dir = run.store_dir
    with open_run_store(pim, run) as store:
        uuid_now = store.store_identity()["store_id"]
        if uuid_now != run.meta["store"]["store_uuid"]:
            raise MomoError(
                "store-identity-mismatch",
                f"{store_dir} is store {uuid_now}, but run {run.run_id} recorded "
                f"{run.meta['store']['store_uuid']}",
            )
        ns = run.meta["plan"]["namespace"]
        mounts = store.graph_mounts()["mounts"]
        pinned = run.meta["plan"]["mount_sha256"]
        if not any(m["name"] == PLAN_MOUNT and pinned in m.get("digests", []) for m in mounts):
            raise MomoError(
                "plan-mount-missing", f"run {run.run_id}'s store has no mount {PLAN_MOUNT}@{pinned}"
            )
        ready = ready_nodes(pim, store, plan, ns)
    from .worktree import verify

    return {
        **verify(run, workspace),
        "action": "resume",
        **run.summary(),
        "mounts": mounts,
        "ready": ready,
        "capabilities": {k: caps[k] for k in ("contract", "manifest_sha256", "source_revision")},
    }


def rebuild_store(plan: PlanDir, pim: Any, run_id: str | None = None) -> dict:
    """Rebuild a run store's native graph from its journal with the binding's bundled
    ``pim-owner`` (``maintenance --action rebuild``; offline, so no owner may be running). Needed
    when pim's store schema changes: pim does not migrate a store, and refuses it until rebuilt.
    The journal is not modified and pim keeps the previous native files in the store. One-way:
    an older pim cannot read the rebuilt store."""
    require_capabilities(pim)
    run = plan.run(run_id)
    store_dir = run.store_dir
    if run.backend != "ladybug":
        raise MomoError(
            "rebuild-not-applicable",
            f"run {run.run_id} keeps its store in an EDN file ({run.meta['store']['dsn']}), which has no "
            "native graph to rebuild; `graph rebuild` applies to Ladybug run stores only",
            store=str(store_dir),
            backend=run.backend,
        )
    if not store_dir.is_dir():
        raise MomoError("store-missing", f"the run store {store_dir} does not exist")
    if owner_status(pim, store_dir).get("state") == "running":
        raise MomoError(
            "store-owner-running",
            f"an owner is serving {store_dir}; stop the run's controller before rebuilding",
            store=str(store_dir),
        )
    report = _owner(pim, "maintenance", store_dir, "--action", "rebuild", timeout=1800)
    return {
        "action": "rebuild",
        "run_id": run.run_id,
        "store": str(store_dir),
        "rebuild": report,
        "binding_drift": binding_drift(pim, run.path),
    }


def rerun(
    plan: PlanDir,
    pim: Any,
    *,
    cfg=None,
    source_run: str | None = None,
    revision: str | None = None,
    guidance: list[tuple[Path, str | None]] | None = None,
    process_dirs: dict | None = None,
    backend: str | None = None,
) -> dict:
    """An explicit rerun: a fresh run id and store referencing the source run's plan revision.
    ``revision`` is ``source`` (default: the source run's pinned plan), ``current`` or a digest."""
    src = plan.run(source_run)
    return start(
        plan,
        pim,
        cfg=cfg,
        revision=revision or "source",
        guidance=guidance,
        process_dirs=process_dirs,
        rerun_of=src,
        backend=backend,
    )


def show(plan: PlanDir) -> dict:
    """Offline view of a plan directory: revisions and runs (opens no store)."""
    return {
        "plan": plan.name,
        "path": str(plan.path),
        "plan_file": str(plan.plan_file),
        "revisions": plan.revisions(),
        "runs": plan.runs(),
        "latest": plan.latest_run_id(),
    }
