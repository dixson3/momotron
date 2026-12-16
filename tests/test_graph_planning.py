# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""momotron-graph-runtime `planning`: foreground planning and validation rounds, interventions,
research and experiment evidence. Real pim binding; the agents are test doubles."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from momotron_lib import graph_layout as G
from momotron_lib import graph_planning as P
from momotron_lib.errors import MomoError
from test_graph_layout import ENTRY, _env, no_leaked_owners  # noqa: F401 - owner hygiene

pytestmark = [pytest.mark.pim, pytest.mark.req("REQ-MOMO-014")]

FAST = "Responses complete within 100 ms."
SLOW = "Responses take at least 1 second."
PLAN = """(pim {:format :pim/document :version 1 :role :definition :id "svc"}
  (namespace work {:app issue}
    (epic svc {:title "Ship the service"})
    (issue api {:title "Build the API" :acceptance "%s"})
    (issue perf {:title "Tune performance" :acceptance "%s"})
    (contains c1 svc api) (contains c2 svc perf) (depends-on d1 perf api)))
"""


def plan_text(*criteria: str) -> str:
    a, b = (list(criteria) + [FAST, FAST])[:2]
    return PLAN % (a, b)


def contradictory(packet) -> bool:
    plan = packet["subject"]["plan"]
    return FAST in plan and SLOW in plan


def reviewer(packet):
    """Raises a finding when the plan's criteria contradict each other."""
    if contradictory(packet):
        return {
            "status": "succeeded",
            "outputs": {
                "verdict": "revise",
                "findings": [
                    {
                        "subject": "perf",
                        "severity": "blocking",
                        "text": "perf's latency criterion contradicts api's",
                        "disposition": "open",
                    }
                ],
            },
        }
    return {"status": "succeeded", "outputs": {"verdict": "accept", "findings": []}}


def red_team(packet):
    assert "upstream" not in packet  # never sees the reviewer's output for this round
    if contradictory(packet):
        f = {
            "subject": "api",
            "severity": "blocking",
            "text": "100 ms and 1 s cannot both hold",
            "disposition": "open",
        }
        return {"status": "succeeded", "outputs": {"verdict": "revise", "findings": [f]}}
    return {"status": "succeeded", "outputs": {"verdict": "accept", "findings": []}}


def always_revise(packet):
    f = {"subject": "plan", "severity": "blocking", "text": "not convinced", "disposition": "open"}
    return {"status": "succeeded", "outputs": {"verdict": "revise", "findings": [f]}}


def accepting(*severities: str):
    """A review that accepts while raising one open finding per given severity (None: omitted)."""

    def review(packet):
        fs = []
        for i, sev in enumerate(severities, 1):
            f = {"subject": "api", "text": f"worry {i}", "disposition": "open"}
            if sev is not None:
                f["severity"] = sev
            fs.append(f)
        return {"status": "succeeded", "outputs": {"verdict": "accept", "findings": fs}}

    return review


AGENTS = {"validation:review": reviewer, "validation:red-team": red_team}


def _spy(seen: list, key, agent):
    def wrapped(packet):
        seen.append(key(packet))
        return agent(packet)

    return wrapped


def drive(pl: P.Planner, agents: dict, limit: int = 40) -> dict:
    """The foreground loop: do each packet with the matching double until something else."""
    for _ in range(limit):
        out = pl.next()
        if out["result"] != "work-ready" or out["kind"] == "revision":
            return out
        pl.submit(out["attempt"], agents[out["kind"]](out["packet"]))
    raise AssertionError("foreground loop did not settle")


@pytest.fixture
def project(tmp_path) -> Path:
    p = tmp_path / "planning project"
    p.mkdir()
    return p


def _run(pim, project, text) -> G.Run:
    pd = G.create_plan(project, "svc")
    pd.plan_file.write_text(text)
    out = G.start(pd, pim)
    return pd.run(out["run_id"])


@pytest.fixture
def planner(pim_binding, project):
    def make(text=None):
        run = _run(pim_binding, project, text or plan_text(FAST, SLOW))
        cm = G.open_store(pim_binding, run.plan, run.store_dir)
        store = cm.__enter__()
        made.append(cm)
        return P.Planner(run, pim_binding, store)

    made: list = []
    yield make
    for cm in made:
        cm.__exit__(None, None, None)


# ----------------------------------------------------- contradictory criteria, revise, accept


def test_contradictory_criteria_are_revised_and_both_reviews_rerun(planner):
    pl = planner()
    r1 = pl.latest()
    out = drive(pl, AGENTS)
    assert out["kind"] == "revision" and out["subject"] == r1["digest"]
    assert sorted(f["subject"] for f in out["findings"]) == ["api", "perf"]
    assert all(f["disposition"] == "open" and f["subject_digest"] == r1["digest"] for f in out["findings"])
    ids = {f["role"]: f["id"] for f in out["findings"]}

    pl.run.plan.plan_file.write_text(plan_text(FAST, FAST))
    with pytest.raises(MomoError) as ei:  # every open finding needs a disposition
        pl.revise({ids["review"]: "fixed"})
    assert ei.value.code == "dispositions-invalid"
    rev = pl.revise({ids["review"]: "fixed", ids["red-team"]: {"disposition": "fixed", "note": "one budget"}})
    r2 = rev["revision"]
    assert r2["n"] == 2 and r2["digest"] != r1["digest"] and r2["parent"] == r1["digest"]
    assert (pl.run.plan.revisions_dir / f"{r2['digest']}.edn").is_file()

    seen = []
    agents = {k: _spy(seen, lambda p: p["subject"]["digest"], f) for k, f in AGENTS.items()}
    done = drive(pl, agents)
    assert done["result"] == "completed" and done["state"] == "validated" and done["subject"] == r2["digest"]
    assert seen == [r2["digest"], r2["digest"]]  # a fresh round ran BOTH reviews on r2

    st = pl.status()
    rounds = st["validation"][0]["rounds"]
    assert [(r["iteration"], r["subject"], r["verdict"]) for r in rounds] == [
        (1, r1["digest"], "revise"),
        (2, r2["digest"], "accept"),
    ]
    assert st["validation"][0]["status"] == "accepted"
    found = {f["id"]: f for f in st["findings"]}
    assert found[ids["review"]]["disposition"] == "fixed"
    assert found[ids["red-team"]]["note"] == "one budget"
    assert found[ids["review"]]["resolved_in"] == {"revision": 2, "digest": r2["digest"]}
    assert [r["n"] for r in st["revisions"]] == [1, 2]


def test_a_review_bound_to_an_older_revision_is_rejected(planner):
    pl = planner()
    out = pl.next()
    assert out["kind"] == "validation:review"
    old = out["packet"]
    pl.run.plan.plan_file.write_text(plan_text(FAST, FAST))
    pl.revise({})  # no findings yet: a direct edit during the round
    with pytest.raises(MomoError) as ei:
        pl.submit(out["attempt"], reviewer(old))
    assert ei.value.code == "stale-subject"
    # the next round reviews the new digest; the r1 round was cancelled by pim
    nxt = pl.next()
    assert nxt["kind"] == "validation:review" and nxt["packet"]["subject"]["digest"] == pl.latest()["digest"]
    assert nxt["attempt"] != out["attempt"]
    st = pl.status()["validation"][0]["rounds"]
    assert st[0]["outcome"] == "cancelled" and st[1]["subject"] == pl.latest()["digest"]


def test_a_finding_without_subject_or_disposition_cannot_route_accept(planner):
    pl = planner(plan_text(FAST, FAST))

    def sloppy(packet):
        return {
            "status": "succeeded",
            "outputs": {"verdict": "accept", "findings": [{"text": "vague worry"}]},
        }

    out = drive(pl, {"validation:review": sloppy, "validation:red-team": red_team})
    # every round's check fails, so no round routes accept and the series exhausts
    assert out["result"] == "blocked-human" and out["intervention"]["generation"] == 1
    rounds = pl.status()["validation"][0]["rounds"]
    assert len(rounds) == 3 and all(r["outcome"] != "succeeded" and r["verdict"] is None for r in rounds)
    assert pl.status()["validation"][0]["status"] == "exhausted"
    check = json.loads(_check_evidence(pl.run.path))
    assert check["kind"] == "fail" and "missing subject" in check["tool"]["runs"][0]["stdout"]


def test_an_accepted_round_with_only_nonblocking_findings_is_validated_with_notes(planner):
    pl = planner(plan_text(FAST, FAST))
    digest = pl.latest()["digest"]
    agents = {
        "validation:review": accepting("nonblocking", "nonblocking"),
        "validation:red-team": accepting("nonblocking"),
    }
    done = drive(pl, agents)
    # accepted in round 1: no revision packet, no plan edit
    assert done["result"] == "completed" and done["state"] == "validated" and done["subject"] == digest
    assert sorted(n["text"] for n in done["notes"]) == ["worry 1", "worry 1", "worry 2"]
    assert all(n["severity"] == "nonblocking" for n in done["notes"])
    notes_file = pl.run.plan.revisions_dir / f"{digest}.notes.json"
    assert done["notes_file"] == str(notes_file)
    assert json.loads(notes_file.read_text())["notes"] == done["notes"]
    assert pl.next()["result"] == "completed"  # idempotent, still no revision packet

    st = pl.status()
    rounds = st["validation"][0]["rounds"]
    assert [(r["iteration"], r["verdict"]) for r in rounds] == [(1, "accept")]
    assert st["validation"][0]["status"] == "accepted"
    assert len(st["findings"]) == 3
    assert all(f["disposition"] == "deferred" and f["noted"] for f in st["findings"])
    assert st["notes"]["notes"] == done["notes"]
    assert pl.revision_notes() == done["notes"]  # what execution packets carry as plan_notes


def test_an_accepted_round_with_a_blocking_finding_still_routes_revise(planner):
    pl = planner(plan_text(FAST, FAST))
    agents = {
        "validation:review": accepting("nonblocking", "blocking"),
        "validation:red-team": accepting(),
    }
    out = drive(pl, agents)
    assert out["result"] == "work-ready" and out["kind"] == "revision"
    assert sorted(f["severity"] for f in out["findings"]) == ["blocking", "nonblocking"]
    assert all(f["disposition"] == "open" and not f["noted"] for f in out["findings"])
    assert pl.status()["validation"][0]["rounds"][0]["verdict"] == "revise"
    assert pl.status()["notes"] is None


@pytest.mark.parametrize("severity", [None, "minor"])
def test_a_finding_without_a_known_severity_cannot_route(planner, severity):
    pl = planner(plan_text(FAST, FAST))
    out = drive(pl, {"validation:review": accepting(severity), "validation:red-team": accepting()})
    assert out["result"] == "blocked-human"
    rounds = pl.status()["validation"][0]["rounds"]
    assert all(r["outcome"] != "succeeded" and r["verdict"] is None for r in rounds)
    check = json.loads(_check_evidence(pl.run.path))
    assert check["kind"] == "fail" and "severity must be one of" in check["tool"]["runs"][0]["stdout"]


def _check_evidence(run_dir: Path) -> str:
    for f in sorted((run_dir / "attempts").glob("*/attempt.json")):
        if json.loads(f.read_text()).get("tool", {}).get("tool") == "findings-check":
            return f.read_text()
    raise AssertionError("no findings-check evidence")


# --------------------------------------------------------------------- exhausted budget


def test_planning_reports_reply_redactions_and_refuses_an_answer_note(planner, tmp_path):
    pl = planner(plan_text(FAST, FAST))
    token = "ghp_" + "q" * 36
    packet = pl.next()["packet"]
    result = Path(packet["result_path"])
    result.write_text(json.dumps({**reviewer(packet), "summary": token}))
    code, out = _cli(tmp_path, pl, "plan-submit", "--attempt", packet["attempt"])
    assert code == 0 and "rotate" in out["redaction_warning"], out
    assert out["redactions"][0]["attempt"] == packet["attempt"]
    assert token not in result.read_text()

    request = pl.raise_request(
        "synthetic",
        hook="validation",
        generation=1,
        reason=token,
        subject=pl.latest()["digest"],
        options=["stop"],
        title="Stop",
    )
    assert request["reason"] == "[REDACTED:github-token]"
    store = pl.run.store_dir / G.EDN_STORE_FILE
    before = store.read_bytes()
    with pytest.raises(MomoError) as error:
        pl.answer(request["request_id"], 1, "stop", "operator", note=token)
    assert error.value.code == "secret-in-input"
    assert error.value.detail == {"operation": "answer", "field": "note", "kind": "github-token"}
    assert store.read_bytes() == before and token.encode() not in before


def test_an_exhausted_review_budget_yields_a_visible_intervention(planner, tmp_path, pim_binding):
    pl = planner(plan_text(FAST, FAST))
    agents = {"validation:review": always_revise, "validation:red-team": always_revise}
    out: dict = {}
    for n in range(3):  # max_rounds 3: revise twice, the third round exhausts the series
        out = drive(pl, agents)
        if out["result"] != "work-ready":
            break
        pl.run.plan.plan_file.write_text(
            plan_text(FAST, FAST).replace("Build the API", f"Build the API v{n + 2}")
        )
        pl.revise({f["id"]: "rejected" for f in out["findings"]})
    assert out["result"] == "blocked-human"
    iv = out["intervention"]
    assert iv["status"] == "open" and iv["generation"] == 1 and iv["subject"] == pl.latest()["digest"]
    assert "exhausted" in iv["reason"] and iv["options"] == ["extend", "stop"]
    assert pl.status()["validation"][0]["status"] == "exhausted"

    # persisted in the graph: a new process sees the same request
    code, ivs = _cli(tmp_path, pl, "interventions")
    assert code == 0, ivs
    assert ivs["interventions"] == [iv]
    code, again = _cli(tmp_path, pl, "plan-next")
    assert code == 11 and again["intervention"]["request_id"] == iv["request_id"]

    with pytest.raises(MomoError) as ei:
        pl.answer(iv["request_id"], 2, "extend", "operator")
    assert ei.value.code == "stale-generation"
    code, ans = _cli(
        tmp_path,
        pl,
        "answer",
        "--request",
        iv["request_id"],
        "--generation",
        "1",
        "--choice",
        "extend",
        "--actor",
        "operator",
        "--note",
        "one more pass",
    )
    assert code == 0, ans
    assert ans["validation"]["binding"]["attempt"] == 2
    with pytest.raises(MomoError) as ei:
        pl.answer(iv["request_id"], 1, "extend", "operator")
    assert ei.value.code == "intervention-answered"
    recorded = pl.interventions()[0]
    assert (recorded["status"], recorded["action"], recorded["answered_by"]) == (
        "answered",
        "extend",
        "operator",
    )
    nxt = pl.next()  # a fresh series (generation 2) reviews the latest digest
    assert nxt["kind"] == "validation:review" and nxt["packet"]["subject"]["digest"] == pl.latest()["digest"]
    vals = pl.status()["validation"]
    assert [s["generation"] for s in vals] == [1, 2], [
        (s["generation"], s["run"][:8], s["status"]) for s in vals
    ]


def _cli(tmp_path, pl, verb, *args):
    site = Path(pl.pim.__file__).resolve().parents[1]
    p = subprocess.run(
        [
            sys.executable,
            str(ENTRY),
            "graph",
            verb,
            str(pl.run.plan.path),
            "--run",
            pl.run.run_id,
            *map(str, args),
            "--project",
            str(pl.run.plan.path.parents[2]),
        ],
        capture_output=True,
        text=True,
        env=_env(tmp_path, site),
        cwd=str(tmp_path),
        timeout=300,
    )
    try:
        return p.returncode, json.loads(p.stdout)
    except ValueError:
        raise AssertionError(f"non-JSON output: {p.stdout!r} {p.stderr!r}") from None


# ------------------------------------------------------------- research and experiments


RESEARCH_AGENTS = {
    "research:retrieve": lambda p: {
        "status": "succeeded",
        "outputs": {
            "sources": [
                {"id": 1, "title": "Latency budgets", "locator": "doi:10/abc"},
                {"id": 2, "title": "SLO practice", "locator": "https://example.invalid/slo"},
            ]
        },
    },
    "research:assess": lambda p: {
        "status": "succeeded",
        "outputs": {"assessment": ["1 reliable", "2 reliable"]},
    },
    "research:synthesize": lambda p: {"status": "succeeded", "outputs": {"draft": "Use 100 ms [1][2]."}},
    "research:critique": lambda p: {"status": "succeeded", "outputs": {"route": "accept"}},
    "research:publish": lambda p: {
        "status": "succeeded",
        "outputs": {
            "report": f"# {p['question']}\n\n"
            + p["upstream"]["synthesize"]["draft"]
            + "\n\n## Sources\n- [1]\n- [2]\n",
            "sources": p["upstream"]["retrieve"]["sources"],
        },
    },
}


def experiment_agents(expect: int):
    def hypothesis(p):
        return {
            "status": "succeeded",
            "outputs": {
                "hypothesis": "most endpoints are cached",
                "measure": "lines matching CACHED",
                "pattern": "CACHED",
                "expect_at_least": expect,
            },
        }

    def interpret(p):
        obs = p["observations"]
        ok = obs["matches"] >= p["upstream"]["hypothesis"]["expect_at_least"]
        return {
            "status": "succeeded",
            "outputs": {"supported": ok, "interpretation": f"{obs['matches']} of {obs['lines']} matched"},
        }

    return {"experiment:hypothesis": hypothesis, "experiment:interpret": interpret}


def test_research_and_experiments_attach_evidence_to_the_plan_revision(planner, tmp_path):
    pl = planner(plan_text(FAST, FAST))
    rev = pl.latest()
    r = pl.research("What latency budget is realistic?")
    e = pl.experiment("Are endpoints cached?", "GET /a CACHED\nGET /b MISS\nGET /c MISS\n")
    agents = {**AGENTS, **RESEARCH_AGENTS, **experiment_agents(expect=2)}
    seen = []
    done = drive(pl, {k: _spy(seen, lambda p, k=k: k, f) for k, f in agents.items()})
    assert done["state"] == "validated"
    assert seen[:5] == [
        "research:retrieve",
        "research:assess",
        "research:synthesize",
        "research:critique",
        "research:publish",
    ]
    assert seen[5:7] == ["experiment:hypothesis", "experiment:interpret"]

    prov = pl.provenance()["revisions"][0]
    assert prov["digest"] == rev["digest"]
    assert {x["run"] for x in prov["runs"]} == {r["run"], e["run"]}
    files = {Path(x["file"]).name: x for x in prov["evidence"]}
    assert set(files) == {"report.md", "sources.json", "observations.json"}
    assert all(x["verified"] for x in files.values())
    report = pl.run.plan.path / files["report.md"]["file"]
    assert "## Sources" in report.read_text() and files["report.md"]["run"] == r["run"]
    obs = json.loads((pl.run.plan.path / files["observations.json"]["file"]).read_text())
    assert obs["supported"] is False  # 1 of 3 matched: a negative finding, still evidence
    assert obs["observations"]["matches"] == 1 and obs["tool"]["tool"] == "text-metrics"
    assert obs["tool"]["version"] and obs["inputs"]["input.txt"]
    assert (
        pl.pim.Pim(pl.store.store_uri, pl._ns(P.EXPERIMENT)).run_outcome(e["run"])["outcome"] == "succeeded"
    )
    # tampering with an artifact is detected
    report.write_text("edited\n")
    assert not {Path(x["file"]).name: x for x in pl.provenance()["revisions"][0]["evidence"]}["report.md"][
        "verified"
    ]


# --------------------------------------------------------------- CLI foreground loop


def test_cli_foreground_loop_runs_a_round_through_subprocesses(planner, tmp_path):
    pl = planner(plan_text(FAST, FAST))
    for expect in ("validation:review", "validation:red-team"):
        code, out = _cli(tmp_path, pl, "plan-next")
        assert code == 10 and out["kind"] == expect, out
        packet = json.loads(Path(out["packet_path"]).read_text())
        result = AGENTS[expect](packet)
        rf = tmp_path / f"{expect.replace(':', '-')}.json"
        rf.write_text(json.dumps(result))
        code, sub = _cli(tmp_path, pl, "plan-submit", "--attempt", out["attempt"], "--result", rf)
        assert code == 0 and sub["outcome"] == "complete", sub
    code, out = _cli(tmp_path, pl, "plan-next")
    assert code == 0 and out["state"] == "validated" and out["subject"] == pl.latest()["digest"]
    code, st = _cli(tmp_path, pl, "plan-status")
    assert st["validation"][0]["rounds"][0]["verdict"] == "accept"


def test_a_step_without_accepted_outputs_is_refused_not_read_as_none():
    outs = {"publish": None, "measure": {"count": 2}}
    assert P._require_outputs(outs, "measure", "run r") == {"count": 2}
    for name in ("publish", "interpret"):  # no accepted attempt, or no such step
        with pytest.raises(MomoError) as ei:
            P._require_outputs(outs, name, "run r")
        assert ei.value.code == "outputs-missing" and name in ei.value.message
