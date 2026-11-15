"""acpx session identity, native receipts and acknowledged model/config selection
(REQ-MOMO-008.e; acceptance finding A4 of the supervised-execution plan)."""

import json
import os
import platform

import pytest
from helpers import approve_plan, make_bundle, make_project, plan_doc
from momotron_lib import adapters as A
from momotron_lib import adapters_ext as X
from momotron_lib import bundle as bmod
from momotron_lib import ledger as L
from momotron_lib import sessions as S
from momotron_lib.errors import MomoError
from momotron_lib.schema import validate_config
from test_adapters import FIX, log_lines, make_exe, wait_for

pytestmark = pytest.mark.req("REQ-MOMO-008")
AGENT = {"kind": "agent", "role": "worker", "cwd": "repo"}


@pytest.fixture
def fake(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    make_exe(bin_dir, "acpx", FIX / "fake_acpx.py")
    monkeypatch.setenv("FAKE_ACPX_LOG", str(tmp_path / "acpx.log"))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    for k in ("FAKE_ACPX_MODE", "FAKE_ACPX_SHOW", "FAKE_ACPX_SET", "FAKE_ACPX_NOMODEL", "FAKE_ACPX_MODELS"):
        monkeypatch.delenv(k, raising=False)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    proj = make_project(tmp_path, monkeypatch)

    def bundle(plan_id="plan-a"):
        doc = plan_doc(steps=[{"id": "s1", "title": "one", "type": "task", "executor": AGENT}])
        doc["bindings"] = {"repo": {"description": "shared checkout"}}
        b, cfg = make_bundle(proj, doc, plan_id=plan_id)
        bmod.freeze(b, cfg)
        approve_plan(b)
        bmod.record_bindings(b, bmod.parse_bindings(b, [f"repo={checkout}"]))
        return b

    return {
        "tmp": tmp_path,
        "bundle": bundle,
        "checkout": checkout,
        "log": tmp_path / "acpx.log",
        "db": tmp_path / "acpx.log.db.json",
    }


def acpx(cfg=None, provenance=None):
    return {
        "current": A.CurrentSession(),
        "acpx": X.AcpxAdapter({"timeout": 60, **(cfg or {})}, provenance=provenance),
    }


def receipt(b, aid="product:s1#1"):
    return b.ledger().read()["attempts"][aid]["receipt"]


def calls(fake, word):
    return [c for c in log_lines(fake["log"]) if word in c]


def result_of(b, aid="product:s1#1"):
    return json.loads((L.attempt_dir(b.path, aid) / "result.json").read_text())


def reap(*receipts):
    for r in receipts:
        if r.get("pid"):
            X.with_group(r["pid"], 9)


# ------------------------------------------------------------------ identity


def test_attempt_ids_that_sanitize_identically_get_distinct_sessions():
    state = {"plan_id": "p"}
    a1 = {"id": "product:work/step#1", "run": "product", "node": "work/step"}
    a2 = {"id": "product:work-step#1", "run": "product", "node": "work-step"}
    n1 = S.session_identity(state, a1, "/bundle")["session_name"]
    n2 = S.session_identity(state, a2, "/bundle")["session_name"]
    assert n1 != n2
    assert n1 == S.session_identity(state, a1, "/bundle")["session_name"]  # stable


def test_identity_distinguishes_bundle_location_role_group_and_generation():
    a = {"id": "product:s1#1", "run": "product", "node": "s1"}
    s1: dict = {"plan_id": "p"}
    s2: dict = {"plan_id": "p"}
    base = S.session_identity(s1, a, "/x")
    assert base["policy"] == S.POLICY_FRESH and base["generation"] == 1
    assert base["group"] == "attempt:product:s1#1"  # default: no carryover between attempts
    names = {
        base["session_name"],
        S.session_identity(s2, a, "/x")["session_name"],  # another bundle uid
        S.session_identity(s1, a, "/copy")["session_name"],  # relocated copy
        S.session_identity(s1, a, "/x", role="r")["session_name"],
        S.session_identity(s1, a, "/x", group="g")["session_name"],
        S.session_identity(s1, a, "/x", generation=2)["session_name"],
    }
    assert len(names) == 6
    assert s1["identity"]["bundle_uid"] != s2["identity"]["bundle_uid"]


def test_two_bundles_in_one_checkout_never_share_or_cancel_each_others_session(fake, monkeypatch):
    monkeypatch.setenv("FAKE_ACPX_MODE", "hang")
    ba, bb = fake["bundle"]("plan-a"), fake["bundle"]("plan-b")
    assert A.run(ba, "acpx", adapters=acpx())["result"] == "in-progress"
    assert A.run(bb, "acpx", adapters=acpx())["result"] == "in-progress"
    ra, rb = receipt(ba), receipt(bb)
    try:
        assert ra["cwd"] == rb["cwd"] == str(fake["checkout"].resolve())
        assert ra["session"] != rb["session"]
        assert ra["native"]["acp_session_id"] != rb["native"]["acp_session_id"]
        assert ra["identity"]["bundle_uid"] != rb["identity"]["bundle_uid"]
        assert wait_for(lambda: len(calls(fake, "prompt")) == 2)
        out = acpx()["acpx"].cancel(ba, ba.ledger().read()["attempts"]["product:s1#1"], "james")
        assert out["session_target"] == "verified"
        cancels = calls(fake, "cancel")
        assert [c[c.index("-s") + 1] for c in cancels] == [ra["session"]]
        assert wait_for(lambda: not X._alive(ra["pid"]))
        assert X._alive(rb["pid"])  # the other bundle's work is untouched
        assert bb.ledger().read()["attempts"]["product:s1#1"]["state"] == "running"
    finally:
        reap(ra, rb)


def test_replaced_session_is_not_cancelled_by_name(fake, monkeypatch):
    monkeypatch.setenv("FAKE_ACPX_MODE", "hang")
    b = fake["bundle"]()
    A.run(b, "acpx", adapters=acpx())
    r = receipt(b)
    try:
        db = json.loads(fake["db"].read_text())
        key = next(k for k in db if k.endswith("\0" + r["session"]))
        db[key]["acp"] = "someone-elses-session"
        fake["db"].write_text(json.dumps(db))
        ad = acpx()["acpx"]
        assert ad.status(b, b.ledger().read()["attempts"]["product:s1#1"])["session_target"] == "replaced"
        out = ad.cancel(b, b.ledger().read()["attempts"]["product:s1#1"], "james")
        assert out["session_target"] == "replaced" and not calls(fake, "cancel")
        att = b.ledger().read()["attempts"]["product:s1#1"]
        assert att["state"] == "interrupted" and "replaced" in att["interrupted"]["reason"]
    finally:
        reap(r)


def test_missing_session_is_reported_never_claimed(fake, monkeypatch):
    monkeypatch.setenv("FAKE_ACPX_MODE", "hang")
    b = fake["bundle"]()
    A.run(b, "acpx", adapters=acpx())
    r = receipt(b)
    try:
        fake["db"].write_text("{}")
        st = acpx()["acpx"].status(b, b.ledger().read()["attempts"]["product:s1#1"])
        assert st["session_target"] == "missing" and st["native_now"] == {"available": False}
        assert "acpx_status" not in st
    finally:
        reap(r)


def test_receipt_from_another_host_is_not_live(fake):
    ad = acpx()["acpx"]
    att = {"receipt": {"adapter": "acpx", "pid": os.getpid(), "identity": {"host": platform.node()}}}
    assert ad.probe(att) == "running"
    att["receipt"]["identity"]["host"] = "elsewhere.invalid"
    assert ad.probe(att) == "unknown"


# --------------------------------------------------------- model selection


def test_default_model_is_recorded_but_not_claimed_as_acknowledged(fake):
    b = fake["bundle"]()
    A.run(b, "acpx", adapters=acpx(provenance="project:/x/.momotron/config.json"))
    r = receipt(b)
    assert r["selection"]["requested_model"] is None and r["selection"]["acknowledged"] is False
    assert r["selection"]["effective_model"] == "m-default"
    assert r["effective"]["config_source"] == "project:/x/.momotron/config.json"
    assert r["effective"]["session_policy"] == S.POLICY_FRESH
    assert wait_for(lambda: len(calls(fake, "prompt")) == 1)
    reap(r)


def test_advertised_model_is_set_and_acknowledged_before_prompting(fake):
    b = fake["bundle"]()
    A.run(b, "acpx", adapters=acpx({"model": "m-alt", "config": {"effort": "high"}}))
    r = receipt(b)
    sel = r["selection"]
    assert sel["acknowledged"] is True and sel["effective_model"] == "m-alt"
    assert sel["options"]["model"] == {"requested": "m-alt", "effective": "m-alt", "acknowledged": True}
    assert sel["options"]["effort"]["acknowledged"] is True
    assert wait_for(lambda: len(calls(fake, "prompt")) == 1)
    log = log_lines(fake["log"])
    first_prompt = next(i for i, c in enumerate(log) if "prompt" in c)
    assert all(i < first_prompt for i, c in enumerate(log) if "set" in c)
    reap(r)


@pytest.mark.parametrize(
    "cfg,envs,code",
    [
        ({"model": "m-nope"}, {}, "model-unadvertised"),
        ({"model": "m-alt"}, {"FAKE_ACPX_SET": "ignore"}, "selection-unacknowledged"),
        ({"model": "m-alt"}, {"FAKE_ACPX_SET": "fail"}, "selection-rejected"),
        ({"model": "m-alt"}, {"FAKE_ACPX_SHOW": "fail"}, "selection-unverifiable"),
        ({"model": "m-alt"}, {"FAKE_ACPX_NOMODEL": "1"}, "model-control-unsupported"),
        ({"config": {"temperature": "1"}}, {}, "config-unadvertised"),
        ({"config": {"effort": "max"}}, {}, "config-value-unadvertised"),
    ],
)
def test_unsupported_selection_never_falls_back_to_a_default(fake, monkeypatch, cfg, envs, code):
    for k, v in envs.items():
        monkeypatch.setenv(k, v)
    b = fake["bundle"]()
    A.run(b, "acpx", adapters=acpx(cfg))
    assert not calls(fake, "prompt")
    r = receipt(b)
    assert r["selection"]["problem"]["code"] == code and r["selection"]["acknowledged"] is False
    assert result_of(b)["status"] == "failed" and result_of(b)["outputs"]["reason"] == code
    if code == "model-unadvertised":
        assert not calls(fake, "set")


def test_show_unavailable_without_selection_still_runs_with_unknown_native_ids(fake, monkeypatch):
    monkeypatch.setenv("FAKE_ACPX_SHOW", "fail")
    b = fake["bundle"]()
    A.run(b, "acpx", adapters=acpx())
    r = receipt(b)
    assert r["native"] == {"available": False} and r["selection"]["effective_model"] is None
    assert wait_for(lambda: len(calls(fake, "prompt")) == 1)
    reap(r)


def test_config_schema_accepts_model_and_string_config_only():
    ok = validate_config({"acpx": {"model": "m", "config": {"effort": "high"}}}, "t")
    assert ok["acpx"]["model"] == "m"
    with pytest.raises(MomoError):
        validate_config({"acpx": {"config": {"effort": 3}}}, "t")
    with pytest.raises(MomoError):
        validate_config({"acpx": {"models": ["m"]}}, "t")
