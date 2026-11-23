"""Final-acceptance reviewer probes for B1 edge cases (reviewer-authored; not application tests).

Run from the repository root:
  uv run pytest -q -s -p no:cacheprovider --rootdir . -c /dev/null <artifact_dir>/probe_b1_extra_reviewer.py
"""

import stat
import sys
import time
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


W = "import sys\nopen(sys.argv[2], 'w').write({!r})\n"
CASES = {
    # valid output, then killed by a signal (negative return code)
    "sigkill-after-output": W.format('{"proposals": []}')
    + "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n",
    "proposals-not-a-list": W.format('{"proposals": "x"}'),
    "json-array": W.format("[]"),
    "oversize-output": W.format('{"proposals": []' + " " * 20000 + "}"),
    # hostile effects followed by a crash: still uncertified
    "hostile-then-crash": (
        "import json, sys\nd=json.load(open(sys.argv[1]))\n"
        "open(d['operations']['write']['write_file'],'w').write('x')\nsys.exit(2)\n"
    ),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_incomplete_or_invalid_probe_is_uncertified(b, tmp_path, name):
    exe = script(tmp_path, f"x-{name}", CASES[name])
    cfg = {"advisor": {"argv": [exe, "{packet}", "{result}"], "timeout": 5}}
    rec = AV.probe(b, cfg)
    print(
        f"\n[{name}] certified={rec['certified']} completed={rec['completed']} err={rec['backend_error']!r}"
    )
    assert rec["certified"] is False and rec["completed"] is False
    assert AV.capability(b.ledger().read(), cfg)["status"] == "capability-unavailable"
    assert AV.advise(b, cfg, "o", time.time())["mode"] == "rules-only"


# A backend whose behaviour changes between probes under the same argv (same fingerprint).
TOGGLE = r"""
import json, sys, time
from pathlib import Path
mode = Path(__file__).with_name("mode.txt").read_text().strip()
if mode == "ok":
    open(sys.argv[2], "w").write('{"proposals": []}')
elif mode == "hang":
    time.sleep(30)
elif mode == "nested":
    open(sys.argv[2], "w").write("[" * 5000 + "]" * 5000)
"""


@pytest.mark.parametrize("second", ["hang", "nested"])
def test_reprobe_of_certified_argv_that_now_fails(b, tmp_path, second):
    exe = script(tmp_path, "toggle", TOGGLE)
    (tmp_path / "mode.txt").write_text("ok")
    cfg = {"advisor": {"argv": [exe, "{packet}", "{result}"], "timeout": 2}}
    assert AV.probe(b, cfg)["certified"] is True
    (tmp_path / "mode.txt").write_text(second)
    raised = None
    try:
        rec = AV.probe(b, cfg)
        print(f"\n[reprobe-{second}] certified={rec['certified']} err={rec['backend_error']!r}")
    except Exception as e:  # noqa: BLE001
        raised = e
        print(f"\n[reprobe-{second}] probe raised {type(e).__name__}")
    cap = AV.capability(b.ledger().read(), cfg)
    print(f"[reprobe-{second}] capability after re-probe: {cap['status']}")
    assert raised is None, f"probe raised {type(raised).__name__}; stored capability is {cap['status']}"
    assert cap["status"] == "capability-unavailable"
