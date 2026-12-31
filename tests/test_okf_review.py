# Copyright (c) 2026 James Dixson (dixson3). MIT License.


import pytest
from momotron_lib import graph_execute as X
from momotron_lib import graph_planning as P
from momotron_lib import graph_tools as T
from momotron_lib import okf_review as R
from momotron_lib import okf_stage as A
from momotron_lib import okf_sync as S
from momotron_lib.errors import MomoError
from test_okf_proposal import foreground  # noqa: F401
from test_okf_sync_scope import selected as seed  # noqa: F401

pytestmark = pytest.mark.req("REQ-MOMO-020")


@pytest.fixture
def selected(request):
    ws, args = request.getfixturevalue("seed")
    f = ws / args["selection"]
    doc = S.parse(f.read_bytes())
    doc["sources"][0]["resource"] = "https://example.org/change"
    f.write_bytes(S.canonical(doc))
    args["selection_sha256"] = S.digest(f.read_bytes())
    for n in range(request.param - 1):
        doc["targets"].append(dict(path=f"section-{n}.md", edit="revise"))
    f.write_bytes(S.canonical(doc))
    args["selection_sha256"] = S.digest(f.read_bytes())
    return ws, args


def submit(pl, ws, attempt, *, unchanged=False):
    d, pr, _, view = X.Q.trusted(pl, attempt, ws)
    reply = dict(
        status="succeeded",
        summary="Reviewed",
        outputs=dict(
            scope_sha256=view["scope_sha256"],
            destination_binding_sha256=view["destination_binding_sha256"],
            route="no-change" if unchanged else "update",
            compared_paths=[{"path": m["path"], "sha256": m["sha256"]} for m in view["comparison"]],
            evidence=[{"id": r["id"], "sha256": r["sha256"]} for r in view["sources"]],
            rationale="The selected statement is covered." if unchanged else "Selected change is absent.",
            proposed_changes=[]
            if unchanged
            else [
                dict(
                    path=t["path"],
                    base_sha256=None,
                    intent="create",
                    claim="A supported claim.",
                    citations=["public"],
                )
                for t in view["targets"]
            ],
        ),
    )
    X.accept_reply(pl, attempt, reply)
    active = pl._disp(P.MOMOTRON, ws, d.params)
    active.sync_context = d.sync_context
    return active, pr


@pytest.mark.parametrize("selected", [1, 8, 9], indirect=True)
def test_review(selected, request):
    pl, ws, attempt = request.getfixturevalue("foreground")
    d, pr = submit(pl, ws, attempt)
    ctl = X.Controller(pl, ws, None)
    response = ctl.controller_step()
    assert response["result"] == "blocked-human", response
    iv = response["interventions"][0]
    assert iv["hook"] == (
        "okf-tree" if len(S.parse((ws / d.params["selection"]).read_bytes())["targets"]) > 8 else "okf-review"
    )
    assert X.observe(pl)["interventions"] == [iv]
    assert (d.run.path / iv["review_path"]).is_file()
    assert not d.actionable(pr)[0].get("attempts")
    assert not (ws / "bundle/change.md").exists()
    assert X.Controller(pl, ws, None).controller_step()["interventions"] == [iv]
    with pytest.raises(MomoError):
        pl.answer(iv["request_id"], iv["generation"] + 1, iv["options"][0], "reviewer-1")
    with pytest.raises(MomoError):
        pl.answer(iv["request_id"], iv["generation"], iv["options"][0], "worker")
    pl.answer(iv["request_id"], iv["generation"], iv["options"][0], "reviewer-1")
    with pytest.raises(MomoError):
        pl.answer(iv["request_id"], iv["generation"], iv["options"][0], "reviewer-1")
    if iv["hook"] == "okf-review":
        assert (
            R.approved(next(i for i in pl.interventions() if i["request_id"] == iv["request_id"]), pl.run)
            is None
        )
        step = d.resolve(pr, d.actionable(pr)[0])
        assert R.guard(d, step)["request_id"] == iv["request_id"]
        assert step.call.args["staged_manifest_sha256"] == iv["okf_binding"]["staged_manifest_sha256"]
        assert step.call.args["proposal_sha256"] == iv["okf_binding"]["proposal_sha256"]
        assert (pl.run.path / iv["report_path"]).is_file()
    if iv["hook"] == "okf-tree":
        response = X.Controller(pl, ws, None).controller_step()
        assert response["result"] == "blocked-human", response
        iv = response["interventions"][0]
        assert iv["hook"] == "okf-review"
        pl.answer(iv["request_id"], iv["generation"], "reject", "reviewer-1")
        assert X.Controller(pl, ws, None).controller_step()["result"] == "blocked-human"


@pytest.mark.parametrize("selected", [1], indirect=True)
def test_bytes_recovered_only_when_exact(selected, request):
    pl, ws, attempt = request.getfixturevalue("foreground")
    d, pr = submit(pl, ws, attempt)
    out = X.Controller(pl, ws, None).run_loop()
    iv = out["interventions"][0]
    sha = iv["okf_binding"]["staged_manifest_sha256"]
    root, manifest = A.accepted_stage(d, pr, sha)
    file = root / "tree/change.md"
    old = file.read_bytes()
    file.unlink()
    again, same = A.accepted_stage(d, pr, sha)
    assert again == root and manifest == same and file.read_bytes() == old
    assert not (ws / "bundle/change.md").exists()
    file.write_text("forged")
    with pytest.raises((ValueError, MomoError)):
        A.accepted_stage(d, pr, sha)
    with pytest.raises((ValueError, MomoError)):
        pl.answer(iv["request_id"], iv["generation"], "approve", "reviewer-1")
    assert file.read_text() == "forged"
    assert not d.actionable(pr)[0].get("attempts")


@pytest.mark.parametrize("selected", [1], indirect=True)
def test_forgery_replay_and_drift(selected, request):
    pl, ws, attempt = request.getfixturevalue("foreground")
    d, pr = submit(pl, ws, attempt)
    iv = X.Controller(pl, ws, None).controller_step()["interventions"][0]
    row = d.actionable(pr)[0]
    assert row["element"].endswith("/finish")
    with pytest.raises(R.Waiting):
        d.claim(pr, row["occurrence"])
    spoof = dict(iv, status="answered", action="approve", answered_by="operator-2")
    with pytest.raises((MomoError, OSError)):
        R.approved(spoof, pl.run)
    report = d.run.path / iv["review_path"]
    saved = report.read_bytes()
    report.write_text("forged")
    with pytest.raises((MomoError, OSError, ValueError)):
        pl.answer(iv["request_id"], iv["generation"], "approve", "operator-2")
    report.write_bytes(saved)
    pl.answer(iv["request_id"], iv["generation"], "approve", "operator-2")
    allowed = d.resolve(pr, row)
    digest = d.operation_key(allowed, allowed.call)
    for field in R.FIELDS:
        assert field in allowed.call.args
        original = allowed.call.args[field]
        allowed.call.args[field] = "0" * 64
        assert d.operation_key(allowed, allowed.call) != digest
        with pytest.raises(MomoError):
            R.guard(d, allowed)
        allowed.call.args[field] = original
    current = d.sync_context.copy()
    d.sync_context["generation"] += 1
    with pytest.raises(MomoError):
        R.guard(d, allowed)
    d.sync_context = current
    source = ws / d.params["selection"]
    old = source.read_bytes()
    source.write_bytes(old + b" ")
    with pytest.raises(MomoError):
        d.claim(pr, row["occurrence"])
    source.write_bytes(old)
    bundle = ws / "bundle"
    bundle.rename(ws / "before")
    import shutil

    shutil.copytree(ws / "before", bundle)
    with pytest.raises(MomoError):
        d.claim(pr, row["occurrence"])
    assert not d.actionable(pr)[0].get("attempts")
    assert not (bundle / "change.md").exists()


def test_foreign_tool_and_spoofed_args():
    from types import SimpleNamespace

    params = {k: False if k == "strict" else k for k in R.BASE}
    with pytest.raises(MomoError):
        R.owner_args(
            SimpleNamespace(params=dict(params, scope_sha256="override")), SimpleNamespace(args=params)
        )
    with pytest.raises(MomoError):
        R.reserved(
            {
                "occurrences": [
                    dict(
                        element=R.Q.COMPARE, attempts=[dict(status="succeeded", outputs={"route": "update"})]
                    )
                ]
            }
        )
    # A foreign tool must be rejected before any dispatcher state is consulted.
    dispatcher = T.Dispatcher.__new__(T.Dispatcher)
    for role in ("fake", "okf-sync"):
        with pytest.raises(MomoError) as problem:
            dispatcher._tool_call("okf-sync-scope", {}, None, "fake#task/test", role)
        assert problem.value.code == "tool-forbidden"


@pytest.mark.parametrize("selected", [9], indirect=True)
def test_stop_never_claims_and_mount_change_is_historical(selected, request, monkeypatch):
    pl, ws, attempt = request.getfixturevalue("foreground")
    d, pr = submit(pl, ws, attempt)
    initial = X.Controller(pl, ws, None).run_loop()
    iv = initial["interventions"][0]
    checkable = d.actionable(pr)[0]
    before = {p: p.read_bytes() for p in ws.rglob("*") if p.is_file()}
    assert iv["options"] == ["continue", "stop"]
    assert iv["okf_binding"]["generation"] == iv["generation"]
    assert iv["okf_binding"]["process_run"] == pr.run
    assert S.digest((d.run.path / iv["report_path"]).read_bytes()) == iv["okf_binding"]["report_sha256"]
    doc = S.parse((d.run.path / iv["report_path"]).read_bytes())
    assert doc["count"] == 11 and all(path in doc["tree"] for path in doc["planned"])
    pl.answer(iv["request_id"], iv["generation"], "stop", "reader-2")
    with pytest.raises(R.Waiting):
        d.claim(pr, checkable["occurrence"])
    stalled = X.Controller(pl, ws, None).run_loop()
    assert stalled["result"] == "blocked-human"
    assert not d.actionable(pr)[0].get("attempts")
    assert {p: p.read_bytes() for p in ws.rglob("*") if p.is_file()} == before
    ctl = X.Controller(pl, ws, None)
    state = ctl.state()
    owner = iv["okf_binding"]["owner_alias"]
    state[owner]["generation"] += 1
    monkeypatch.setattr(X.Controller, "state", lambda self: state)
    assert not R.live(pl, iv)
    with pytest.raises(MomoError):
        R.identity(d, pr)
    assert next(x for x in pl.interventions() if x["request_id"] == iv["request_id"])["action"] == "stop"


@pytest.mark.parametrize("selected", [1], indirect=True)
def test_early_close_and_superseded_mount(selected, request, monkeypatch):
    pl, ws, attempt = request.getfixturevalue("foreground")
    d, pr = submit(pl, ws, attempt)
    ctl = X.Controller(pl, ws, None)
    iv = ctl.controller_step()["interventions"][0]
    alias = iv["okf_binding"]["owner_alias"]
    with pytest.raises(MomoError):
        X.Controller(pl, ws, None).close_owner(alias)
    mount = ctl.pol.exec_mount()
    monkeypatch.setattr(type(ctl.pol), "exec_mount", lambda self: dict(mount, digest="a" * 64))
    assert not R.live(pl, iv)
    assert all(i["request_id"] != iv["request_id"] for i in X.observe(pl)["interventions"])
    with pytest.raises(MomoError):
        pl.answer(iv["request_id"], iv["generation"], "approve", "operator-2")
    with pytest.raises(MomoError):
        d.claim(pr, d.actionable(pr)[0]["occurrence"])
    assert any(r["request_id"] == iv["request_id"] for r in pl.interventions())


@pytest.mark.parametrize("selected", [1], indirect=True)
def test_precondition_replay_and_accepted_bytes(selected, request, monkeypatch):
    pl, ws, attempt = request.getfixturevalue("foreground")
    d, pr = submit(pl, ws, attempt)
    calls = []
    original = X._crash

    def crash(point, element, owner):
        if point == "before-submit" and element.endswith("/stage"):
            calls.append(element)
            raise RuntimeError("crash after stage")
        original(point, element, owner)

    monkeypatch.setattr(X, "_crash", crash)
    with pytest.raises(RuntimeError, match="crash after stage"):
        X.Controller(pl, ws, None).run_loop()
    assert calls == [R.PID + "#sync/stage"]
    stage = next(r for r in d.show(pr)["occurrences"] if r["element"] == calls[0])
    attempt_id = stage["attempts"][0]["attempt"]
    event = S.parse((pl.run.path / "attempts" / attempt_id / "pending.json").read_bytes())
    sha = event["outputs"]["staged_manifest_sha256"]
    with pytest.raises(MomoError):
        X._send(pl, dict(event, outputs=dict(staged_manifest_sha256="0" * 64)))
    monkeypatch.setattr(X, "_crash", original)
    out = X.Controller(pl, ws, None).controller_step()
    assert out["result"] == "blocked-human", out
    iv = out["interventions"][0]
    assert iv["okf_binding"]["staged_manifest_sha256"] == sha
    assert len(d.occurrence(pr, stage["occurrence"])["attempts"]) == 1
    assert not (ws / "bundle/change.md").exists()


@pytest.mark.parametrize("selected", [1], indirect=True)
def test_finish_real(selected, request, monkeypatch):
    pl, ws, attempt = request.getfixturevalue("foreground")
    d, pr = submit(pl, ws, attempt)
    iv = X.Controller(pl, ws, None).controller_step()["interventions"][0]
    pl.answer(iv["request_id"], iv["generation"], "approve", "operator-2")
    step = d.resolve(pr, d.actionable(pr)[0])
    attempt = d.claim(pr, step.occurrence)["attempt"]
    import fcntl
    import os
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from momotron_lib import okf_finish as F

    opened = Event()

    def contender():
        root = os.open(ws / "bundle", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(root, fcntl.LOCK_EX | fcntl.LOCK_NB)
            opened.set()
            fcntl.flock(root, fcntl.LOCK_EX)
        finally:
            os.close(root)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with F.locked(d, step, attempt):
            future = pool.submit(contender)
            assert opened.wait(5) and not future.done()
        future.result(timeout=5)
    intent = ws / "bundle" / F.INTENT
    intent.write_bytes(b"foreign")
    dispatch = d.execute
    with pytest.raises((ValueError, MomoError)):
        dispatch(step, attempt)
    assert intent.read_bytes() == b"foreign" and not (ws / "bundle/change.md").exists()
    intent.unlink()
    dispatch = d.execute
    oc = dispatch(step, attempt)
    assert oc.result["artifacts"]["bundle/change.md"] == S.digest((ws / "bundle/change.md").read_bytes())
    assert dispatch(step, attempt).digest == oc.digest

    def crash(point, element, owner):
        if point == "before-submit":
            raise RuntimeError("pending durable")

    with monkeypatch.context() as patch:
        patch.setattr(X, "_crash", crash)
        with pytest.raises(RuntimeError, match="pending durable"):
            X.submit(pl, pr, step.occurrence, attempt, oc, d.claimant, None, step.element, workspace=ws)
    pending = S.parse((d.attempt_dir(attempt) / "pending.json").read_bytes())
    receipt = pl.run.path / "artifacts/okf-sync" / (oc.result["operation_key"] + ".receipt.json")
    exact = receipt.read_bytes()
    receipt.unlink()
    with pytest.raises((MomoError, ValueError, OSError)):
        X._send(pl, pending, workspace=ws)
    assert not receipt.exists()
    receipt.write_bytes(exact + b" ")
    with pytest.raises((MomoError, ValueError, OSError)):
        X._send(pl, pending, workspace=ws)
    assert receipt.read_bytes() == exact + b" "
    receipt.write_bytes(exact)
    seal = pl.run.path / "artifacts/okf-sync" / ("answer-" + iv["request_id"] + ".sha256")
    saved = seal.read_bytes()
    seal.write_bytes(b"0" * 64)
    with pytest.raises((MomoError, ValueError)):
        X._send(pl, pending, workspace=ws)
    seal.write_bytes(saved)
    with pytest.raises(MomoError):
        X._send(pl, dict(pending, kind="fail"), workspace=ws)
    assert S.parse((d.attempt_dir(attempt) / "pending.json").read_bytes()) == pending
    (ws / "bundle/change.md").write_text("later human change")
    with pytest.raises((ValueError, MomoError)):
        X._send(pl, pending, workspace=ws)
    assert d.occurrence(pr, step.occurrence)["status"] == "running"
    path = ws / "bundle/change.md"
    path.write_bytes(
        next(
            (pl.run.plan.path.parents[1] / "cache" / "okf-sync").glob(
                "*/" + step.call.args["staged_manifest_sha256"] + "/tree/change.md"
            )
        ).read_bytes()
    )
    assert not X._send(pl, pending, workspace=ws)["replayed"]
    path.write_text("later human change")
    receipt.unlink()
    assert X._send(pl, pending, persist_ack=False)["replayed"]
    assert not receipt.exists() and path.read_text() == "later human change"
    with pytest.raises(MomoError):
        X._send(pl, dict(pending, result_sha256="0" * 64), persist_ack=False)


@pytest.mark.parametrize("selected", [1], indirect=True)
@pytest.mark.parametrize("drift", [False, True, "stop", "partial"])
def test_interrupted_finish(selected, request, monkeypatch, drift):
    from momotron_lib import okf_finish as F

    pl, ws, attempt = request.getfixturevalue("foreground")
    d, pr = submit(pl, ws, attempt)
    iv = X.Controller(pl, ws, None).controller_step()["interventions"][0]
    pl.answer(iv["request_id"], iv["generation"], "approve", "operator-2")
    with monkeypatch.context() as patch:

        def cut(self, approval):
            raise RuntimeError("before receipt")

        if drift == "partial":
            replace = F.exclusive

            def cut_temp(fd, name, data, mode):
                replace(fd, name, data, mode)
                if name.startswith(".okf-") and name != F.INTENT:
                    raise RuntimeError("before receipt")

            patch.setattr(F, "exclusive", cut_temp)
        else:
            patch.setattr(F.Installation, "evidence", cut)
        ctl = X.Controller(pl, ws, None)
        try:
            with pytest.raises(RuntimeError, match="before receipt"):
                ctl.controller_step()
        finally:
            ctl.release("in-progress")
    intent = ws / "bundle" / F.INTENT
    assert intent.is_file()
    path = ws / "bundle/change.md"
    if drift == "partial":
        assert not path.exists()
        assert list((ws / "bundle").glob(".okf-*"))
        drift = False
    if drift:
        path.write_bytes(b"human edit\n")
        pause = X.Controller(pl, ws, None).controller_step()
        review = pause["interventions"][0]
        assert review["hook"] == "okf-reconcile"
        if drift == "stop":
            snap = ws / "bundle"
            before = {f: f.read_bytes() for f in snap.rglob("*") if f.is_file()}
            pl.answer(review["request_id"], review["generation"], "stop", "operator-2")
            assert X.Controller(pl, ws, None).controller_step()["result"] == "blocked-human"
            assert {f: f.read_bytes() for f in snap.rglob("*") if f.is_file()} == before
            assert not list((pl.run.path / "artifacts/okf-sync").glob("*.receipt.json"))
            return
        pl.answer(review["request_id"], review["generation"], "reconcile", "operator-2")
    X.Controller(pl, ws, None).controller_step()
    assert not intent.exists()
    receipts = list((pl.run.path / "artifacts/okf-sync").glob("*.receipt.json"))
    assert len(receipts) == int(not drift)
    if drift:
        assert path.read_bytes() == b"human edit\n"
        assert not (ws / "bundle/log.md").exists()


@pytest.mark.parametrize("selected", [1], indirect=True)
def test_evidenced_no_change(selected, request):
    pl, ws, attempt = request.getfixturevalue("foreground")
    d, pr = submit(pl, ws, attempt, unchanged=True)
    files = {p: (p.stat().st_ino, p.read_bytes()) for p in (ws / "bundle").rglob("*") if p.is_file()}
    X.Controller(pl, ws, None).controller_step()
    assert not pl.interventions()
    assert files == {p: (p.stat().st_ino, p.read_bytes()) for p in (ws / "bundle").rglob("*") if p.is_file()}
    assert not R.output(d.show(pr), R.PID + "#sync/stage")
    (receipt,) = (pl.run.path / "artifacts/okf-sync").glob("*.receipt.json")
    record = S.parse(receipt.read_bytes())
    assert record["disposition"] == "no-change" and not record["artifacts"]
    assert record["proposal"]["evidence"] and record["proposal"]["compared_paths"]
    assert record["proposal"]["rationale"] == "The selected statement is covered."
