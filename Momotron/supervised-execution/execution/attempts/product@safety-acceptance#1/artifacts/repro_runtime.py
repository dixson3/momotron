# Reproduction of R1/R2 from references/acceptance-reproductions.md, adapted only
# to report exceptions raised by the interleaved transitions (current code is
# expected to refuse them while a publication intent is pending).
# Run: PYTHONPATH=skills/momotron/scripts:tests uv run python <this file>
from pathlib import Path
from tempfile import TemporaryDirectory

from helpers import make_project
from momotron_lib import planning as P
from momotron_lib import runner as R
from momotron_lib.errors import MomoError
from pytest import MonkeyPatch
from test_planning import STEP, Worker, drive, reject_review, start, to_review_handoff

print("=== R1 publication interleaving ===")
with TemporaryDirectory() as t, MonkeyPatch.context() as mp:
    b, cfg = start(make_project(Path(t), mp))
    w = Worker()
    to_review_handoff(b, cfg, w)
    R.start_review(b, "alice")
    reject_review(b, cfg, w)
    P.revise(b, "alice", "new draft")
    w.steps = [STEP, dict(STEP, id="s2", depends_on=["s1"])]
    original = P._apply
    before_disk = {}

    def step(label, fn, *a):
        try:
            r = fn(*a)
            print(f"  {label}: ALLOWED")
            return r
        except MomoError as e:
            print(f"  {label}: refused {e.code}")
            return None

    def interleave(bundle, pub, fail_after=None):
        before_disk["digest"] = bundle.definition_digest()
        step("start_review", R.start_review, bundle, "alice")
        a = step("claim review", R.claim, bundle)
        if a:
            step("submit", R.submit, bundle, a["attempt"], {"status": "succeeded"})
            step("decide", R.decide, bundle, a["attempt"], {"decision": "accept", "reason": "ok"})
        step("approve", R.approve, bundle, "alice", "approve existing candidate")
        step("claim s1", R.claim, bundle, "s1")
        original(bundle, pub, fail_after)

    mp.setattr(P, "_apply", interleave)
    try:
        drive(b, cfg, w)
        print("publication: completed")
    except MomoError as e:
        print("publication error:", e.code)
    st = b.ledger().read()
    print("locked_digest:", st.get("locked_digest"))
    print("locked digest matches disk:", st["locked_digest"] == b.definition_digest())
    print("publication pending:", bool(st["planning"]["publication"]))
    print("approval present:", bool(st.get("approval")))
    print("product runs:", sorted(k for k, v in st["runs"].items() if v.get("kind") == "product"))

print("=== R2 bound-review cancellation ===")
with TemporaryDirectory() as t, MonkeyPatch.context() as mp:
    b, cfg = start(make_project(Path(t), mp))
    w = Worker()
    to_review_handoff(b, cfg, w)
    R.start_review(b, "alice")
    drive(b, cfg, w)
    P.cancel(b, "alice", "stop lifecycle")
    print("child after cancel:", b.ledger().read()["runs"]["review-1"]["status"])
    try:
        print("approved after cancel:", bool(R.approve(b, "alice", "approve")["approval"]))
    except MomoError as e:
        print("approve after cancel refused:", e.code)
    print("planning status:", b.ledger().read()["planning"]["status"])
