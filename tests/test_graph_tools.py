# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""momotron-graph-runtime `tools`: bundled tool and agent steps of a process run in a run store
created by the layout module. Real pim binding throughout; the agent is a test double."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from momotron_lib import graph_layout as G
from momotron_lib import graph_tools as T
from momotron_lib.errors import MomoError
from test_graph_layout import no_leaked_owners  # noqa: F401 - owner hygiene for every test

pytestmark = pytest.mark.pim

ARGS = '{:index "docs/adr/README.md" :adr_dir "docs/adr"}'
PROCESS = """(pim {:format :pim/document :version 1 :role :definition :id "adr-tools"}
  (namespace adr-tools {:app process}
    (process sync {:title "ADR sync"}
      (start s)
      (task check {:executor {:kind :tool :tool "CHECK_TOOL" :args CHECK_ARGS CHECK_LIMITS}})
      (task record {:executor {:kind :tool :tool "index-entry"
                               :args {:index "docs/INDEX.md" :key "adrs" :text "{param:summary}"}}
                    :checks [{:name "adr-links" :tool "adr-index-check" :args ARGS}]})
      (task review {:executor {:kind :agent :role "agents/reviewer.md"}
                    :accepts {:verdict {:type :string :required true} :notes {:type :array}}})
      (end e)
      (sequence-flow f1 s check) (sequence-flow f2 check record)
      (sequence-flow f3 record review) (sequence-flow f4 review e))))
"""
PLAN = """(pim {:format :pim/document :version 1 :role :definition :id "tools-plan"}
  (namespace work {:app issue}
    (epic adrs {:title "Keep ADRs in sync"})
    (issue sync {:title "Sync the ADR index" :process "adr-tools"})
    (contains c1 adrs sync)))
"""
INDEX = "# ADRs\n\n- [0001](0001-first.md)\n- [0002](0002-second.md)\n"


def _process(tool="adr-index-check", args=ARGS, limits="") -> str:
    lim = f":limits {limits}" if limits else ""
    return (
        PROCESS.replace("CHECK_TOOL", tool)
        .replace("CHECK_ARGS", args)
        .replace("CHECK_LIMITS", lim)
        .replace("ARGS", ARGS)
    )


@pytest.fixture
def workspace(tmp_path) -> Path:
    ws = tmp_path / "target repo"
    adr = ws / "docs" / "adr"
    adr.mkdir(parents=True)
    (adr / "0001-first.md").write_text("# 0001 First\n\nStatus: accepted\n")
    (adr / "0002-second.md").write_text("# 0002 Second\n\nStatus: accepted\n")
    (adr / "README.md").write_text(INDEX)
    return ws


def _start(tmp_path, pim, **proc) -> G.Run:
    procdir = tmp_path / "procs" / "adr-tools"
    (procdir / "agents").mkdir(parents=True)
    (procdir / "process.edn").write_text(_process(**proc))
    (procdir / "agents" / "reviewer.md").write_text("# Reviewer\n\nReturn outputs.verdict.\n")
    plan_src = tmp_path / "plan.edn"
    plan_src.write_text(PLAN)
    project = tmp_path / "project dir"
    project.mkdir(exist_ok=True)
    pd = G.create_plan(project, "tools", template=plan_src)
    out = G.start(pd, pim, process_dirs={"adr-tools": procdir})
    return pd.run(out["run_id"])


@pytest.fixture
def started(tmp_path, pim_binding, workspace):
    """(run, dispatcher factory) with the run store open for the test's duration."""
    run = _start(tmp_path, pim_binding)
    with G.open_store(pim_binding, run.plan, run.store_dir) as store:

        def make(**kw):
            kw.setdefault("params", {"summary": "ADR index checked"})
            return T.Dispatcher(run, pim_binding, store, workspace=workspace, **kw)

        yield run, make


def _row(d, pr, element_suffix):
    rows = [r for r in d.actionable(pr) if r["element"].endswith("/" + element_suffix)]
    assert len(rows) == 1, d.actionable(pr)
    return rows[0]


def _status(d, pr, suffix) -> dict:
    return next(o for o in d.show(pr)["occurrences"] if o["element"].endswith("/" + suffix))


def _advance_to(d, pr, suffix):
    """Dispatch tool steps until `suffix` is actionable."""
    for _ in range(5):
        rows = d.actionable(pr)
        if any(r["element"].endswith("/" + suffix) for r in rows):
            return _row(d, pr, suffix)
        out = d.dispatch_tool(pr, rows[0])
        assert out["outcome"] == "complete", out
    raise AssertionError(f"{suffix} never became actionable")


# --------------------------------------------------------------------------- pinning


def test_run_start_pins_the_bundled_tools(started):
    run, _ = started
    m = json.loads((run.inputs_dir / "manifest.json").read_text())
    tools = m["bundled_tools"]["tools"]
    assert "okf-sync" not in m["processes"]
    observer = m["processes"]["plan-observer"]
    assert observer["mount"] == observer["namespace"] == "plan-observer"
    assert observer["files"]["process.edn"] == T.sha256_file(run.inputs_dir / observer["dir"] / "process.edn")
    assert all(tools[f"observer-{step}"]["mode"] == "read-only" for step in ("observe", "classify", "decide"))
    assert set(tools) == {
        "adr-index-check",
        "index-entry",
        "findings-check",
        "text-metrics",
        "md-link-check",
        "observer-observe",
        "observer-classify",
        "observer-decide",
        "okf-sync-scope",
        "okf-sync-stage",
        "okf-sync-finish",
        "okf-scan",
        "okf-validate",
    }
    for tid, t in tools.items():
        assert t["script_sha256"] == T.sha256_file(run.inputs_dir / "tools" / t["script"])
        assert t["script_sha256"] == T.sha256_file(T.REGISTRY_DIR / t["script"])
        assert t["spec_sha256"] == T.spec_digest(T.load_registry()[tid])
    assert m["bundled_tools"]["registry_sha256"] == T.sha256_file(T.REGISTRY_DIR / "registry.json")


def test_observer_process_and_tools_are_reserved_for_disposable_probes(started):
    _, make = started
    dispatcher = make()
    before = dispatcher.store.store_identity()["head"]
    with pytest.raises(MomoError) as error:
        dispatcher.start_process("plan-observer")
    assert error.value.code == "process-forbidden"
    with pytest.raises(MomoError) as error:
        dispatcher._tool_call("observer-classify", {"input": "result.json"}, None, "user-check")
    assert error.value.code == "tool-forbidden"
    assert dispatcher.store.store_identity()["head"] == before


# ------------------------------------------------------------- deterministic read-only


def test_deterministic_read_only_check_advances_with_identical_digests(started, workspace):
    _, make = started
    d = make()
    digests = []
    for _ in range(2):  # two runs of the process, same inputs
        pr = d.start_process("adr-tools")
        out = d.dispatch_tool(pr, _row(d, pr, "check"))
        assert out["outcome"] == "complete" and out["replayed"] is False
        digests.append(out["result_sha256"])
        assert _status(d, pr, "check")["status"] == "succeeded"
        assert [r["element"] for r in d.actionable(pr)] == ["adr-tools#sync/record"]
        ev = json.loads((d.attempt_dir(out["attempt"]) / "attempt.json").read_text())
        assert ev["outputs"] == {"ok": True, "adrs": 2, "links": 2, "problems": []}
        assert ev["tool"]["limits"] == {"timeout": 60, "max_output_bytes": 65536}
        assert ev["tool"]["runs"][0]["argv"] == ["--index", "docs/adr/README.md", "--adr-dir", "docs/adr"]
        assert ev["paths"]["docs/adr/README.md"] == T.sha256_file(workspace / "docs/adr/README.md")
        assert out["ack"]["result_sha256"] == out["result_sha256"]
    assert digests[0] == digests[1]
    assert (workspace / "docs/adr/README.md").read_text() == INDEX  # read-only


# ------------------------------------------------------------------ idempotent write


def test_idempotent_write_survives_a_lost_acknowledgement(started, workspace):
    _, make = started
    d = make()
    pr = d.start_process("adr-tools")
    row = _advance_to(d, pr, "record")
    step = d.resolve(pr, row)
    attempt = d.claim(pr, step.occurrence)["attempt"]
    index = workspace / "docs" / "INDEX.md"

    run_claimed_step = d.execute
    first = run_claimed_step(step, attempt)
    assert first.kind == "complete" and first.evidence["tool"]["status"] == "applied"
    assert first.evidence["tool"]["postcondition"] == {"before": False, "after": True}
    body, mtime = index.read_bytes(), index.stat().st_mtime_ns
    ack1 = d.submit(step, attempt, first)
    assert ack1["replayed"] is False

    # the acknowledgement is lost: the controller re-runs the same attempt and operation key
    again = run_claimed_step(step, attempt)
    assert again.evidence["tool"]["status"] == "already-applied"
    assert again.evidence["tool"]["operation_key"] == first.evidence["tool"]["operation_key"]
    assert len(again.evidence["tool"]["runs"]) == 1  # the postcondition check only
    assert again.digest == first.digest
    assert index.read_bytes() == body and index.stat().st_mtime_ns == mtime
    ack2 = d.submit(step, attempt, again)
    assert ack2["replayed"] is True and ack2["ack"] == ack1["ack"]
    lines = [ln for ln in index.read_text().splitlines() if ln.startswith("- adrs: ")]
    assert lines == [f"- adrs: ADR index checked <!-- op:{first.evidence['tool']['operation_key']} -->"]
    assert _status(d, pr, "record")["status"] == "succeeded"
    assert [r["element"] for r in d.actionable(pr)] == ["adr-tools#sync/review"]


def test_write_applied_but_never_submitted_is_not_applied_twice(started, workspace):
    _, make = started
    d = make()
    pr = d.start_process("adr-tools")
    step = d.resolve(pr, _advance_to(d, pr, "record"))
    attempt = d.claim(pr, step.occurrence)["attempt"]
    run_claimed_step = d.execute
    first = run_claimed_step(step, attempt)  # the worker dies before submitting
    body = (workspace / "docs/INDEX.md").read_bytes()
    restarted = make()  # a new controller handle
    assert not any(r["element"].endswith("/record") for r in restarted.actionable(pr))  # claimed
    replay_step = restarted.resolve(pr, restarted.row(pr, step.occurrence))
    run_after_restart = restarted.execute
    again = run_after_restart(replay_step, attempt)
    assert again.evidence["tool"]["status"] == "already-applied" and again.digest == first.digest
    assert (workspace / "docs/INDEX.md").read_bytes() == body
    assert restarted.submit(step, attempt, again)["replayed"] is False


# ------------------------------------------------------------ stale and malformed


def test_a_stale_result_is_rejected_and_does_not_advance(started, workspace):
    _, make = started
    d = make()
    pr = d.start_process("adr-tools")
    readme = workspace / "docs/adr/README.md"
    readme.write_text("# ADRs\n\n- [0001](0001-first.md)\n")  # 0002 unlinked: the check fails
    failed = d.dispatch_tool(pr, _row(d, pr, "check"))
    assert failed["outcome"] == "fail" and "exited 1" in failed["reason"]
    old = failed["attempt"]
    readme.write_text(INDEX)
    step = d.resolve(pr, _row(d, pr, "check"))
    new = d.claim(pr, step.occurrence)["attempt"]
    run_claimed_step = d.execute
    with pytest.raises(MomoError) as ei:  # Momotron refuses to work a superseded attempt
        run_claimed_step(step, old)
    assert ei.value.code == "stale-attempt"
    stale = T.Outcome("complete", {"ok": True, "adrs": 2, "links": 2, "problems": []}, {"tool": "x"})
    with pytest.raises(MomoError) as ei:  # and pim refuses its submission
        d.submit(step, old, stale)
    assert ei.value.code == "pim-stale-attempt"
    with pytest.raises(MomoError) as ei:
        d.submit(step, "0" * 64, stale)
    assert ei.value.code == "pim-unknown-attempt"
    assert _status(d, pr, "check")["status"] != "succeeded"
    assert not any(r["element"].endswith("/record") for r in d.actionable(pr))
    ok = run_claimed_step(step, new)
    d.submit(step, new, ok)
    with pytest.raises(MomoError) as ei:  # a different result for the accepted attempt
        d.submit(step, new, stale)
    assert ei.value.code == "pim-result-conflict"
    assert _status(d, pr, "check")["status"] == "succeeded"


def test_a_malformed_tool_output_fails_the_attempt(started, monkeypatch):
    _, make = started
    d = make()
    pr = d.start_process("adr-tools")
    real = T.Dispatcher._invoke

    def wrong_shape(self, call, argv):
        rec = real(self, call, argv)
        rec["parsed"] = {"ok": "yes", "extra": 1}  # the process ran; its output breaks the shape
        return rec

    monkeypatch.setattr(T.Dispatcher, "_invoke", wrong_shape)
    out = d.dispatch_tool(pr, _row(d, pr, "check"))
    assert out["outcome"] == "fail" and "malformed output" in out["reason"]
    assert "outputs.ok: expected boolean" in out["reason"] and "outputs.extra: undeclared" in out["reason"]
    assert _status(d, pr, "check")["status"] != "succeeded"
    assert not any(r["element"].endswith("/record") for r in d.actionable(pr))


@pytest.mark.req("REQ-MOMO-007")
def test_tool_scan_cleans_stdout_stderr_and_store(started, monkeypatch):
    run, make = started
    d = make()
    pr = d.start_process("adr-tools")
    token = "ghp_" + "q" * 36
    marker = "[REDACTED:github-token]"
    invoke = T.Dispatcher._invoke

    def with_token(self, call, argv):
        rec = invoke(self, call, argv)
        rec["parsed"]["problems"] = [token]
        rec["stdout"] = json.dumps(rec["parsed"])
        rec["stderr"] = token
        return rec

    monkeypatch.setattr(T.Dispatcher, "_invoke", with_token)
    out = d.dispatch_tool(pr, _row(d, pr, "check"))
    assert out["outcome"] == "complete"
    adir = d.attempt_dir(out["attempt"])
    for path in (
        adir / "attempt.json",
        adir / "stdout-1.txt",
        adir / "stderr-1.txt",
        run.store_dir / G.EDN_STORE_FILE,
    ):
        text = path.read_text()
        assert token not in text and marker in text, path.name
    findings = json.loads((adir / "attempt.json").read_text())["redactions"]
    assert {row["location"] for row in findings} >= {"stdout-1.txt", "stderr-1.txt", "/outputs/problems/0"}


def test_output_limits_are_enforced_and_recorded(tmp_path, pim_binding, workspace):
    run = _start(tmp_path, pim_binding, limits="{:max_output_bytes 10 :timeout 999}")
    with G.open_store(pim_binding, run.plan, run.store_dir) as store:
        d = T.Dispatcher(run, pim_binding, store, workspace=workspace)
        pr = d.start_process("adr-tools")
        out = d.dispatch_tool(pr, _row(d, pr, "check"))
        assert out["outcome"] == "fail" and "output limit exceeded" in out["reason"]
        ev = json.loads((d.attempt_dir(out["attempt"]) / "attempt.json").read_text())
        assert ev["tool"]["limits"] == {"timeout": 60, "max_output_bytes": 10}  # only tightened
        assert _status(d, pr, "check")["status"] != "succeeded"


# ------------------------------------------------------------ refused before running


def test_an_unknown_tool_is_rejected_before_execution(tmp_path, pim_binding, workspace):
    run = _start(tmp_path, pim_binding, tool="no-such-tool")
    with G.open_store(pim_binding, run.plan, run.store_dir) as store:
        d = T.Dispatcher(run, pim_binding, store, workspace=workspace)
        pr = d.start_process("adr-tools")
        with pytest.raises(MomoError) as ei:
            d.dispatch_tool(pr, _row(d, pr, "check"))
        assert ei.value.code == "tool-unknown"
        occ = _status(d, pr, "check")
        assert occ["attempts"] == [] and occ["status"] != "succeeded"  # never claimed
        assert list((run.path / "attempts").iterdir()) == []


CHECK_EXECUTOR = '{:kind :tool :tool "CHECK_TOOL" :args CHECK_ARGS CHECK_LIMITS}'


@pytest.mark.parametrize(
    "executor",
    ['{:tool "adr-index-check" :args ARGS}', '{:kind 7 :tool "adr-index-check" :args ARGS}'],
    ids=["no-kind", "non-string-kind"],
)
def test_an_executor_without_a_string_kind_is_rejected_before_any_claim(
    tmp_path, pim_binding, workspace, monkeypatch, executor
):
    monkeypatch.setattr(sys.modules[__name__], "PROCESS", PROCESS.replace(CHECK_EXECUTOR, executor))
    run = _start(tmp_path, pim_binding)
    with G.open_store(pim_binding, run.plan, run.store_dir) as store:
        d = T.Dispatcher(run, pim_binding, store, workspace=workspace)
        pr = d.start_process("adr-tools")
        before = _status(d, pr, "check")
        with pytest.raises(MomoError) as ei:
            d.resolve(pr, _row(d, pr, "check"))
        assert ei.value.code == "executor-invalid" and "needs a kind" in ei.value.message
        with pytest.raises(MomoError) as ei:
            d.dispatch_tool(pr, _row(d, pr, "check"))
        assert ei.value.code == "executor-invalid"
        after = _status(d, pr, "check")
        assert after == before and after["attempts"] == []  # nothing was claimed
        assert list((run.path / "attempts").iterdir()) == []


@pytest.mark.parametrize(
    ("args", "needle"),
    [
        ('{:index "../outside.md" :adr_dir "docs/adr"}', "outside the workspace"),
        ('{:index "docs/adr/README.md"}', "adr_dir: required argument missing"),
        ('{:index "docs/adr/README.md" :adr_dir "docs/adr" :shell "rm -rf /"}', "shell: undeclared argument"),
        ('{:index "docs/missing.md" :adr_dir "docs/adr"}', "does not exist"),
    ],
)
def test_invalid_tool_arguments_are_rejected_before_execution(tmp_path, pim_binding, workspace, args, needle):
    run = _start(tmp_path, pim_binding, args=args)
    with G.open_store(pim_binding, run.plan, run.store_dir) as store:
        d = T.Dispatcher(run, pim_binding, store, workspace=workspace)
        pr = d.start_process("adr-tools")
        with pytest.raises(MomoError) as ei:
            d.dispatch_tool(pr, _row(d, pr, "check"))
        assert ei.value.code == "tool-args-invalid" and any(needle in p for p in ei.value.detail["problems"])
        assert _status(d, pr, "check")["attempts"] == []


def test_a_bundled_tool_that_no_longer_matches_its_pinned_digest_is_refused(started, tmp_path):
    run, make = started
    changed = tmp_path / "changed-registry"
    shutil.copytree(T.REGISTRY_DIR, changed)
    script = changed / "scripts" / "adr_index_check.py"
    script.write_text(script.read_text() + "\n# changed after the run started\n")
    d = make(registry_root=changed)
    pr = d.start_process("adr-tools")
    with pytest.raises(MomoError) as ei:
        d.dispatch_tool(pr, _row(d, pr, "check"))
    assert ei.value.code == "tool-digest-mismatch"
    assert set(ei.value.detail["mismatch"]) == {"bundled script"}
    assert _status(d, pr, "check")["attempts"] == []
    # a tampered pinned copy is refused as well
    pinned = run.inputs_dir / "tools" / "scripts" / "adr_index_check.py"
    pinned.write_text(pinned.read_text() + "\n# tampered\n")
    with pytest.raises(MomoError) as ei:
        make().dispatch_tool(pr, _row(d, pr, "check"))
    assert ei.value.code == "tool-digest-mismatch" and set(ei.value.detail["mismatch"]) == {"pinned copy"}


# ------------------------------------------------------------------ failed checks


def test_a_failing_tool_check_never_advances_and_exhausts_its_budget(started, workspace):
    _, make = started
    d = make()
    pr = d.start_process("adr-tools")
    (workspace / "docs/adr/0003-orphan.md").write_text("no title\n")
    outs = [d.dispatch_tool(pr, _row(d, pr, "check")) for _ in range(2)]  # max_cycles 1: one retry
    assert [o["outcome"] for o in outs] == ["fail", "fail"]
    occ = _status(d, pr, "check")
    assert occ["status"] != "succeeded" and len(occ["attempts"]) == 2
    assert d.show(pr)["outcome"]["outcome"] == "exhausted"
    assert d.actionable(pr) == []
    ev = json.loads((d.attempt_dir(outs[0]["attempt"]) / "attempt.json").read_text())
    assert ev["kind"] == "fail" and ev["tool"]["runs"][0]["exit"] == 1
    assert "docs/adr/0003-orphan.md: not linked from docs/adr/README.md" in ev["tool"]["runs"][0]["stdout"]


def test_a_failing_declared_check_fails_the_write_step(started, workspace):
    _, make = started
    d = make()
    pr = d.start_process("adr-tools")
    row = _advance_to(d, pr, "record")
    (workspace / "docs/adr/0003-orphan.md").write_text("# 0003 Orphan\n")  # after `check` passed
    out = d.dispatch_tool(pr, row)
    assert out["outcome"] == "fail" and out["reason"].startswith("check adr-links failed")
    assert _status(d, pr, "record")["status"] != "succeeded"
    assert not any(r["element"].endswith("/review") for r in d.actionable(pr))
    # the retry does not repeat the edit; with the check fixed the step completes
    (workspace / "docs/adr/README.md").write_text(INDEX + "- [0003](0003-orphan.md)\n")
    again = d.dispatch_tool(pr, _row(d, pr, "record"))
    assert again["outcome"] == "complete"
    ev = json.loads((d.attempt_dir(again["attempt"]) / "attempt.json").read_text())
    assert ev["tool"]["status"] == "already-applied" and ev["checks"][0]["ok"] is True


# --------------------------------------------------------------------------- agents


class DoubleAgent:
    """A test-double agent: answers from the packet alone."""

    def __init__(self, *results):
        self.results = list(results)
        self.packets = []

    def __call__(self, packet):
        self.packets.append(packet)
        return self.results.pop(0)


def test_agent_step_packet_and_result_validation(started):
    run, make = started
    d = make()
    pr = d.start_process("adr-tools")
    row = _advance_to(d, pr, "review")
    step = d.resolve(pr, row)
    assert step.kind == "agent" and step.call is None
    agent = DoubleAgent(
        {"status": "succeeded", "outputs": {"verdict": 7}},  # malformed: wrong type
        {"status": "succeeded", "summary": "fine", "outputs": {"verdict": "accept", "notes": ["ok"]}},
    )
    manifest = json.loads((run.inputs_dir / "manifest.json").read_text())

    a1 = d.claim(pr, step.occurrence)["attempt"]
    p1 = d.agent_packet(step, a1)
    assert p1["role"]["path"] == "processes/adr-tools/agents/reviewer.md"
    assert p1["role"]["sha256"] == manifest["processes"]["adr-tools"]["roles"]["agents/reviewer.md"]
    assert p1["role"]["text"].startswith("# Reviewer")
    assert p1["params"]["run"] == {"summary": "ADR index checked"}
    assert p1["accepts"] == {"verdict": {"type": "string", "required": True}, "notes": {"type": "array"}}
    assert json.loads((d.attempt_dir(a1) / "packet.json").read_text()) == p1
    bad = d.submit_agent(step, p1, agent(p1))
    assert bad["outcome"] == "fail" and "outputs.verdict: expected string" in bad["reason"]
    assert _status(d, pr, "review")["status"] != "succeeded"

    a2 = d.claim(pr, step.occurrence)["attempt"]
    p2 = d.agent_packet(step, a2)
    with pytest.raises(MomoError) as ei:  # the old packet is stale now
        d.submit_agent(step, p1, {"status": "succeeded", "outputs": {"verdict": "accept"}})
    assert ei.value.code == "stale-attempt"
    good = d.submit_agent(step, p2, agent(p2))
    assert good["outcome"] == "complete" and good["replayed"] is False
    assert (
        d.submit_agent(
            step,
            p2,
            {"status": "succeeded", "summary": "fine", "outputs": {"verdict": "accept", "notes": ["ok"]}},
        )["replayed"]
        is True
    )
    outcome = d.show(pr)["outcome"]
    assert outcome["outcome"] == "succeeded"
    assert _status(d, pr, "review")["attempts"][-1]["outputs"] == {"verdict": "accept", "notes": ["ok"]}


def test_agent_with_inline_instructions_and_a_failed_report(started):
    _, make = started
    d = make()
    pr = d.start_process("adr-tools")
    step = d.resolve(pr, _advance_to(d, pr, "review"))
    step.props = {**step.props, "executor": {"kind": "agent", "instructions": "Say accept."}}
    a = d.claim(pr, step.occurrence)["attempt"]
    p = d.agent_packet(step, a)
    assert p["instructions"] == {"text": "Say accept.", "sha256": T.sha256_bytes(b"Say accept.")}
    out = d.submit_agent(step, p, {"status": "failed", "summary": "could not decide"})
    assert out["outcome"] == "fail" and out["reason"] == "agent reported failure: could not decide"


def test_the_link_check_decodes_percent_encoded_paths(tmp_path):
    """A link to a file whose name holds ``#`` or a space is written percent-encoded."""
    script = (
        Path(__file__).resolve().parents[1] / "skills" / "momotron" / "tools" / "scripts" / "md_link_check.py"
    )
    docs = tmp_path / "docs"
    (docs / "attempt#1").mkdir(parents=True)
    (docs / "attempt#1" / "result file.json").write_text("{}")
    (docs / "index.md").write_text(
        "[ok](attempt%231/result%20file.json) [anchor](index.md#top) [gone](attempt%232/result.json)\n"
    )
    proc = subprocess.run([sys.executable, str(script), "--root", str(docs)], capture_output=True, text=True)
    out = json.loads(proc.stdout)
    assert proc.returncode == 1 and out["links"] == 3
    assert out["problems"] == [f"{(docs / 'index.md').as_posix()}: broken link attempt%232/result.json"]


@pytest.mark.parametrize("tid", ["okf-scan", "okf-validate"])
def test_okf_process(tmp_path, workspace, pim_binding, monkeypatch, tid):
    from tests.test_okf_env import CACHE

    if not CACHE.is_dir():
        pytest.skip("Prime OKF fixture with uv run --no-project -m tests.test_okf_env")
    monkeypatch.setenv("UV_CACHE_DIR", str(CACHE))
    root = workspace / ".okf"
    root.mkdir()
    (root / "index.md").write_text('---\nokf_version: "0.3"\n---\n# Index\n')
    page = root / "page.md"
    page.write_text("---\ntype: concept\ntitle: SENTINEL\ndescription: SENTINEL\n---\n# Page\n")
    args = '{:root ".okf" :now "2026-12-26T00:00:00Z"}'
    run = _start(tmp_path, pim_binding, tool=tid, args=args, limits="{:timeout 15}")
    with G.open_store(pim_binding, run.plan, run.store_dir) as store:
        d = T.Dispatcher(run, pim_binding, store, workspace=workspace)
        for bad in ({"root": "../outside"}, {"root": "/tmp"}, {"script": "override"}):
            with pytest.raises(MomoError):
                d._tool_call(tid, dict({"root": ".okf", "now": "2026-12-26T00:00:00Z"}, **bad), {}, "test")
        for i in range(2):
            if i:
                page.write_text("---\ntype: concept\ntype: SENTINEL\n---\n")
            pr = d.start_process("adr-tools")
            out = d.dispatch_tool(pr, _row(d, pr, "check"))
            report = out["tool_result"]["okf"]
            assert report["verdict"] == ("fail" if i else "pass"), report["code"]
            assert out["outcome"] == ("fail" if i else "complete")
            assert report["membership"] and report["hashes"]["adapter/okf_adapter.py.lock"]
            attempt = d.attempt_dir(out["attempt"])
            for path in attempt.iterdir():
                if path.is_file():
                    assert b"SENTINEL" not in path.read_bytes()
                    assert str(workspace).encode() not in path.read_bytes()
            if tid == "okf-scan":
                break


def test_okf_negative_check(tmp_path, workspace, pim_binding, monkeypatch):
    from tests.test_okf_env import CACHE

    if not CACHE.is_dir():
        pytest.skip("Prime the offline OKF integration cache")
    monkeypatch.setenv("UV_CACHE_DIR", str(CACHE))
    root = workspace / ".okf"
    root.mkdir()
    (root / "bad.md").write_text("---\ntype: [SENTINEL\n---\n")
    monkeypatch.setitem(
        globals(),
        "PROCESS",
        PROCESS.replace(
            ':tool "adr-index-check" :args ARGS',
            ':tool "okf-validate" :args {:root ".okf" :now "2026-12-26T00:00:00Z" :strict true}',
        ),
    )
    run = _start(tmp_path, pim_binding)
    with G.open_store(pim_binding, run.plan, run.store_dir) as store:
        d = T.Dispatcher(run, pim_binding, store, workspace=workspace, params={"summary": "index"})
        pr = d.start_process("adr-tools")
        out = d.dispatch_tool(pr, _advance_to(d, pr, "record"))
        assert out["outcome"] == "fail"
        report = out["tool_result"]["checks"][0]["okf"]
        assert report["policy"] == "strict" and report["counts"]["errors"]
        assert "SENTINEL" not in json.dumps(out)
        assert _status(d, pr, "record")["status"] != "succeeded"


@pytest.mark.parametrize(
    "member",
    [
        "okf/adapter/okf_adapter.py.lock",
        "okf/okf-consume/references/trust.md",
        "tools/okf_adapter.py",
        "tools/registry.json",
    ],
)
def test_okf_rechecks_before_claim(started, member):
    run, make = started
    d = make()
    (run.inputs_dir / member).write_bytes(b"changed")
    with pytest.raises(MomoError):
        d._tool_call("okf-scan", {"root": ".okf", "now": "2026-12-26T00:00:00Z"}, {}, "test")


@pytest.mark.parametrize("cold", [True, False])
def test_okf_limits_and_setup(tmp_path, workspace, pim_binding, monkeypatch, cold):
    from tests.test_okf_env import CACHE

    if not cold and not CACHE.is_dir():
        pytest.skip("Prime the offline OKF integration cache")
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "cold" if cold else CACHE))
    (workspace / ".okf").mkdir()
    (workspace / ".okf/index.md").write_text("# Index\n")
    run = _start(
        tmp_path,
        pim_binding,
        tool="okf-scan",
        args='{:root ".okf" :now "2026-12-26T00:00:00Z"}',
        limits="{:max_output_bytes 65536}" if cold else "{:max_output_bytes 32}",
    )
    with G.open_store(pim_binding, run.plan, run.store_dir) as store:
        d = T.Dispatcher(run, pim_binding, store, workspace=workspace)
        pr = d.start_process("adr-tools")
        out = d.dispatch_tool(pr, _row(d, pr, "check"))
        assert out["outcome"] == "fail"
        assert out["tool_result"]["okf"]["code"] == ("setup-required" if cold else "stdout-limit")


def test_opt_in_sync(tmp_path, pim_binding, workspace):
    source = tmp_path / "sync.edn"
    source.write_text(
        PLAN.replace(
            ':process "adr-tools"',
            ':process "okf-sync" :params {:bundle "docs" :selection "list" :selection_sha256 "abc" :strict false}',
        )
    )
    project = tmp_path / "sync-project"
    project.mkdir()
    pd = G.create_plan(project, "sync", template=source)
    with pytest.raises(MomoError, match="bundled process"):
        G.start(pd, pim_binding, process_dirs={"okf-sync": tmp_path})
    run = pd.run(G.start(pd, pim_binding)["run_id"])
    manifest = json.loads((run.inputs_dir / "manifest.json").read_text())
    proc = manifest["processes"]["okf-sync"]
    assert proc["roles"]["agents/generator.md"] == T.sha256_file(
        run.inputs_dir / "processes/okf-sync/agents/generator.md"
    )
    with G.open_store(pim_binding, run.plan, run.store_dir) as store:
        d = T.Dispatcher(
            run,
            pim_binding,
            store,
            workspace=workspace,
            params={"bundle": "docs", "selection": "list", "selection_sha256": "abc", "strict": False},
        )
        pr = d.start_process("okf-sync")
        row = _row(d, pr, "scope")
        assert row["element"] == "okf-sync#sync/scope"
        with pytest.raises(MomoError, match="OKF work"):
            d.resolve(pr, row)
        for op in ("scope", "stage", "finish"):
            with pytest.raises(MomoError, match="require the bundled"):
                d._tool_call("okf-sync-" + op, {}, None, "spoof", "other")
        packet = {
            "attempt": "a",
            "occurrence": "o",
            "element": "okf-sync#sync/compare",
            "accepts": {"route": {"type": "string", "required": True}},
        }
        assert (
            d.agent_outcome(packet, {"status": "succeeded", "outputs": {"route": "unknown"}}).kind == "fail"
        )
