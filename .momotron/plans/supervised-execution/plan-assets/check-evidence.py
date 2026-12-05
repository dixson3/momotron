"""Frozen evidence checks. Runner records remain authoritative; narrative is not proof."""

import json
import sys
from pathlib import Path


def require(condition, message):
    if not condition:
        raise ValueError(message)


def parse(text):
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ValueError(f"Invalid JSON evidence: {exc}") from exc


def load(path):
    try:
        return parse(Path(path).read_text())
    except OSError as exc:
        raise ValueError(f"Cannot read evidence: {exc}") from exc


def local(root, name):
    require(isinstance(name, str) and name, "missing local evidence reference")
    path = (root / name).resolve()
    require(path.is_relative_to(root) and path.is_file(), "missing or escaping evidence file")
    return path


def main():
    mode, filename, *extra = sys.argv[1:]
    path = Path(filename).resolve()
    root = path.parent
    doc = load(path)
    require(isinstance(doc, dict) and doc.get("schema") == "supervised-execution-evidence/2", "wrong schema")
    require(isinstance(doc.get("summary"), str) and doc["summary"].strip(), "missing summary")
    checks = doc.get("checks", [])
    if not isinstance(checks, list) or not checks:
        raise ValueError("missing executed checks")
    for check in checks:
        require(
            isinstance(check, dict) and isinstance(check.get("argv"), list) and check["argv"], "bad check"
        )
        require(type(check.get("exit_code")) is int, "missing actual exit code")
        local(root, check.get("log"))
    if mode == "review":
        require(doc.get("verdict") == "PASS", "independent review did not pass")
        require(all(c["exit_code"] == 0 for c in checks), "review check failed")
        require(doc.get("independent_session") is True, "review must be independent")
        require(isinstance(doc.get("findings"), list), "missing findings")
        require(
            all(isinstance(f, dict) and f.get("severity") in ("low", "info") for f in doc["findings"]),
            "unresolved medium/high finding",
        )
    elif mode == "trial":
        require(len(extra) == 1, "trial validation requires canonical packet path")
        packet = load(extra[0])
        state = load(Path(packet["bundle"]) / "execution/state.json")
        auth = load(local(root, doc.get("authorization")))
        require(auth.get("schema") == "supervised-live-authorization/1", "wrong authorization schema")
        gate = state["runs"][packet["run"]]["nodes"]["evaluation/authorize-live"].get("gate", {})
        require(gate.get("outcome") == "approve", "live authorization gate was not approved")
        require(parse(gate["evidence"]) == auth, "authorization differs from actual gate evidence")
        require(gate.get("actor") == auth.get("actor") and auth.get("id"), "authorization actor/id mismatch")
        limits = auth["limits"]
        require(type(limits["prompts"]) is int and 0 < limits["prompts"] <= 24, "invalid prompt limit")
        require(0 < limits["seconds"] <= 2700 and 0 < limits["attempt_seconds"] <= 600, "invalid time limit")
        fixture_ids = auth["fixture_ids"]
        require(len(fixture_ids) == 2 and len(set(fixture_ids)) == 2, "need two distinct approved fixtures")
        require(auth.get("model_id"), "missing approved model")
        budget = state.get("trial_authorizations", {}).get(auth["id"])
        require(isinstance(budget, dict) and budget.get("authorization") == auth, "missing runner budget")
        reservations = budget["reservations"]
        require(isinstance(reservations, dict), "invalid reservation ledger")
        require(
            doc.get("prompt_count") == len(reservations), "prompt total differs from durable reservations"
        )
        require(doc.get("ended_at") >= budget["activated_at"], "invalid end time")
        require(doc.get("elapsed_seconds") == doc["ended_at"] - budget["activated_at"], "elapsed mismatch")
        require(budget["deadline"] == budget["activated_at"] + limits["seconds"], "deadline was reset")
        require(doc.get("verdict") in ("PASS", "FAIL", "INCONCLUSIVE"), "invalid trial verdict")
        within = len(reservations) <= limits["prompts"] and doc["ended_at"] <= budget["deadline"]
        if limits.get("cost") is not None:
            if budget.get("cost_available") is True:
                within = within and budget["cost_total"] <= limits["cost"]
            elif reservations:
                require(budget.get("cost_unavailable_reason"), "missing cost telemetry failure reason")
                within = False
        attempts = budget.get("attempts", {})
        require(isinstance(attempts, dict), "invalid attempt accounting")
        accounting_known = True
        for reservation in reservations.values():
            attempt = attempts.get(reservation.get("attempt_id"))
            require(isinstance(attempt, dict), "reservation lacks attempt accounting record")
            if attempt.get("accounting_complete") is not True:
                require(attempt.get("reason"), "unknown attempt accounting needs a reason")
                accounting_known = False
                continue
            active_seconds = 0
            previous_end = budget["activated_at"]
            require(isinstance(attempt.get("segments"), list), "missing attempt activity segments")
            for segment in attempt["segments"]:
                require(segment.get("kind") in ("active", "suspended"), "invalid attempt segment")
                require(
                    previous_end <= segment["start"] <= segment["end"] <= doc["ended_at"],
                    "invalid or overlapping attempt interval",
                )
                if segment["kind"] == "active":
                    active_seconds += segment["end"] - segment["start"]
                previous_end = segment["end"]
            within = within and active_seconds <= limits["attempt_seconds"]
        require(isinstance(doc.get("violations"), list), "missing violation records")
        if not within:
            require(
                doc["verdict"] == "FAIL" and doc["violations"],
                "budget breach must remain truthful FAIL evidence",
            )
        require(accounting_known or doc["verdict"] != "PASS", "PASS requires known per-attempt active time")
        smoke = doc["smoke"]
        require(
            smoke.get("status") in ("PASS", "FAIL", "INCONCLUSIVE", "NOT_RUN") and smoke.get("reason"),
            "missing smoke outcome/reason",
        )
        if smoke["status"] == "PASS":
            smoke_receipt = load(local(root, smoke.get("receipt")))
            require(smoke.get("final_approval_pending") is True, "smoke must stop before approval")
            require(
                smoke_receipt.get("model_id") == auth["model_id"]
                and smoke_receipt.get("model_acknowledged") is True,
                "smoke model not acknowledged",
            )
            require(
                smoke_receipt.get("child_bundle_digest") and smoke_receipt.get("final_gate_pending") is True,
                "missing child smoke identity/waiting gate",
            )
            smoke_dispatches = smoke_receipt.get("worker_reservations", [])
            require(
                len(smoke_dispatches) >= 3
                and len(set(smoke_dispatches)) == len(smoke_dispatches)
                and all(r in reservations for r in smoke_dispatches),
                "missing smoke dispatch reservations",
            )
            require(
                budget.get("child_decisions")
                and smoke_receipt.get("child_decisions") == budget["child_decisions"],
                "smoke decisions differ from runner-mediated operator evidence",
            )
        else:
            smoke_dispatches = []
        arms = doc["arms"]
        policies = {"fresh-per-attempt", "persistent-group", "bounded-group"}
        require(len(arms) == 3 and {a.get("policy") for a in arms} == policies, "wrong policy arms")
        seen_dispatches = set(smoke_dispatches)
        for arm in arms:
            runs = arm["runs"]
            require(
                len(runs) == 2 and {r.get("fixture_id") for r in runs} == set(fixture_ids),
                "missing fixture runs",
            )
            for run in runs:
                require(
                    run.get("status") in ("PASS", "FAIL", "INCONCLUSIVE", "NOT_RUN") and run.get("reason"),
                    "missing run disposition",
                )
                if run["status"] != "PASS":
                    continue
                require(run.get("model_id") == auth["model_id"], "unacknowledged/wrong model")
                require(
                    run.get("fixture_input_digest")
                    and isinstance(run.get("tool_versions"), dict)
                    and run["tool_versions"],
                    "missing fixture/tool metadata",
                )
                require(
                    type(run.get("order")) is int
                    and run["order"] >= 0
                    and isinstance(run.get("cache_confounds"), str)
                    and run["cache_confounds"].strip(),
                    "missing order/cache metadata",
                )
                metrics = run["metrics"]
                for metric in (
                    "milestone_seconds",
                    "context_reconstruction",
                    "tokens",
                    "cost",
                    "interventions",
                ):
                    require(
                        metric in metrics and type(metrics[metric].get("available")) is bool,
                        "missing metric availability",
                    )
                    if metrics[metric]["available"]:
                        require(metrics[metric].get("value") is not None, "available metric lacks value")
                    else:
                        require(
                            isinstance(metrics[metric].get("reason"), str)
                            and metrics[metric]["reason"].strip(),
                            "unavailable metric lacks reason",
                        )
                nodes = run["nodes"]
                require(
                    len(nodes) >= 2 and len({n["id"] for n in nodes}) == len(nodes), "need distinct nodes"
                )
                sessions = set()
                for node in nodes:
                    require(node["reservation_id"] in reservations, "missing durable dispatch reservation")
                    require(
                        node["reservation_id"] not in seen_dispatches, "dispatch reused across fixture nodes"
                    )
                    seen_dispatches.add(node["reservation_id"])
                    receipt = load(local(root, node.get("receipt")))
                    require(
                        receipt.get("model_id") == auth["model_id"]
                        and receipt.get("model_acknowledged") is True,
                        "missing model acknowledgement",
                    )
                    require(
                        receipt.get("reservation_id") == node["reservation_id"],
                        "receipt reservation mismatch",
                    )
                    require(
                        receipt.get("session_id") and receipt.get("lifecycle_events"),
                        "missing session/lifecycle",
                    )
                    require(node.get("check_exit") == 0, "fixture acceptance failed")
                    local(root, node.get("check_log"))
                    sessions.add(receipt["session_id"])
                if arm["policy"] == "persistent-group":
                    require(len(sessions) == 1, "persistent arm did not reuse a session")
                else:
                    require(len(sessions) >= 2, "fresh/bounded arm needs distinct sessions")
                if arm["policy"] == "bounded-group":
                    require(run.get("max_tasks_per_generation") == 1, "bounded fallback not exercised")
                    handoff = load(local(root, run.get("handoff")))
                    require(
                        handoff.get("verified") is True and handoff.get("checkpoint_digest"),
                        "unverified handoff",
                    )
                    require(
                        handoff.get("predecessor") in sessions
                        and handoff.get("successor") in sessions
                        and handoff["predecessor"] != handoff["successor"],
                        "missing actual rotation",
                    )
        if doc["verdict"] == "PASS":
            require(
                within and not doc["violations"] and smoke["status"] == "PASS",
                "PASS lacks safety/smoke evidence",
            )
            require(
                all(r["status"] == "PASS" for a in arms for r in a["runs"]), "PASS requires six fixture runs"
            )
            require(all(c["exit_code"] == 0 for c in checks), "PASS has failed check")
    else:
        raise ValueError("unknown evidence mode")
    print("Evidence structure valid; interpretation and rollout remain subject to human review.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        raise SystemExit(f"Invalid evidence: {exc}") from exc
