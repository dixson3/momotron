# Reviewer probe: revise checks only a *pending* intent, not a publication-conflict.
# Path: conflict -> cancel (allowed) -> revise. SPEC REQ-MOMO-014.c1 lists both as refused.
# Run: PYTHONPATH=skills/momotron/scripts:tests uv run python <this file>
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from helpers import make_project
from momotron_lib import adapters as A
from momotron_lib import ledger as L
from momotron_lib import planning as P
from momotron_lib.errors import MomoError
from pytest import MonkeyPatch
from test_planning import start
from test_planning_safety import Crash, asset_worker, crash_at, publish_ready


def try_(label, fn):
    try:
        r = fn()
        print(f"  {label}: ALLOWED -> {str(r)[:200]}")
        return r
    except MomoError as e:
        print(f"  {label}: refused {e.code}")
    return None


with TemporaryDirectory() as t, MonkeyPatch.context() as mp:
    b, cfg = start(make_project(Path(t), mp))
    publish_ready(b, cfg, asset_worker())
    P.FAULT_HOOK = crash_at("plan-assets:moved-old")
    try:
        P.publish(b, cfg)
    except Crash:
        pass
    P.FAULT_HOOK = None
    os.replace(b.path / ".plan-assets.pubold", b.path / "plan-assets")
    (b.path / "plan-assets" / "foreign.txt").write_text("neither old nor new")
    P.recover_publication(b)
    print("block before:", (L.publication_block(b.ledger().read()) or {}).get("kind"))
    try_("cancel", lambda: P.cancel(b, "alice", "cancel during conflict"))
    try_("revise", lambda: P.revise(b, "alice", "revise during conflict"))
    st = b.ledger().read()
    print(
        "after revise: planning",
        st["planning"]["status"],
        "block",
        (L.publication_block(st) or {}).get("kind"),
        "runs",
        {k: v["status"] for k, v in st["runs"].items()},
    )
    out = A.run(b, cfg=cfg, max_steps=1)
    print("run:", {k: out.get(k) for k in ("result", "phase", "run", "attempt")})
    print("mixed foreign file still on disk:", (b.path / "plan-assets" / "foreign.txt").exists())
