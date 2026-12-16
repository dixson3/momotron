#!/usr/bin/env -S uv run --script
# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Measure Momotron controller step and observation on actual completed graph runs."""

from __future__ import annotations

import argparse
import inspect
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from unittest.mock import patch


def independent_plan(tasks: int) -> str:
    issues = "\n".join(f'    (issue t{i:03} {{:title "Task {i}"}})' for i in range(tasks))
    links = "\n".join(f"    (contains c{i:03} delivery t{i:03})" for i in range(tasks))
    return (
        '(pim {:format :pim/document :version 1 :role :definition :id "benchmark"}\n'
        '  (namespace work {:app issue}\n    (epic delivery {:title "Deliver independent tasks"})\n'
        f"{issues}\n{links}))\n"
    )


def measure(pim, fn) -> tuple[dict, dict]:
    """Count PIM's physical loads independently of the read queries and elapsed time."""
    queries: Counter[str] = Counter()
    query = pim.ReadSession._query

    def counted(session, name, *args, **kwargs):
        queries[name] += 1
        return query(session, name, *args, **kwargs)

    with tempfile.TemporaryFile(mode="w+b") as stderr, patch.object(pim.ReadSession, "_query", counted):
        saved = os.dup(2)
        try:
            os.dup2(stderr.fileno(), 2)
            old = os.environ.get("PIM_EDN_LOAD_TRACE")
            os.environ["PIM_EDN_LOAD_TRACE"] = "1"
            try:
                began = time.perf_counter()
                result = fn()
                seconds = time.perf_counter() - began
            finally:
                if old is None:
                    os.environ.pop("PIM_EDN_LOAD_TRACE", None)
                else:
                    os.environ["PIM_EDN_LOAD_TRACE"] = old
        finally:
            os.dup2(saved, 2)
            os.close(saved)
        stderr.seek(0)
        loads = Counter(line.split()[-1].decode() for line in stderr if line.startswith(b"pim-edn-load "))
    return {
        "seconds": round(seconds, 4),
        "physical_edn_loads": sum(loads.values()),
        "load_kinds": dict(sorted(loads.items())),
        "session_queries": sum(queries.values()),
        "query_kinds": dict(sorted(queries.items())),
    }, result


def cli_measure(pim, pl, workspace: Path, verb: str) -> dict:
    """Measure a fresh CLI process, including binding and store opening."""
    entry = Path.cwd() / "skills/momotron/scripts/momotron.py"
    args = [sys.executable, str(entry), "graph", verb, str(pl.run.plan.path), "--run", pl.run.run_id]
    if verb == "controller-step":
        args += ["--workspace", str(workspace)]
    env = {
        **os.environ,
        "MOMOTRON_PIM_SITE": str(Path(pim.__file__).resolve().parents[1]),
        "PIM_EDN_LOAD_TRACE": "1",
    }
    began = time.perf_counter()
    completed = subprocess.run(args, env=env, capture_output=True, text=True, check=True, timeout=300)
    seconds = time.perf_counter() - began
    loads = Counter(
        line.split()[-1] for line in completed.stderr.splitlines() if line.startswith("pim-edn-load ")
    )
    try:
        outcome = json.loads(completed.stdout)["result"]
    except (ValueError, KeyError, TypeError) as error:
        raise RuntimeError(f"{verb} returned an invalid result") from error
    assert outcome == ("completed" if verb == "controller-step" else "ok"), outcome
    return {
        "seconds": round(seconds, 4),
        "physical_edn_loads": sum(loads.values()),
        "load_kinds": dict(loads),
    }


def run_independent_tasks(ctl, tasks: int, seq) -> dict:
    """Drive independent owners through the normal work and close routines with a fake worker.

    The generator knows the tasks have no dependencies and dispatches them in alias order.
    This avoids a full readiness scan of every owner for each task while building the store.
    The mid-run and completed measurements use the unmodified controller step and observer.
    """
    from momotron_lib import pim_backend

    ctl.acquire()
    assert ctl.prepare() is None
    aliases = [f"t{i:03}" for i in range(tasks)]
    state = ctl.state()

    def finish(alias):
        with pim_backend.read_scope():
            assert ctl._leaf(alias, state[alias])["action"] == "work"
            assert ctl._leaf(alias, state[alias])["action"] == "closed"

    split = tasks - 10
    for alias in aliases[:split]:
        finish(alias)
    writes_before = seq()
    ctl.worker, worker = None, ctl.worker
    mid_run, decision = measure(ctl.pl.pim, ctl.controller_step)
    assert decision["decision"]["action"] == "dispatch", decision
    mid_run.update(commands_before=writes_before, writes=seq() - writes_before, tasks_remaining=10)
    ctl.worker = worker
    for alias in aliases[split:]:
        finish(alias)
    return mid_run


def benchmark(pim, backend: str, tasks: int | None, lease_seconds: int) -> dict:
    import conftest
    from momotron_lib import graph_execute as execute
    from test_graph_execute import PLAN, Worker
    from test_graph_policy import policy

    with tempfile.TemporaryDirectory(prefix=f"pim-surface-cost-{backend}-") as home:
        tmp = Path(home)
        workspace = inspect.unwrap(conftest.workspace)(tmp)
        fixtures = inspect.unwrap(conftest.setup)(pim, tmp)
        build = next(fixtures)
        try:
            pl = (
                build(PLAN, backend=backend)
                if tasks is None
                else build(independent_plan(tasks), pol=policy(), backend=backend)
            )
            ctl = execute.Controller(pl, workspace, Worker(), ttl=lease_seconds)

            def seq():
                return pl.store.store_identity()["seq"]

            mid_run = run_independent_tasks(ctl, tasks, seq) if tasks is not None else None
            assert ctl.run_loop()["result"] == "completed"
            commands = seq()
            if tasks is not None:
                assert commands >= 1000, commands
            store = pl.run.store_dir
            size = sum(f.stat().st_size for f in store.rglob("*") if f.is_file())
            step, result = measure(pim, ctl.controller_step)
            assert result["result"] == "completed", result
            observe, seen = measure(pim, lambda: execute.observe(pl))
            assert all(owner["closed"] for owner in seen["graph"].values()), seen
            fixtures.close()
            cli_step = cli_measure(pim, pl, workspace, "controller-step")
            cli_observe = cli_measure(pim, pl, workspace, "observe")
            return {
                "backend": backend,
                "tasks": tasks if tasks is not None else 3,
                "benchmark_lease_seconds": lease_seconds,
                "commands": commands,
                "store_bytes": size,
                "controller_step": step,
                "observe": observe,
                "cli_controller_step": cli_step,
                "cli_observe": cli_observe,
                "mid_run_controller_step": mid_run,
            }
        finally:
            fixtures.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("edn", "ladybug"), required=True)
    parser.add_argument("--tasks", type=int, help="generate a large plan with this many independent tasks")
    parser.add_argument(
        "--lease-seconds", type=int, default=60, help="lease used by the in-process benchmark"
    )
    args = parser.parse_args()
    root = Path.cwd()
    sys.path[:0] = [str(root / "skills/momotron/scripts"), str(root / "tests")]
    from momotron_lib import graph_layout

    pim = graph_layout.binding(None)
    start_load = os.getloadavg()
    data = benchmark(pim, args.backend, args.tasks, args.lease_seconds)
    data["conditions"] = {
        "os": platform.platform(),
        "machine": platform.machine(),
        "logical_cpus": os.cpu_count(),
        "load_average_before": start_load,
        "load_average_after": os.getloadavg(),
        "pim_revision": pim.capabilities()["build"]["source_revision"],
    }
    print(json.dumps(data, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
