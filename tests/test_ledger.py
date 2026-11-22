"""Durable ledger: atomic writes, serialization, attempts, recovery (REQ-MOMO-006)."""
import json
import os
import signal
import subprocess
import sys
import textwrap
import time

import pytest
from conftest import SKILL
from momotron_lib import ledger as L
from momotron_lib.errors import MomoError

pytestmark = pytest.mark.req("REQ-MOMO-006")
LIB = str(SKILL / "scripts")


@pytest.fixture
def led(tmp_path):
    b = tmp_path / "bundle"
    b.mkdir()
    lg = L.Ledger(b, "plan-a")
    lg.transact(lambda s: L.new_run(s, "product-1", "product", "d" * 64, ["a", "b"]))
    return lg


def child(code: str, *args) -> subprocess.Popen:
    env = dict(os.environ, PYTHONPATH=LIB)
    return subprocess.Popen([sys.executable, "-c", textwrap.dedent(code), *map(str, args)], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_initial_and_revision_increment(led):
    s = led.read()
    assert s["revision"] == 1 and s["runs"]["product-1"]["nodes"]["a"]["state"] == "pending"
    assert led.path.is_file() and json.loads(led.path.read_text())["revision"] == 1


def test_expected_revision_conflict_writes_nothing(led):
    before = led.path.read_bytes()
    with pytest.raises(MomoError) as ei:
        led.transact(lambda s: s["observations"].append(1), expected_revision=0)
    assert ei.value.code == "revision-conflict"
    assert led.path.read_bytes() == before
    led.transact(lambda s: s["observations"].append(1), expected_revision=1)
    assert led.revision == 2


def test_failed_mutation_writes_nothing(led):
    before = led.path.read_bytes()

    def boom(s):
        s["observations"].append("half")
        raise MomoError("x", "abort")

    with pytest.raises(MomoError):
        led.transact(boom)
    assert led.path.read_bytes() == before


def test_crash_during_replace_leaves_previous_state_and_no_temp(led, monkeypatch):
    before = led.path.read_bytes()

    def crash(src, dst):
        raise OSError("power loss")

    monkeypatch.setattr(L.os, "replace", crash)
    with pytest.raises(OSError):
        led.transact(lambda s: s["observations"].append(1))
    monkeypatch.undo()
    assert led.path.read_bytes() == before
    assert not [p for p in led.dir.iterdir() if p.name.endswith(".tmp")]


def test_two_writers_never_lose_updates(led):
    code = """
        import sys
        from pathlib import Path
        from momotron_lib.ledger import Ledger
        lg = Ledger(Path(sys.argv[1]), "plan-a")
        for i in range(60):
            lg.transact(lambda s: s["observations"].append(sys.argv[2] + str(i)))
    """
    procs = [child(code, led.bundle, tag) for tag in ("x", "y", "z")]
    for p in procs:
        out, err = p.communicate(timeout=120)
        assert p.returncode == 0, err
    s = led.read()
    assert s["revision"] == 1 + 180
    assert len(s["observations"]) == 180 and len(set(s["observations"])) == 180


def test_concurrent_claims_produce_one_attempt(led):
    code = """
        import sys, time
        from pathlib import Path
        from momotron_lib.ledger import Ledger, claim
        from momotron_lib.errors import MomoError
        lg = Ledger(Path(sys.argv[1]), "plan-a")
        while time.time() < float(sys.argv[2]):
            pass
        try:
            lg.transact(lambda s: claim(s, "product-1", "a", sys.argv[3], "current"))
            print("won")
        except MomoError as e:
            print(e.code)
    """
    go = time.time() + 1.0
    procs = [child(code, led.bundle, go, f"c{i}") for i in range(6)]
    outs = [p.communicate(timeout=60)[0].strip() for p in procs]
    assert outs.count("won") == 1 and outs.count("not-claimable") == 5, outs
    s = led.read()
    assert list(s["attempts"]) == ["product-1:a#1"]


def test_kill_during_writes_never_corrupts(led):
    code = """
        import sys
        from pathlib import Path
        from momotron_lib.ledger import Ledger
        lg = Ledger(Path(sys.argv[1]), "plan-a")
        while True:
            lg.transact(lambda s: s["observations"].append("x" * 2000))
    """
    for _ in range(5):
        p = child(code, led.bundle)
        time.sleep(0.4)
        p.send_signal(signal.SIGKILL)
        p.wait()
        s = led.read()  # parses and validates
        assert s["revision"] == 1 + len(s["observations"])


def test_kill_after_claim_then_resume_interrupts_without_retry(led):
    code = """
        import sys, time
        from pathlib import Path
        from momotron_lib.ledger import Ledger, claim, set_receipt
        lg = Ledger(Path(sys.argv[1]), "plan-a")
        lg.transact(lambda s: claim(s, "product-1", "a", "worker", "command"))
        lg.transact(lambda s: set_receipt(s, "product-1:a#1", {"adapter": "command", "pid": 1}))
        print("claimed", flush=True)
        time.sleep(60)
    """
    p = child(code, led.bundle)
    assert p.stdout is not None
    assert p.stdout.readline().strip() == "claimed"
    p.send_signal(signal.SIGKILL)
    p.wait()
    actions = L.resume(led)
    assert actions == [{"attempt": "product-1:a#1", "action": "interrupted",
                        "reason": "no result and no live dispatch after interruption"}]
    s = led.read()
    assert s["runs"]["product-1"]["nodes"]["a"]["state"] == "blocked"
    assert s["attempts"]["product-1:a#1"]["state"] == "interrupted"
    with pytest.raises(MomoError, match="not pending"):
        led.transact(lambda st: L.claim(st, "product-1", "a", "again", "command"))
    assert L.resume(led) == []  # nothing running: idempotent


def test_claim_without_receipt_is_ambiguous_dispatch(led):
    led.transact(lambda s: L.claim(s, "product-1", "a", "w", "acpx"))
    [act] = L.resume(led)
    assert "ambiguous dispatch" in act["reason"]


def test_resume_records_a_proven_result(led):
    led.transact(lambda s: L.claim(s, "product-1", "a", "w", "command"))
    d = L.attempt_dir(led.bundle, "product-1:a#1")
    d.mkdir(parents=True)
    (d / "result.json").write_text(json.dumps({"status": "succeeded", "summary": "done"}))
    assert L.resume(led)[0]["action"] == "result-recovered"
    s = led.read()
    assert s["runs"]["product-1"]["nodes"]["a"]["state"] == "awaiting-decision"
    assert led.get_blob(s["attempts"]["product-1:a#1"]["result"])["summary"] == "done"


def test_resume_leaves_live_background_job_running(led):
    led.transact(lambda s: L.claim(s, "product-1", "a", "w", "acpx"))
    assert L.resume(led, probe=lambda att: "running")[0]["action"] == "still-running"
    assert led.read()["attempts"]["product-1:a#1"]["state"] == "running"


def test_recover_requires_human_actor_and_evidence(led):
    led.transact(lambda s: L.claim(s, "product-1", "a", "w", "command"))
    L.resume(led)
    with pytest.raises(MomoError, match="requires --actor"):
        led.transact(lambda s: L.recover(s, "product-1:a#1", "retry", "", ""))
    led.transact(lambda s: L.recover(s, "product-1:a#1", "retry", "james", "checked: never launched"))
    s = led.read()
    assert s["runs"]["product-1"]["nodes"]["a"]["state"] == "pending"
    led.transact(lambda st: L.claim(st, "product-1", "a", "w", "command"))
    assert "product-1:a#2" in led.read()["attempts"]


def test_stale_result_rejected_without_progress(led):
    led.transact(lambda s: L.claim(s, "product-1", "a", "w", "command"))
    led.transact(lambda s: L.record_result(s, "product-1:a#1", "ref"))
    rev = led.revision
    with pytest.raises(MomoError) as ei:
        led.transact(lambda s: L.record_result(s, "product-1:a#1", "ref2"))
    assert ei.value.code == "stale-attempt" and led.revision == rev


def test_blobs_are_content_addressed_and_tamper_evident(led):
    ref = led.put_blob("packets", {"a": 1})
    assert led.get_blob(ref) == {"a": 1}
    assert led.put_blob("packets", {"a": 1}) == ref
    (led.bundle / ref).write_text('{"a": 2}')
    with pytest.raises(MomoError, match="content digest"):
        led.get_blob(ref)


def test_symlinked_execution_dir_escaping_bundle_rejected(tmp_path):
    b = tmp_path / "b"
    b.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (b / "execution").symlink_to(outside)
    with pytest.raises(MomoError, match="outside the bundle"):
        L.Ledger(b, "p").transact(lambda s: None)


def test_foreign_ledger_rejected(led):
    with pytest.raises(MomoError) as ei:
        L.Ledger(led.bundle, "other-plan").read()
    assert ei.value.code == "ledger-foreign"


def test_projection_is_reconstructible(led):
    led.transact(lambda s: None, event="hello")
    text = L.projection_log(led.read())
    assert "r2 hello" in text and text == L.projection_log(json.loads(led.path.read_text()))


@pytest.mark.parametrize("doc,ok", [
    ({"status": "succeeded"}, True),
    ({"status": "done"}, False),
    ({"status": "failed", "outputs": []}, False),
    ({"status": "succeeded", "extra": 1}, False),
    ([], False),
])
def test_result_schema(doc, ok):
    if ok:
        assert L.validate_result(doc)["status"] == "succeeded"
    else:
        with pytest.raises(MomoError):
            L.validate_result(doc)
