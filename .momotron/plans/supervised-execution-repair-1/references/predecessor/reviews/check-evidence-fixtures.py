import copy
import json
import subprocess
import sys
import tempfile
from pathlib import Path

checker = Path(__file__).resolve().parents[1] / "plan-assets/check-evidence.py"
with tempfile.TemporaryDirectory() as d:
    root = Path(d)
    artifacts = root / "artifacts"
    artifacts.mkdir()
    (root / "execution").mkdir()
    (artifacts / "check.log").write_text("fixture check output\n")
    auth = {
        "schema": "supervised-live-authorization/1",
        "id": "test-auth",
        "actor": "test-operator",
        "model_id": "test/model",
        "fixture_ids": ["a", "b"],
        "limits": {"prompts": 24, "seconds": 2700, "attempt_seconds": 600},
    }
    budget = {
        "authorization": auth,
        "activated_at": 0,
        "deadline": 2700,
        "reservations": {},
        "child_decisions": [{"gate": "scope", "actor": "test-operator", "evidence": "test"}],
    }
    doc = {
        "schema": "supervised-execution-evidence/2",
        "summary": "synthetic checker fixture",
        "verdict": "PASS",
        "checks": [{"argv": ["fixture-check"], "exit_code": 0, "log": "check.log"}],
        "authorization": "authorization.json",
        "ended_at": 100,
        "elapsed_seconds": 100,
        "violations": [],
        "smoke": {
            "status": "PASS",
            "reason": "fixture",
            "receipt": "smoke.json",
            "final_approval_pending": True,
        },
        "arms": [],
    }
    smoke_ids = ["smoke1", "smoke2", "smoke3"]
    for rid in smoke_ids:
        budget["reservations"][rid] = {"status": "spent"}
    (artifacts / "smoke.json").write_text(
        json.dumps(
            {
                "model_id": "test/model",
                "model_acknowledged": True,
                "child_bundle_digest": "synthetic",
                "final_gate_pending": True,
                "worker_reservations": smoke_ids,
                "child_decisions": budget["child_decisions"],
            }
        )
    )
    for policy in ["fresh-per-attempt", "persistent-group", "bounded-group"]:
        arm = {"policy": policy, "runs": []}
        for fixture in ["a", "b"]:
            run = {
                "fixture_id": fixture,
                "status": "PASS",
                "reason": "fixture",
                "model_id": "test/model",
                "metrics": {
                    m: {"available": False, "reason": "synthetic"}
                    for m in [
                        "milestone_seconds",
                        "context_reconstruction",
                        "tokens",
                        "cost",
                        "interventions",
                    ]
                },
                "nodes": [],
            }
            sessions = []
            for i in range(2):
                rid = f"{policy}-{fixture}-{i}"
                sid = f"{policy}-{fixture}-{0 if policy == 'persistent-group' else i}"
                sessions.append(sid)
                budget["reservations"][rid] = {"status": "spent"}
                receipt = f"{rid}.json"
                (artifacts / receipt).write_text(
                    json.dumps(
                        {
                            "reservation_id": rid,
                            "model_id": "test/model",
                            "model_acknowledged": True,
                            "session_id": sid,
                            "lifecycle_events": [{"kind": "new"}],
                        }
                    )
                )
                run["nodes"].append(
                    {
                        "id": f"n{i}",
                        "reservation_id": rid,
                        "receipt": receipt,
                        "check_exit": 0,
                        "check_log": "check.log",
                    }
                )
            if policy == "bounded-group":
                handoff = f"handoff-{fixture}.json"
                (artifacts / handoff).write_text(
                    json.dumps(
                        {
                            "verified": True,
                            "checkpoint_digest": "synthetic",
                            "predecessor": sessions[0],
                            "successor": sessions[1],
                        }
                    )
                )
                run.update(max_tasks_per_generation=1, handoff=handoff)
            arm["runs"].append(run)
        doc["arms"].append(arm)
    doc["prompt_count"] = len(budget["reservations"])
    budget["attempts"] = {}
    for rid, reservation in budget["reservations"].items():
        reservation["attempt_id"] = rid
        budget["attempts"][rid] = {
            "accounting_complete": True,
            "segments": [{"kind": "active", "start": 0, "end": 5}],
        }
    for index, arm in enumerate(doc["arms"]):
        for run in arm["runs"]:
            run.update(
                fixture_input_digest="synthetic-digest",
                tool_versions={"python": "test"},
                order=index,
                cache_confounds="synthetic test; no live cache",
            )
    packet = {"bundle": str(root), "run": "product"}
    (root / "packet.json").write_text(json.dumps(packet))

    def check(label, change, good):
        candidate = copy.deepcopy(doc)
        a = copy.deepcopy(auth)
        b = copy.deepcopy(budget)
        change(candidate, a, b)
        b["authorization"] = a
        state = {
            "runs": {
                "product": {
                    "nodes": {
                        "evaluation/authorize-live": {
                            "gate": {"actor": a["actor"], "outcome": "approve", "evidence": json.dumps(a)}
                        }
                    }
                }
            },
            "trial_authorizations": {a["id"]: b},
        }
        (root / "execution/state.json").write_text(json.dumps(state))
        (artifacts / "authorization.json").write_text(json.dumps(a))
        (artifacts / "trial.json").write_text(json.dumps(candidate))
        p = subprocess.run(
            [sys.executable, str(checker), "trial", str(artifacts / "trial.json"), str(root / "packet.json")],
            capture_output=True,
            text=True,
        )
        assert (p.returncode == 0) == good, (label, p.stdout, p.stderr)
        print(label + ": expected outcome confirmed")

    check("complete manifest", lambda d, a, b: None, True)
    check("missing fixture", lambda d, a, b: d["arms"][0]["runs"].pop(), False)
    check("wrong model", lambda d, a, b: d["arms"][0]["runs"][0].update(model_id="wrong"), False)
    check(
        "missing receipt", lambda d, a, b: d["arms"][0]["runs"][0]["nodes"][0].update(receipt="absent"), False
    )
    check("lower limit violated", lambda d, a, b: a["limits"].update(prompts=1), False)

    def overrun(d, a, b):
        a["limits"]["prompts"] = 1
        d["verdict"] = "FAIL"
        d["violations"] = ["prompt budget exceeded"]

    check("truthful overrun FAIL retained", overrun, True)
    check("counter mismatch", lambda d, a, b: d.update(prompt_count=0), False)
    check("reset deadline", lambda d, a, b: b.update(deadline=99999), False)
    check(
        "rotation not exercised",
        lambda d, a, b: d["arms"][2]["runs"][0].update(max_tasks_per_generation=2),
        False,
    )
    check("attempt-only lower limit breach", lambda d, a, b: a["limits"].update(attempt_seconds=1), False)

    def attempt_fail(d, a, b):
        a["limits"]["attempt_seconds"] = 1
        d["verdict"] = "FAIL"
        d["violations"] = ["active attempt time exceeded"]

    check("truthful attempt overrun FAIL", attempt_fail, True)

    def suspended(d, a, b):
        a["limits"]["attempt_seconds"] = 1
        for entry in b["attempts"].values():
            entry["segments"] = [
                {"kind": "active", "start": 0, "end": 1},
                {"kind": "suspended", "start": 1, "end": 99},
            ]

    check("suspended time excluded from attempt limit", suspended, True)
    check(
        "unknown attempt duration blocks PASS",
        lambda d, a, b: b["attempts"]["smoke1"].update(accounting_complete=False, reason="lost clock"),
        False,
    )

    def unknown_cost(d, a, b):
        a["limits"]["cost"] = 1
        b.update(cost_available=False, cost_unavailable_reason="provider unavailable")

    check("unknown required cost blocks PASS", unknown_cost, False)

    def failed_cost(d, a, b):
        unknown_cost(d, a, b)
        d.update(verdict="FAIL", violations=["dispatch without required cost telemetry"])

    check("truthful unavailable-cost FAIL", failed_cost, True)
    check(
        "missing metric value",
        lambda d, a, b: d["arms"][0]["runs"][0]["metrics"].update(tokens={"available": True}),
        False,
    )
    check(
        "missing metric reason",
        lambda d, a, b: d["arms"][0]["runs"][0]["metrics"].update(tokens={"available": False}),
        False,
    )
    check(
        "missing fixture metadata", lambda d, a, b: d["arms"][0]["runs"][0].pop("fixture_input_digest"), False
    )
