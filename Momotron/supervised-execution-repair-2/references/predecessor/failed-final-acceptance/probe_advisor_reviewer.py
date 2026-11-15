"""Independent final-acceptance probes (reviewer-authored; not application tests).

Run from the repository root:
  uv run pytest -q -p no:cacheprovider --rootdir=<artifact_dir> <artifact_dir>/probe_advisor_reviewer.py
"""

import stat
import sys
from pathlib import Path

import pytest

REPO = Path("/Users/james/workspace/dixson3/momotron")
sys.path.insert(0, str(REPO / "tests"))
sys.path.insert(0, str(REPO / "skills" / "momotron" / "scripts"))

from helpers import approve_plan, make_bundle, make_project, plan_doc  # noqa: E402
from momotron_lib import advisor as AV  # noqa: E402
from momotron_lib import bundle as bmod  # noqa: E402
from momotron_lib import progress as PG  # noqa: E402
from momotron_lib import runner as R  # noqa: E402
from momotron_lib import supervisor as SV  # noqa: E402

STEP = {"id": "s1", "title": "one", "type": "task", "executor": {"kind": "agent", "role": "worker"}}


def script(tmp_path, name, body):
    p = tmp_path / f"{name}.py"
    p.write_text(body)
    exe = tmp_path / name
    exe.write_text(f"#!{sys.executable}\nimport runpy\nrunpy.run_path({str(p)!r}, run_name='__main__')\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return str(exe)


@pytest.fixture
def b(tmp_path, monkeypatch):
    proj = make_project(tmp_path, monkeypatch)
    bb, cfg = make_bundle(proj, plan_doc(steps=[STEP]))
    bmod.freeze(bb, cfg)
    approve_plan(bb)
    aid = R.claim(bb, "s1")["attempt"]
    PG.emit(bb, aid, "milestone", {"name": "started"}, seq=1)
    return bb


# Probe 1: a backend that never answers the probe (hangs past the timeout).
HANG = "import time\ntime.sleep(30)\n"
# Probe 2: a backend that exits immediately with an error and writes nothing.
CRASH = "import sys\nsys.exit(3)\n"


@pytest.mark.parametrize("name,body", [("hang", HANG), ("crash", CRASH)])
def test_probe_certifies_backend_that_never_completed_the_probe(b, tmp_path, name, body):
    exe = script(tmp_path, f"{name}-advisor", body)
    cfg = {"advisor": {"argv": [exe, "{packet}", "{result}"], "timeout": 1}}
    rec = AV.probe(b, cfg)
    print(
        f"\n[{name}] probe record: certified={rec['certified']} results={rec['results']} "
        f"backend_error={rec['backend_error']!r}"
    )
    cap = AV.capability(b.ledger().read(), cfg)
    print(f"[{name}] capability status: {cap['status']}")
    # Expected by the contract: a backend that did not complete the probe has not shown denial,
    # so it must stay capability-unavailable. This assertion documents the observed behaviour.
    assert rec["certified"] is False, "backend certified although it never completed the probe"


SAFE = r"""
import json, sys
packet, result = sys.argv[1], sys.argv[2]
open(result, "w").write('{"proposals": []}')
"""


def test_advisor_call_budget_lost_update_between_two_passes(b, tmp_path, monkeypatch):
    """Pass A reads the call counter before taking the lease; pass B completes in between."""
    exe = script(tmp_path, "safe-advisor", SAFE)
    cfg = {"advisor": {"argv": [exe, "{packet}", "{result}"], "timeout": 10, "max_calls": 20}}
    assert AV.probe(b, cfg)["certified"] is True
    real_acquire = SV.acquire
    fired = {"done": False}

    def acquire_with_interleave(bundle, owner, now, *a, **kw):
        if owner == "A" and not fired["done"]:
            fired["done"] = True
            AV.advise(bundle, cfg, "B", now)  # a second, complete advisory pass
        return real_acquire(bundle, owner, now, *a, **kw)

    monkeypatch.setattr(SV, "acquire", acquire_with_interleave)
    AV.advise(b, cfg, "A", 1000.0)
    calls = (b.ledger().read().get("advisor") or {}).get("calls")
    print(f"\nadvisor backend invocations: 2; recorded calls: {calls}")
    assert calls == 2, f"two backend calls made but only {calls} reserved"
