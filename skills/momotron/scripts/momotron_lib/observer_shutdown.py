# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Private spawn receipts. Only verified pidfds may receive a shutdown signal."""

import contextlib
import json
import os
import platform
import signal
import time
import uuid
import weakref
from datetime import UTC, datetime

from . import ledger
from . import worker_deadline as W

# Hold no child alive for the sake of monitoring. Only the spawning interpreter
# can wait through the original Popen object without stealing another caller's exit.
_children = weakref.WeakValueDictionary()


def _save(root, entry):
    path = root / "owned" / (entry["launch"] + ".json")
    ledger.atomic_write(path, json.dumps(entry).encode(), durable=True)


def intent(root, generation, role, turn=None) -> dict:
    directory = root / "owned"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("redirected process inventory")
    meta = W._read_mapping(root / "run.json")
    entry = dict(
        run=root.name,
        run_path=str(root.resolve(strict=True)),
        store_uuid=meta["store"]["store_uuid"],
        generation=generation,
        role=role,
        turn=turn,
        launch=uuid.uuid4().hex,
        host=platform.node(),
        boot=W.boot(),
        phase="intent",
    )
    _save(root, entry)
    return entry


def spawned(root, entry, pid):
    tick = W.process_identity(pid)
    entry.update(pid=pid, tick=tick, phase="spawned" if tick else "unknown")
    _save(root, entry)
    return entry


def launch(run, role, start, turn=None):
    """Called under the run lock. An interrupted launch leaves an unresolved intent."""
    from .observer_control import capture_generation

    generation = capture_generation(run)
    if not generation:
        return start()
    entry = intent(run.path, generation, role, turn)
    try:
        child = start()
    except OSError:
        entry.update(phase="unstarted")
        _save(run.path, entry)
        raise
    spawned(run.path, entry, child.pid)
    if hasattr(child, "poll"):
        _children[entry["launch"]] = child
    return child


@contextlib.contextmanager
def dispatcher(run, attempt, generation):
    """A CLI caller can own a dispatch scope without surrendering its process."""
    from . import graph_execute as X
    from .observer_control import check_generation

    entry = None
    with X._controller_lock(run):
        check_generation(run, generation)
        if generation:
            entry = intent(run.path, generation, "dispatcher", attempt)
            spawned(run.path, entry, os.getpid())
    try:
        yield
    finally:
        if entry is not None:
            entry.update(phase="joined")
            _save(run.path, entry)


def _bound(entry, run):
    launch = entry.get("launch")
    return (
        isinstance(launch, str)
        and len(launch) == 32
        and all(c in "0123456789abcdef" for c in launch)
        and entry.get("run") == run.run_id
        and entry.get("run_path") == str(run.path.resolve())
        and entry.get("store_uuid") == run.meta["store"]["store_uuid"]
    )


def _state(entry, run, generation):
    if (
        not _bound(entry, run)
        or entry.get("host") != platform.node()
        or not entry.get("boot")
        or entry["boot"] != W.boot()
        or type(entry.get("generation")) is not int
        or not 0 < entry["generation"] < generation
    ):
        return "unknown"
    if entry.get("phase") in ("unstarted", "joined"):
        return "gone"
    pid = entry.get("pid")
    if (
        entry.get("phase") != "spawned"
        or type(pid) is not int
        or pid <= 1
        or type(entry.get("tick")) is not int
        or entry["tick"] <= 0
    ):
        return "unknown"
    return {"dead": "gone", "live": "live"}.get(W.process_state(pid, entry["tick"]), "unknown")


def _signal(entry, run, generation, sig):
    if not _bound(entry, run) or entry.get("role") not in {
        "controller-prompt",
        "native-controller",
        "waiter",
        "adapter",
        "watch-probe",
        "formatter",
        "verification",
        "tool",
        "poller",
    }:
        return False
    if entry.get("pid") in (os.getpid(), os.getppid()):
        return False
    if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        return False
    try:
        with os.fdopen(os.pidfd_open(entry["pid"]), "rb", buffering=0) as handle:
            path = run.path / "owned" / (entry["launch"] + ".json")
            if (
                path.parent.is_symlink()
                or W._read_mapping(path, 16384) != entry
                or _state(entry, run, generation) != "live"
            ):
                return False
            signal.pidfd_send_signal(handle.fileno(), sig)
            return True
    except (OSError, ValueError, OverflowError):
        return False


def inventory(run, generation):
    directory = run.path / "owned"
    records = {}
    if directory.is_symlink():
        return {"inventory": {}}
    for path in directory.glob("*.json"):
        try:
            doc = json.loads(W.read_record(path, 16384))
            if not isinstance(doc, dict) or doc.get("launch") != path.stem or not _bound(doc, run):
                raise ValueError("invalid receipt")
            records[path.stem] = doc
        except (OSError, ValueError, RecursionError):
            records[path.stem] = {}
    return records


def inspect(run, generation):
    groups: dict = {"gone": [], "live": [], "unknown": []}
    for key, entry in inventory(run, generation).items():
        groups[_state(entry, run, generation)].append(key)
    return groups


def reconcile_lease(run, report):
    """Retire only a lease matching a directly observed, now gone launch."""
    from . import graph_execute as X

    doc = X._controller_doc(run, allow_stopped=True)
    records = inventory(run, report["generation"])
    for name in ("prompt", "native"):
        launch_doc = doc.get(name) or {}
        if (
            not launch_doc
            or launch_doc.get("exit") is not None
            or launch_doc.get("phase") in ("completed", "failed")
        ):
            continue
        if not any(
            row.get("phase") == "spawned"
            and row.get("pid") == launch_doc.get("pid")
            and row.get("tick") == launch_doc.get("tick")
            and row.get("boot") == launch_doc.get("boot")
            and row.get("host") == launch_doc.get("host")
            for row in records.values()
        ):
            report["unknown"].append(name + "-launch")
            report["complete"] = False
    lease = doc.get("lease") or {}
    if not lease:
        return
    matches = [
        key
        for key, row in records.items()
        if row.get("phase") == "spawned"
        and row.get("pid") == lease.get("pid")
        and row.get("tick") == lease.get("tick")
        and row.get("host") == lease.get("host")
        and row.get("generation") == lease.get("control_generation")
    ]
    if len(matches) == 1 and matches[0] in report["gone"]:
        doc.update(lease=None, token=doc.get("token", 0) + 1)
        X._write_controller_doc(run, doc)
    elif not matches:
        report["unknown"].append("controller-lease")
        report["complete"] = False


def cleanup(run, generation, grace=0.25, *, hard=True):
    for sig in ((signal.SIGTERM, signal.SIGKILL) if hard else (signal.SIGTERM,)):
        records = inventory(run, generation)
        for entry in records.values():
            # The foreground timer may share the caller's interpreter. Its fenced loop
            # observes the revoked lease and joins its probe cooperatively.
            if (
                entry.get("role") not in ("watchdog", "dispatcher", "turn-poller")
                and _state(entry, run, generation) == "live"
            ):
                _signal(entry, run, generation, sig)
        until = time.monotonic() + grace
        while time.monotonic() < until and inspect(run, generation)["live"]:
            time.sleep(0.01)
    groups = inspect(run, generation)
    for key in groups["gone"]:
        child = _children.get(key)
        if child is not None:
            child.poll()
    groups.update(
        complete=not groups["live"] and not groups["unknown"],
        checked_at=datetime.now(UTC).isoformat(),
        generation=generation,
    )
    return groups
