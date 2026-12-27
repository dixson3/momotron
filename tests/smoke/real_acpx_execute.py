# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Real-ACPX smoke of graph execution through the named controller session.

Not collected by the default run (the file name is not ``test_*.py``) and skipped unless
``MOMOTRON_REAL_ACPX=1``. Run it explicitly:

    MOMOTRON_REAL_ACPX=1 MOMOTRON_PIM_SITE=$HOME/.local/share/pim/releases/a143f3a980f1/pim-py/site \\
      MOMOTRON_PIM_REQUIRE=1 uv run pytest -s -p no:cacheprovider -m real_acpx tests/smoke/real_acpx_execute.py

A tiny plan (one epic, two leaf tasks, ADR hook on the epic from a policy file) is executed
with the normal operator entry ``momotron graph execute --wait``: real ``acpx`` controller and
worker sessions (``--model``, ``--approve-all``). It prints the session names, acpx record ids
and agent session ids, the ordered prompt events, the attempts, the hook run and the guarded
close read from pim, and asserts the epic closed through its guard.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from momotron_lib import graph_execute as X
from momotron_lib import graph_layout as G
from momotron_lib import graph_planning as P
from momotron_lib import graph_policy as Y
from test_graph_layout import ENTRY, _env, no_leaked_owners  # noqa: F401 - owner hygiene
from test_graph_planning import AGENTS, drive

pytestmark = [
    pytest.mark.pim,
    pytest.mark.real_acpx,
    pytest.mark.skipif(os.environ.get("MOMOTRON_REAL_ACPX") != "1", reason="set MOMOTRON_REAL_ACPX=1"),
]

MODEL = os.environ.get("MOMOTRON_REAL_ACPX_MODEL", "claude-opus-5-5")
TIMEOUT = int(os.environ.get("MOMOTRON_REAL_ACPX_TIMEOUT", "600"))

PLAN = """(pim {:format :pim/document :version 1 :role :definition :id "smoke-plan"}
  (namespace work {:app issue}
    (epic e1 {:title "Greeting files"})
    (issue t1 {:title "Write hello.txt" :description "Create hello.txt containing the word hello."
               :acceptance "hello.txt exists and contains hello"})
    (issue t2 {:title "Write world.txt" :description "Create world.txt containing the word world."
               :acceptance "world.txt exists and contains world"})
    (contains c1 e1 t1) (contains c2 e1 t2)))
"""
POLICY = {
    "schema": "momotron-policy/1",
    "rules": [
        {
            "id": "adr-epics",
            "hook": "adr-sync",
            "strength": "should",
            "scope": "repo",
            "select": {"kind": "epic"},
            "params": {"index": "docs/adr/README.md", "adr_dir": "docs/adr"},
            "text": "Sync ADRs at every epic boundary",
            "rationale": "smoke",
        }
    ],
}


def test_real_acpx_controller_session_executes_a_tiny_plan(pim_binding, tmp_path):
    if shutil.which("acpx") is None:
        pytest.skip("acpx is not installed")
    project = tmp_path / "smoke project"
    (project / ".momotron").mkdir(parents=True)
    (project / ".momotron" / "policy.json").write_text(json.dumps(POLICY))
    ws = tmp_path / "workspace"
    (ws / "docs" / "adr").mkdir(parents=True)
    (ws / "docs/adr/0001-first.md").write_text("# 0001 First\n\nStatus: accepted\n")
    (ws / "docs/adr/README.md").write_text("# ADRs\n\n- [0001](0001-first.md)\n")
    pd = G.create_plan(project, "smoke")
    pd.plan_file.write_text(PLAN)
    run = pd.run(G.start(pd, pim_binding)["run_id"])
    with G.open_store(pim_binding, run.plan, run.store_dir) as store:
        pl = P.Planner(run, pim_binding, store)
        assert drive(pl, AGENTS)["state"] == "validated"  # planning doubles; execution is real

        env = _env(tmp_path, Path(pim_binding.__file__).resolve().parents[1])
        env["PATH"] = os.environ["PATH"]
        p = subprocess.run(
            [sys.executable, str(ENTRY), "graph", "execute", str(pd.path), "--controller", "agent", "--run", run.run_id,
             "--workspace", str(ws), "--model", MODEL, "--timeout", str(TIMEOUT), "--wait"],
            capture_output=True, text=True, env=env, timeout=TIMEOUT * 4,
        )  # fmt: skip
        out = json.loads(p.stdout)
        rc = out["receipt"]
        print("\n== sessions")
        for role, s in rc["sessions"].items():
            print(
                f"{role}: {s['name']} record={s['acpx_record_id']} acp={s['acp_session_id']} agent={s['agent_session_id']}"
            )
        print("== prompt events (ordered)")
        for line in (run.path / "sessions" / "prompts.jsonl").read_text().splitlines():
            ev = json.loads(line)
            print(f"{ev['at']} {ev['event']} {ev['role']} {ev['session']} parent={ev['parent']}")
        ctl = X.Controller(pl, ws, None)
        print("== attempts")
        for a in ctl.attempts():
            print(f"{a['owner']} {a['hook']} {a['element']} attempt={a['attempt']} {a['status']}")
        pol = Y.Policy(pl)
        oid = pol._owner_ids()["e1"]
        h = pl._h(pol.plan_ns)
        guard = pl._call("guard-show", h.guard_show, oid)
        node = pl._call("node-show", h.node_show, {"id": oid})["node"]
        print("== hook runs and guarded close (pim)")
        for hk in guard.get("hooks") or []:
            print(
                f"hook {hk.get('hook')} status={hk.get('status')} runs={[r.get('run') for r in hk.get('runs') or []]}"
            )
        print(
            f"e1 status={node.get('effective_status')} closable={guard.get('closable')} seals={len(guard.get('seals') or [])}"
        )
        print("== result", out["result"], "controller exit", rc["exit"])
        assert out["result"] == "completed", out
        assert node.get("effective_status") == "closed"
        assert guard.get("guarded") and all(
            hk.get("status") == "satisfied" for hk in guard.get("hooks") or []
        )
        assert rc["sessions"]["controller"]["name"] != rc["sessions"]["worker"]["name"]
