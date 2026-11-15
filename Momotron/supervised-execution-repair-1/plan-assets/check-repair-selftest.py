"""Self-test for check-repair.py (review-3 RT3-1). Builds fixtures in a temporary directory
from the predecessor's real tree-identity.txt and probe logs, then requires every positive case
to pass and every negative case to fail. Also requires the positive acceptance.json to pass the
frozen check-evidence.py review mode, so the two checkers cannot contradict each other.

    check-repair-selftest.py <bundle>
"""

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

LOGS = {
    "probe_conflict.py": "probe-conflict.log",
    "probe_conflict_revise.py": "probe-conflict-revise.log",
    "probe_conflict_followup.py": "probe-conflict-followup.log",
    "probe_cancel_host.py": "probe-cancel-host.log",
}
POST = {
    "probe_conflict.py": "  cancel: refused publication-conflict\n  revise: refused publication-conflict\n"
    "  adopt: refused publication-conflict\n",
    "probe_conflict_revise.py": "  cancel: refused publication-conflict\n  revise: refused publication-conflict\n",
    "probe_conflict_followup.py": "  cancel: refused publication-conflict\n  recover retry: ALLOWED -> {}\n"
    "  adopt: refused publication-conflict\n",
    "probe_cancel_host.py": "cancel() result: {'attempt': 'product:n#1', 'signalled': False, 'reason': 'foreign host'}\n"
    "unrelated local process after cancel: alive\n",
}


def probe_log(outputs, code=0):
    return "".join(f"### {p}\n{o.rstrip()}\nexit_code: {code}\n" for p, o in outputs.items())


def acceptance(directory, outputs, severity="info", probe_argv=True, pred_sev=None, evidence="e", one_check=False):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "suite.log").write_text("ok\n")
    checks = [{"argv": ["uv", "run", "pytest", "-q"], "exit_code": 0, "log": "suite.log"}]
    for probe, out in outputs.items():
        name = probe.replace(".py", ".log")
        (directory / name).write_text(out)
        argv = ["uv", "run", "python", probe] if probe_argv else ["echo", "probe"]
        if one_check:
            argv = ["sh", "-c", " ".join(outputs)]
        checks.append({"argv": argv, "exit_code": 0, "log": name})
    findings = [
        {"predecessor": f, "predecessor_severity": pred_sev or s, "severity": severity, "evidence": evidence,
         "impact": "none",
         "disposition": "resolved: fixed"}
        for f, s in (("F1", "medium"), ("F2", "medium"), ("F3", "low"))
    ]
    doc = {"schema": "supervised-execution-evidence/2", "summary": "s", "verdict": "PASS", "independent_session": True,
           "findings": findings, "coverage": {"section-1": "a", "section-2": "b", "section-3": "c"}, "checks": checks}
    (directory / "acceptance.json").write_text(json.dumps(doc))
    return directory / "acceptance.json"


def main():
    bundle = Path(sys.argv[1]).resolve()
    assets = bundle / "plan-assets"
    pred = bundle / "references/predecessor/failed-safety-acceptance"
    ident = (pred / "tree-identity.txt").read_text()
    raw = {p: (pred / log).read_text() for p, log in LOGS.items()}

    def run(*args, script="check-repair.py"):
        return subprocess.run([sys.executable, str(assets / script), *map(str, args)],
                              capture_output=True, text=True).returncode

    failures = []

    def expect(name, code, ok):
        print(f"{'ok  ' if (code == 0) == ok else 'BAD '} {name}: exit {code} (expected {'pass' if ok else 'fail'})")
        if (code == 0) != ok:
            failures.append(name)

    with tempfile.TemporaryDirectory() as tmp:
        art = Path(tmp) / "art"
        art.mkdir()
        # tree-identity.txt verbatim, metadata lines included, plus a drift note
        (art / "tree-baseline.txt").write_text(ident + "\nnote: drift listed here\n")
        (art / "baseline-probes.log").write_text(probe_log(raw))
        cases = {
            "repair positive": (POST, True),
            "repair unrepaired post": (raw, False),
            "repair post shows NOT KILLED": ({**POST, "probe_cancel_host.py": POST["probe_cancel_host.py"].replace(
                "alive", "NOT KILLED rc=None")}, False),
            "repair post lacks signalled": ({**POST, "probe_cancel_host.py": POST["probe_cancel_host.py"].replace(
                "'signalled': False, ", "")}, False),
            "repair post shows no adopt refusal": (
                {p: o.replace("adopt: refused", "adopt: skipped") for p, o in POST.items()}, False),
            "repair revise refused only for an unrelated reason": (
                {p: o.replace("revise: refused publication-conflict", "revise: refused planning-active")
                 for p, o in POST.items()}, False),
            "repair conflict probes print nothing": (
                {p: ("" if p != "probe_cancel_host.py" else o) for p, o in POST.items()}, False),
        }
        for name, (outputs, ok) in cases.items():
            (art / "post-probes.log").write_text(probe_log(outputs))
            expect(name, run("repair", art, bundle), ok)
        # RT3-1: a baseline in plain `shasum -a 256` format (no metadata lines) must pass
        (art / "tree-baseline.txt").write_text(
            "".join(ln + "\n" for ln in ident.splitlines() if re.match(r"^[0-9a-f]{64}\s", ln)))
        (art / "post-probes.log").write_text(probe_log(POST))
        expect("repair positive, sha-only tree baseline", run("repair", art, bundle), True)
        (art / "tree-baseline.txt").write_text(ident + "\nnote: drift listed here\n")
        (art / "post-probes.log").write_text(probe_log(POST) + probe_log({"probe_conflict.py": raw["probe_conflict.py"]}))
        expect("repair duplicate probe section", run("repair", art, bundle), False)
        (art / "post-probes.log").write_text(probe_log(POST, code=1))
        expect("repair crashed post probe", run("repair", art, bundle), False)
        (art / "post-probes.log").write_text(probe_log(POST))
        (art / "tree-baseline.txt").write_text(re.sub(r"^.*planning\.py\n", "", ident, flags=re.M))
        expect("repair tree baseline missing a file", run("repair", art, bundle), False)
        (art / "tree-baseline.txt").write_text(ident)
        (art / "baseline-probes.log").write_text(probe_log(POST))
        expect("repair baseline does not reproduce", run("repair", art, bundle), False)

        good = acceptance(Path(tmp) / "acc", POST)
        expect("acceptance positive", run("acceptance", good), True)
        expect("acceptance positive vs check-evidence review", run("review", good, script="check-evidence.py"), True)
        expect("acceptance medium residual", run("acceptance", acceptance(Path(tmp) / "a2", POST, "medium")), False)
        expect("acceptance echo probe", run("acceptance", acceptance(Path(tmp) / "a3", POST, probe_argv=False)), False)
        expect("acceptance unrepaired probe logs",
               run("acceptance", acceptance(Path(tmp) / "a4", {p: raw[p] for p in POST})), False)
        expect("acceptance one check names every probe",
               run("acceptance", acceptance(Path(tmp) / "a5", POST, one_check=True)), False)
        expect("acceptance wrong predecessor_severity",
               run("acceptance", acceptance(Path(tmp) / "a6", POST, pred_sev="low")), False)
        expect("acceptance empty evidence", run("acceptance", acceptance(Path(tmp) / "a7", POST, evidence=" ")), False)

        def probe_dir(name, outputs, code=0, drop=None):
            d = Path(tmp) / name
            (d / "probes").mkdir(parents=True)
            for probe, out in outputs.items():
                if probe != drop:
                    (d / "probes" / probe).write_text(f"import sys\nsys.stdout.write({out!r})\nsys.exit({code})\n")
            return d
        expect("probes positive", run("probes", probe_dir("p1", POST)), True)
        expect("probes unrepaired output", run("probes", probe_dir("p2", raw)), False)
        expect("probes crashed", run("probes", probe_dir("p3", POST, code=1)), False)
        expect("probes missing copy", run("probes", probe_dir("p4", POST, drop="probe_cancel_host.py")), False)
    if failures:
        print(f"FAIL: {failures}")
        sys.exit(1)
    print("check-repair self-test ok")


if __name__ == "__main__":
    main()
