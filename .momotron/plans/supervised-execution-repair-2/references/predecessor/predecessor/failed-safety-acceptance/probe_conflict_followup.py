# Reviewer probe: consequences of `plan cancel` and `plan adopt` accepted during a
# publication-conflict (SPEC REQ-MOMO-014.c1 lists both as refused).
# Run: PYTHONPATH=skills/momotron/scripts:tests uv run python <this file>
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from helpers import make_project
from momotron_lib import adapters as A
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
        print(f"  {label}: ALLOWED -> {str(r)[:200]}")
        return r
    except MomoError as e:
        print(f"  {label}: refused {e.code}: {e.message[:160]}")
    except Exception as e:  # noqa: BLE001
        print(f"  {label}: error {type(e).__name__}: {str(e)[:160]}")
    return None


def conflicted(t, mp):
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
    rec = P.recover_publication(b) or {}
    return b, cfg, str(rec.get("attempt"))


def show(b, label):
    st = b.ledger().read()
    blk = L.publication_block(st) or {}
    runs = {k: v["status"] for k, v in st["runs"].items()}
    print(
        f"  [{label}] planning={st['planning']['status']} block={blk.get('kind')} "
        f"cand_rev={st['planning']['candidate']['revision']} runs={runs}"
    )


print("=== cancel during conflict, then recover retry/fail of the publish attempt ===")
for action in ("retry", "fail"):
    with TemporaryDirectory() as t, MonkeyPatch.context() as mp:
        b, cfg, aid = conflicted(t, mp)
        print("action", action, "publish attempt", aid)
        try_("cancel", lambda b=b: P.cancel(b, "alice", "cancel during conflict"))
        show(b, "after cancel")
        try_(f"recover {action}", lambda b=b, a=aid, act=action: R.recover(b, a, act, "alice", "reconcile"))
        show(b, "after recover")
        st = b.ledger().read()
        print("  publish attempt state:", st["attempts"][aid]["state"])
        try_(
            "run",
            lambda b=b, c=cfg: {
                k: v
                for k, v in A.run(b, cfg=c, max_steps=1).items()
                if k in ("result", "phase", "run", "error")
            },
        )
        show(b, "after run")

print("=== adopt during conflict: is the mixed definition recorded as a candidate? ===")
with TemporaryDirectory() as t, MonkeyPatch.context() as mp:
    b, cfg, aid = conflicted(t, mp)
    st = b.ledger().read()
    conf = st["planning"]["publication_conflicts"][-1]
    disk = b.definition_digest()
    print(
        "  disk digest equals staged:",
        disk == conf["staged_digest"],
        "equals base:",
        disk == conf["base_digest"],
    )
    try_("adopt", lambda: P.adopt(b, "alice", "adopt during conflict"))
    show(b, "after adopt")
    print("  block still in force after adopt:", bool(L.publication_block(b.ledger().read())))
    try_("recover retry", lambda: R.recover(b, aid, "retry", "alice", "adopted mixture"))
    show(b, "after recover")
