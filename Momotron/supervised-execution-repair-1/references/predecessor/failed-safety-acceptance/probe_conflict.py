# Reviewer probe: which definition-sensitive transitions refuse while an interrupted
# publication awaits human reconciliation (publication-conflict), per SPEC REQ-MOMO-014.c1.
# Also probes the same calls while an intent is pending (publish-pending).
# Run: PYTHONPATH=skills/momotron/scripts:tests uv run python <this file>
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from helpers import make_project
from momotron_lib import ledger as L
from momotron_lib import planning as P
from momotron_lib import runner as R
from momotron_lib.errors import MomoError
from pytest import MonkeyPatch
from test_planning import start
from test_planning_safety import Crash, asset_worker, crash_at, publish_ready


def try_(label, fn):
    try:
        r = fn()
        print(f"  {label}: ALLOWED -> {str(r)[:160]}")
    except MomoError as e:
        print(f"  {label}: refused {e.code}")
    except Exception as e:  # noqa: BLE001
        print(f"  {label}: error {type(e).__name__}: {str(e)[:160]}")


def crashed(t, mp):
    b, cfg = start(make_project(Path(t), mp))
    publish_ready(b, cfg, asset_worker())
    P.FAULT_HOOK = crash_at("plan-assets:moved-old")
    try:
        P.publish(b, cfg)
    except Crash:
        pass
    P.FAULT_HOOK = None
    return b, cfg


print("=== conflict state (live member damaged) ===")
for call in ("cancel", "revise", "adopt"):
    with TemporaryDirectory() as t, MonkeyPatch.context() as mp:
        b, cfg = crashed(t, mp)
        os.replace(b.path / ".plan-assets.pubold", b.path / "plan-assets")
        (b.path / "plan-assets" / "foreign.txt").write_text("neither old nor new")
        rec = P.recover_publication(b) or {}
        blk0 = L.publication_block(b.ledger().read()) or {}
        print(call, "recover:", rec.get("recovered"), "block:", blk0.get("kind"))
        fn = {
            "cancel": lambda b=b: P.cancel(b, "alice", "cancel during conflict"),
            "revise": lambda b=b: P.revise(b, "alice", "revise during conflict"),
            "adopt": lambda b=b: P.adopt(b, "alice", "adopt during conflict"),
        }[call]
        try_(call, fn)
        st = b.ledger().read()
        blk = L.publication_block(st)
        print(
            "  after: planning",
            st["planning"]["status"],
            "block",
            blk and blk["kind"],
            "candidate rev",
            st["planning"]["candidate"]["revision"],
        )

print("=== pending state: planning-run submit/decide are exempt by design ===")
with TemporaryDirectory() as t, MonkeyPatch.context() as mp:
    b, cfg = crashed(t, mp)
    st = b.ledger().read()
    print("  pending:", bool(st["planning"]["publication"]))
    open_planning = [
        a
        for a, v in st["attempts"].items()
        if v["state"] in ("running", "submitted") and st["runs"][v["run"]]["kind"] == "planning"
    ]
    print("  open planning attempts (other than publish):", open_planning)
    try_("claim", lambda: R.claim(b))
    try_("recover other", lambda: R.recover(b, "nonexistent", "retry", "alice", "x"))
