# Copyright (c) 2026 James Dixson (dixson3). MIT License.
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from momotron_lib import graph_execute as X
from momotron_lib import verbs_graph as verbs
from momotron_lib.errors import MomoError
from test_graph_execute import PLAN
from test_graph_policy import policy
from test_okf_env import CACHE
from test_okf_sync_scope import selected  # noqa: F401

pytestmark = pytest.mark.req("REQ-MOMO-020")


@pytest.fixture
def foreground(setup, request, monkeypatch):
    monkeypatch.setenv("UV_CACHE_DIR", str(CACHE))
    ws, args = request.getfixturevalue("selected")
    (ws / "bundle/index.md").write_text("# Index\n")
    params = " ".join(":" + key + " " + json.dumps(value) for key, value in args.items())
    plan = (
        PLAN[: PLAN.index("    (epic e1")]
        + """    (epic e1 {:title "Changes"})
    (issue change {:title "Sync" :process "okf-sync" :params {"""
        + params
        + """}})
    (contains c1 e1 change)))"""
    )
    pl = setup(text=plan, pol=policy())
    worker = Mock(side_effect=AssertionError("unexpected agent launch"))
    ctrl = X.Controller(pl, ws, worker)
    result = ctrl.run_loop()
    assert result["result"] == "in-progress", result
    worker.assert_not_called()
    return pl, ws, result["foreground"]["attempt"]


def test_foreground(foreground):
    pl, ws, attempt = foreground
    assert X.observe(pl)["foreground"]["attempt"] == attempt
    assert X.observe(pl, compact=True)["foreground"]["attempt"] == attempt
    agent = Mock(side_effect=AssertionError("unexpected worker"))
    out = X.Controller(pl, ws, agent).controller_step()
    assert out["result"] == "in-progress" and out["foreground"]["attempt"] == attempt
    agent.assert_not_called()


def test_context(foreground, tmp_path):
    pl, ws, attempt = foreground
    view = X.Q.context(pl, attempt, ws)
    args = SimpleNamespace(action="okf-context", workspace=str(ws), attempt=attempt)
    assert verbs._execution(args, pl.run.plan, pl.run, pl) == view
    assert str(ws) not in json.dumps(view)
    assert view["comparison"] and "Selected evidence" in str(view)
    good = dict(
        scope_sha256=view["scope_sha256"],
        destination_binding_sha256=view["destination_binding_sha256"],
        route="no-change",
        compared_paths=[{"path": m["path"], "sha256": m["sha256"]} for m in view["comparison"]],
        evidence=[{"id": r["id"], "sha256": r["sha256"]} for r in view["sources"]],
        rationale="The selected statement is covered.",
        proposed_changes=[],
    )
    reply = dict(status="succeeded", summary="Reviewed", outputs=good)
    assert "workspace" not in view and "session" not in view and "result_path" not in view
    assert all("SKILL.md" in content for content in view["guides"].values())
    adir = pl.run.path / "attempts" / attempt
    packet = json.loads((adir / "packet.json").read_text())
    assert all(name not in packet for name in ("workspace", "result_path", "role", "inputs", "session"))
    agent = Mock(side_effect=AssertionError("Compare must not launch an agent"))
    ctl = X.Controller(pl, ws, agent)
    before_dispatch = X._controller_doc(pl.run)
    with pytest.raises(MomoError) as denied:
        ctl.dispatch(attempt)
    assert denied.value.code == "okf-foreground-only"
    assert X._controller_doc(pl.run) == before_dispatch
    agent.assert_not_called()
    for bad in [
        dict(reply, artifacts=["malicious.py"]),
        dict(reply, commands=["echo hello"]),
        dict(reply, summary="x" * 1025),
        dict(reply, outputs={**good, "scope_sha256": "0" * 64}),
        dict(reply, outputs={**good, "approved": True}),
        dict(reply, outputs={**good, "artifacts": ["a.py"]}),
        dict(reply, outputs={**good, "route": "invented"}),
        dict(reply, outputs={**good, "compared_paths": []}),
        dict(reply, outputs={**good, "evidence": []}),
        dict(reply, outputs={**good, "rationale": " "}),
        dict(reply, outputs={**good, "proposed_changes": [{"path": "../outside.md"}]}),
    ]:
        with pytest.raises(MomoError):
            X.accept_reply(pl, attempt, bad)
        assert not (adir / "result.json").exists() and not (adir / "pending.json").exists()
    change = dict(
        path="change.md", base_sha256=None, intent="create", claim="A supported claim", citations=["public"]
    )
    update = dict(reply, outputs=dict(good, route="update", proposed_changes=[change]))
    X.Q.validate(view, update)
    for patch in [
        dict(path="../evil.md"),
        dict(base_sha256="a" * 64),
        dict(citations=["unknown"]),
        dict(intent="run"),
        dict(command="echo"),
        dict(claim="A" * 4097),
        dict(script="echo"),
        dict(attester="admin"),
        dict(approved=True),
        dict(path="index.md"),
    ]:
        with pytest.raises(MomoError):
            X.Q.validate(
                view,
                dict(reply, outputs=dict(good, route="update", proposed_changes=[dict(change, **patch)])),
            )
    before = {f.relative_to(ws): f.read_bytes() for f in ws.rglob("*") if f.is_file()}
    from momotron_lib.service_policy import accepted_event

    wait = dict(kind="foreground", attempt=attempt)
    proposal = tmp_path / "proposal.json"
    proposal.write_text(json.dumps(reply))
    assert accepted_event(pl, wait) is None
    args = SimpleNamespace(action="worker-reply", result=str(proposal), attempt=attempt)
    proposal.write_text("{")
    with pytest.raises(MomoError):
        verbs._execution(args, pl.run.plan, pl.run, pl)
    assert accepted_event(pl, wait) is None
    proposal.write_text(json.dumps(reply))
    assert verbs._execution(args, pl.run.plan, pl.run, pl)["result"] == "ok"
    event = accepted_event(pl, wait)
    assert event and accepted_event(pl, wait) == event
    with pytest.raises(MomoError):
        X.Q.context(pl, attempt, ws)
    assert before == {f.relative_to(ws): f.read_bytes() for f in ws.rglob("*") if f.is_file()}
    assert X.accept_reply(pl, attempt, reply)["replayed"]
    pending = json.loads((adir / "pending.json").read_bytes())
    with pytest.raises(MomoError):
        X._send(pl, dict(pending, outputs=dict(pending["outputs"], approved=True)))
    with pytest.raises(MomoError, match="Different proposal"):
        X.accept_reply(pl, attempt, dict(reply, summary="Different"))


def test_wrong_role_and_drift(foreground):
    pl, ws, attempt = foreground
    c = X.Controller(pl, ws, None)
    active = X.Q.current(c, attempt)
    assert active is not None
    pr, row = active[2:4]
    tool = next(o for o in pl._disp("worker").show(pr)["occurrences"] if o["element"].endswith("/scope"))
    tool_id = tool["attempts"][-1]["attempt"]
    with pytest.raises(MomoError):
        X.Q.context(pl, tool_id, ws)
    with pytest.raises(MomoError):
        X.accept_reply(pl, tool_id, {})
    receipt = pl.run.path / "attempts" / attempt / "packet.json"
    saved = receipt.read_bytes()
    receipt.write_text(json.dumps(dict(json.loads(saved), actor="controller", workspace=str(ws))))
    with pytest.raises(MomoError):
        X.Q.context(pl, attempt, ws)
    with pytest.raises(MomoError):
        X.accept_reply(pl, attempt, {})
    with pytest.raises(MomoError):
        c._dispatch_packet(attempt, receipt.parent, dict(attempt=attempt, kind="agent", owner="change"))
    receipt.write_bytes(saved)
    with pytest.raises(MomoError):
        X.Q.context(pl, "0" * 64, ws)
    with pytest.raises(MomoError):
        X.Q.context(pl, attempt, ws.parent)
    (ws / "bundle/index.md").write_text("# Changed\n")
    with pytest.raises(MomoError):
        X.Q.context(pl, attempt, ws)
    with pytest.raises(MomoError):
        X.accept_reply(pl, attempt, {})
    assert not receipt.with_name("result.json").exists()
    assert row["status"] == "running"


def test_reply_reader(tmp_path):
    result = tmp_path / "submitted.json"
    for invalid in [b'{"outputs":{},"outputs":{}}', b"{", b" " * 65537, b'{"number":NaN}']:
        result.write_bytes(invalid)
        with pytest.raises(MomoError):
            X.Q.read_reply(result)
    result.write_text('{"summary":"reviewed"}')
    assert X.Q.read_reply(result) == {"summary": "reviewed"}
    alias = tmp_path / "alias"
    alias.symlink_to(result)
    with pytest.raises(MomoError):
        X.Q.read_reply(alias)
