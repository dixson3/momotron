"""Optional PIM backend: PIM EDN plans and processes executed by Momotron (edn-native-pim P7).

Ownership split
---------------
* **PIM owns semantics and state**: plan validation and instantiation, issue-app dependency
  readiness, process activation and gateway routing, run / occurrence / attempt identity, the
  rework budget for process tasks, and every durable record. Momotron reaches it only through
  the native Python binding's document or namespace API, never through the low-level
  ``Store`` facade (#47) and never through a subprocess.
* **Momotron is the executor**: it builds packets, hands work to a worker (the current session,
  a test worker or a script executor), runs acceptance checks with ``pim_worker``,
  binds process parameters (``schema.check_params``, ``{param:…}``), and reports the outcome back through PIM
  (``run-complete`` / ``run-fail`` for process work; ``set`` / ``close`` for plan tasks).

Coordination between workers
----------------------------
* A claimed (``in_progress``) plan step belongs to its PIM ``assignee``. Only that worker starts
  its process run, works its occurrences, finishes its decisions or submits its results; every
  other worker sees ``in-progress``.
* Every plan write (claim, ``set``, ``close``) and every ``run-start`` carries
  ``expected_frontier`` from a read taken before the props it depends on, so a write based on a
  stale read fails with ``conflict`` and is re-evaluated instead of overwriting.
* A plan-task claim and its attempt record are separate frontier-checked writes. In version 1 a
  process step records its run in ``:invocation`` under a frontier check. A worker losing that
  race keeps the recorded run and lists its own in ``:abandoned_runs``. Version 2 uses one
  native EDN store, with the mounted task as owner of an atomic PIM invocation. A workspace
  lock covers native head comparison, writes and the claimant recheck before invocation.

There is no second implementation of readiness, activation or routing here. The only state this
module writes outside PIM is the static workspace layout (``pim-workspace.json``) and
execution artifacts (packets, result files, check output).

The workspace CLI is optional and the PIM binding is imported lazily.
"""

from __future__ import annotations

import contextlib
import fcntl
import getpass
import importlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import uuid
import weakref
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from . import ledger as L
from . import pim_worker as R
from . import skill_root
from .edn import edn
from .errors import MomoError
from .schema import check_params

PACKET_SCHEMA = "momotron-pim-packet/1"
WORKSPACE_SCHEMA = "momotron-pim-workspace/1"
SHARED_WORKSPACE_SCHEMA = "momotron-pim-workspace/2"
SHARED_STORE = "workspace.edn"
SHARED_LOCK = ".momotron-workspace.lock"
INVOCATION_HOOK = "process"
WS_FILE = "pim-workspace.json"
CLAIMANT_FILE = ".momotron-claimant"  # per-workspace CLI session claimant (gitignored)
ACTOR = "momotron"
MAX_RACE = 8
MAX_STEPS = 500
SUPPORTED_ADAPTERS = (None, "current")  # the PIM backend hands agent work to the session/worker

_binding: Any = None


def _now_ms() -> int:
    import time

    return int(time.time() * 1000)


def default_claimant() -> str:
    """A claimant unique to this worker: ``<user>@<host>:<pid>:<random6>``. Each ``Workspace``
    draws its own, so two workers never share an identity unless one is passed explicitly."""
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - no login name in some sandboxes
        user = "user"
    return f"{user}@{socket.gethostname().split('.')[0]}:{os.getpid()}:{secrets.token_hex(3)}"


# ------------------------------------------------------------------- the binding


def default_checkout() -> Path | None:
    """The PIM checkout named by ``MOMOTRON_PIM_CHECKOUT``, if any."""
    p = os.environ.get("MOMOTRON_PIM_CHECKOUT")
    return Path(p).expanduser().resolve() if p else None


def _explicit_site(cfg_values: dict | None) -> Path | None:
    env = os.environ.get("MOMOTRON_PIM_SITE")
    if env:
        return Path(env).expanduser().resolve()
    pcfg = (cfg_values or {}).get("pim") or {}
    return Path(pcfg["site"]).expanduser().resolve() if pcfg.get("site") else None


def binding_site(checkout: Path | None = None, cfg_values: dict | None = None) -> Path | None:
    """Directory holding an unpacked ``pim`` wheel, in order: ``MOMOTRON_PIM_SITE``; config
    ``pim.site``; ``<checkout>/target/pim-py/site`` (where PIM's ``build_native.py`` unpacks it)
    for ``checkout`` / ``MOMOTRON_PIM_CHECKOUT`` / config ``pim.checkout``."""
    explicit = _explicit_site(cfg_values)
    if explicit:
        return explicit
    pcfg = (cfg_values or {}).get("pim") or {}
    checkout = checkout or default_checkout()
    if checkout is None and pcfg.get("checkout"):
        checkout = Path(pcfg["checkout"]).expanduser().resolve()
    if checkout is None:
        return None
    # A relocated build directory is not guessed here: point MOMOTRON_PIM_SITE at it instead.
    return checkout / "target" / "pim-py" / "site"


def build_binding(checkout: Path) -> Path:
    """Build PIM's Python binding from a local checkout (``uv run …/build_native.py``) and return
    the site directory. Nothing is published or installed into an environment."""
    script = checkout / "crates" / "pim-py" / "scripts" / "build_native.py"
    if not script.is_file():
        raise MomoError("pim-unavailable", f"{checkout} is not a PIM checkout (no {script})")
    p = subprocess.run(
        ["uv", "run", "--quiet", str(script), "--release"],
        cwd=checkout,
        capture_output=True,
        text=True,
        timeout=1800,
    )
    if p.returncode != 0:
        raise MomoError(
            "pim-unavailable", "building the pim binding failed", log=(p.stdout + p.stderr)[-4000:]
        )
    lines = p.stdout.strip().splitlines()
    site = Path(lines[-1]) if lines else None
    if site is None or not (site / "pim").is_dir():
        raise MomoError(
            "pim-unavailable", f"the build reported no pim package at {site}", log=p.stdout[-2000:]
        )
    return site


def _load_from_site(site: Path) -> Any:
    """Import ``pim`` from ``site`` explicitly, without prepending ``site`` to ``sys.path``."""
    init = site / "pim" / "__init__.py"
    if not init.is_file():
        raise MomoError("pim-unavailable", f"no pim package at {site}", site=str(site))
    spec = importlib.util.spec_from_file_location("pim", init, submodule_search_locations=[str(site / "pim")])
    if spec is None or spec.loader is None:  # pragma: no cover - a file location always has a loader
        raise MomoError("pim-unavailable", f"cannot load {init}")
    mod = importlib.util.module_from_spec(spec)
    saved = {k: sys.modules.pop(k) for k in list(sys.modules) if k == "pim" or k.startswith("pim.")}
    sys.modules["pim"] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception as e:  # noqa: BLE001 - any import failure means "unavailable"
        for k in [k for k in sys.modules if k == "pim" or k.startswith("pim.")]:
            del sys.modules[k]
        sys.modules.update(saved)
        raise MomoError("pim-unavailable", f"cannot import pim from {site}: {e}") from None
    return mod


def _has_api(mod: Any) -> bool:
    return mod is not None and hasattr(mod, "doc_run_start") and hasattr(mod, "PimError")


def binding(site: Path | None = None, cfg_values: dict | None = None) -> Any:
    """Load the ``pim`` binding (lazily, once). An explicit site (argument, ``MOMOTRON_PIM_SITE``,
    config ``pim.site``) is loaded from that path first. Otherwise an importable ``pim`` is used
    when it has the document API, falling back to the checkout's site. Raises ``pim-unavailable``."""
    global _binding
    if _binding is not None:
        return _binding
    explicit = Path(site) if site else _explicit_site(cfg_values)
    if explicit is not None:
        mod = _load_from_site(explicit)
    else:
        mod, why = None, "no importable pim"
        try:
            cand = importlib.import_module("pim")
            if _has_api(cand):
                mod = cand
            else:
                why = f"{getattr(cand, '__file__', 'pim')} has no document/process API"
        except ImportError:
            pass
        if mod is None:
            fallback = binding_site(cfg_values=cfg_values)
            if fallback is None or not (fallback / "pim").is_dir():
                raise MomoError(
                    "pim-unavailable",
                    f"the PIM backend needs the `pim` Python binding ({why}); build it from a PIM "
                    "checkout (see docs/pim-backend.md) and set MOMOTRON_PIM_SITE or MOMOTRON_PIM_CHECKOUT",
                    site=str(fallback) if fallback else None,
                )
            mod = _load_from_site(fallback)
    if not _has_api(mod):
        raise MomoError("pim-unavailable", f"{getattr(mod, '__file__', 'pim')} has no document/process API")
    _binding = mod
    return mod


def binding_info() -> dict:
    """The loaded binding's file and, when it publishes a capability manifest (ADR 0020), the
    contract it serves, the manifest's sha256 and the pim source revision it was built from."""
    mod = binding()
    out: dict[str, Any] = {"file": getattr(mod, "__file__", None)}
    caps = getattr(mod, "capabilities", None)
    if callable(caps):
        try:
            m = caps()
        except Exception as e:  # noqa: BLE001 - report, do not fail, a binding without a manifest
            out["manifest_error"] = str(e)
        else:
            build = m.get("build") if isinstance(m, dict) else None
            if not isinstance(m, dict):
                out["manifest_error"] = f"capabilities() returned {type(m).__name__}, not a manifest object"
                return out
            if build is not None and not isinstance(build, dict):
                out["manifest_error"] = f"manifest build is {type(build).__name__}, not an object"
                build = None
            build = build or {}
            out.update(
                contract=m.get("contract"),
                manifest_sha256=m.get("sha256"),
                source_revision=build.get("source_revision"),
                source_dirty=build.get("source_dirty"),
                pim_version=build.get("pim_version"),
            )
    return out


def available() -> bool:
    try:
        binding()
        return True
    except MomoError:
        return False


# ---------------------------------------------------------------- error envelope


def _diag_line(d: dict) -> str:
    span = d.get("span") or {}
    where = d.get("file") or "?"
    if span.get("line"):
        where += f":{span['line']}:{span.get('column', 0)}"
    rule = f"[{d['rule']}]" if d.get("rule") else ""
    return f"{where}: {d.get('code')}{rule}: {d.get('message')}"


def pim_error(e: Exception, op: str) -> MomoError:
    """Translate ``pim.PimError`` into a Momotron error keeping every envelope field."""
    code = getattr(e, "code", None) or "internal_error"
    details = getattr(e, "details", None) or {}
    diags = details.get("diagnostics") or []
    message = getattr(e, "message", None) or str(e)
    info = {
        "op": op,
        "code": code,
        "message": message,
        "document_code": details.get("document_code"),
        "rule": details.get("rule"),
        "diagnostics": diags,
        "exit_code": getattr(e, "exit_code", None),
    }
    info.update({k: details[k] for k in ("contract_code", "waited_ms", "lock_timeout_ms") if k in details})
    if diags:
        info["summary"] = [_diag_line(d) for d in diags]
    first = message.splitlines()[0] if message else code
    return MomoError("pim-" + code.replace("_", "-"), f"pim doc {op}: {first}", pim=info)


# ------------------------------------------------------------ EDN run store errors
#
# A pim EDN file store (pim ADR 0021) is opened per call under an advisory file lock. Three pim
# error codes then describe the store rather than the request, and Momotron reports them under
# its own codes, for EDN run stores only.

#: Elapsed time one call may wait for the store lock, pim's own wait included, before
#: ``store-busy`` (override: MOMOTRON_STORE_BUSY_BUDGET_MS). Below the controller lease (60 s).
STORE_BUSY_BUDGET_MS = 30_000
#: PIM's default wait for the lock of an EDN store.
PIM_LOCK_WAIT_MS = 10_000
EDN_STORE_ERRORS = {
    "db_busy": "store-busy",
    "wal_error": "store-defective",
    "io_error": "store-write-unknown",
}
#: Handle methods that only read; anything else may write, so its ``io_error`` leaves the
#: outcome unknown. ``run`` and ``builtin`` are classified by their arguments.
_SESSION_METHODS = frozenset(
    {"node_list", "node_show", "ref_list", "ref_show", "graph_mounts", "guard_show", "rounds", "invocations"}
)
_READ_METHODS = _SESSION_METHODS | {"invocation_caller", "read_session", "run_outcome", "store_identity"}
_READ_RUN_OPS = frozenset({"show", "ready", "invocations", "caller", "rounds"})


class _StoreRevision:
    """An in-process invalidation counter shared by handles for the same EDN file."""

    generation = 0


_REVISIONS: weakref.WeakValueDictionary[Path, _StoreRevision] = weakref.WeakValueDictionary()
_REVISIONS_LOCK = threading.Lock()


class _ReadView:
    key: tuple[_StoreRevision, int] | None = None
    session: Any = None


_READ_VIEW: ContextVar[_ReadView | None] = ContextVar("graph_read_view", default=None)


@contextlib.contextmanager
def read_scope() -> Iterator[None]:
    """Keep at most one current EDN read session for a verb, including its nested calls."""
    if _READ_VIEW.get() is not None:
        yield
        return
    token = _READ_VIEW.set(_ReadView())
    try:
        yield
    finally:
        discard_read_view()
        _READ_VIEW.reset(token)


def discard_read_view() -> None:
    """Discard the current view before handing work or time to another process."""
    view = _READ_VIEW.get()
    if view is not None:
        view.key = view.session = None


def _session_query(name: str, args: tuple, kwargs: dict) -> tuple[str, tuple, dict] | None:
    if name in _SESSION_METHODS:
        return name, args, kwargs
    if name == "run_outcome":
        return "run_show", args, kwargs
    if name == "builtin" and args and args[0] == "readiness" and not kwargs:
        return "readiness", args[1:], {}
    if name == "run" and len(args) == 2 and args[0] == "run" and not kwargs:
        opts = args[1]
        if isinstance(opts, dict) and opts.keys() == {"op", "target"} and opts["op"] in {"show", "ready"}:
            return f"run_{opts['op']}", (opts["target"],), {}
    return None


def store_busy_budget_ms() -> int:
    v = os.environ.get("MOMOTRON_STORE_BUSY_BUDGET_MS")
    if not v:
        return STORE_BUSY_BUDGET_MS
    if not v.isdigit():
        raise MomoError("usage", f"MOMOTRON_STORE_BUSY_BUDGET_MS must be milliseconds, got {v!r}")
    return int(v)


def _writes(method: str, args: tuple) -> bool:
    if method in _READ_METHODS:
        return False
    if method == "run":
        op = args[1].get("op") if len(args) > 1 and isinstance(args[1], dict) else None
        return op not in _READ_RUN_OPS
    if method == "builtin":
        return not (args and args[0] == "readiness")
    return True


def edn_store_error(
    code: str | None,
    message: str,
    store_file: Path | str,
    op: str,
    *,
    plan: str | None = None,
    writes: bool = True,
    waited_ms: int | None = None,
    pim_details: dict | None = None,
) -> MomoError | None:
    """The Momotron error for a pim error code that describes an EDN run store (None for any
    other code, and for an ``io_error`` of a call that only reads)."""
    first = message.splitlines()[0] if message else str(code)
    detail: dict[str, Any] = {"store": str(store_file), "pim": {"op": op, "code": code, "message": message}}
    if code == "db_busy":
        if waited_ms is not None:
            detail["waited_ms"] = waited_ms
        for key in ("waited_ms", "lock_timeout_ms"):
            if pim_details is not None and key in pim_details:
                detail["pim"][key] = pim_details[key]
        return MomoError(
            "store-busy",
            f"the run store {store_file} stayed locked by another process ({op}); nothing was "
            "written. Run the verb again.",
            **detail,
        )
    if code == "wal_error":
        remedy = f"momotron graph rerun {plan}" if plan else "momotron graph rerun <plan>"
        return MomoError(
            "store-defective",
            f"the run store file {store_file} is defective and pim will not read it ({op}): {first}. "
            f"Momotron does not repair a store; `{remedy}` creates a new run.",
            remedy=remedy,
            **detail,
        )
    if code == "io_error" and writes:
        return MomoError(
            "store-write-unknown",
            f"pim reported an I/O error during {op} on {store_file}: {first}. Whether the command was "
            "written is unknown. Run the verb again: it reads the store before it repeats anything.",
            **detail,
        )
    return None


def edn_call(
    pim: Any,
    store_file: Path | str,
    op: str,
    fn: Callable[[int], Any],
    *,
    writes: bool = True,
    plan: str | None = None,
) -> Any:
    """Retry EDN lock contention while a full PIM wait fits inside the call budget."""
    budget = store_busy_budget_ms()
    wait = min(budget, PIM_LOCK_WAIT_MS)
    began = time.monotonic()
    while True:
        try:
            return fn(wait)
        except pim.PimError as e:
            elapsed = (time.monotonic() - began) * 1000
            if e.code == "db_busy" and elapsed + wait + 20 <= budget:
                discard_read_view()
                time.sleep(0.02)
                if (time.monotonic() - began) * 1000 + wait <= budget:
                    continue
            err = edn_store_error(
                e.code,
                e.message,
                store_file,
                op,
                plan=plan,
                writes=writes,
                waited_ms=int((time.monotonic() - began) * 1000),
                pim_details=e.details,
            )
            if err is None:
                raise
            raise err from None


class EdnHandle:
    """A PIM handle on an EDN run store with a lock wait set by Momotron's budget."""

    def __init__(
        self,
        pim: Any,
        uri: str,
        namespace: str | None,
        cwd: Path | str,
        actor: str,
        create: bool,
        source: EdnHandle | None = None,
    ):
        self._pim = pim
        self.store_uri, self.namespace = uri, namespace
        self._file, self._plan = Path(uri[len("edn:") :]).resolve(), Path(cwd).name
        self._cwd, self._actor = str(cwd), actor
        self._inner, self._wait = None, None
        self._source = source
        with _REVISIONS_LOCK:
            revision = _REVISIONS.get(self._file)
            if revision is None:
                revision = _REVISIONS[self._file] = _StoreRevision()
            self._revision = revision
        # Within a verb, a namespace can read from the store's existing handle before it opens its own.
        if source is None or _READ_VIEW.get() is None:
            edn_call(
                pim,
                self._file,
                "open",
                lambda wait: self._open(wait, create=create),
                writes=create,
                plan=self._plan,
            )

    def _open(self, wait: int, *, create: bool = False) -> Any:
        if self._inner is None or wait != self._wait:
            self._inner = self._pim.Pim(
                self.store_uri,
                self.namespace,
                actor=self._actor,
                cwd=self._cwd,
                create=create,
                lock_timeout_ms=wait,
            )
            self._wait = wait
        return self._inner

    def _session(self, view: _ReadView) -> Any:
        key = self._revision, self._revision.generation
        if key != view.key:
            discard_read_view()
            source = self._source or self
            view.session = edn_call(
                self._pim,
                self._file,
                "read-session",
                lambda wait: source._open(wait).read_session(lock_timeout_ms=wait),
                writes=False,
                plan=self._plan,
            )
            view.key = key
        return view.session

    def _invalidate(self) -> None:
        discard_read_view()
        with _REVISIONS_LOCK:
            self._revision.generation += 1

    def __getattr__(self, name: str) -> Any:
        if not callable(getattr(self._pim.Pim, name)):
            return getattr(self._inner, name)

        def call(*args: Any, **kwargs: Any) -> Any:
            view = _READ_VIEW.get()
            if view is not None and (query := _session_query(name, args, kwargs)) is not None:
                method, qargs, qkw = query
                options = {"namespace": self.namespace, **qkw} if self.namespace is not None else qkw
                result = getattr(self._session(view), method)(*qargs, **options)
                return result["outcome"] if name == "run_outcome" else result
            writes = _writes(name, args)
            if writes:
                self._invalidate()
            try:
                return edn_call(
                    self._pim,
                    self._file,
                    name.replace("_", "-"),
                    lambda wait: getattr(self._open(wait), name)(*args, **kwargs),
                    writes=writes,
                    plan=self._plan,
                )
            finally:
                if writes:
                    self._invalidate()

        return call


def store_handle(
    pim: Any,
    uri: str,
    namespace: str | None,
    *,
    cwd: Path | str,
    actor: str = ACTOR,
    create: bool = False,
    source: Any = None,
) -> Any:
    """A ``pim.Pim`` handle on a run store. On an ``edn:`` store it is an :class:`EdnHandle`,
    so lock contention and store defects are reported the same way from every caller. A
    namespace handle can use its store's existing handle to open a read session."""
    if uri.startswith("edn:"):
        if create:
            discard_read_view()
        return EdnHandle(pim, uri, namespace, cwd, actor, create, source)
    opts = {"create": True} if create else {}
    return pim.Pim(uri, namespace, actor=actor, cwd=str(cwd), **opts)


def doc(op: str, *args: Any, **kwargs: Any) -> dict:
    """Call ``pim.doc_<op>`` with Momotron's actor; PimError becomes a ``pim-*`` MomoError."""
    p = binding()
    fn = getattr(p, "doc_" + op.replace("-", "_"))
    kwargs.setdefault("actor", ACTOR)
    if not kwargs.get("frozen"):
        kwargs.pop("frozen", None)
    try:
        return fn(*[str(a) if isinstance(a, Path) else a for a in args], **kwargs)
    except p.PimError as e:
        raise pim_error(e, op) from None


def validate(path: Path) -> dict:
    return doc("validate", Path(path).resolve())


def _conflict(e: MomoError) -> bool:
    return e.code == "pim-conflict"


# ------------------------------------------------------------------ the workspace


class _BundleShim:
    """What ``runner.expand_argv`` / ``working_dir`` read from a bundle."""

    def __init__(self, ws: Workspace):
        self.path = ws.path
        self._ws = ws

    def process_dir(self, pid: str, root: str = "processes") -> Path:
        return self._ws.process_dir(pid)


class _CtxShim:
    def __init__(self, ws: Workspace):
        self.bundle = _BundleShim(ws)
        self.state = {"bindings": dict(ws.meta.get("bindings") or {})}


def _process_source(pid: str, process_dirs: dict | None, cfg) -> Path:
    if process_dirs and pid in process_dirs:
        d = Path(process_dirs[pid])
    elif cfg is not None and pid in cfg.processes:
        d = cfg.processes[pid].ref
        d = d.parent if d.is_file() else d
    else:
        raise MomoError("pim-process-missing", f"no process {pid!r} in config or --process-dir")
    if not (d / "process.edn").is_file():
        raise MomoError(
            "pim-process-missing",
            f"process {pid!r} at {d} has no process.edn",
        )
    return d


def _executor_gaps(where: str, ex: dict | None) -> list[dict]:
    ex = ex or {}
    gaps = []
    if ex.get("adapter") not in SUPPORTED_ADAPTERS:
        gaps.append(
            {
                "path": f"{where}.executor.adapter",
                "field": "adapter",
                "reason": f"adapter {ex['adapter']!r} is unsupported in EDN workspaces, which hand agent "
                "work to the current session or a supplied worker",
            }
        )
    if ex.get("kind") == "builtin":
        gaps.append(
            {
                "path": f"{where}.executor",
                "field": "executor",
                "reason": "builtin executor ops are planning-only",
            }
        )
    return gaps


class Workspace:
    """A PIM-backed plan workspace: copied definitions, PIM instances and attempt artifacts.

    Layout::

        pim-workspace.json        static layout (mode switches to "frozen" once, at freeze)
        plan.edn, plan.inst.edn   plan definition and its PIM instance (plan.db when frozen)
        plan-assets/              copied when present beside the plan definition
        processes/<pid>/          copied process directory (process.edn, roles, scripts)
        processes/<pid>.inst.edn  one PIM process instance per process id; every run lives here
        attempts/<step>[/<element>]#<n>/  packet.json, result.json, artifacts/

    Version 2 replaces the separate instances with ``workspace.edn`` and records
    each definition mount, namespace and local alias map in the manifest.
    """

    def __init__(self, path: Path):
        self.path = Path(path).resolve()
        f = self.path / WS_FILE
        if not f.is_file():
            raise MomoError("not-a-pim-workspace", f"no {WS_FILE} in {self.path}")
        try:
            self.meta = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise MomoError("not-a-pim-workspace", f"cannot read {f}: {exc}") from None
        if not isinstance(self.meta, dict) or self.meta.get("schema") not in (
            WORKSPACE_SCHEMA,
            SHARED_WORKSPACE_SCHEMA,
        ):
            raise MomoError("not-a-pim-workspace", f"{f}: unsupported workspace schema")
        if self.shared:
            identity = self.meta.get("store_identity")
            if not isinstance(identity, dict) or any(
                not isinstance(identity.get(key), str) or not identity[key]
                for key in ("store_id", "journal_id")
            ):
                raise MomoError("not-a-pim-workspace", f"{f}: missing shared store identity")
            with self._shared_lock():
                self._shared_handle(self.meta["plan"])
        # The default claimant of this handle; pass an explicit claimant to resume as another.
        self.claimant = default_claimant()

    # -- claimant identity --------------------------------------------------------------

    def process_claimant(self, explicit: str | None = None) -> tuple[str, str]:
        """For one long-lived worker process (`pim run`): ``explicit``, else
        ``MOMOTRON_CLAIMANT``, else this handle's unique claimant."""
        if explicit:
            return explicit, "flag"
        if os.environ.get("MOMOTRON_CLAIMANT"):
            return os.environ["MOMOTRON_CLAIMANT"], "env"
        return self.claimant, "process"

    def session_claimant(self, explicit: str | None = None) -> tuple[str, str]:
        """For a session made of separate invocations (`pim next` / `submit` / `takeover`):
        ``explicit``, else ``MOMOTRON_CLAIMANT``, else a claimant generated once and saved in
        ``<ws>/.momotron-claimant``. Concurrent CLI workers on one workspace must therefore set
        distinct ``--claimant`` / ``MOMOTRON_CLAIMANT`` values."""
        if explicit:
            return explicit, "flag"
        if os.environ.get("MOMOTRON_CLAIMANT"):
            return os.environ["MOMOTRON_CLAIMANT"], "env"
        f = self.path / CLAIMANT_FILE
        if not f.is_file():
            tmp = self.path / f".{CLAIMANT_FILE}.{uuid.uuid4().hex[:8]}"
            tmp.write_text(default_claimant() + "\n")
            try:
                os.link(tmp, f)  # no-clobber publish: the first writer wins
            except FileExistsError:
                pass
            finally:
                tmp.unlink()
            gi = self.path / ".gitignore"
            if not gi.is_file():
                gi.write_text(f"# local to this machine and session\n{CLAIMANT_FILE}\n")
        return f.read_text().strip(), "workspace-file"

    # -- creation ---------------------------------------------------------------------

    @classmethod
    def create(
        cls,
        plan_definition: Path,
        dest: Path,
        cfg=None,
        process_dirs: dict | None = None,
        bindings: dict | None = None,
        *,
        shared: bool = False,
    ) -> Workspace:
        """Build the workspace in a temporary sibling directory and rename it into place, so a
        failed init leaves nothing behind and can simply be retried."""
        plan_definition = Path(plan_definition).resolve()
        dest = Path(dest).resolve()
        if (dest / WS_FILE).exists():
            raise MomoError("pim-workspace-exists", f"{dest} already holds a PIM workspace")
        if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
            raise MomoError("pim-workspace-exists", f"{dest} exists and is not an empty directory")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.parent / f".{dest.name}.init-{uuid.uuid4().hex[:12]}"
        tmp.mkdir()
        try:
            meta = cls._build(plan_definition, tmp, cfg, process_dirs, bindings)
            if shared:
                cls._build_shared(tmp, meta)
            L.atomic_write(tmp / WS_FILE, (json.dumps(meta, indent=1) + "\n").encode())
            if dest.exists():
                dest.rmdir()  # empty (checked above)
            os.rename(tmp, dest)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        return cls(dest)

    @staticmethod
    def _build(
        plan_definition: Path, tmp: Path, cfg, process_dirs: dict | None, bindings: dict | None
    ) -> dict:
        v = validate(plan_definition)
        if v.get("app") != "issue":
            raise MomoError(
                "pim-gap", f"{plan_definition}: a plan must use the issue app, not {v.get('app')!r}"
            )
        shutil.copyfile(plan_definition, tmp / "plan.edn")
        assets = plan_definition.parent / "plan-assets"
        if assets.is_dir():
            shutil.copytree(assets, tmp / "plan-assets")
        # Relative paths with cwd: the instance lineage never records the temporary directory.
        doc("instantiate", "plan.edn", "plan.inst.edn", cwd=str(tmp))
        shown = doc("show", tmp / "plan.inst.edn")
        meta: dict[str, Any] = {
            "schema": WORKSPACE_SCHEMA,
            "plan_id": shown["definition"]["id"],
            "plan_semantic_sha256": v["semantic_sha256"],
            "mode": "document",
            "plan": {"instance": "plan.inst.edn", "db": "plan.db"},
            "processes": {},
            "bindings": dict(bindings or {}),
        }
        gaps: list[dict] = []
        invocations: list[tuple[str, str, dict]] = []
        for n in shown["nodes"]:
            if n["kind"] != "task":
                continue
            props = doc("show", tmp / "plan.inst.edn", n["alias"])["node"]["props"]
            gaps += _executor_gaps(f"steps.{n['alias']}", props.get("executor"))
            pid = props.get("process")
            if pid:
                invocations.append((n["alias"], pid, props.get("params") or {}))
            if not pid or pid in meta["processes"]:
                continue
            src = _process_source(pid, process_dirs, cfg)
            pdir = tmp / "processes" / pid
            shutil.copytree(src, pdir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            pv = validate(pdir / "process.edn")
            if pv.get("app") != "process":
                raise MomoError(
                    "pim-gap", f"{pdir / 'process.edn'}: expected the process app, got {pv.get('app')!r}"
                )
            inst = tmp / "processes" / f"{pid}.inst.edn"
            doc("instantiate", f"processes/{pid}/process.edn", f"processes/{pid}.inst.edn", cwd=str(tmp))
            nodes = doc("show", inst)["nodes"]
            aliases = [m["alias"] for m in nodes if m["kind"] == "process"]
            alias = pid if pid in aliases else (aliases[0] if len(aliases) == 1 else None)
            if alias is None:
                raise MomoError(
                    "pim-process-missing", f"{pdir / 'process.edn'} declares no unique process {pid!r}"
                )
            for m in nodes:
                if m["kind"] == "task":
                    ex = doc("show", inst, m["alias"])["node"]["props"].get("executor")
                    gaps += _executor_gaps(f"processes.{pid}.{m['alias']}", ex)
            meta["processes"][pid] = {
                "dir": f"processes/{pid}",
                "instance": f"processes/{pid}.inst.edn",
                "db": f"processes/{pid}.db",
                "alias": alias,
                "semantic_sha256": pv["semantic_sha256"],
            }
        if gaps:
            raise MomoError(
                "pim-gap", f"{len(gaps)} executor setting(s) the PIM backend cannot honour", gaps=gaps
            )
        for step, pid, params in invocations:  # Momotron binds parameters; fail before any run
            proc = doc("show", tmp / meta["processes"][pid]["instance"], meta["processes"][pid]["alias"])
            check_params(proc["node"]["props"].get("parameters") or {}, params, f"{step}.params")
        (tmp / ".gitignore").write_text(f"# local to this machine and session\n{CLAIMANT_FILE}\n")
        return meta

    @staticmethod
    def _build_shared(tmp: Path, meta: dict) -> None:
        """Mount the validated, copied definitions in one native EDN store."""
        pim = binding()
        try:
            store = pim.Pim(f"edn:{tmp / SHARED_STORE}", None, cwd=str(tmp), actor=ACTOR, create=True)
            for entry, args in [
                (meta["plan"], {"file": "plan.edn", "as": "plan"}),
                *((entry, {"file": f"{entry['dir']}/process.edn"}) for entry in meta["processes"].values()),
            ]:
                # With no requested name, PIM reuses an existing mount by its
                # resolved digest, including equivalent pinned/unpinned apps.
                mounted = store.graph_mount(args)
                instance = tmp / entry.pop("instance")
                instance.unlink()
                instance.with_name(instance.name + ".lock").unlink(missing_ok=True)
                entry.pop("db")
                entry.update(
                    namespace=mounted["namespace"],
                    mount=mounted["name"],
                    mount_sha256=mounted["sha256"],
                    nodes={n["alias"]: n["id"] for n in mounted["nodes"]},
                )
            identity = store.store_identity()
            meta["store_identity"] = {key: identity[key] for key in ("store_id", "journal_id")}
        except pim.PimError as e:
            raise pim_error(e, "workspace-init") from None
        meta.update(schema=SHARED_WORKSPACE_SCHEMA, mode="shared", store=SHARED_STORE)
        with (tmp / ".gitignore").open("a") as f:
            f.write(f"{SHARED_LOCK}\n")

    @property
    def shared(self) -> bool:
        return self.meta["schema"] == SHARED_WORKSPACE_SCHEMA

    @contextlib.contextmanager
    def _shared_lock(self) -> Iterator[None]:
        """Serialize workspace CAS and claimant checks across Momotron processes."""
        with (self.path / SHARED_LOCK).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _shared_handle(self, entry: dict) -> Any:
        pim = binding()
        try:
            handle = store_handle(
                pim, f"edn:{self.path / self.meta['store']}", entry["namespace"], cwd=self.path
            )
            identity = handle.store_identity()
        except pim.PimError as e:
            raise pim_error(e, "store-identity") from None
        actual = {key: identity[key] for key in ("store_id", "journal_id")}
        expected = self.meta["store_identity"]
        if actual != expected:
            raise MomoError(
                "pim-store-mismatch",
                f"{self.path}: shared store identity changed",
                expected=expected,
                actual=actual,
            )
        return handle

    @staticmethod
    def _shared_frontier(handle: Any) -> str:
        return handle.store_identity()["head"]

    @staticmethod
    def _shared_node(aliases: dict[str, str], node: dict) -> dict:
        return {
            **node,
            "alias": aliases.get(node["id"], node["id"]),
            "status": node.get("effective_status", node["status"]),
        }

    def _shared_show(self, handle: Any, entry: dict, target: str | None, frontier: str) -> dict:
        aliases = {v: k for k, v in entry["nodes"].items()}
        if target is not None:
            return {
                "node": self._shared_node(aliases, handle.node_show(id=target)["node"]),
                "frontier": frontier,
            }
        process_key = f"{entry['mount']}#{entry['alias']}" if "alias" in entry else None
        nodes = [
            self._shared_node(aliases, n)
            for n in handle.node_list()["nodes"]
            if n["id"] in aliases
            or (
                process_key is not None
                and n["kind"] == "process-run"
                and n["props"].get("process") == process_key
            )
        ]
        return {"nodes": nodes, "frontier": frontier}

    @staticmethod
    def _shared_run_doc(
        handle: Any, entry: dict, run_op: str, target: str, options: dict, by: str | None
    ) -> dict:
        for key in ("outputs", "result", "params"):
            if key in options:
                options[key] = json.dumps(options[key])
        result = handle.run("run", {"op": run_op, "target": target, **options}, by=by)
        if run_op in ("show", "ready"):
            # Mounted definitions qualify aliases. The packet and attempt contract uses local keys.
            prefix = f"{entry['mount']}#"
            for key in ("occurrences", "actionable"):
                for occurrence in result.get(key, []):
                    occurrence["element"] = occurrence["element"].removeprefix(prefix)
        return result

    def _shared_doc(self, entry: dict, op: str, *args: Any, **kw: Any) -> dict:
        pim = binding()
        with self._shared_lock():
            try:
                handle = self._shared_handle(entry)
                frontier = self._shared_frontier(handle)
                expected = kw.pop("expected_frontier", None)
                if expected is not None and expected != frontier:
                    raise MomoError("pim-conflict", "workspace frontier changed")
                target = args[0] if args else None
                if isinstance(target, str):
                    target = target.removeprefix(f"{entry['mount']}#")
                target = entry["nodes"].get(target, target)
                if op == "show":
                    return self._shared_show(handle, entry, target, frontier)
                if op == "ready":
                    aliases = {v: k for k, v in entry["nodes"].items()}
                    ready = handle.builtin("readiness")["ready"]
                    return {
                        "ready": [aliases[n["id"]] for n in ready if n["id"] in aliases],
                        "frontier": frontier,
                    }
                by = kw.pop("by", None)
                options = {k.replace("_", "-"): v for k, v in kw.items() if v is not None}
                if op == "set":
                    if unset := options.pop("unset", []):
                        options["set"] = [*options.get("set", []), *(f"{key}=null" for key in unset)]
                    result = handle.node_update({"id": target, **options, "by": by})
                elif op in ("claim", "close"):
                    result = handle.run(op, {"id": target, **options}, by=by)
                elif op.startswith("run-"):
                    run_op = op[4:]
                    result = self._shared_run_doc(handle, entry, run_op, target, options, by)
                    if run_op in ("show", "ready"):
                        return {**result, "frontier": frontier}
                else:
                    raise MomoError("internal-error", f"unsupported shared workspace operation {op}")
                return {"result": result, "frontier": self._shared_frontier(handle)}
            except pim.PimError as e:
                raise pim_error(e, op) from None

    def _plan_doc(self, op: str, *args: Any, **kw: Any) -> dict:
        if self.shared:
            return self._shared_doc(self.meta["plan"], op, *args, **kw)
        f, fz = self.plan_file()
        return doc(op, f, *args, frozen=fz, **kw)

    def _process_doc(self, pid: str, op: str, *args: Any, **kw: Any) -> dict:
        if self.shared:
            return self._shared_doc(self.meta["processes"][pid], op, *args, **kw)
        f, fz = self.process_file(pid)
        return doc(op, f, *args, frozen=fz, **kw)

    # -- files --------------------------------------------------------------------------

    def _ctx(self) -> Any:
        """The duck-typed runner Context (bundle path, process dirs, bindings) for this workspace."""
        return _CtxShim(self)

    @property
    def frozen(self) -> bool:
        return self.meta["mode"] == "frozen"

    def _target(self, entry: dict) -> tuple[Path, bool]:
        if self.shared:
            raise MomoError(
                "pim-gap", "shared workspaces use namespaces of one store, not document instance files"
            )
        key = "db" if self.frozen else "instance"
        return self.path / entry[key], self.frozen

    def plan_file(self) -> tuple[Path, bool]:
        return self._target(self.meta["plan"])

    def process_file(self, pid: str) -> tuple[Path, bool]:
        return self._target(self.meta["processes"][pid])

    def process_dir(self, pid: str) -> Path:
        return self.path / self.meta["processes"][pid]["dir"]

    def freeze(self) -> dict:
        """Freeze every instance into a LadybugDB store directory (PIM ``doc freeze``); later operations use
        ``frozen=True`` against the stores, keeping every id."""
        if self.shared:
            raise MomoError(
                "pim-gap", "shared workspaces already use a native store; freeze is supported only for v1"
            )
        if self.frozen:
            raise MomoError("pim-already-frozen", f"{self.path} is already frozen")
        out = {}
        for key, entry in [("plan", self.meta["plan"]), *self.meta["processes"].items()]:
            r = doc("freeze", self.path / entry["instance"], self.path / entry["db"])
            out[key] = {"db": entry["db"], "status": r.get("status")}
        self.meta["mode"] = "frozen"
        L.atomic_write(self.path / WS_FILE, (json.dumps(self.meta, indent=1) + "\n").encode())
        return out

    # -- plan reads (PIM-owned) ----------------------------------------------------------

    def plan_snapshot(self) -> tuple[str, list[dict]]:
        """The plan frontier and node list, read together (take this *before* reading props)."""
        s = self._plan_doc("show")
        return s["frontier"], s["nodes"]

    def plan_nodes(self) -> list[dict]:
        return self.plan_snapshot()[1]

    def plan_node(self, alias: str) -> dict:
        node = self._plan_doc("show", alias)["node"]
        if self.shared:
            props = node["props"]
            # V2 reads the native binding exclusively, even if the definition supplied legacy props.
            props.pop("invocation", None)
            props.pop("abandoned_runs", None)
            if props.get("process") and (inv := self._shared_invocation(node)) is not None:
                props["invocation"] = inv
        return node

    def plan_epic(self) -> dict:
        """Props of the plan-level epic (alias = plan id), if any."""
        for n in self.plan_nodes():
            if n["alias"] == self.meta["plan_id"] and n["kind"] == "epic":
                return self.plan_node(n["alias"])["props"]
        return {}

    def ready_steps(self) -> list[str]:
        """Issue-app dependency readiness, restricted to executable steps (epics group)."""
        ready = self._plan_doc("ready")["ready"]
        kinds = {n["alias"]: n["kind"] for n in self.plan_nodes()}
        return [a for a in ready if kinds.get(a) == "task"]

    def run_show(self, pid: str, run: str) -> dict:
        return self._process_doc(pid, "run-show", run)

    def process_frontier(self, pid: str) -> str:
        if self.shared:
            pim = binding()
            try:
                return self._shared_frontier(self._shared_handle(self.meta["processes"][pid]))
            except pim.PimError as e:
                raise pim_error(e, "store-identity") from None
        return self._process_doc(pid, "show")["frontier"]

    def _run_summary(self, pid: str, run: str) -> dict:
        show = self.run_show(pid, run)
        return {
            "id": show["run"],
            "process_node": show["process"],
            "process_key": show["process_key"],
            "definition_sha256": show["definition_sha256"],
            "definition_current": show["definition_current"],
            "status": show["status"],
        }

    def provenance(self) -> list[dict]:
        """Per process step: the invocation recorded on the plan step, the run's own definition
        provenance (``instance-of`` process, pinned definition digest), and any runs this step's
        workers started but abandoned after losing the invocation race."""
        out = []
        for n in self.plan_nodes():
            if n["kind"] != "task":
                continue
            props = self.plan_node(n["alias"])["props"]
            if not props.get("process"):
                continue
            inv = props.get("invocation")
            entry: dict[str, Any] = {
                "step": n["alias"],
                "process": props["process"],
                "invocation": inv,
                "abandoned_runs": list(props.get("abandoned_runs") or []),
            }
            if inv:
                entry["run"] = self._run_summary(inv["process"], inv["run"])
            out.append(entry)
        return out

    # -- plan writes (always frontier-checked) ----------------------------------------------

    def _plan_write(
        self, op: str, alias: str, frontier: str | None = None, *, expected_frontier: str | None = None, **kw
    ) -> dict:
        frontier = frontier or expected_frontier
        if not frontier:  # every plan write is frontier-checked
            raise MomoError("internal-error", f"plan {op} on {alias!r} without expected_frontier")
        return self._plan_doc(op, alias, expected_frontier=frontier, **kw)

    def _update_step(self, alias: str, fn: Callable[[dict], tuple[dict | None, Any]], by: str) -> Any:
        """Read-modify-write of one step under a frontier check, retried on conflict.
        ``fn(props) -> (set_kwargs or None, value)``; None skips the write."""
        for _ in range(MAX_RACE):
            frontier, _nodes = self.plan_snapshot()
            kw, value = fn(self.plan_node(alias)["props"])
            if kw is None:
                return value
            try:
                self._plan_write("set", alias, frontier, by=by, **kw)
                return value
            except MomoError as e:
                if not _conflict(e):
                    raise
        raise MomoError(
            "pim-contended", f"step {alias!r} kept changing under concurrent writers; retry later"
        )

    def _prop_value(self, value: Any) -> str:
        return json.dumps(value) if self.shared else edn(value)

    def _set_attempts(
        self, alias: str, attempts: list[dict], by: str, extra: list[str] | None = None
    ) -> None:
        """Replace the attempt records of ``alias`` (frontier-checked, retried on conflict)."""
        self._update_step(
            alias,
            lambda _p: (
                {"set": [f"momotron_attempts={self._prop_value(attempts)}"], "set_str": extra or []},
                None,
            ),
            by,
        )

    # -- the work loop ---------------------------------------------------------------------

    def next_work(self, claimant: str | None = None) -> dict:
        """Claim (or re-hand) the next piece of work; returns an envelope like ``momotron run``:
        ``work-ready`` with a packet, or ``completed`` / ``blocked-human`` / ``failed`` /
        ``in-progress`` / ``needs-takeover``. ``claimant`` defaults to this handle's unique
        claimant; the effective claimant is in the envelope (and the packet)."""
        claimant = claimant or self.claimant
        races = 0
        for _ in range(MAX_STEPS):
            try:
                out = self._next(claimant)
            except MomoError as e:
                if not _conflict(e):
                    raise
                races += 1
                if races > MAX_RACE:
                    raise MomoError(
                        "pim-contended", "lost the PIM claim race repeatedly; retry later"
                    ) from None
                continue
            if out is not None:
                out["claimant"] = claimant
                if out["result"] == "work-ready":
                    out["packet"]["claimant"] = claimant
                    L.atomic_write(
                        Path(out["packet_path"]), (json.dumps(out["packet"], indent=1) + "\n").encode()
                    )
                return out
        raise MomoError("pim-runaway", "too many internal transitions without work")

    def _next(self, claimant: str) -> dict | None:
        frontier, all_nodes = self.plan_snapshot()
        nodes = [n for n in all_nodes if n["kind"] == "task"]
        busy: list[str] = []
        holders: list[dict] = []
        blocked: list[str] = []
        failed: list[str] = []
        stranded: list[dict] = []
        for n in nodes:
            if n["status"] == "blocked":
                blocked.append(n["alias"])
            if n["status"] != "in_progress":
                continue
            node = self.plan_node(n["alias"])
            props = node["props"]
            if props.get("assignee") != claimant:  # someone else's claimed step
                busy.append(n["alias"])
                holders.append(self._holder_info(n["alias"], props))
                continue
            if props.get("process"):
                inv = props.get("invocation")
                if inv is None:
                    self._start_run(n["alias"], props, claimant)
                    return None
                out = self._advance_run(n["alias"], props, inv, claimant, frontier)
                if out is None:
                    return None
                if out["result"] == "work-ready":
                    return out
                if out["result"] == "needs-takeover":
                    stranded.extend(out["ids"])
                    continue
                {"blocked-human": blocked, "failed": failed, "in-progress": busy}[out["result"]].extend(
                    out["ids"]
                )
                continue
            att = _open_attempt(props)
            if att is not None and att.get("claimant") != claimant:
                # Reassigned while another worker's attempt is open: never resume it silently.
                stranded.append(
                    {"step": n["alias"], "from": att.get("claimant"), "attempt": f"{n['alias']}#{att['n']}"}
                )
                continue
            if att is not None:
                return self._handoff_plan(n["alias"], node, att, resumed=True)
            last = (props.get("momotron_attempts") or [None])[-1]
            if last and last.get("state") == "succeeded":
                # This worker accepted the attempt but the close was interrupted.
                self._finish_plan_decision(n["alias"], props, claimant, frontier)
                return None
            # Claimed (PIM `claim`) but the attempt record was not written yet (crash window):
            # the assignee recreates it.
            attempts = list(props.get("momotron_attempts") or [])
            att = {"n": len(attempts) + 1, "claimant": claimant, "state": "running", "at": _now_ms()}
            self._plan_write(
                "set",
                n["alias"],
                frontier,
                by=claimant,
                set=[f"momotron_attempts={self._prop_value([*attempts, att])}"],
            )
            return None
        rd = self._plan_doc("ready")
        kinds = {n["alias"]: n["kind"] for n in nodes}
        for alias in [a for a in rd["ready"] if kinds.get(a) == "task"]:
            props = self.plan_node(alias)["props"]  # read after rd's frontier
            # PIM's issue-app `claim` (app rules apply), frontier-checked.
            claimed = self._plan_write("claim", alias, rd["frontier"], by=claimant)
            if props.get("process"):
                return None
            # The attempt record follows as its own frontier-checked write. If this worker dies
            # in between, the step is claimed without an attempt and its assignee recreates it.
            attempts = list(props.get("momotron_attempts") or [])
            att = {"n": len(attempts) + 1, "claimant": claimant, "state": "running", "at": _now_ms()}
            self._plan_write(
                "set",
                alias,
                claimed["frontier"],
                by=claimant,
                set=[f"momotron_attempts={self._prop_value([*attempts, att])}"],
            )
            return self._handoff_plan(alias, self.plan_node(alias), att)
        if stranded:
            return {
                "result": "needs-takeover",
                "steps": stranded,
                "reason": "an open attempt belongs to another worker; run `momotron pim takeover`",
            }
        if blocked:
            return {
                "result": "blocked-human",
                "blocked": blocked,
                "reason": "rework exhausted; a human must recover",
            }
        if failed:
            return {"result": "failed", "failed": failed}
        if busy:
            return {
                "result": "in-progress",
                "running": busy,
                "holders": holders,
                "hint": "these steps are held by other claimants; if one is you, pass its --claimant "
                "(or MOMOTRON_CLAIMANT); if its holder is gone, run `momotron pim takeover`",
            }
        if all(n["status"] == "closed" for n in nodes):
            return {"result": "completed", "plan_id": self.meta["plan_id"]}
        return {"result": "blocked-human", "blocked": [], "reason": "no executable step is ready"}

    # -- process steps -------------------------------------------------------------------

    def _invocation_projection(self, pid: str, record: dict, owner: str) -> dict:
        entry = self.meta["processes"][pid]
        plan = self.meta["plan"]
        binding = record["binding"]
        definition = binding["definition"]
        if (
            record["namespace"] != entry["namespace"]
            or definition["process"] != entry["nodes"][entry["alias"]]
            or definition["process_key"] != f"{entry['mount']}#{entry['alias']}"
            or definition["mount"] != entry["mount"]
            or definition["mount_sha256"] != entry["mount_sha256"]
            or binding["owner"] != owner
            or binding["owner_namespace"] != plan["namespace"]
        ):
            raise MomoError(
                "pim-conflict",
                f"native invocation for owner {owner} does not match workspace definition {pid!r}",
            )
        return {
            "process": pid,
            "process_alias": entry["alias"],
            "run": record["run"],
            "namespace": entry["namespace"],
            "definition_sha256": definition["definition_sha256"],
            "binding": binding,
        }

    def _shared_invocation(self, node: dict) -> dict | None:
        pid = node["props"]["process"]
        pim = binding()
        try:
            records = self._shared_handle(self.meta["processes"][pid]).invocations(
                node["id"], owner_namespace=self.meta["plan"]["namespace"]
            )["invocations"]
        except pim.PimError as e:
            raise pim_error(e, "invocations") from None
        generation = node["props"].get("hook_generation", 1)
        for record in reversed(records):
            b = record["binding"]
            if (
                b["hook"] == INVOCATION_HOOK
                and b["generation"] == generation
                and b["plan"] == self.meta["plan"]["mount"]
            ):
                return self._invocation_projection(pid, record, node["id"])
        return None

    def _start_shared_run(self, step: str, claimant: str) -> dict:
        pim = binding()
        with self._shared_lock():
            try:
                plan = self.meta["plan"]
                owner = plan["nodes"][step]
                current = self._shared_handle(plan).node_show(id=owner)["node"]
                props = current["props"]
                if props.get("assignee") != claimant or props.get("status") != "in_progress":
                    raise MomoError("not-claimant", f"step {step!r} is not claimed by {claimant!r}")
                pid = props["process"]
                entry = self.meta["processes"][pid]
                record = self._shared_handle(entry).invoke(
                    entry["nodes"][entry["alias"]],
                    owner=owner,
                    hook=INVOCATION_HOOK,
                    owner_namespace=plan["namespace"],
                    plan=plan["mount"],
                    generation=props.get("hook_generation", 1),
                    params=props.get("params") or {},
                    by=claimant,
                )
                return self._invocation_projection(pid, record, owner)
            except pim.PimError as e:
                raise pim_error(e, "invoke") from None

    def _start_run(self, step: str, props: dict, claimant: str) -> dict | None:
        """Start the step's PIM run and record it as the step's invocation. Only the step's
        assignee may do this. If another invocation was recorded meanwhile, the recorded one wins
        and this run is listed in ``:abandoned_runs``; returns the invocation now in force."""
        if self.shared:
            return self._start_shared_run(step, claimant)
        if props.get("assignee") != claimant:
            raise MomoError("not-claimant", f"step {step!r} is claimed by {props.get('assignee')!r}")
        pid = props["process"]
        entry = self.meta["processes"][pid]
        f, fz = self.process_file(pid)
        res = doc(
            "run-start",
            f,
            entry["alias"],
            by=claimant,
            frozen=fz,
            expected_frontier=self.process_frontier(pid),
        )["result"]
        inv = {
            "process": pid,
            "process_alias": entry["alias"],
            "run": res["run"],
            "instance": entry["instance"],
            "definition_sha256": res["definition_sha256"],
            "started_by": claimant,
            "started_at": _now_ms(),
        }

        def record(p: dict) -> tuple[dict, dict | None]:
            if p.get("invocation") or p.get("assignee") != claimant or p.get("status") != "in_progress":
                why = (
                    "another invocation was recorded first"
                    if p.get("invocation")
                    else "the step is no longer claimed by this worker"
                )
                lost = {**inv, "abandoned_by": claimant, "reason": why}
                return {"set": [f"abandoned_runs={edn([*(p.get('abandoned_runs') or []), lost])}"]}, p.get(
                    "invocation"
                )
            return {"set": [f"invocation={edn(inv)}"]}, inv

        return self._update_step(step, record, claimant)

    def _advance_run(
        self, step: str, props: dict, inv: dict, claimant: str, plan_frontier: str
    ) -> dict | None:
        pid = inv["process"]
        r = self._process_doc(pid, "run-ready", inv["run"])
        if r["completed"]:
            # Since pim ADR 0017 an exhausted (or excepted) step ends the run with a terminal
            # outcome instead of leaving it blocked: read the outcome before closing the step.
            done = self.run_show(pid, inv["run"])
            oc = done.get("outcome") or {}
            if oc.get("terminal") and not oc.get("success"):
                stuck = [o for o in done["occurrences"] if o["status"] in ("blocked", "failed", "exhausted")]
                if not stuck:
                    m = re.search(r"`([^`]+)`", oc.get("reason") or "")
                    stuck = [o for o in done["occurrences"] if m and o["element"] == m.group(1)]
                return {
                    "result": "blocked-human",
                    "outcome": oc.get("outcome"),
                    "reason": oc.get("reason"),
                    "ids": [_momo_id(step, inv, o["element"]) for o in stuck] or [step],
                }
            self._plan_write(
                "close", step, plan_frontier, reason=f"process run {inv['run']} completed", by=claimant
            )
            return None
        show = self.run_show(pid, inv["run"])
        running = [o for o in show["occurrences"] if o["status"] == "running"]
        for o in running:
            a = o["attempts"][-1]
            if a.get("actor") == claimant and o["kind"] == "exclusive-gateway":
                # Claimed before a crash but never completed: let PIM route it now. A gateway is
                # never handed out as a task packet.
                self._process_doc(
                    pid,
                    "run-complete",
                    o["occurrence"],
                    attempt=a["attempt"],
                    by=claimant,
                    # A shared frontier also protects the preceding plan-assignee read.
                    expected_frontier=plan_frontier if self.shared else self.process_frontier(pid),
                )
                return None
            if a.get("actor") == claimant:
                return self._handoff_occ(step, props, inv, o["element"], a["attempt"], a["n"], resumed=True)
        if running:  # this worker is the assignee, but another worker's PIM attempt is open
            return {
                "result": "needs-takeover",
                "ids": [
                    {
                        "step": step,
                        "from": o["attempts"][-1].get("actor"),
                        "attempt": f"{_momo_id(step, inv, o['element'])}#{o['attempts'][-1]['n']}",
                    }
                    for o in running
                ],
            }
        for a in r["actionable"]:
            claimed = self._process_doc(
                pid,
                "run-claim",
                a["occurrence"],
                by=claimant,
                expected_frontier=plan_frontier if self.shared else r["frontier"],
            )
            c = claimed["result"]
            if a["kind"] == "exclusive-gateway":
                # PIM routes the gateway from its predecessors' outputs.route, else :default.
                self._process_doc(
                    pid,
                    "run-complete",
                    a["occurrence"],
                    attempt=c["attempt"],
                    by=claimant,
                    expected_frontier=claimed["frontier"],
                )
                return None
            return self._handoff_occ(step, props, inv, a["element"], c["attempt"], c["n"])
        stuck = [o for o in show["occurrences"] if o["status"] in ("blocked", "failed")]
        kind = "failed" if any(o["status"] == "failed" for o in stuck) else "blocked-human"
        return {"result": kind, "ids": [_momo_id(step, inv, o["element"]) for o in stuck]}

    def _occ_spec(
        self, step: str, step_props: dict, inv: dict, element: str, n: int
    ) -> tuple[R.Node, str, Path]:
        """The Momotron node, attempt id and canonical attempt directory of a process occurrence,
        from PIM-owned state only: the invocation's pinned inputs (or the v1 step params),
        the process element's props and parameter declarations. Read-only."""
        pid = inv["process"]
        el = self._process_doc(pid, "show", element)["node"]["props"]
        proc_props = self._process_doc(pid, "show", inv["process_alias"])["node"]["props"]
        given = inv["binding"]["params"] if self.shared else step_props.get("params") or {}
        params = check_params(proc_props.get("parameters") or {}, given, f"{step}.params")
        local = element.split("/", 1)[1]
        nid = f"{step}/{local}"
        return _node(nid, el, process=pid, params=params), f"{nid}#{n}", self._attempt_path(step, local, n)

    def _handoff_occ(
        self,
        step: str,
        step_props: dict,
        inv: dict,
        element: str,
        attempt: str,
        n: int,
        resumed: bool = False,
    ) -> dict:
        node, akey, adir = self._occ_spec(step, step_props, inv, element, n)
        pid = inv["process"]
        extra = {
            "run": inv["run"],
            "pim_attempt": attempt,
            "occurrence_ref": f"{inv['run']}:{element}",
            "element": element,
            "invocation": {"step": step, "process": pid, "run": inv["run"]},
        }
        deps = self._completed_outputs(exclude=step, run=(pid, inv["run"], step))
        return self._handoff(node, akey, n, adir, deps, extra, resumed)

    # -- plan task steps ----------------------------------------------------------------

    def _plan_spec(self, alias: str, props: dict, n: int) -> tuple[R.Node, str, Path]:
        """The Momotron node, attempt id and canonical attempt directory of plan-task attempt
        ``n``, from the plan node's PIM props only. Read-only."""
        g = _node(alias, props, params=props.get("params") or {})
        if g.executor is None:
            raise MomoError("pim-gap", f"plan step {alias!r} has neither an executor nor a process")
        return g, f"{alias}#{n}", self._attempt_path(alias, "", n)

    def _handoff_plan(self, alias: str, node: dict, att: dict, resumed: bool = False) -> dict:
        g, akey, adir = self._plan_spec(alias, node["props"], att["n"])
        deps = self._completed_outputs(exclude=alias)
        return self._handoff(g, akey, att["n"], adir, deps, {}, resumed)

    # -- packets ------------------------------------------------------------------------

    def _contract(self, node: R.Node, adir: Path) -> dict:
        """The runner-owned fields of an attempt: where checks run, which checks, and where the
        result and artifacts live. Built from a node derived from PIM state and the canonical
        attempt directory. The handoff packet copies these fields for the worker; ``submit``
        rebuilds them here and never reads them back from the worker-editable ``packet.json``."""
        return {
            "bundle": str(self.path),
            "process_dir": str(self.process_dir(node.process)) if node.process else None,
            "working_dir": str(R.working_dir(self._ctx(), node)),
            "checks": node.checks,
            "result_path": str(adir / "result.json"),
            "artifact_dir": str(adir / "artifacts"),
        }

    def _handoff(
        self, node: R.Node, akey: str, n: int, adir: Path, deps: dict, extra: dict, resumed: bool
    ) -> dict:
        (adir / "artifacts").mkdir(parents=True, exist_ok=True)
        ctx = self._ctx()
        c = self._contract(node, adir)
        role = self._role_path(node)
        epic = self.plan_epic()
        desc = node.description
        if node.description_asset:
            asset = (self.path / node.description_asset).resolve()
            if not asset.is_relative_to(self.path) or not asset.is_file():
                raise MomoError(
                    "asset-missing", f"{node.id}: description_asset {node.description_asset!r} not found"
                )
            desc = asset.read_text(encoding="utf-8")
        ex = node.executor or {}
        packet = {
            "schema": PACKET_SCHEMA,
            "backend": "pim",
            "plan_id": self.meta["plan_id"],
            "objective": epic.get("objective"),
            "attempt": akey,
            "attempt_n": n,
            **extra,
            "node": {
                "id": node.id,
                "kind": node.kind,
                "title": node.title,
                "description": desc,
                "executor": node.executor,
                "params": node.params,
                "inputs": node.inputs,
                "outputs": node.outputs,
                "outcomes": node.outcomes,
                "process": node.process,
            },
            "role": {
                "path": str(role) if role else None,
                "text": role.read_text(encoding="utf-8") if role and role.is_file() else None,
            },
            "bundle": c["bundle"],
            "process_dir": c["process_dir"],
            "dependency_outputs": deps,
            "working_dir": c["working_dir"],
            "checks": c["checks"],
            "allowed_operations": ex.get("allowed_operations")
            or ["read-bundle", "write-artifacts", "edit-working-dir"],
            "session": ex.get("session"),
            "independent": bool(ex.get("independent")),
            "result_path": c["result_path"],
            "artifact_dir": c["artifact_dir"],
            "result_schema": R.RESULT_SCHEMA,
            "bindings": dict(sorted(ctx.state["bindings"].items())),
            "instructions": (
                "Do the work described by node.title/description, write artifacts under "
                "artifact_dir, then write a result matching result_schema to result_path. "
                "Set outputs.route to choose a downstream gateway outcome."
            ),
        }
        b = str(self.path)
        scope = {
            "allowed": R.allowed_writes(packet),
            "protected": [
                f"{b}/{WS_FILE}",
                f"{b}/.settlements/",
                f"{b}/plan.edn",
                f"{b}/plan.inst.edn",
                f"{b}/plan.db",
                f"{b}/plan-assets/",
                f"{b}/processes/",
                f"{b}/attempts/ (every other attempt, and this attempt's packet.json)",
            ],
        }
        packet["write_scope"] = scope
        packet["permissions"] = R.permission_text(scope)
        L.atomic_write(adir / "packet.json", (json.dumps(packet, indent=1) + "\n").encode())
        return {
            "result": "work-ready",
            "backend": "pim",
            "attempt": akey,
            "node": node.id,
            "resumed": resumed,
            "packet_path": str(adir / "packet.json"),
            "packet": packet,
        }

    def _role_path(self, node: R.Node) -> Path | None:
        ex = node.executor or {}
        if ex.get("kind") != "agent" or not ex.get("role"):
            return None
        role = ex["role"]
        if "/" not in role and not role.endswith(".md"):
            return skill_root() / "agents" / f"{role}.md"
        base = self.process_dir(node.process) if node.process else self.path
        return (base / role).resolve()

    def _completed_outputs(self, exclude: str, run: tuple[str, str, str] | None = None) -> dict:
        """Outputs of completed work, keyed by Momotron node id: closed plan tasks, every
        succeeded task occurrence of completed process steps, and the current run's succeeded
        occurrences."""
        out: dict[str, Any] = {}
        for n in self.plan_nodes():
            if n["kind"] != "task" or n["alias"] == exclude or n["status"] != "closed":
                continue
            props = self.plan_node(n["alias"])["props"]
            inv = props.get("invocation")
            if inv:
                out.update(self._run_outputs(n["alias"], inv["process"], inv["run"]))
            else:
                done = [a for a in props.get("momotron_attempts") or [] if a.get("state") == "succeeded"]
                if done:
                    a = done[-1]
                    out[n["alias"]] = {
                        "state": "succeeded",
                        **{k: a.get(k) for k in ("outputs", "summary", "artifacts", "artifact_dir")},
                    }
        if run:
            pid, rid, step = run
            out.update(self._run_outputs(step, pid, rid))
        return out

    def _run_outputs(self, step: str, pid: str, run: str) -> dict:
        out = {}
        for o in self.run_show(pid, run)["occurrences"]:
            if o["kind"] != "task" or o["status"] != "succeeded":
                continue
            a = next((a for a in reversed(o["attempts"]) if a["status"] == "succeeded"), None)
            if a is None:
                continue
            res = a.get("result") or {}
            out[f"{step}/{o['element'].split('/', 1)[1]}"] = {
                "state": "succeeded",
                "outputs": a.get("outputs") or {},
                "summary": res.get("summary", ""),
                "artifacts": res.get("artifacts", []),
                "artifact_dir": res.get("artifact_dir"),
            }
        return out

    # -- submit ---------------------------------------------------------------------------

    def submit(self, akey: str, result: Any, claimant: str | None = None) -> dict:
        """Record a worker result: run the node's acceptance checks with Momotron's machinery,
        then report success (``run-complete`` / ``close``) or failure (``run-fail`` / reopen or
        block) through PIM. The rules are Momotron's ``rules_controller``: accept a succeeded
        result whose checks pass, otherwise retry within the rework budget. Only the worker that
        holds the attempt may submit it (``not-claimant``).

        The submission contract (node, checks and their argv/cwd/params, working_dir,
        result_path, artifact_dir) is rebuilt from PIM-owned state and canonical paths after
        ownership is validated. ``packet.json`` is the worker's handoff, never authority: its
        presence is required, its content is not read."""
        claimant = claimant or self.claimant
        res = L.validate_result(result)
        step, local, n = _parse_attempt(akey)
        if not (self.attempt_dir(akey) / "packet.json").is_file():
            raise MomoError("unknown-attempt", f"no packet for attempt {akey!r}")
        if local:
            return self._submit_occ(akey, step, local, n, res, claimant)
        return self._submit_plan(akey, step, n, res, claimant)

    def attempt_dir(self, akey: str) -> Path:
        step, local, n = _parse_attempt(akey)
        return self._attempt_path(step, local, n)

    def attempt_holder(self, akey: str) -> str | None:
        """The claimant PIM records for attempt ``akey`` (plan attempt record or PIM occurrence
        attempt actor); None when unknown. Read-only; ``packet.json`` is not consulted."""
        step, local, n = _parse_attempt(akey)
        self._attempt_path(step, local, n)
        props = self.plan_node(step)["props"]
        if not local:
            att = next((a for a in props.get("momotron_attempts") or [] if a.get("n") == n), None)
            return (att or {}).get("claimant")
        inv = props.get("invocation")
        if not inv:
            return None
        element = f"{inv['process_alias']}/{local}"
        for o in self.run_show(inv["process"], inv["run"])["occurrences"]:
            if o["element"] == element:
                att = next((a for a in o.get("attempts", []) if a["n"] == n), None)
                return (att or {}).get("actor")
        return None

    def _attempt_path(self, step: str, local: str, n: int) -> Path:
        base = self.path / "attempts"
        adir = base / step / (f"{local}#{n}" if local else f"#{n}")
        if not adir.resolve().is_relative_to(base.resolve()):
            raise MomoError("unknown-attempt", f"attempt {step}/{local}#{n} is outside the workspace")
        return adir

    def _checks(self, node: R.Node, contract: dict) -> list[dict]:
        """Run ``node``'s checks (a node derived from PIM state) in the trusted ``contract``."""
        return R.run_checks(self._ctx(), node, contract) if node.checks else []

    @staticmethod
    def _write_result(contract: dict, res: dict) -> None:
        L.atomic_write(Path(contract["result_path"]), (json.dumps(res) + "\n").encode())

    @staticmethod
    def _require_owner(akey: str, holder: str | None, claimant: str) -> None:
        if holder != claimant:
            raise MomoError("not-claimant", f"{akey} is held by {holder!r}, not {claimant!r}")

    @staticmethod
    def _settlement_fd(path: Path, flags: int) -> int:
        """An authoritative file must be regular, unlinked from other names and never followed."""
        fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise MomoError("settlement-invalid", f"invalid settlement file {path}")
            return fd
        except BaseException:
            os.close(fd)
            raise

    @contextlib.contextmanager
    def _controller_lock(self, key: str) -> Iterator[Path]:
        """Controller-owned locks, addressed only by verified PIM node IDs."""
        if not re.fullmatch(r"(?:step-)?[0-9a-f]{64}", key):
            raise MomoError("settlement-invalid", f"invalid PIM lock identity {key!r}")
        base = self.path / ".settlements"
        try:
            base.mkdir(mode=0o700, exist_ok=True)
            if not stat.S_ISDIR(base.lstat().st_mode):
                raise MomoError("settlement-invalid", f"invalid settlement directory {base}")
            L._fsync_dir(self.path)
            fd = self._settlement_fd(base / f"{key}.lock", os.O_RDWR | os.O_CREAT)
        except OSError as e:
            raise MomoError("settlement-invalid", f"cannot open settlement lock: {e}") from e
        with os.fdopen(fd, "r+b") as lock:
            # Keep the lock inode in place across submissions, including after a lost reply.
            try:
                fcntl.flock(lock, fcntl.LOCK_EX)
            except OSError as e:
                raise MomoError("settlement-invalid", f"cannot acquire settlement lock: {e}") from e
            yield base

    @contextlib.contextmanager
    def _step_settlement_lock(self, step: str) -> Iterator[None]:
        """Fence takeover against the final ownership check and write on legacy v1 workspaces.

        Shared stores already fence both with one frontier. Legacy plan and process heads
        are independent, so cooperating Momotron writers also synchronize on the plan node.
        The submitter acquires its attempt lock first and the step lock only after checks.
        Takeover needs only the step lock. Native clients bypassing Momotron cannot coordinate.
        """
        if self.shared:
            yield
        else:
            node_id = self.plan_node(step)["id"]
            with self._controller_lock(f"step-{node_id}"):
                yield

    @staticmethod
    def _occ_settlement_payload(res: dict, checks: list[dict], artifact_dir: str) -> tuple[str, dict]:
        failed = [c["name"] for c in checks if not c["passed"]]
        if res["status"] == "succeeded" and not failed:
            return "run-complete", {
                "outputs": res["outputs"],
                "result": {
                    "status": res["status"],
                    "summary": res["summary"],
                    "artifacts": res["artifacts"],
                    "artifact_dir": artifact_dir,
                    "checks": [{k: c[k] for k in ("name", "exit", "passed")} for c in checks],
                },
            }
        why = "worker reported failure" if res["status"] != "succeeded" else f"checks failed: {failed}"
        return "run-fail", {"reason": why}

    def _read_occ_settlement(self, akey: str, receipt: Path, adir: Path) -> dict | None:
        try:
            fd = self._settlement_fd(receipt, os.O_RDONLY)
        except FileNotFoundError:
            return None
        except OSError as e:
            raise MomoError("settlement-invalid", f"{akey}: cannot open saved settlement: {e}") from e
        try:
            with os.fdopen(fd, encoding="utf-8") as stream:
                saved = json.load(stream)
            if not isinstance(saved, dict) or set(saved) != {
                "identity",
                "input",
                "kind",
                "payload",
                "checks",
            }:
                raise ValueError("invalid settlement fields")
            identity = saved["identity"]
            if (
                not isinstance(identity, dict)
                or set(identity) != {"run", "occurrence", "attempt", "claimant"}
                or not all(isinstance(v, str) and v for v in identity.values())
            ):
                raise ValueError("invalid settlement identity")
            res = L.validate_result(saved["input"])
            if res != saved["input"]:
                raise ValueError("invalid normalized worker result")
            checks = saved["checks"]
            if not isinstance(checks, list):
                raise ValueError("invalid saved checks")
            for check in checks:
                if (
                    not isinstance(check, dict)
                    or set(check) != {"name", "argv", "exit", "passed", "output"}
                    or not isinstance(check["name"], str)
                    or not isinstance(check["argv"], list)
                    or not all(isinstance(arg, str) for arg in check["argv"])
                    or (check["exit"] is not None and type(check["exit"]) is not int)
                    or type(check["passed"]) is not bool
                    or check["passed"] != (check["exit"] == 0)
                    or not isinstance(check["output"], str)
                ):
                    raise ValueError("invalid saved check")
            kind, payload = self._occ_settlement_payload(res, checks, str(adir / "artifacts"))
            if saved["kind"] != kind or saved["payload"] != payload:
                raise ValueError("inconsistent settlement payload")
            return saved
        except (OSError, ValueError, MomoError) as e:
            raise MomoError("settlement-invalid", f"{akey}: cannot read saved settlement: {e}") from e

    def _submit_occ(self, akey, step, local, n, res, claimant) -> dict:
        step_props = self.plan_node(step)["props"]
        inv = step_props.get("invocation")
        if not inv:
            raise MomoError("unknown-attempt", f"step {step!r} has no PIM run")
        self._require_owner(akey, step_props.get("assignee"), claimant)
        element = f"{inv['process_alias']}/{local}"

        def current() -> tuple[str, dict, dict]:
            frontier = self.process_frontier(inv["process"])
            props = self.plan_node(step)["props"]
            self._require_owner(akey, props.get("assignee"), claimant)
            if props.get("invocation") != inv:
                raise MomoError("stale-attempt", f"{akey}: the step's invocation changed")
            show = self.run_show(inv["process"], inv["run"])
            occ = next((o for o in show["occurrences"] if o["element"] == element), None)
            att = next((a for a in (occ or {}).get("attempts", []) if a["n"] == n), None)
            if occ is None or att is None:
                raise MomoError("unknown-attempt", f"no PIM attempt {n} for {element} in run {inv['run']}")
            if occ["attempts"][-1]["attempt"] != att["attempt"]:
                raise MomoError("stale-attempt", f"{akey}: a newer attempt exists")
            self._require_owner(akey, att.get("actor"), claimant)
            return frontier, occ, att

        _, occ, att = current()
        identity = {
            "run": inv["run"],
            "occurrence": occ["occurrence"],
            "attempt": att["attempt"],
            "claimant": claimant,
        }
        with self._controller_lock(att["attempt"]) as base:
            receipt = base / f"{att['attempt']}.json"
            return self._settle_occ(
                akey, step, n, res, claimant, step_props, inv, element, identity, receipt, current
            )

    def _settle_occ(
        self, akey, step, n, res, claimant, step_props, inv, element, identity, receipt, current
    ) -> dict:
        _, occ, att = current()
        if (occ["occurrence"], att["attempt"]) != (identity["occurrence"], identity["attempt"]):
            raise MomoError("stale-attempt", f"{akey}: the claim changed")
        adir = self.attempt_dir(akey)
        saved = self._read_occ_settlement(akey, receipt, adir)
        if saved is not None:
            if saved["identity"] != identity:
                raise MomoError("stale-attempt", f"{akey}: saved settlement names a different claim")
            if json.dumps(saved["input"], sort_keys=True) != json.dumps(res, sort_keys=True):
                raise MomoError("stale-attempt", f"{akey}: a different result was already prepared")
        else:
            if att["status"] != "running":
                raise MomoError("stale-attempt", f"{akey} is {att['status']}; no saved settlement")
            node, key, spec_dir = self._occ_spec(step, step_props, inv, element, n)
            if key != akey:
                raise MomoError("unknown-attempt", f"{akey} does not name occurrence {key}")
            contract = self._contract(node, spec_dir)
            self._write_result(contract, res)
            checks = self._checks(node, contract)
            kind, payload = self._occ_settlement_payload(res, checks, contract["artifact_dir"])
            saved = {"identity": identity, "input": res, "kind": kind, "payload": payload, "checks": checks}
            try:
                L.atomic_write(receipt, (json.dumps(saved) + "\n").encode())
            except OSError as e:
                raise MomoError("settlement-invalid", f"{akey}: cannot persist settlement: {e}") from e

        with self._step_settlement_lock(step):
            return self._commit_occ_settlement(akey, claimant, inv, identity, saved, current)

    def _commit_occ_settlement(self, akey, claimant, inv, identity, saved, current) -> dict:
        for _ in range(MAX_RACE):
            frontier, occ, att = current()
            if (occ["occurrence"], att["attempt"]) != (identity["occurrence"], identity["attempt"]):
                raise MomoError("stale-attempt", f"{akey}: the claim changed")
            try:
                out = self._process_doc(
                    inv["process"],
                    saved["kind"],
                    occ["occurrence"],
                    attempt=att["attempt"],
                    by=claimant,
                    expected_frontier=frontier,
                    **saved["payload"],
                )["result"]
                if saved["kind"] == "run-complete":
                    decision = "accept"
                elif out.get("replayed"):
                    # Replay returns current occurrence state, which may have changed since
                    # failure. The attempt records whether the original failure exhausted it.
                    decision = "exhausted" if att.get("exhausted") else "retry"
                else:
                    decision = "retry" if out.get("status") == "pending" else "exhausted"
                return {
                    "result": "ok",
                    "attempt": akey,
                    "status": saved["input"]["status"],
                    "checks": saved["checks"],
                    "decision": decision,
                    "pim": out,
                }
            except MomoError as e:
                if not _conflict(e) or e.detail.get("pim", {}).get("contract_code"):
                    raise
        raise MomoError("pim-contended", f"{akey}: the run kept changing; retry the submit")

    def _submit_plan(self, akey, step, n, res, claimant) -> dict:
        def held(props: dict) -> tuple[list[dict], dict]:
            attempts = [dict(a) for a in props.get("momotron_attempts") or []]
            att = next((a for a in attempts if a.get("n") == n), None)
            if att is None:
                raise MomoError("unknown-attempt", f"no attempt {n} on plan step {step!r}")
            if att.get("state") != "running" or props.get("status") != "in_progress":
                raise MomoError(
                    "stale-attempt", f"{akey} is {att.get('state')}; only running attempts take results"
                )
            self._require_owner(akey, att.get("claimant"), claimant)
            self._require_owner(akey, props.get("assignee"), claimant)
            return attempts, att

        props = self.plan_node(step)["props"]
        held(props)
        node, _key, adir = self._plan_spec(step, props, n)
        contract = self._contract(node, adir)
        self._write_result(contract, res)
        checks = self._checks(node, contract)
        failed = [c["name"] for c in checks if not c["passed"]]
        ok = res["status"] == "succeeded" and not failed
        why = (
            None
            if ok
            else ("worker reported failure" if res["status"] != "succeeded" else f"checks failed: {failed}")
        )

        def decide(props: dict) -> tuple[dict, str]:
            attempts, att = held(props)
            att.update(
                summary=res["summary"],
                outputs=res["outputs"],
                artifacts=res["artifacts"],
                artifact_dir=contract["artifact_dir"],
                checks=[{k: c[k] for k in ("name", "exit", "passed")} for c in checks],
            )
            if ok:
                att["state"] = "succeeded"
                return {"set": [f"momotron_attempts={self._prop_value(attempts)}"]}, "accept"
            att.update(state="failed", reason=why)
            # The decision and its status change are one write: a retry (status open) or an
            # exhausted step (status blocked) never sits claimed with a failed attempt.
            if _retry_allowed(props, attempts):
                # A retry is ordinary ready work: release the assignee so PIM's `claim` lets any
                # worker take it.
                return (
                    {
                        "set": [f"momotron_attempts={self._prop_value(attempts)}"],
                        "set_str": ["status=open"],
                        "unset": ["assignee"],
                    },
                    "retry",
                )
            return {
                "set": [f"momotron_attempts={self._prop_value(attempts)}"],
                "set_str": ["status=blocked"],
            }, "exhausted"

        decision = self._update_step(step, decide, claimant)
        if decision == "accept":
            for _ in range(MAX_RACE):
                frontier, _nodes = self.plan_snapshot()
                props = self.plan_node(step)["props"]
                if props.get("status") == "closed":
                    break
                try:
                    self._plan_write("close", step, frontier, reason=f"attempt {n} accepted", by=claimant)
                    break
                except MomoError as e:
                    if not _conflict(e):
                        raise
        out = {
            "result": "ok",
            "attempt": akey,
            "status": res["status"],
            "checks": checks,
            "decision": decision,
        }
        if why:
            out["reason"] = why
        return out

    def _finish_plan_decision(self, step: str, props: dict, claimant: str, frontier: str) -> None:
        """Owner-only: complete a decision whose follow-up write was interrupted."""
        last = (props.get("momotron_attempts") or [])[-1]
        self._plan_write("close", step, frontier, reason=f"attempt {last['n']} accepted", by=claimant)

    # -- recovery -------------------------------------------------------------------------

    def _holder_info(self, step: str, props: dict) -> dict:
        """Who holds a claimed step, its open attempt and since when (for `in-progress`)."""
        info: dict[str, Any] = {
            "step": step,
            "assignee": props.get("assignee"),
            "attempt": None,
            "held_since": None,
        }
        if props.get("process"):
            inv = props.get("invocation")
            info["held_since"] = props.get("held_since") or (inv or {}).get("started_at")
            if inv:
                for o in self.run_show(inv["process"], inv["run"])["occurrences"]:
                    if o["status"] == "running":
                        a = o["attempts"][-1]
                        info.update(
                            attempt=f"{_momo_id(step, inv, o['element'])}#{a['n']}",
                            attempt_holder=a.get("actor"),
                        )
        else:
            att = _open_attempt(props)
            if att:
                info.update(
                    attempt=f"{step}#{att['n']}",
                    attempt_holder=att.get("claimant"),
                    held_since=att.get("at") or props.get("held_since"),
                )
            else:
                info["held_since"] = props.get("held_since")
        if info["held_since"]:
            info["held_seconds"] = max(0, (_now_ms() - int(info["held_since"])) // 1000)
        return info

    def takeover(
        self, step: str, old: str, new: str | None = None, expected_frontier: str | None = None
    ) -> dict:
        """Operator-invoked recovery from a crashed or vanished assignee: move ``step`` from
        ``old`` to ``new``. Refused (``not-holder``) unless ``old`` holds the step's open attempt
        (or, with none open, is its assignee). The winner of concurrent takeovers is decided by
        one frontier-checked plan write *before* anything else is spent; losers re-read and are
        refused. Each takeover is recorded on the step (``:takeovers``).

        * Plan task: that write marks ``old``'s open attempt ``abandoned`` (kept, with
          ``abandoned_by`` / ``reason``; it does not count against the rework budget), assigns
          ``new`` and opens a new attempt for ``new``.
        * Process step: that write reassigns the step; then ``old``'s running PIM attempt is
          failed with reason ``abandoned: takeover by NEW``. PIM has no release verb, so this
          spends one unit of PIM's retry budget; when it is exhausted the occurrence becomes
          ``blocked``, reported here. If the takeover stops between the two writes, the reply
          (or a re-run of the same takeover, which is idempotent) says so.

        With ``expected_frontier`` the plan write uses it exactly once (a stale value is
        ``pim-conflict``, before any write); otherwise it re-reads and retries on conflict."""
        new = new or self.claimant
        if new == old:
            raise MomoError("usage", "takeover needs a different claimant")
        if expected_frontier is not None and self.plan_snapshot()[0] != expected_frontier:
            raise MomoError(
                "pim-conflict",
                f"the plan is no longer at frontier {expected_frontier}",
                pim={"code": "conflict", "exit_code": 4},
            )
        props = self.plan_node(step)["props"]
        out: dict[str, Any] = {"result": "ok", "step": step, "from": old, "claimant": new}
        if props.get("process"):
            out.update(self._takeover_process_step(step, old, new, expected_frontier))
        else:
            out.update(self._takeover_plan_task(step, old, new, expected_frontier))
        return out

    def _holder(self, props: dict) -> str | None:
        att = _open_attempt(props)
        return att.get("claimant") if att else props.get("assignee")

    def _commit_takeover(self, step: str, move, new: str, expected_frontier: str | None):
        if expected_frontier is None:
            return self._update_step(step, move, new)
        kw, info = move(self.plan_node(step)["props"])
        self._plan_write("set", step, expected_frontier, by=new, **kw)
        return info

    def _takeover_record(self, p: dict, old: str, new: str) -> str:
        log = [*(p.get("takeovers") or []), {"from": old, "to": new, "at": _now_ms()}]
        return f"takeovers={self._prop_value(log)}"

    def _takeover_plan_task(self, step: str, old: str, new: str, expected_frontier: str | None) -> dict:
        def move(p: dict) -> tuple[dict, dict]:
            if p.get("status") != "in_progress" or self._holder(p) != old:
                raise MomoError("not-holder", f"step {step!r} is held by {self._holder(p)!r}, not {old!r}")
            attempts = [dict(a) for a in p.get("momotron_attempts") or []]
            info: dict[str, Any] = {}
            for a in attempts:
                if a.get("state") == "running":
                    a.update(state="abandoned", abandoned_by=new, reason=f"takeover by {new}")
                    info["abandoned_attempt"] = f"{step}#{a['n']}"
            att = {"n": len(attempts) + 1, "claimant": new, "state": "running", "at": _now_ms()}
            info["attempt"] = f"{step}#{att['n']}"
            return (
                {
                    "set": [
                        f"momotron_attempts={self._prop_value([*attempts, att])}",
                        self._takeover_record(p, old, new),
                    ],
                    "set_str": [f"assignee={new}"],
                },
                info,
            )

        return self._commit_takeover(step, move, new, expected_frontier)

    def _running_attempt(self, inv: dict | None) -> tuple[dict, dict] | None:
        if not inv:
            return None
        for o in self.run_show(inv["process"], inv["run"])["occurrences"]:
            if o["status"] == "running":
                return o, o["attempts"][-1]
        return None

    def _takeover_process_step(self, step: str, old: str, new: str, expected_frontier: str | None) -> dict:
        def move(p: dict) -> tuple[dict, tuple]:
            if p.get("status") != "in_progress":
                raise MomoError("not-holder", f"step {step!r} is {p.get('status')}, not claimed")
            inv = p.get("invocation")
            running = self._running_attempt(inv)
            holder = running[1].get("actor") if running else p.get("assignee")
            # A re-run of the same takeover (assignee already NEW, OLD's attempt still running)
            # is allowed; anyone else's win is not.
            if holder != old or p.get("assignee") not in (old, new):
                raise MomoError(
                    "not-holder",
                    f"step {step!r} is held by {holder!r} (assignee {p.get('assignee')!r}), not {old!r}",
                )
            return (
                {
                    "set_str": [f"assignee={new}"],
                    "set": [f"held_since={_now_ms()}", self._takeover_record(p, old, new)],
                },
                (inv, running),
            )

        # Once reassigned, the previous worker fails the locked settlement ownership
        # check. The subsequent native abandonment remains recoverable as before.
        with self._step_settlement_lock(step):
            inv, running = self._commit_takeover(step, move, new, expected_frontier)
        info: dict[str, Any] = {"reassigned": True}
        if running is None:
            return info
        o, a = running
        aid = f"{_momo_id(step, inv, o['element'])}#{a['n']}"
        try:
            for _ in range(MAX_RACE):
                frontier = self.process_frontier(inv["process"])
                cur = self._running_attempt(inv)
                if cur is None or cur[1]["attempt"] != a["attempt"]:
                    info["note"] = f"{aid} was already settled; no retry budget spent"
                    return info
                try:
                    r = self._process_doc(
                        inv["process"],
                        "run-fail",
                        o["occurrence"],
                        attempt=a["attempt"],
                        reason=f"abandoned: takeover by {new}",
                        by=new,
                        expected_frontier=frontier,
                    )["result"]
                    break
                except MomoError as e:
                    if not _conflict(e):
                        raise
            else:
                raise MomoError("pim-contended", f"run of {step!r} kept changing")
        except MomoError as e:
            raise MomoError(
                "takeover-incomplete",
                f"step {step!r} was reassigned to {new!r}, but {aid} held by {old!r} was not failed "
                f"({e.code}); re-run the same takeover to finish it",
                step=step,
                attempt=aid,
                cause=e.to_json(),
            ) from None
        info.update(
            abandoned_attempt=aid,
            occurrence_status=r.get("status"),
            cycles=r.get("cycles"),
            max_cycles=r.get("max_cycles"),
        )
        if r.get("status") == "blocked":
            info["blocked"] = True
            info["warning"] = (
                "the takeover spent the last unit of PIM's retry budget: the occurrence is "
                "blocked and needs human recovery (PIM has no release verb)"
            )
        return info

    # -- the driver -----------------------------------------------------------------------

    def run(self, worker=None, claimant: str | None = None, max_steps: int = MAX_STEPS) -> dict:
        """Claim → execute → submit until work needs someone else. ``script`` executors run
        here; agent work goes to ``worker(packet) -> result`` when given, else it is handed
        back (``work-ready``) for the current session to submit."""
        claimant = claimant or self.claimant
        steps = []
        for _ in range(max_steps):
            out = self.next_work(claimant)
            if out["result"] != "work-ready":
                out["steps"] = steps
                return out
            packet = out["packet"]
            ex = packet["node"]["executor"] or {}
            result_path = Path(packet["result_path"])
            if ex.get("kind") == "script":
                self._run_script(packet)
                result = L.read_result_file(result_path)
            elif worker is not None:
                result = worker(packet)
            else:
                out["steps"] = steps
                return out
            sub = self.submit(out["attempt"], result, claimant)
            steps.append({"attempt": out["attempt"], "decision": sub["decision"]})
        raise MomoError("pim-runaway", f"no settled state after {max_steps} steps")

    def _run_script(self, packet: dict) -> None:
        ex = packet["node"]["executor"]
        nd = packet["node"]
        node = R.Node(
            id=nd["id"],
            kind="task",
            title=nd["title"],
            executor=ex,
            params=nd.get("params") or {},
            process=nd.get("process"),
        )
        ctx = self._ctx()
        argv = R.expand_argv(ex["argv"], ctx, node, packet)
        result_path = Path(packet["result_path"])
        try:
            p = subprocess.run(
                argv,
                cwd=packet["working_dir"],
                env=R.script_env(ex.get("env", []), packet),
                capture_output=True,
                text=True,
                timeout=ex.get("timeout", R.SCRIPT_TIMEOUT),
            )
            log, code = (p.stdout + p.stderr)[-4000:], p.returncode
        except subprocess.TimeoutExpired as e:
            log, code = f"timeout after {e.timeout}s", None
        except OSError as e:
            log, code = f"could not launch: {e}", None
        (result_path.parent / "script.log").write_text(log)
        if L.read_result_file(result_path) is None:
            why = "exited 0 without a valid result file" if code == 0 else f"exit {code}"
            L.atomic_write(
                result_path,
                json.dumps(
                    {
                        "status": "failed",
                        "summary": f"script {why}",
                        "outputs": {"exit": code},
                        "artifacts": [],
                    }
                ).encode(),
            )

    # -- status -----------------------------------------------------------------------------

    def _shared_orphans(self, linked: set[str]) -> list[dict]:
        """Scan the mounted process namespaces, regardless of the selected process aliases."""
        namespaces: dict[str, dict] = {}
        process_ids: dict[tuple[str, str], str] = {}
        for pid, entry in self.meta["processes"].items():
            namespace = entry["namespace"]
            namespaces.setdefault(namespace, entry)
            key = f"{entry['mount']}#{entry['alias']}"
            process_ids.setdefault((namespace, key), pid)

        orphans = []
        pim = binding()
        with self._shared_lock():
            try:
                for namespace, entry in namespaces.items():
                    nodes = self._shared_handle(entry).node_list(kind="process-run")["nodes"]
                    for node in nodes:
                        if node["id"] in linked:
                            continue
                        key = node["props"]["process"]
                        orphans.append(
                            {
                                "process": process_ids.get((namespace, key), key),
                                "run": node["id"],
                                "status": node["effective_status"],
                            }
                        )
            except pim.PimError as e:
                raise pim_error(e, "orphan-runs") from None
        return orphans

    def status(self) -> dict:
        steps = []
        linked: dict[str, set[str]] = {pid: set() for pid in self.meta["processes"]}
        abandoned: list[dict] = []
        for n in self.plan_nodes():
            if n["kind"] != "task":
                continue
            props = self.plan_node(n["alias"])["props"]
            row: dict[str, Any] = {"step": n["alias"], "status": n["status"]}
            if props.get("assignee"):
                row["assignee"] = props["assignee"]
            for a in props.get("abandoned_runs") or []:
                linked.setdefault(a["process"], set()).add(a["run"])
                abandoned.append({"step": n["alias"], **a})
            if props.get("invocation"):
                inv = props["invocation"]
                linked.setdefault(inv["process"], set()).add(inv["run"])
                show = self.run_show(inv["process"], inv["run"])
                row["run"] = inv["run"]
                row["run_status"] = show["status"]
                row["occurrences"] = {
                    _momo_id(n["alias"], inv, o["element"]): o["status"] for o in show["occurrences"]
                }
            elif props.get("momotron_attempts"):
                row["attempts"] = [a.get("state") for a in props["momotron_attempts"]]
            steps.append(row)
        if self.shared:
            orphans = self._shared_orphans(set().union(*linked.values()))
        else:
            orphans = []
            for pid in self.meta["processes"]:
                for m in self._process_doc(pid, "show")["nodes"]:
                    if m["kind"] == "process-run" and m["id"] not in linked[pid]:
                        orphans.append({"process": pid, "run": m["id"], "status": m["status"]})
        return {
            "result": "ok",
            "plan_id": self.meta["plan_id"],
            "mode": self.meta["mode"],
            "ready": self.ready_steps(),
            "steps": steps,
            "abandoned_runs": abandoned,
            "orphan_runs": orphans,
        }


def _node(nid: str, props: dict, process: str | None = None, params: dict | None = None) -> R.Node:
    return R.Node(
        id=nid,
        kind="task",
        title=props.get("title", nid),
        description=props.get("description", ""),
        description_asset=props.get("description_asset"),
        executor=props.get("executor"),
        outcomes=props.get("outcomes") or [],
        checks=props.get("checks") or [],
        outputs=props.get("outputs") or [],
        inputs=props.get("inputs") or [],
        process=process,
        params=params or {},
    )


def _parse_attempt(akey: str) -> tuple[str, str, int]:
    """``<step>#<n>`` (plan task) or ``<step>/<element>#<n>`` (process occurrence)."""
    nid, _, n = akey.rpartition("#")
    step, _, local = nid.partition("/")
    if not step or not n.isdigit():
        raise MomoError("unknown-attempt", f"malformed attempt id {akey!r}")
    return step, local, int(n)


def _retry_allowed(props: dict, attempts: list[dict]) -> bool:
    """Plan-level rework budget, as Momotron's runner bounds it (retry while cycles < max_cycles).

    Gap: the issue app has no attempt/rework model, so for plan-level tasks this budget is
    Momotron's, journaled in PIM on the step (``momotron_attempts``). Process tasks use PIM's own
    ``run-fail`` budget."""
    cycles = sum(1 for a in attempts if a.get("state") == "failed")
    return cycles <= (props.get("rework") or {}).get("max_cycles", 1)


def _open_attempt(props: dict) -> dict | None:
    for a in reversed(props.get("momotron_attempts") or []):
        if a.get("state") == "running":
            return a
    return None


def _momo_id(step: str, inv: dict, element: str) -> str:
    return f"{step}/{element.split('/', 1)[1]}"
