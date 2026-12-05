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
NAMED = [
    ("tests.test_planning_safety", "test_f1_pending_publication_refuses_cancel_revise_adopt"),
    ("tests.test_planning_safety", "test_f1_conflict_refuses_cancel_revise_adopt_without_mutation"),
    ("tests.test_planning_safety", "test_f1_recovery_still_lifts_conflict"),
    ("tests.test_acpx_sessions", "test_f2_cancel_refuses_unverified_receipts"),
    ("tests.test_acpx_sessions", "test_f2_cancel_signals_verified_local_process"),
    ("tests.test_acpx_sessions", "test_f3_status_process_alive_requires_verification"),
]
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


def acceptance(
    directory,
    outputs,
    severity="info",
    probe_argv=True,
    pred_sev=None,
    evidence="e",
    one_check=False,
    shared_log=False,
):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "suite.log").write_text("ok\n")
    checks = [{"argv": ["uv", "run", "pytest", "-q"], "exit_code": 0, "log": "suite.log"}]
    for probe, out in outputs.items():
        name = "shared.log" if shared_log else probe.replace(".py", ".log")
        (directory / name).write_text(out)
        argv = ["uv", "run", "python", probe] if probe_argv else ["echo", "probe"]
        if one_check:
            argv = ["sh", "-c", " ".join(outputs)]
        checks.append({"argv": argv, "exit_code": 0, "log": name})
    findings = [
        {
            "predecessor": f,
            "predecessor_severity": pred_sev or s,
            "severity": severity,
            "evidence": evidence,
            "impact": "none",
            "disposition": "resolved: fixed",
        }
        for f, s in (("F1", "medium"), ("F2", "medium"), ("F3", "low"))
    ]
    doc = {
        "schema": "supervised-execution-evidence/2",
        "summary": "s",
        "verdict": "PASS",
        "independent_session": True,
        "findings": findings,
        "coverage": {"section-1": "a", "section-2": "b", "section-3": "c"},
        "checks": checks,
    }
    (directory / "acceptance.json").write_text(json.dumps(doc))
    return directory / "acceptance.json"


def main():
    bundle = Path(sys.argv[1]).resolve()
    assets = bundle / "plan-assets"
    pred = bundle / "references/predecessor/failed-safety-acceptance"
    ident = (pred / "tree-identity.txt").read_text()
    raw = {p: (pred / log).read_text() for p, log in LOGS.items()}

    def run(*args, script="check-repair.py"):
        return subprocess.run(
            [sys.executable, str(assets / script), *map(str, args)], capture_output=True, text=True
        ).returncode

    failures = []

    def expect(name, code, ok):
        print(
            f"{'ok  ' if (code == 0) == ok else 'BAD '} {name}: exit {code} (expected {'pass' if ok else 'fail'})"
        )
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
            "repair post shows NOT KILLED": (
                {
                    **POST,
                    "probe_cancel_host.py": POST["probe_cancel_host.py"].replace(
                        "alive", "NOT KILLED rc=None"
                    ),
                },
                False,
            ),
            "repair post lacks signalled": (
                {
                    **POST,
                    "probe_cancel_host.py": POST["probe_cancel_host.py"].replace("'signalled': False, ", ""),
                },
                False,
            ),
            "repair post shows no adopt refusal": (
                {p: o.replace("adopt: refused", "adopt: skipped") for p, o in POST.items()},
                False,
            ),
            "repair revise refused only for an unrelated reason": (
                {
                    p: o.replace("revise: refused publication-conflict", "revise: refused planning-active")
                    for p, o in POST.items()
                },
                False,
            ),
            "repair conflict probes print nothing": (
                {p: ("" if p != "probe_cancel_host.py" else o) for p, o in POST.items()},
                False,
            ),
        }
        for name, (outputs, ok) in cases.items():
            (art / "post-probes.log").write_text(probe_log(outputs))
            expect(name, run("repair", art, bundle), ok)
        # RT3-1: a baseline in plain `shasum -a 256` format (no metadata lines) must pass
        (art / "tree-baseline.txt").write_text(
            "".join(ln + "\n" for ln in ident.splitlines() if re.match(r"^[0-9a-f]{64}\s", ln))
        )
        (art / "post-probes.log").write_text(probe_log(POST))
        expect("repair positive, sha-only tree baseline", run("repair", art, bundle), True)
        (art / "tree-baseline.txt").write_text(ident + "\nnote: drift listed here\n")
        (art / "post-probes.log").write_text(
            probe_log(POST) + probe_log({"probe_conflict.py": raw["probe_conflict.py"]})
        )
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
        expect(
            "acceptance positive vs check-evidence review",
            run("review", good, script="check-evidence.py"),
            True,
        )
        expect(
            "acceptance medium residual",
            run("acceptance", acceptance(Path(tmp) / "a2", POST, "medium")),
            False,
        )
        expect(
            "acceptance echo probe",
            run("acceptance", acceptance(Path(tmp) / "a3", POST, probe_argv=False)),
            False,
        )
        expect(
            "acceptance unrepaired probe logs",
            run("acceptance", acceptance(Path(tmp) / "a4", {p: raw[p] for p in POST})),
            False,
        )
        expect(
            "acceptance one check names every probe",
            run("acceptance", acceptance(Path(tmp) / "a5", POST, one_check=True)),
            False,
        )
        expect(
            "acceptance wrong predecessor_severity",
            run("acceptance", acceptance(Path(tmp) / "a6", POST, pred_sev="low")),
            False,
        )
        expect(
            "acceptance empty evidence",
            run("acceptance", acceptance(Path(tmp) / "a7", POST, evidence=" ")),
            False,
        )

        expect(
            "acceptance probe checks share one log",
            run("acceptance", acceptance(Path(tmp) / "a8", POST, shared_log=True)),
            False,
        )

        def fake_bundle(name, outputs, code=0, drop=None):
            d = Path(tmp) / name
            src = d / "references/predecessor/failed-safety-acceptance"
            src.mkdir(parents=True)
            for probe, out in outputs.items():
                if probe != drop:
                    (src / probe).write_text(f"import sys\nsys.stdout.write({out!r})\nsys.exit({code})\n")
            return d

        for name, outputs, code, drop, ok in (
            ("probes positive", POST, 0, None, True),
            ("probes unrepaired output", raw, 0, None, False),
            ("probes nonzero exit after required lines", POST, 1, None, True),
            ("probes crash before printing", {k: "" for k in POST}, 1, None, False),
            ("probes missing predecessor probe", POST, 0, "probe_cancel_host.py", False),
        ):
            fb = fake_bundle(name.replace(" ", "-"), outputs, code, drop)
            expect(name, run("probes", Path(tmp) / ("out-" + fb.name), fb), ok)

        def junit_xml(name, cases):
            body = "".join(
                f'<testcase classname="{c}" name="{n}">{extra}</testcase>' for c, n, extra in cases
            )
            f = Path(tmp) / f"{name}.xml"
            f.write_text(f'<testsuites><testsuite name="pytest">{body}</testsuite></testsuites>')
            return f

        named = [(c, n, "") for c, n in NAMED]
        expect("junit positive", run("junit", junit_xml("j1", named)), True)
        expect(
            "junit one skipped",
            run(
                "junit",
                junit_xml(
                    "j2", named[:-1] + [(named[-1][0], named[-1][1], '<skipped message="runtime skip"/>')]
                ),
            ),
            False,
        )
        expect("junit one missing", run("junit", junit_xml("j3", named[:-1])), False)
        expect(
            "junit one failed",
            run(
                "junit",
                junit_xml("j4", named[:-1] + [(named[-1][0], named[-1][1], '<failure message="x"/>')]),
            ),
            False,
        )
        expect(
            "junit extra case", run("junit", junit_xml("j5", named + [("tests.test_x", "test_y", "")])), False
        )

        # retry: attempt 2 must carry attempt 1's baseline unchanged
        atts = Path(tmp) / "bundle-attempts"
        first = atts / "product@safety-repair#1" / "artifacts"
        retry = atts / "product@safety-repair#2" / "artifacts"
        for d in (first, retry):
            d.mkdir(parents=True)
            (d / "post-probes.log").write_text(probe_log(POST))
        (first / "tree-baseline.txt").write_text(ident)
        (first / "baseline-probes.log").write_text(probe_log(raw))
        (retry / "baseline-probes.log").write_text(probe_log(raw))
        (retry / "tree-baseline.txt").write_text("# copied from product:safety-repair#1\n" + ident)
        expect("repair retry with copied baseline", run("repair", retry, bundle), True)
        (retry / "tree-baseline.txt").write_text(ident)
        expect("repair retry without copied-from line", run("repair", retry, bundle), False)
        (retry / "tree-baseline.txt").write_text(
            "# copied from product:safety-repair#1\n" + ident + "edited\n"
        )
        expect("repair retry with altered baseline", run("repair", retry, bundle), False)
    if failures:
        print(f"FAIL: {failures}")
        sys.exit(1)
    print("check-repair self-test ok")


if __name__ == "__main__":
    main()
