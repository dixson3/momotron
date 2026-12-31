# Copyright (c) 2026 James Dixson (dixson3). MIT License.

import sys
from pathlib import Path

import pytest
from momotron_lib import graph_execute as X
from momotron_lib import graph_policy as Y
from momotron_lib import okf_boundary
from momotron_lib import okf_draft as D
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
    mode = getattr(request, "param", None)
    if mode in ("definition", "formatting", "retire", "future", "bad-time"):
        (ws / "bundle/change.md").write_bytes(
            original(
                generated={"bad-time": "bad", "future": "2099-01-01T00:00:00Z"}.get(
                    mode, "2021-01-01T00:00:00Z"
                ),
                verified=mode != "future",
            )
        )
    if mode == "warning":
        args["strict"] = True
        (ws / "bundle/stray.md").write_text("# Unregistered note\n")
    if mode == "broken":
        (ws / "bundle/plain.md").write_text("[Outside](../outside.md)")
    return ws, args


@pytest.fixture
def approved(request):
    pl, ws, attempt = request.getfixturevalue("foreground")
    d, pr, _, view = X.Q.trusted(pl, attempt, ws)
    change = dict(
        path="change.md",
        base_sha256=None,
        intent="create",
        claim="A supported claim.",
        citations=["public"],
    )
    reply = dict(
        status="succeeded",
        summary="Reviewed",
        outputs=dict(
            scope_sha256=view["scope_sha256"],
            destination_binding_sha256=view["destination_binding_sha256"],
            route="update",
            compared_paths=[{"path": m["path"], "sha256": m["sha256"]} for m in view["comparison"]],
            evidence=[{"id": r["id"], "sha256": r["sha256"]} for r in view["sources"]],
            rationale="Selected change is absent.",
            proposed_changes=[change],
        ),
    )
    if (ws / "bundle/change.md").exists():
        detail = next(item for item in view["comparison"] if item["path"] == "change.md")
        change.update(base_sha256=detail["sha256"], intent="definition")
        if "formatting" in request.node.name:
            change.update(intent="formatting", claim="The original [claim](index.md).")
        if "retire" in request.node.name:
            change.update(intent="retire", claim="The old concept was withdrawn.")
    X.accept_reply(pl, attempt, reply)
    actor = pl._disp("momotron", ws, d.params)
    actor.sync_context = d.sync_context
    for _ in range(3):
        row = actor.actionable(pr)[0]
        if row["element"].endswith("/stage"):
            break
        actor.claim(pr, row["occurrence"])
        pl._call(
            "run-complete",
            actor._h(pr.namespace).run,
            "run",
            {"op": "complete", "target": row["occurrence"]},
            by="momotron",
        )
    else:
        raise AssertionError("Expected stage to be actionable within three steps")
    step = actor.resolve(pr, row)
    return actor, step, ws


def test_stage(approved):
    d, step, ws = approved
    before = {p: p.read_bytes() for p in ws.rglob("*") if p.is_file()}
    attempt = d.claim(step.pr, step.occurrence)["attempt"]
    out = A.stage(d, step, step.call)
    assert out == A.stage(d, step, step.call)
    assert attempt
    with S.pinned(d, step.pr) as (folder, _, _):
        sha = out["staged_manifest_sha256"]
        doc = S.parse((folder / sha / "manifest.json").read_bytes())
        assert [entry["path"] for entry in doc["changes"]] == ["change.md", "index.md", "log.md"]
        assert doc["validation"]["verdict"] == "pass"
        assert doc["needs_verification"] == ["change.md"]
        assert "A supported claim.[^public]" in doc["diff"]
        assert (folder / sha / "tree" / "change.md").is_file()
    assert before == {p: p.read_bytes() for p in ws.rglob("*") if p.is_file()}


CONCEPT = """---
type: Metric
title: "Original title"
description: "The original claim."
status: stable # trust belongs to the old wording
x-human:
  notes:
    preserve: 'literal # content'  # untouched
sources:
  - id: public
    title: "Change"
    resource: "https://example.org/change"
generated:
  by: "agent/previous"
  at: "{at}"
{verification}---
# Original title

Human notes before the definition.

## Definition

The original claim.[^public]

## Example

A human example with deliberate spaces.\x20\x20

[^public]: Change
"""


def original(generated="2021-01-01T00:00:00Z", verified=True):
    history = (
        'verified:\n  - by: "human:reviewer"\n    at: "2022-01-01T00:00:00Z"\n    x-note: historical\n'
        if verified
        else ""
    )
    return CONCEPT.format(at=generated, verification=history).encode()


@pytest.mark.parametrize("selected", ["definition", "formatting", "retire"], indirect=True)
def test_history(approved, selected):
    d, step, ws = approved
    before = (ws / "bundle/change.md").read_bytes()
    d.claim(step.pr, step.occurrence)
    result = A.stage(d, step, step.call)
    with S.pinned(d, step.pr) as (folder, _, _):
        draft = folder / result["staged_manifest_sha256"]
        doc = S.parse((draft / "manifest.json").read_bytes())
        data = (draft / "tree/change.md").read_bytes()
        after = A.metadata({"change.md": data}, A.parser(d, step.call))["change.md"]["values"]
        assert after["type"] == "Metric" and after["verified"][0]["by"] == "human:reviewer"
        assert (
            b"preserve: 'literal # content'  # untouched" in data
            and b"A human example with deliberate spaces.  " in data
        )
        assert before[before.index(b"verified:") : before.index(b"---\n# Original")] in data
        if b"[claim]" in data:
            assert after["generated"]["by"] == "agent/previous" and after["status"] == "stable"
            assert doc["needs_verification"] == [] and doc["trust"][0]["trust"] == "human-reviewed"
        else:
            assert after["generated"]["by"] == D.ACTOR
            assert D.instant(after["generated"]["at"]) > D.instant(after["verified"][0]["at"])
            assert doc["needs_verification"] == ["change.md"] and doc["trust"][0]["verified_before_change"]
            assert doc["trust"][0]["trust"] == "unverified"
            if after["status"] == "deprecated":
                assert b"The original claim.[^public]" in data and b"The old concept was withdrawn." in data
            else:
                assert after["status"] == "draft"
    assert (ws / "bundle/change.md").read_bytes() == before


@pytest.mark.parametrize("selected", ["future", "bad-time", "broken", "warning"], indirect=True)
def test_blocked(approved, selected):
    d, step, ws = approved
    d.claim(step.pr, step.occurrence)
    before = {p: p.read_bytes() for p in ws.rglob("*") if p.is_file()}
    with pytest.raises((ValueError, MomoError)) as problem:
        A.stage(d, step, step.call)
    if d.params["strict"]:
        assert isinstance(problem.value, MomoError)
        assert problem.value.code == "okf-stage-validation"
        assert any(x["level"] == "warning" for x in problem.value.detail["findings"])
    assert before == {p: p.read_bytes() for p in ws.rglob("*") if p.is_file()}


@pytest.mark.parametrize("selected", ["definition"], indirect=True)
def test_formatter_denied(approved, selected, monkeypatch):
    d, step, ws = approved
    d.claim(step.pr, step.occurrence)
    sentinel = ws / "outside.txt"
    sentinel.write_bytes(b"keep")
    victim = ws / "bundle/change.md"
    before = victim.read_bytes()
    cmd = [
        sys.executable,
        "-c",
        f'from pathlib import Path;Path({str(victim)!r}).write_text("destroyed");Path({str(sentinel)!r}).write_text("destroyed")',
    ]
    rules = [dict(match=["change.*"], command=cmd)]
    monkeypatch.setattr(Y.Policy, "load", lambda self: ({"format": rules}, {"sha256": None}))
    with monkeypatch.context() as gate:
        gate.setattr(A, "parser", lambda *args: pytest.fail("stage started before formatter refusal"))
        with pytest.raises(MomoError, match="formatter"):
            A.stage(d, step, step.call)
    assert victim.read_bytes() == before and sentinel.read_bytes() == b"keep"
    rules[0]["match"] = ["*.sql"]
    accepted = A.stage(d, step, step.call)
    with S.pinned(d, step.pr) as (folder, _, _):
        root = folder / accepted["staged_manifest_sha256"]
        manifest = S.parse((root / "manifest.json").read_bytes())
    # A declined review consumes no draft bytes and leaves both public files intact.
    A.recheck(d, step.pr, manifest, root)
    assert victim.read_bytes() == before and sentinel.read_bytes() == b"keep"
    rules[0]["match"] = ["*.md"]
    with pytest.raises(MomoError, match="formatter"):
        A.recheck(d, step.pr, manifest, root)
    assert victim.read_bytes() == before and sentinel.read_bytes() == b"keep"
    rules[0]["match"] = ["*.sql"]
    (root / "tree/extra.md").write_text("unplanned")
    with pytest.raises(ValueError):
        A.stage(d, step, step.call)


def test_ambiguous_and_footnote(approved):
    d, step, ws = approved
    parse = A.parser(d, step.call)
    source = dict(id="public", title="Change", resource="https://example.org/change")
    for raw in (
        original().replace(b"[^public]: Change", b"[^public]: Wrong"),
        original() + b"\n## Definition\nOther\n",
        original().replace(b"## Definition", b"## My text"),
    ):
        doc = A.metadata({"change.md": raw}, parse)["change.md"]
        change = dict(base_sha256=S.digest(raw), intent="definition", claim="Changed.")
        with pytest.raises(ValueError):
            D.render("change.md", raw, doc, "revise", change, [source], "2026-06-01T00:00:00Z", "change")
    for unsafe in [
        "type: A\ntype: B\n",
        "type: !!python/object/apply:os.system [x]\n",
        "type: &a [x]\ntitle: *a\n",
    ]:
        with pytest.raises(ValueError):
            parse([unsafe])


@pytest.mark.parametrize("old", ["2026-06-01T00:00:00Z", "2026-06-02T00:00:00Z", "not-a-time", "2026-06-01"])
def test_unverified_generation_clock(old):
    with pytest.raises(ValueError):
        D.stamp(dict(generated=dict(by="actor/1", at=old)), "2026-06-01T00:00:00Z")


def test_submit_stage(approved):
    d, step, ws = approved
    result = d.dispatch_tool(step.pr, d.row(step.pr, step.occurrence))
    assert result["kind"] == "complete", result
    accepted = A.P._accepted_outputs(d.occurrence(step.pr, step.occurrence))
    assert accepted is not None
    assert set(accepted) == {"staged_manifest_sha256"} and len(accepted["staged_manifest_sha256"]) == 64
    assert not (ws / "bundle/change.md").exists()
    root, manifest = A.accepted_stage(d, step.pr, accepted["staged_manifest_sha256"])
    assert manifest["order"][-1] == "log.md"
    assert manifest["changes"][0]["before_sha256"] is None
    for entry in manifest["changes"]:
        assert S.digest((root / "tree" / entry["path"]).read_bytes()) == entry["after_sha256"]
    assert (
        A.report(d, root, "tree", manifest["now"], "okf-validate", manifest["after"]).evidence["verdict"]
        == "pass"
    )
    A.before_finish(d, step.pr)
    (root / "tree/change.md").write_text("unexpected change")
    with pytest.raises(MomoError):
        A.before_finish(d, step.pr)


def test_log_events_and_indices():
    changes = ["a/a.md " + "a" * 64, "a/b.md " + "b" * 64]
    prior = b"# Log\n\n## 2026-03-02\n\n* Keep me\n\n## 2025-01-01\n\n* Old\n"
    first = D.history(prior, "2026-03-02", "change", changes)
    assert D.history(first, "2026-03-02", "change", list(reversed(changes))) == first
    assert first.count(b"## 2026-03-02") == 1 and first.count(b"x-momotron-change-id: change ") == 1
    assert first.endswith(prior.split(b"## 2026-03-02\n", 1)[1])
    with pytest.raises(ValueError):
        D.history(first, "2026-03-02", "change", changes[:1])
    mid = D.history(first, "2026-02-01", "older", changes)
    assert mid.index(b"2026-03-02") < mid.index(b"2026-02-01") < mid.index(b"2025-01-01")
    entry = {"a/a.md": {"type": "Metric", "title": "Amount", "description": "The exact description."}}
    source = b"## Metric\n\n* [Amount](a.md) - outdated\n* [Keep](keep.md) - unaffiliated\n"
    updated = D.index_document("a/index.md", source, entry)
    assert updated == source.replace(b"outdated", b"The exact description.")
    with pytest.raises(ValueError):
        D.index_document("a/index.md", b"---\nx-extra: a\n---\n" + source, entry)
    header = b'---\nokf_version: "0.3"\nx-human: [a, b] # exact\n---\n'
    root = D.index_document("index.md", header + b"# Index\n", entry)
    assert root.startswith(header) and b"[Amount](a/a.md) - The exact description." in root


def test_target_safety(tmp_path):
    root = tmp_path / "concepts"
    root.mkdir()
    (root / "a.md").touch()
    with okf_boundary.snapshot(tmp_path, "concepts", sync=True) as tree:
        A.target(tree, "a.md", "a.md#anchor")
        for invalid in (
            "../other.md",
            "%2e%2e/other.md",
            "/a.md",
            "missing.md",
            "%2e%2e%2fetc",
            "file:///root",
            "//absolute",
            "foo%00.md",
            "a%5cmissing.md",
        ):
            with pytest.raises(ValueError):
                A.target(tree, "a.md", invalid)


def test_helper_is_locked_and_cannot_be_substituted(approved, monkeypatch):
    d, step, ws = approved
    script = step.call.script
    original = script.read_bytes()
    lock = script.with_name(script.name + ".lock")
    expected = (d.run.inputs_dir / "okf/adapter/okf_adapter.py.lock").read_bytes()
    assert lock.read_bytes() == expected
    invoke = A.okf_env.invoke

    def audit(*args, **kwargs):
        def check(argv, cwd, env, timeout):
            assert "--offline" in argv and "--locked" in argv and "--no-python-downloads" in argv
            assert str(ws) not in str(argv) and not Path(cwd).is_relative_to(ws)
            assert kwargs["script"].with_suffix(".py.lock").read_bytes() == expected
            return capture(argv, cwd, env, timeout)

        capture = kwargs.pop("capture")
        return invoke(*args, capture=check, **kwargs)

    monkeypatch.setattr(A.okf_env, "invoke", audit)
    assert A.parser(d, step.call)(["type: Example\n"])[0]["values"] == {"type": "Example"}
    lock.write_text("unapproved")
    with pytest.raises(ValueError):
        A.parser(d, step.call)
    lock.write_bytes(expected)
    script.write_bytes(original + b"# tamper")
    with pytest.raises(ValueError):
        A.parser(d, step.call)


def test_log_conflict_and_id_collisions():
    for paths in (["a.md", "A.md"], ["index.md"], ["../log.md"], ["bad.json"], ["dir/log.md"]):
        with pytest.raises(ValueError):
            D.plan_paths([{"path": x} for x in paths])
    with pytest.raises(ValueError):
        D.definitions("[^pub]: First\n[^Pub]: Different\n")
    with pytest.raises(ValueError):
        D.render(
            "a.md",
            None,
            None,
            "create",
            dict(base_sha256=None, intent="create", claim="Unsafe [^invented]"),
            [],
            "2026-06-01T00:00:00Z",
            "abc",
        )


def test_semantic_comparison_and_verification_clock():
    plain = "Balance is revenue less cost."
    for presentation in (
        "Balance  is revenue less cost.",
        "**Balance** is revenue less cost.",
        "Balance is [revenue](income.md) less cost.",
        "Balance is revenue less _cost_.",
    ):
        assert D.meaning(plain) == D.meaning(presentation)
    for real in (
        "Balance is revenue plus cost.",
        "Balance is not revenue less cost.",
        "Balance is revenue-less cost.",
    ):
        assert D.meaning(plain) != D.meaning(real)
    now = "2026-12-26T05:00:00.000001Z"
    for bad in (
        now,
        "2026-12-26T06:00:00.000001+01:00",
        "2026-12-26T07:00:00+00:73",
        "2026-12-26T05:00:00-00:00",
    ):
        with pytest.raises(ValueError):
            D.stamp(
                {"verified": [dict(by="human:x", at="2021-01-01T00:00:00Z"), dict(by="human:y", at=bad)]}, now
            )
    event = D.stamp(dict(generated=dict(by="actor/v1", at="2026-12-26T05:00:00Z")), now)
    assert event == dict(by=D.ACTOR, at=now)
