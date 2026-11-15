PYTHONPATH=skills/momotron/scripts:tests uv run python - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from pytest import MonkeyPatch
from test_planning import *

with TemporaryDirectory() as t, MonkeyPatch.context() as mp:
    b, cfg = start(make_project(Path(t), mp))
    w = Worker()
    to_review_handoff(b, cfg, w)
    R.start_review(b, 'alice')
    reject_review(b, cfg, w)
    P.revise(b, 'alice', 'new draft')
    w.steps = [STEP, dict(STEP, id='s2', depends_on=['s1'])]
    original = P._apply

    def interleave(bundle, pub, fail_after=None):
        R.start_review(bundle, 'alice')
        a = R.claim(bundle)
        R.submit(bundle, a['attempt'], {'status': 'succeeded'})
        R.decide(bundle, a['attempt'], {'decision': 'accept', 'reason': 'ok'})
        R.approve(bundle, 'alice', 'approve existing candidate')
        R.claim(bundle, 's1')
        original(bundle, pub, fail_after)

    mp.setattr(P, '_apply', interleave)
    try:
        drive(b, cfg, w)
    except MomoError as e:
        print('publication error:', e.code)
    st = b.ledger().read()
    print('locked digest matches disk:', st['locked_digest'] == b.definition_digest())
    print('publication pending:', bool(st['planning']['publication']))

with TemporaryDirectory() as t, MonkeyPatch.context() as mp:
    b, cfg = start(make_project(Path(t), mp))
    w = Worker()
    to_review_handoff(b, cfg, w)
    R.start_review(b, 'alice')
    drive(b, cfg, w)
    P.cancel(b, 'alice', 'stop lifecycle')
    print('child after cancel:', b.ledger().read()['runs']['review-1']['status'])
    print('approved after cancel:', bool(R.approve(b, 'alice', 'approve')['approval']))
    print('planning status:', b.ledger().read()['planning']['status'])
PY

## Long literal request and initial planning binding

