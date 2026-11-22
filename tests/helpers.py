"""Shared builders for plan and process documents."""
import copy
import json
from pathlib import Path

import yaml


def process_doc(pid="proc", nodes=None, edges=None, **extra):
    nodes = nodes if nodes is not None else [
        {"id": "start", "type": "start"},
        {"id": "work", "type": "task", "executor": {"kind": "agent", "role": "worker"}},
        {"id": "end", "type": "end"},
    ]
    edges = edges if edges is not None else [{"from": "start", "to": "work"}, {"from": "work", "to": "end"}]
    doc = {"schema_version": 1, "id": pid, "type": "Process", "okf_spec": "MOMOTRON-PROCESS",
           "version": "1.0.0", "title": pid, "nodes": nodes, "edges": edges}
    doc.update(extra)
    return doc


def plan_doc(pid="plan-a", steps=None, **extra):
    steps = steps if steps is not None else [
        {"id": "s1", "title": "first", "type": "task", "executor": {"kind": "agent", "role": "worker"}},
    ]
    doc = {"schema_version": 1, "id": pid, "type": "Plan", "okf_spec": "MOMOTRON-PLAN",
           "title": "A plan", "objective": "Do it", "steps": steps}
    doc.update(extra)
    return copy.deepcopy(doc)


def write_process(dirpath: Path, doc: dict, files: dict | None = None) -> Path:
    dirpath.mkdir(parents=True, exist_ok=True)
    (dirpath / "process.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    for rel, text in (files or {}).items():
        p = dirpath / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return dirpath


def write_json(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return path


REVIEW_PROCESS = process_doc(
    "test-review",
    nodes=[
        {"id": "start", "type": "start"},
        {"id": "check", "type": "task", "executor": {"kind": "agent", "role": "conformance-reviewer"}},
        {"id": "approve", "type": "gate", "outcomes": ["approve", "reject"]},
        {"id": "end", "type": "end"},
    ],
    edges=[{"from": "start", "to": "check"}, {"from": "check", "to": "approve"},
           {"from": "approve", "to": "end", "outcome": "approve"}],
    kind="review",
)


def make_project(tmp_path, monkeypatch, review=REVIEW_PROCESS, processes=None):
    """A project with a test review process and optional extra project processes."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    proj = tmp_path / "proj"
    (proj / ".momotron").mkdir(parents=True)
    write_process(proj / ".momotron/processes" / review["id"], review)
    for doc, files in (processes or []):
        write_process(proj / ".momotron/processes" / doc["id"], doc, files)
    # YAML-engine fixtures: the graph runtime is the default for fresh projects (cutover)
    write_json(proj / ".momotron/config.json", {"review_process": review["id"], "engine": "yaml"})
    return proj


def make_bundle(proj, plan=None, plan_id="plan-a"):
    from momotron_lib import bundle as bmod
    from momotron_lib import config as cfgmod

    cfg = cfgmod.resolve(proj)
    b = bmod.new_bundle(cfg, plan_id, "A plan", "Do it")
    if plan is not None:
        plan = dict(plan, id=plan_id)
        plan.setdefault("review_process", cfg.values["review_process"])
        (b.path / "plan.yaml").write_text(yaml.safe_dump(plan, sort_keys=False))
    return b, cfg


def drive(b, worker, controller=None, max_loops=50, adapter="current"):
    """Run the bundle with the current-session adapter; ``worker(packet) -> result dict``."""
    from momotron_lib import adapters as A
    from momotron_lib import runner as R

    out = None
    for _ in range(max_loops):
        out = A.run(b, adapter=adapter, controller=controller)
        if out["result"] == "work-ready" and out.get("attempt"):
            packet = json.loads(Path(out["packet_path"]).read_text())
            res = worker(packet)
            Path(packet["result_path"]).write_text(json.dumps(res))
            R.submit(b, out["attempt"], res)
            continue
        return out
    raise AssertionError(f"did not settle: {out}")


def ok_worker(packet):
    return {"status": "succeeded", "summary": f"did {packet['node']['id']}", "outputs": {}}


def approve_plan(b, actor="james"):
    from momotron_lib import runner as R

    R.start_review(b, actor)
    out = drive(b, ok_worker)
    assert out["result"] == "blocked-human" and out["gates"], out
    return R.approve(b, actor, "reviewed")
