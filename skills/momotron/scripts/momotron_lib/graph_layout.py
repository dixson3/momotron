# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Portable graph-runtime plan directories and runs (momotron-graph-runtime: ``layout``).

An issue-app plan lives in a plan directory under ``<project>/.momotron/plans/<plan>/``::

    plan.edn                      current issue-app definition (editable during planning)
    revisions/<digest>.edn        snapshot of every validated revision (pim semantic sha256)
    runs/<run-id>/
      run.json                    Momotron's run record, written last (a run without it is
                                  incomplete and is never reopened)
      inputs/                     pinned plan.edn, process definitions (roles, scripts), the
                                  guidance snapshot and manifest.json (digests, tool versions)
      store/                      the run's single Ladybug store (``ladybug:runs/<id>/store``),
                                  served by its pim store owner; every namespace of the run
      attempts/  artifacts/       reserved for execution (later items)

Ownership: pim owns the graph. The plan revision is *instantiated* by mounting the pinned
definition into the run store (``Pim.graph_mount``, ADR 0015); process definitions the plan
invokes are mounted next to it. Momotron owns only the directory layout, the pinned inputs and
``run.json``. Every operation that opens or creates a store first checks the published pim
capability manifest (ADR 0020) and refuses, creating nothing, when the contract or a capability
this runtime uses is missing or too old.

Lifecycle: ``start`` creates the first run of a plan (one unique store, created at planning time);
``resume`` reopens a run's same store (the latest run by default); ``rerun`` is the only way to get
another run: a fresh run id and store that records the source run and its plan revision digest.

Relative ``file:`` and ``ladybug:`` DSNs resolve against the plan directory; ``run.json`` records
them relative so the plan directory stays portable.

The pim binding has no owner lifecycle operation, so stopping a store owner this process started
uses the binding's own bundled, verified ``pim-owner`` executable (``native_identity()``).
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import __version__, skill_root
from . import ledger as L
from . import pim_backend as PB
from .errors import MomoError

PLANS_DIR = Path(".momotron") / "plans"
PLAN_FILE = "plan.edn"
RUN_FILE = "run.json"
RUN_SCHEMA = "momotron-graph-run/1"
INPUTS_SCHEMA = "momotron-graph-inputs/1"
ACTOR = "momotron"
PLAN_MOUNT = "plan"

CONTRACT_NAME = "pim-plan-contract"
SUPPORTED_CONTRACT_VERSIONS = (2, 3)
#: Capabilities this runtime uses, with the minimum version (ADR 0020: a capability's version
#: only rises for additive changes, so a higher version still satisfies the requirement).
REQUIRED_CAPABILITIES: dict[str, int] = {
    "graph_mount": 1,
    "invoke": 2,
    "run_outcomes": 1,
    "attempt_identity": 1,
    "guarded_close": 2,
    "repeat_rounds": 1,
    "export_restore": 1,
    "offline_inspection": 1,
}

_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,62}$")  # a pim declaration alias; also a dir name
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
EXAMPLE = skill_root() / "examples" / "graph-plan" / PLAN_FILE
EXAMPLE_ID = "example-graph-plan"
#: Bundled planning definitions pinned and mounted into every run store (planning item).
GRAPH_DIR = skill_root() / "graph"
PLANNING_FILE = "planning.edn"
PLANNING_MOUNT = "planning"
#: Native buffer pool of owners Momotron starts (override: MOMOTRON_PIM_BUFFER_POOL_BYTES).
OWNER_BUFFER_POOL_BYTES = 512 * 1024 * 1024
BUNDLED_PROCESSES = (
    "plan-validation",
    "plan-research",
    "plan-experiment",
    "plan-adr-sync",
    "plan-docs-sync",
    "plan-task",
    "plan-controller",
)


# --------------------------------------------------------------------------- helpers


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_json(path: Path, doc: dict) -> None:
    L.atomic_write(path, (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode())


def _git(cwd: Path, *args: str) -> str | None:
    try:
        p = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout.strip() or None if p.returncode == 0 else None


def resolve_dsn(base: Path, dsn: str) -> Path:
    """The local path of a ``file:`` or ``ladybug:`` DSN (or a bare path); relative paths resolve
    against ``base`` — the plan directory — never the current directory."""
    scheme, sep, rest = dsn.partition(":")
    if sep and scheme in ("file", "ladybug"):
        target = rest
    elif sep and len(scheme) > 1:  # not a Windows drive letter
        raise MomoError("dsn-unsupported", f"{dsn!r}: only local file: and ladybug: DSNs resolve here")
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


def require_capabilities(pim: Any) -> dict:
    """Read the binding's published manifest and refuse (``pim-capabilities-unsupported``) unless
    it serves this runtime's contract and capabilities. Returns the pinned manifest summary."""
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
    problems = check_capabilities(manifest)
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
            f"{p.get('capability') or p.get('contract')} ({p['problem']}: need {p['required']}, "
            f"have {p['observed'] if p['observed'] is not None else 'none'})"
            for p in problems
        )
        raise MomoError(
            "pim-capabilities-unsupported",
            f"the installed pim does not support this runtime: {names}",
            missing=problems,
            required={
                "contract": {CONTRACT_NAME: list(SUPPORTED_CONTRACT_VERSIONS)},
                "capabilities": REQUIRED_CAPABILITIES,
            },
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
    return out


# ------------------------------------------------------------------------ owners


def _owner_exe(pim: Any) -> Path:
    ident = pim.native_identity()
    owner = ident.get("owner") or {}
    if not owner.get("ok") or not owner.get("path"):
        raise MomoError(
            "pim-owner-unavailable", "the binding's bundled pim-owner is not verified", owner=owner
        )
    return Path(owner["path"])


def _owner(pim: Any, action: str, store_dir: Path, *extra: str, timeout: int = 60) -> dict:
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


def binding_drift(pim: Any, store_dir: Path) -> dict | None:
    """The pim build ``run.json`` recorded when the run owning ``store_dir`` was created and the
    build of the binding in use, when they differ (None when they match or neither is known).
    The record is looked up next to the store (``runs/<id>/run.json``, the default layout)."""
    try:
        meta = json.loads((store_dir.parent / RUN_FILE).read_text(encoding="utf-8"))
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


def _store_error(pim: Any, plan: PlanDir, store_dir: Path, e: Exception) -> MomoError:
    """A pim refusal while a run store is open. A store whose native graph the binding cannot
    read (pim ``rebuild_required``, e.g. after a store schema change) becomes
    ``store-rebuild-required`` naming the store and the rebuild command; that and an internal
    error (an older binding on a newer store) carry the recorded and current pim builds."""
    err = PB.pim_error(e, "store")
    code = getattr(e, "code", None)
    if code not in ("rebuild_required", "internal_error"):
        return err
    drift = binding_drift(pim, store_dir)
    if drift:
        err.detail["binding_drift"] = drift
    if code != "rebuild_required":
        return err
    remedy = f"momotron graph rebuild {plan.name} --run {store_dir.parent.name}"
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


def plans_root(project_root: Path) -> Path:
    return Path(project_root) / PLANS_DIR


def discover(project_root: Path) -> list[dict]:
    """Every graph plan under ``<project>/.momotron/plans/*/plan.edn``."""
    root = plans_root(project_root)
    out = []
    if root.is_dir():
        for d in sorted(root.iterdir()):
            if (d / PLAN_FILE).is_file():
                pd = PlanDir(d)
                runs = pd.runs()
                out.append(
                    {
                        "plan": d.name,
                        "path": str(d),
                        "runs": [r["run_id"] for r in runs if r["status"] == "ready"],
                        "latest": pd.latest_run_id(),
                    }
                )
    return out


def locate(project_root: Path, plan: str | os.PathLike) -> PlanDir:
    """A plan by name (``<project>/.momotron/plans/<name>``) or by directory path."""
    s = str(plan)
    if _NAME.match(s):
        p = plans_root(project_root) / s
    else:
        p = Path(s).expanduser()
        p = p if p.is_absolute() else Path.cwd() / p
    if not (p / PLAN_FILE).is_file():
        raise MomoError("plan-not-found", f"no {PLAN_FILE} in {p}", path=str(p))
    return PlanDir(p)


def create_plan(project_root: Path, name: str, template: Path | None = None) -> PlanDir:
    """A new plan directory holding a starting ``plan.edn`` (the bundled example by default)."""
    if not _NAME.match(name):
        raise MomoError("usage", f"plan name {name!r} must match {_NAME.pattern}")
    d = plans_root(project_root) / name
    if d.exists():
        raise MomoError("plan-exists", f"{d} already exists", path=str(d))
    src = Path(template) if template else EXAMPLE
    text = src.read_text(encoding="utf-8")
    if template is None:
        text = text.replace(f':id "{EXAMPLE_ID}"', f':id "{name}"', 1)
    d.mkdir(parents=True)
    L.atomic_write(d / PLAN_FILE, text.encode())
    return PlanDir(d)


@dataclass
class Validated:
    revision: Path  # revisions/<digest>.edn
    digest: str  # pim semantic sha256 of the definition
    source_sha256: str
    info: dict  # doc validate's reply


class PlanDir:
    """One plan directory (see the module docstring for the layout)."""

    def __init__(self, path: Path):
        self.path = Path(path).resolve()
        self.name = self.path.name

    @property
    def plan_file(self) -> Path:
        return self.path / PLAN_FILE

    @property
    def runs_dir(self) -> Path:
        return self.path / "runs"

    @property
    def revisions_dir(self) -> Path:
        return self.path / "revisions"

    def resolve(self, dsn: str) -> Path:
        return resolve_dsn(self.path, dsn)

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
        rev = self.revisions_dir / f"{digest}.edn"
        if not rev.is_file():  # first validated bytes of a revision win; same semantics either way
            L.atomic_write(rev, src.read_bytes())
        return Validated(rev, digest, sha256_file(rev), info)

    def revision(self, digest: str) -> Validated:
        if not _DIGEST.match(digest or ""):
            raise MomoError("usage", f"--revision expects a plan digest (64 hex), got {digest!r}")
        rev = self.revisions_dir / f"{digest}.edn"
        if not rev.is_file():
            raise MomoError("revision-not-found", f"no validated revision {digest} in {self.revisions_dir}")
        v = self.validate(rev)
        if v.digest != digest:
            raise MomoError("revision-mismatch", f"{rev} now has digest {v.digest}, not {digest}")
        return v

    def revisions(self) -> list[str]:
        return sorted(p.stem for p in self.revisions_dir.glob("*.edn")) if self.revisions_dir.is_dir() else []

    # -- runs ---------------------------------------------------------------------------

    def runs(self) -> list[dict]:
        out = []
        if self.runs_dir.is_dir():
            for d in sorted(self.runs_dir.iterdir()):
                if not d.is_dir() or d.name.startswith("."):
                    continue
                f = d / RUN_FILE
                meta = None
                if f.is_file():
                    with contextlib.suppress(ValueError, OSError):
                        meta = json.loads(f.read_text(encoding="utf-8"))
                if meta and meta.get("schema") == RUN_SCHEMA:
                    out.append({"run_id": d.name, "status": "ready", **_run_summary(meta)})
                else:  # interrupted start, or a directory that is not a graph run
                    out.append({"run_id": d.name, "status": "unrecognized"})
        return out

    def latest_run_id(self) -> str | None:
        ready = [r["run_id"] for r in self.runs() if r["status"] == "ready"]
        return ready[-1] if ready else None

    def run(self, run_id: str | None = None) -> Run:
        rid = run_id or self.latest_run_id()
        if rid is None:
            raise MomoError("no-run", f"{self.name} has no run yet; start one with `momotron graph start`")
        return Run(self, rid)

    def _allocate_run_dir(self) -> Path:
        """A fresh ``runs/<UTC date>-<NN>`` directory, claimed with an exclusive mkdir."""
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        day = _dt.datetime.now(_dt.UTC).strftime("%Y%m%d")
        for n in range(1, 1000):
            d = self.runs_dir / f"{day}-{n:02d}"
            try:
                d.mkdir()
            except FileExistsError:
                continue
            return d
        raise MomoError("run-id-exhausted", f"no free run id for {day} in {self.runs_dir}")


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
        self.path = plan.runs_dir / run_id
        f = self.path / RUN_FILE
        if not f.is_file():
            raise MomoError("run-not-found", f"no {RUN_FILE} in {self.path}", run=run_id)
        self.meta = json.loads(f.read_text(encoding="utf-8"))
        if self.meta.get("schema") != RUN_SCHEMA:
            raise MomoError("run-not-found", f"{f}: unknown schema {self.meta.get('schema')!r}")

    @property
    def store_dir(self) -> Path:
        return self.plan.resolve(self.meta["store"]["dsn"])

    @property
    def inputs_dir(self) -> Path:
        return self.path / "inputs"

    def summary(self) -> dict:
        return {
            "run_id": self.run_id,
            "run_dir": str(self.path),
            "store": {**self.meta["store"], "path": str(self.store_dir)},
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
    exe = _owner_exe(pim)
    proc = subprocess.Popen(
        [str(exe), "serve", "--store-dir", str(store_dir), "--buffer-pool-bytes", str(_buffer_pool_bytes())],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    for _ in range(200):
        if owner_status(pim, store_dir).get("state") == "running":
            return proc
        if proc.poll() is not None:  # lost a race to another owner: use that one
            return None
        time.sleep(0.05)
    proc.kill()
    proc.wait()
    raise MomoError("pim-owner-failed", f"the owner of {store_dir} did not start")


@contextlib.contextmanager
def open_store(pim: Any, plan: PlanDir, store_dir: Path, *, create: bool = False) -> Iterator[Any]:
    """A ``pim.Pim`` handle on a run store (no namespace; pass ``namespace`` per call through
    :func:`ns_handle`). ``cwd`` is the plan directory, so relative ``file:`` DSNs resolve there.
    The owner is started by Momotron (``serve_owner``) when none is running, and an owner that
    was not running before is stopped again on exit, leaving no process behind."""
    if create:
        if store_dir.exists():
            raise MomoError("store-exists", f"{store_dir} already exists")
        _owner(pim, "init", store_dir)
        was_running = False
    else:
        if not store_dir.is_dir():
            raise MomoError("store-missing", f"the run store {store_dir} does not exist")
        was_running = owner_status(pim, store_dir).get("state") == "running"
    proc = None if was_running else serve_owner(pim, store_dir)
    handle = None
    try:
        handle = pim.Pim(f"ladybug:{store_dir}", None, actor=ACTOR, cwd=str(plan.path))
        yield handle
    except pim.PimError as e:
        raise _store_error(pim, plan, store_dir, e) from None
    finally:
        del handle
        if not was_running and store_dir.is_dir():
            with contextlib.suppress(MomoError):
                owner_stop(pim, store_dir)
        if proc is not None:
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def ns_handle(pim: Any, store: Any, plan: PlanDir, namespace: str) -> Any:
    return pim.Pim(store.store_uri, namespace, actor=ACTOR, cwd=str(plan.path))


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


def store_identity(pim: Any, store_dir: Path) -> str:
    return owner_status(pim, store_dir)["store_uuid"]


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
            "binding_file": getattr(pim, "__file__", None),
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


def _pin_processes(plan_nodes: list[dict], inputs: Path, cfg, process_dirs: dict | None) -> dict:
    """Copy and validate every process the plan invokes (``:process`` on a task) into
    ``inputs/processes/<pid>/``; roles and scripts travel with their process directory."""
    out: dict[str, dict] = {}
    for n in plan_nodes:
        pid = (n.get("props") or {}).get("process")
        if not pid or pid in out:
            continue
        src = PB._process_source(pid, process_dirs, cfg)
        dest = inputs / "processes" / pid
        shutil.copytree(src, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        info = PB.doc("validate", dest / "process.edn")
        if info.get("app") != "process":
            raise MomoError(
                "pim-gap", f"{dest / 'process.edn'}: expected the process app, got {info.get('app')!r}"
            )
        files = _files(dest)
        out[pid] = {
            "dir": f"processes/{pid}",
            "source": str(src),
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


def start(
    plan: PlanDir,
    pim: Any,
    *,
    cfg=None,
    revision: str | None = None,
    guidance: list[tuple[Path, str | None]] | None = None,
    process_dirs: dict | None = None,
    rerun_of: Run | None = None,
) -> dict:
    """Create a run: capability gate, validated revision, one fresh store holding the mounted plan
    (and the processes it invokes), pinned inputs; ``run.json`` last. Nothing remains on failure."""
    caps = require_capabilities(pim)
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
    guidance_entries = [_guidance_entry(p, r) for p, r in (guidance or [])]

    run_dir = plan._allocate_run_dir()
    run_id = run_dir.name
    store_dir = run_dir / "store"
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
            g["file"] = f"guidance/{name}"
        rel_plan = f"file:runs/{run_id}/inputs/{PLAN_FILE}"
        with open_store(pim, plan, store_dir, create=True) as store:
            mounted = store.graph_mount({"file": rel_plan, "as": PLAN_MOUNT})
            ns = mounted["namespace"]
            h = ns_handle(pim, store, plan, ns)
            plan_nodes = [n for n in h.node_list()["nodes"] if n.get("kind") == "task"]
            processes = _pin_processes(plan_nodes, inputs, cfg, process_dirs)
            clash = sorted(set(processes) & set(BUNDLED_PROCESSES))
            if clash:
                raise MomoError("process-id-reserved", f"process ids {clash} are reserved for planning")
            bundled = [{"props": {"process": pid}} for pid in BUNDLED_PROCESSES]
            processes.update(
                _pin_processes(
                    bundled, inputs, None, {p: GRAPH_DIR / "processes" / p for p in BUNDLED_PROCESSES}
                )
            )
            shutil.copyfile(GRAPH_DIR / PLANNING_FILE, inputs / PLANNING_FILE)
            planning = store.graph_mount(
                {"file": f"file:runs/{run_id}/inputs/{PLANNING_FILE}", "as": PLANNING_MOUNT}
            )
            for pid, entry in processes.items():
                pm = store.graph_mount(
                    {"file": f"file:runs/{run_id}/inputs/{entry['dir']}/process.edn", "as": pid}
                )
                entry.update(mount=pid, mount_sha256=pm["sha256"], namespace=pm["namespace"])
            ready = ready_nodes(pim, store, plan, ns)
            mounts = store.graph_mounts()["mounts"]
            store_uuid = store_identity(pim, store_dir)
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
                "revision": f"file:revisions/{v.digest}.edn",
                "inputs": f"file:runs/{run_id}/inputs/{PLAN_FILE}",
                "namespace": ns,
                "mount": PLAN_MOUNT,
                "mount_sha256": mounted["sha256"],
            },
            "store": {"dsn": f"ladybug:runs/{run_id}/store", "store_uuid": store_uuid},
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
        _write_json(run_dir / RUN_FILE, meta)  # last: the run exists only once this is published
    except BaseException:
        if store_dir.is_dir():
            with contextlib.suppress(MomoError):
                owner_stop(pim, store_dir)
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


def resume(plan: PlanDir, pim: Any, run_id: str | None = None) -> dict:
    """Reopen a run's same store (the latest run by default); verify its identity and that the
    pinned plan revision is still mounted; report readiness. Never creates a store."""
    caps = require_capabilities(pim)
    run = plan.run(run_id)
    store_dir = run.store_dir
    with open_store(pim, plan, store_dir) as store:
        uuid_now = store_identity(pim, store_dir)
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
    return {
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
        "binding_drift": binding_drift(pim, store_dir),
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
