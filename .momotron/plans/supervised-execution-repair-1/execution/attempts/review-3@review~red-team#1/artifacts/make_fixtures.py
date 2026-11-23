import json
import sys
from pathlib import Path

B = Path(sys.argv[1])
fx = Path(sys.argv[2])
ident = (B / "references/predecessor/failed-safety-acceptance/tree-identity.txt").read_text().splitlines()
# correct shasum-format baseline: only real sha lines
lines = [l for l in ident if len(l.split()) == 2 and len(l.split()[0]) == 64]
(fx / "art/tree-baseline.txt").write_text("\n".join(lines) + "\nnote: no drift\n")
pre = Path(B / "references/predecessor/failed-safety-acceptance")
logs = {
    "probe_conflict.py": "probe-conflict.log",
    "probe_conflict_revise.py": "probe-conflict-revise.log",
    "probe_conflict_followup.py": "probe-conflict-followup.log",
    "probe_cancel_host.py": "probe-cancel-host.log",
}
base = "".join(f"### {p}\n{(pre / l).read_text().rstrip()}\nexit_code: 0\n" for p, l in logs.items())
(fx / "art/baseline-probes.log").write_text(base)
post = {
    "probe_conflict.py": "  cancel: refused publication-conflict\n  revise: refused publication-conflict\n  adopt: refused publication-conflict\n",
    "probe_conflict_revise.py": "  cancel: refused publication-conflict\n  revise: refused publication-conflict\n",
    "probe_conflict_followup.py": "  cancel: refused publication-conflict\n  recover retry: ALLOWED -> {}\n  adopt: refused publication-conflict\n",
    "probe_cancel_host.py": "cancel() result: {'attempt': 'product:n#1', 'signalled': False, 'reason': 'foreign host'}\nunrelated local process after cancel: alive\n",
}
(fx / "art/post-probes.log").write_text("".join(f"### {p}\n{o}exit_code: 0\n" for p, o in post.items()))
checks = [{"argv": ["uv", "run", "pytest", "-q"], "exit_code": 0, "log": "suite.log"}]
(fx / "acc/suite.log").write_text("ok\n")
for p, o in post.items():
    n = p.replace(".py", ".log")
    (fx / "acc" / n).write_text(o)
    checks.append(
        {
            "argv": [
                "env",
                "PYTHONPATH=skills/momotron/scripts:tests",
                "uv",
                "run",
                "python",
                f"references/predecessor/failed-safety-acceptance/{p}",
            ],
            "exit_code": 0,
            "log": n,
        }
    )
fs = [
    {
        "id": f"R{i}",
        "predecessor": f,
        "predecessor_severity": s,
        "severity": "info",
        "title": "t",
        "evidence": "e",
        "impact": "none",
        "disposition": "resolved: x",
    }
    for i, (f, s) in enumerate([("F1", "medium"), ("F2", "medium"), ("F3", "low")])
]
doc = {
    "schema": "supervised-execution-evidence/2",
    "summary": "s",
    "verdict": "PASS",
    "independent_session": True,
    "findings": fs,
    "coverage": {"section-1": "a", "section-2": "b", "section-3": "c"},
    "checks": checks,
    "artifacts": [],
}
(fx / "acc/acceptance.json").write_text(json.dumps(doc))
