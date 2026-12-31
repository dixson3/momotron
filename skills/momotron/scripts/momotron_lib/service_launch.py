"""Native service launch authorization. All functions named locked require controller exclusion."""

import os
import platform
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import NoReturn

from . import graph_execute as X
from . import observer_control, observer_shutdown
from . import worker_deadline as W
from .errors import MomoError
from .supervision import read_object, state_for


def reject(reason) -> NoReturn:
    raise MomoError("service-fenced", reason)


def environment(run, spec):
    from .verbs_service import identity

    home = run.path / "service-home"
    home.mkdir(mode=0o700, exist_ok=True)
    if home.is_symlink() or home.stat().st_uid != os.getuid() or home.stat().st_mode & 0o077:
        reject("invalid service home")
    executable = Path(spec["executable"])
    site = spec["pins"]["pim_site"]
    if identity(site[0]) != site:
        reject("PIM site changed")
    uv = shutil.which("uv")
    if not uv:
        reject("uv runtime missing")
    result = dict(
        HOME=str(home),
        PATH=os.pathsep.join(
            [
                str(executable.parent),
                str(Path(sys.executable).parent),
                str(Path(uv).parent),
                "/usr/bin",
                "/bin",
            ]
        ),
        LANG="C.UTF-8",
        PYTHONNOUSERSITE="1",
        UV_OFFLINE="1",
        MOMOTRON_PIM_SITE=site[0],
    )
    for name, pin in spec["credential_references"].items():
        if (
            not name.endswith("_FILE")
            or name.startswith(("PYTHON", "LD_", "MOMOTRON_", "UV_", "GIT_"))
            or name in result
            or identity(pin[0]) != pin
        ):
            reject("unapproved credential reference")
        result[name] = pin[0]
    return result


def authority_locked(run, ticket, *, receipt=None, handoff=False):
    from .service_policy import scope
    from .verbs_service import check_binding, identity

    state = state_for(run)
    if not state or state["desired"] == "removed":
        previous = X._controller_doc(run, allow_stopped=True).get("native") or {}
        if ticket or (not state and previous.get("service_ticket")):
            reject("registration missing")
        return
    if not ticket:
        reject("registered run requires service launch")
    control = observer_control.control(run)
    intent = state.get("reservation") or {}
    if (
        state["desired"] != "running"
        or control.get("stop")
        or control.get("sealed")
        or ticket["scope"] != scope(state, control)
        or state.get("escalation")
    ):
        reject("obsolete authorization")
    if not (handoff and state.get("launch_id") == ticket["launch_id"]):
        if (
            intent != ticket
            or intent["phase"] != "starting"
            or ticket["launch_id"] != "native-" + ticket["id"]
        ):
            reject("reservation mismatch")
    root = Path(state["registry"][0])
    if identity(root) != state["registry"]:
        reject("registry changed")
    with closing(
        sqlite3.connect((root / "registry.sqlite").as_uri() + "?mode=ro", uri=True, timeout=0.1)
    ) as db:
        row = db.execute("SELECT path,spec,status FROM registry WHERE id=?", (state["id"],)).fetchone()
    if not row or row[0] != str(run.path) or read_object(row[1]) != state["spec"] or row[2] != "active":
        reject("inactive registration")
    startup_id = ticket["launch_id"] if receipt else None
    if check_binding(state["spec"], observing=True, startup_id=startup_id) != state["spec"]["pins"]:
        reject("binding changed")
    if receipt:
        proof = X._read(run.path / "controller" / ticket["launch_id"] / "receipt.json")
        if (
            receipt != proof
            or receipt.get("service_ticket") != ticket
            or receipt.get("deadline", 0) <= time.time()
            or receipt["launch_id"] != ticket["launch_id"]
            or receipt["host"] != platform.node()
            or receipt["boot"] != W.boot()
            or receipt["pid"] != os.getpid()
            or W.process_identity(os.getpid()) != receipt["tick"]
            or receipt["owner"] != ticket["owner"]
            or receipt["control_generation"] != control["generation"]
        ):
            reject("child identity changed")
    else:
        doc = X._controller_doc(run)
        native = doc.get("native") or {}
        if native.get("launch_id") != ticket["predecessor"]:
            reject("predecessor changed")
        if native and (
            native.get("boot") != W.boot()
            or native.get("host") != platform.node()
            or W.process_state(native.get("pid"), native.get("tick")) != "dead"
        ):
            reject("controller ownership unresolved")
        groups = observer_shutdown.inspect(run, control["generation"] + 1)
        if groups["live"] or groups["unknown"]:
            reject("child ownership unresolved")
        X.guard_dispatch(run, doc)
    return state["spec"]


def isolate_probe(spec):
    """Set the project context once, only inside a dedicated probe process."""
    from multiprocessing import parent_process
    from types import SimpleNamespace

    from .verbs_service import identity

    if parent_process() is None:
        reject("project isolation requires a disposable process")
    run_pin = spec["pins"]["paths"][4]
    root = Path(run_pin[0])
    if identity(root) != run_pin or identity(spec["project"]) != spec["pins"]["paths"][0]:
        reject("project or run was replaced")
    private = environment(SimpleNamespace(path=root), spec)
    # The scheduler never imports a store. A fork inheriting a different binding fails closed.
    bound = sys.modules.get("pim")
    if bound and (
        not bound.__file__ or identity(Path(bound.__file__).resolve().parents[1]) != spec["pins"]["pim_site"]
    ):
        reject("unexpected inherited store binding")
    os.chdir(spec["project"])
    os.environ.clear()
    os.environ.update(private)


def perform(sample, deadline):
    """Invoked only inside the disposable, single-project scheduler child."""
    from . import config, graph_planning
    from . import graph_layout as G
    from . import service_policy as policy

    binding = sample["binding"]
    cfg = config.resolve(binding["project"])
    run = G.locate(cfg, binding["plan"]).run(binding["run"])
    state = state_for(run)
    if not state or state["id"] != sample["registration"] or state["generation"] != sample["generation"]:
        return
    rid = state["id"]
    intent = state.get("reservation")
    if intent and intent["phase"] == "starting":
        policy.reconcile(run, rid)
        return
    if not intent:
        decision = policy.observation_action(sample, deadline)
        if decision.get("action") != "reserved":
            return
        # start_reserved rechecks this exact ID under the lock. Never follow a replacement.
        intent = decision
    if time.monotonic() < intent["ready_at"] or time.monotonic() >= deadline:
        return
    spec = state["spec"]
    workspace = Path(spec["workspace"])
    pim = G.binding(cfg.values)

    def launch(ticket):
        with G.open_run_store(pim, run) as store:
            planner = graph_planning.Planner(run, pim, store)
            planner.control_generation = ticket["scope"][2]
            sessions = X.Sessions(
                run, agent=spec["acpx_agent"], model=spec["model"], cwd=workspace, exe=spec["executable"]
            )
            X.launch_controller(
                planner,
                sessions,
                workspace,
                controller="native",
                timeout=spec["timeout"],
                require_linked_worktree=spec["require_linked_worktree"],
                service_ticket=ticket,
            )

    try:
        policy.start_reserved(run, rid, intent["id"], lambda *_: time.monotonic() < deadline, launch)
    finally:
        # A caller timeout can race a successful claim. Only the exact persisted
        # receipt can consume a wake, including when the launcher raised.
        policy.reconcile(run, rid)


def check_handoff(run, attempt):
    from .supervision import require_effect, worker_scope
    from .verbs_service import check_binding, identity

    state = state_for(run)
    doc = X._controller_doc(run)
    if not state or state["desired"] == "removed":
        if (doc.get("native") or {}).get("service_ticket"):
            reject("worker registration lost")
        return
    require_effect(run, attempt)
    native = doc.get("native") or {}
    claim = doc.get("lease") or {}
    scope = worker_scope(state, native, native.get("control_generation"))
    if (
        not native.get("ready")
        or native.get("phase") != "running"
        or native.get("pid") != os.getpid()
        or native.get("host") != platform.node()
        or native.get("boot") != W.boot()
        or native.get("tick") != W.process_identity(os.getpid())
        or not native.get("token")
        or claim.get("token") != native["token"]
        or claim.get("owner") != native["owner"]
        or claim.get("expires", 0) <= time.time()
    ):
        reject("worker launch authority changed")
    root = Path(state["registry"][0])
    if identity(root) != state["registry"]:
        reject("worker registry changed")
    with closing(
        sqlite3.connect((root / "registry.sqlite").as_uri() + "?mode=ro", uri=True, timeout=0.1)
    ) as db:
        row = db.execute("SELECT path,spec,status FROM registry WHERE id=?", (state["id"],)).fetchone()
    if not row or row[0] != str(run.path) or row[2] != "active" or read_object(row[1]) != state["spec"]:
        reject("worker registration missing")
    if check_binding(state["spec"]) != state["spec"]["pins"]:
        reject("worker binding changed")
    return scope
