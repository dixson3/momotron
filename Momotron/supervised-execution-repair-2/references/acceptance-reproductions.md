# Acceptance reproduction commands

Run from the repository root with the existing uv development environment. These probes create temporary bundles and use existing test helpers; they do not edit application files. The parent ran both runtime probes and independently confirmed the outputs recorded in acceptance-review.md. Test helper coupling means these commands may need updating after implementation changes.

## Publication interleaving and bound-review cancellation

```bash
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
```

## Long literal request and initial planning binding

```bash
uv run python - <<'PY'
import json
import subprocess
import sys
import tempfile
from pathlib import Path

cli = Path('skills/momotron/scripts/momotron.py').resolve()
with tempfile.TemporaryDirectory(prefix='momo-request-review-') as d:
    p = subprocess.run(
        [sys.executable, str(cli), 'plan', 'start', 'demo',
         '--objective', 'Assess request', '--actor', 'alice', '--request',
         'Please investigate the configuration and propose a durable implementation. ' * 8],
        cwd=d, text=True, capture_output=True,
    )
    print('long request exit:', p.returncode)
    print(p.stderr.strip().splitlines()[-1] if p.stderr.strip() else p.stdout)

with tempfile.TemporaryDirectory(prefix='momo-binding-review-') as d:
    for args in [
        ['init'],
        ['plan', 'start', 'demo', '--objective', 'Inspect this checkout before drafting', '--actor', 'alice'],
        ['run', 'demo', '--bind', f'repo={d}'],
    ]:
        p = subprocess.run([sys.executable, str(cli), *args], cwd=d, text=True, capture_output=True)
        out = json.loads(p.stdout)
        print(args[0], p.returncode, out.get('result'), out.get('error'))
PY
```

The binding probe demonstrates rejection before dispatch. The integration reviewer additionally reproduced it with a project planning-investigate override whose executor explicitly selects `cwd: repo`.
