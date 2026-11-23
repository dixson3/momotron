import json
import re
import subprocess
import sys
from pathlib import Path

B = Path(sys.argv[1])
REPO = Path(sys.argv[2])
T = Path(sys.argv[3])
pred = B / "references/predecessor/failed-safety-acceptance"
CR = B / "plan-assets/check-repair.py"
CE = B / "plan-assets/check-evidence.py"
LOGS = {
    "probe_conflict.py": "probe-conflict.log",
    "probe_conflict_revise.py": "probe-conflict-revise.log",
    "probe_conflict_followup.py": "probe-conflict-followup.log",
    "probe_cancel_host.py": "probe-cancel-host.log",
}
raw = {p: (pred / l).read_text() for p, l in LOGS.items()}


def log(o, code=0):
    return "".join(f"### {p}\n{v.rstrip()}\nexit_code: {code}\n" for p, v in o.items())


def run(*a, script=CR):
    r = subprocess.run([sys.executable, str(script), *map(str, a)], capture_output=True, text=True)
    return r.returncode, (r.stdout + r.stderr).strip()[-160:]


# realistic post: real logs with ALLOWED for adopt/cancel/revise turned into refusals
def fix(t):
    return re.sub(r"(adopt|cancel|revise): ALLOWED.*", r"\1: refused publication-conflict", t)


post = {p: fix(v) for p, v in raw.items()}
post["probe_cancel_host.py"] = (
    raw["probe_cancel_host.py"]
    .replace("'cancelled': True", "'cancelled': True, 'signalled': False")
    .replace("KILLED rc=-15", "alive")
)
art = T / "art"
art.mkdir(parents=True, exist_ok=True)
paths = [
    m.group(1) for m in re.finditer(r"^[0-9a-f]{64}\s+(\S+)", (pred / "tree-identity.txt").read_text(), re.M)
]
sh = subprocess.run(["shasum", "-a", "256", *paths], cwd=REPO, capture_output=True, text=True).stdout
(art / "tree-baseline.txt").write_text(sh)
(art / "baseline-probes.log").write_text(log(raw))


def case(name, postd, want):
    (art / "post-probes.log").write_text(log(postd) if isinstance(postd, dict) else postd)
    c, o = run("repair", art, B)
    print(("ok  " if (c == 0) == want else "GAP "), name, c, o.splitlines()[-1] if o else "")


case("real shasum baseline + realistic post", post, True)
# revise masking: conflict-revise probe shows cancel refused then revise refused planning-active (revise conflict check absent)
m = dict(post)
m["probe_conflict.py"] = post["probe_conflict.py"].replace(
    "revise: refused planning-active", "revise: refused planning-active"
)
m["probe_conflict_revise.py"] = (
    "block before: conflict\n  cancel: refused publication-conflict\n  revise: refused planning-active\nrevise-probe exit 0\n"
)
case("revise refused only for planning-active (revise fix absent) -- should fail", m, False)
# refusal for unrelated code everywhere
u = {p: re.sub(r"refused publication-conflict", "refused not-revisable", v) for p, v in post.items()}
case("all refusals carry unrelated codes -- should fail", u, False)
# duplicate sections: unrepaired run first, repaired run second
d = log(raw) + log(post)
case("post log contains unrepaired run then repaired run -- arguably should fail", d, False)
# probe output 'error' instead of refusal for cancel in one probe but refused elsewhere
e = dict(post)
e["probe_conflict.py"] = post["probe_conflict.py"].replace(
    "cancel: refused publication-conflict", "cancel: error RuntimeError: boom"
)
case("cancel errors (not refused) in probe_conflict, refused elsewhere", e, True)
# acceptance: one combined check naming all probes
acc = T / "acc"
acc.mkdir(exist_ok=True)
(acc / "all.log").write_text("".join(post.values()))
f = [
    {
        "predecessor": x,
        "predecessor_severity": "high",
        "severity": "info",
        "evidence": "",
        "impact": "",
        "disposition": "resolved",
    }
    for x in ("F1", "F2", "F3")
]
doc = {
    "schema": "supervised-execution-evidence/2",
    "summary": "s",
    "verdict": "PASS",
    "independent_session": True,
    "findings": f,
    "coverage": {"section-1": "x", "section-2": "x", "section-3": "x"},
    "checks": [{"argv": ["sh", "-c", " ".join(LOGS)], "exit_code": 0, "log": "all.log"}],
}
(acc / "acceptance.json").write_text(json.dumps(doc))
print(
    "acc: one combined check, wrong predecessor_severity (F3 high), empty evidence ->",
    run("acceptance", acc / "acceptance.json"),
    run("review", acc / "acceptance.json", script=CE)[0],
)
# acceptance with F1 recorded twice under different text plus finding medium for unrelated new issue
doc2 = dict(doc)
doc2["findings"] = f + [{"severity": "medium", "evidence": "new", "impact": "x", "disposition": "open"}]
(acc / "acceptance.json").write_text(json.dumps(doc2))
print(
    "acc + new medium finding -> repair-acceptance",
    run("acceptance", acc / "acceptance.json")[0],
    "check-evidence",
    run("review", acc / "acceptance.json", script=CE)[0],
)
