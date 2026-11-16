"""Shared drivers for the PIM-backend tests: the same plan and worker under both backends."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import yaml
from conftest import SKILL
from helpers import approve_plan, drive, make_bundle, make_project, plan_doc, process_doc, write_process

RESEARCH = SKILL / "processes" / "research"
PLAN_YAML = RESEARCH / "examples" / "plan-with-research.yaml"
PLAN_EDN = RESEARCH / "examples" / "plan-with-research.edn"
PROCESS_YAML = RESEARCH / "process.yaml"
PROCESS_EDN = RESEARCH / "process.edn"

REPORT = "Answer [1], [2] and [3].\n\n## Sources\n- [1] a\n- [2] b\n- [3] c\n"


class Worker:
    """A deterministic fake agent: only the packet decides what it does. Behaviour knobs:

    route      — critique's outputs.route ("accept", "refine" or None for the gateway default)
    fail       — {node_id: number of leading attempts that report failure}
    no_report  — number of leading package attempts that skip report.md (checks fail)
    no_decision — number of leading decide attempts that skip decision.md (checks fail)
    """

    def __init__(self, route="accept", fail=None, no_report=0, no_decision=0):
        self.route = route
        self.fail = dict(fail or {})
        self.no_report = no_report
        self.no_decision = no_decision
        self.seen: list[str] = []
        self.packets: list[dict] = []

    def __call__(self, p: dict) -> dict:
        nid = p["node"]["id"]
        self.seen.append(nid)
        self.packets.append(p)
        art = Path(p["artifact_dir"])
        n = self.seen.count(nid)
        local = nid.rsplit("/", 1)[-1]  # the element, whatever step invoked the process
        if n <= self.fail.get(nid, 0):
            return {"status": "failed", "summary": f"{nid} failed (attempt {n})"}
        if local == "critique":
            outputs = {"route": self.route} if self.route else {}
            return {"status": "succeeded", "summary": "critiqued", "outputs": outputs}
        if local == "package":
            if n > self.no_report:
                (art / "report.md").write_text(REPORT)
            return {"status": "succeeded", "outputs": {"report": "report.md"}, "artifacts": ["report.md"]}
        if nid == "decide":
            if n > self.no_decision:
                (art / "decision.md").write_text("Engine X, per the report.\n")
            return {"status": "succeeded", "summary": "decided"}
        return {"status": "succeeded", "summary": f"did {nid}", "outputs": {"node": nid}}


def yaml_plan(steps=None) -> dict:
    plan = yaml.safe_load(PLAN_YAML.read_text()) if steps is None else plan_doc("example-research-plan", steps)
    plan = copy.deepcopy(plan)
    plan["review_process"] = "test-review"  # the catalog review needs real reviewer scripts
    return plan


def run_yaml(tmp_path, monkeypatch, worker, plan=None, processes=None):
    """The default YAML path: freeze, approve through the test review, drive the product run."""
    from momotron_lib import bundle as bmod

    proj = make_project(tmp_path / "yaml", monkeypatch, processes=processes)
    b, cfg = make_bundle(proj, plan or yaml_plan(), plan_id="example-research-plan")
    bmod.freeze(b, cfg)
    approve_plan(b)
    worker.seen.clear()
    out = drive(b, worker, max_loops=80)
    state = json.loads((b.path / "execution" / "state.json").read_text())
    return out, state["runs"]["product"], b


def run_pim(tmp_path, worker, plan_edn=PLAN_EDN, process_dirs=None):
    from momotron_lib import pim_backend as PB

    ws = PB.Workspace.create(plan_edn, tmp_path / "pimws", process_dirs=process_dirs or {"research": RESEARCH})
    out = ws.run(worker)
    return out, ws


def yaml_states(run: dict) -> dict:
    return {nid: n["state"] for nid, n in run["nodes"].items()}


def yaml_attempts(run: dict) -> dict:
    return {nid: len(n["attempts"]) for nid, n in run["nodes"].items() if n["attempts"]}


PLAN_STATE = {"closed": "succeeded", "blocked": "blocked", "open": "pending", "in_progress": "running"}


def pim_states(ws) -> dict:
    """Momotron-named node states from PIM: occurrences of process steps, plan task status."""
    out = {}
    for row in ws.status()["steps"]:
        if "occurrences" in row:
            out.update(row["occurrences"])
        else:
            out[row["step"]] = PLAN_STATE[row["status"]]
    return out


def pim_attempts(ws) -> dict:
    out = {}
    for n in ws.plan_nodes():
        if n["kind"] != "task":
            continue
        props = ws.plan_node(n["alias"])["props"]
        inv = props.get("invocation")
        if inv:
            for o in ws.run_show(inv["process"], inv["run"])["occurrences"]:
                if o["attempts"]:
                    out[f"{n['alias']}/{o['element'].split('/', 1)[1]}"] = len(o["attempts"])
        elif props.get("momotron_attempts"):
            out[n["alias"]] = len(props["momotron_attempts"])
    return out


def write_edn_process(dirpath: Path, doc: dict) -> Path:
    """A YAML process plus its converted process.edn (both backends can load the directory)."""
    from momotron_lib.pim_convert import process_to_edn, require_no_gaps

    write_process(dirpath, doc)
    text, gaps, _ = process_to_edn(doc)
    require_no_gaps(gaps, doc["id"])
    (dirpath / "process.edn").write_text(text)
    return dirpath


def strip_at(attempts: list[dict]) -> list[dict]:
    return [{k: v for k, v in a.items() if k != "at"} for a in attempts]


def assert_busy(out: dict, steps: list[str], claimant: str) -> None:
    """An `in-progress` reply: the busy steps, the effective claimant and a visible holder."""
    assert (out["result"], out["running"], out["claimant"]) == ("in-progress", steps, claimant), out
    assert [h["step"] for h in out["holders"]] == steps
    for h in out["holders"]:
        assert h["assignee"] and h["assignee"] != claimant
    assert "--claimant" in out["hint"] and "takeover" in out["hint"]


__all__ = ["process_doc", "Worker", "assert_busy", "strip_at"]
