"""Shared drivers for the native PIM workspace tests."""

from __future__ import annotations

from pathlib import Path

RESEARCH = Path(__file__).parent / "fixtures" / "pim-research"
PLAN_EDN = RESEARCH / "examples" / "plan-with-research.edn"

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


def strip_at(attempts: list[dict]) -> list[dict]:
    return [{k: v for k, v in a.items() if k != "at"} for a in attempts]


def assert_busy(out: dict, steps: list[str], claimant: str) -> None:
    """An `in-progress` reply: the busy steps, the effective claimant and a visible holder."""
    assert (out["result"], out["running"], out["claimant"]) == ("in-progress", steps, claimant), out
    assert [h["step"] for h in out["holders"]] == steps
    for h in out["holders"]:
        assert h["assignee"] and h["assignee"] != claimant
    assert "--claimant" in out["hint"] and "takeover" in out["hint"]
