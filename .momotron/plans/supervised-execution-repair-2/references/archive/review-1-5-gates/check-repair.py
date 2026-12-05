"""Repair-specific evidence checks for supervised-execution-repair-1 (see repair-contract.md).

Structural only: these checks make the repair and its acceptance able to fail when the
required evidence is absent or shows the defect. They do not prove the evidence true; tests
and the independent reviewer remain the substance.

    check-repair.py repair <artifact_dir> <bundle>
    check-repair.py acceptance <artifact_dir>/acceptance.json
    check-repair.py probes <artifact_dir> <bundle>     (run from the repository root)
    check-repair.py junit <junit.xml>

`probes` executes the unmodified predecessor probe scripts itself, so the after-repair rules are
applied to output captured by the check, not to a log or script the worker wrote. `junit`
requires the six named regression tests to have run and passed (none skipped).
"""

import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

CONFLICT_PROBES = ("probe_conflict.py", "probe_conflict_revise.py", "probe_conflict_followup.py")
CANCEL_PROBE = "probe_cancel_host.py"
PROBES = (*CONFLICT_PROBES, CANCEL_PROBE)
F1_LABELS = {"adopt", "cancel", "revise"}
ALLOWED = re.compile(r"^\s*(adopt|cancel|revise): ALLOWED\b", re.M)
# F1 refusals count only with a publication-exclusion code, not an unrelated refusal
REFUSED = re.compile(r"^\s*(adopt|cancel|revise): refused (publication-conflict|publish-pending)\b", re.M)
VICTIM = re.compile(r"^unrelated local process after cancel: (.*)$", re.M)
CANCEL_RESULT = re.compile(r"^cancel\(\) result: (.*)$", re.M)
EXIT = re.compile(r"exit_code: (-?\d+)")
SHA_LINE = re.compile(r"^[0-9a-f]{64}[ \t]+\*?(\S.*)$", re.M)
FINDINGS = {"F1": "medium", "F2": "medium", "F3": "low"}
SECTIONS = ("section-1", "section-2", "section-3")
NAMED_TESTS = {
    ("tests.test_planning_safety", "test_f1_pending_publication_refuses_cancel_revise_adopt"),
    ("tests.test_planning_safety", "test_f1_conflict_refuses_cancel_revise_adopt_without_mutation"),
    ("tests.test_planning_safety", "test_f1_recovery_still_lifts_conflict"),
    ("tests.test_acpx_sessions", "test_f2_cancel_refuses_unverified_receipts"),
    ("tests.test_acpx_sessions", "test_f2_cancel_signals_verified_local_process"),
    ("tests.test_acpx_sessions", "test_f3_status_process_alive_requires_verification"),
}
ATTEMPT = re.compile(r"@safety-repair#(\d+)$")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    require(path.is_file(), f"missing {path.name}")
    return path.read_text(errors="replace")


def sections(text, name):
    """Split a probe log into {probe: (output, exit_code)} using `### <probe>` headers and a
    final `exit_code: <n>` line per section written by the harness."""
    out = {}
    parts = re.split(r"^### (\S+)\s*$", text, flags=re.M)
    for i in range(1, len(parts), 2):
        require(parts[i] not in out, f"{name}: duplicate section for {parts[i]}")
        lines = parts[i + 1].rstrip().splitlines()
        m = EXIT.fullmatch(lines[-1].strip()) if lines else None
        if m is None:
            raise ValueError(f"{name}: {parts[i]} lacks a final `exit_code: <n>` line")
        out[parts[i]] = ("\n".join(lines[:-1]), int(m.group(1)))
    for probe in PROBES:
        require(probe in out, f"{name} lacks the output of {probe}")
        require(out[probe][1] == 0, f"{name}: {probe} exited {out[probe][1]} (crashed probes prove nothing)")
    return {k: v[0] for k, v in out.items()}


def defect_reproduced(outputs, name):
    allowed = {m.group(1) for p in CONFLICT_PROBES for m in ALLOWED.finditer(outputs[p])}
    require(
        allowed == F1_LABELS, f"{name}: F1 not reproduced for all of adopt/cancel/revise: {sorted(allowed)}"
    )
    victims = VICTIM.findall(outputs[CANCEL_PROBE])
    require(victims and all(v.startswith("KILLED rc=") for v in victims), f"{name}: F2 not reproduced")


def repaired(outputs, name):
    allowed = {m.group(1) for p in CONFLICT_PROBES for m in ALLOWED.finditer(outputs[p])}
    require(not allowed, f"{name}: still allowed during a publication conflict: {sorted(allowed)}")
    refused = {m.group(1) for p in CONFLICT_PROBES for m in REFUSED.finditer(outputs[p])}
    require(refused >= F1_LABELS, f"{name}: no refusal shown for {sorted(F1_LABELS - refused)}")
    victims = VICTIM.findall(outputs[CANCEL_PROBE])
    require(
        victims and all(v.strip() == "alive" for v in victims), f"{name}: unrelated process not shown alive"
    )
    results = CANCEL_RESULT.findall(outputs[CANCEL_PROBE])
    require(
        results and all("'signalled': False" in r for r in results),
        f"{name}: cancel did not report signalled False",
    )


def hashed_paths(text):
    """Paths from `shasum -a 256` lines only; metadata lines (tool versions, commit IDs, notes)
    are ignored."""
    return [m.group(1).strip() for m in SHA_LINE.finditer(text)]


def repair(artifacts, bundle):
    ident = bundle / "references/predecessor/failed-safety-acceptance/tree-identity.txt"
    expected = hashed_paths(read(ident))
    require(expected, "tree-identity.txt lists no hashed files")
    listed = set(hashed_paths(read(artifacts / "tree-baseline.txt")))
    missing = [p for p in expected if p not in listed]
    require(not missing, f"tree-baseline.txt lacks reviewed files: {missing[:5]}")
    m = ATTEMPT.search(artifacts.parent.name)
    if m and int(m.group(1)) > 1:  # a retry reuses attempt 1's baseline unchanged
        first = (
            artifacts.parent.with_name(ATTEMPT.sub("@safety-repair#1", artifacts.parent.name)) / "artifacts"
        )
        tree = read(artifacts / "tree-baseline.txt")
        head, _, rest = tree.partition("\n")
        require(
            head.strip() == "# copied from product:safety-repair#1",
            "retry baseline lacks its copied-from line",
        )
        require(rest == read(first / "tree-baseline.txt"), "retry tree-baseline.txt differs from attempt 1")
        require(
            read(artifacts / "baseline-probes.log") == read(first / "baseline-probes.log"),
            "retry baseline-probes.log differs from attempt 1",
        )
    defect_reproduced(sections(read(artifacts / "baseline-probes.log"), "baseline-probes.log"), "baseline")
    repaired(sections(read(artifacts / "post-probes.log"), "post-probes.log"), "post-probes.log")


def acceptance(path):
    root = path.parent
    doc = json.loads(read(path))
    findings = doc.get("findings")
    require(isinstance(findings, list), "missing findings")
    for fid, sev in FINDINGS.items():
        hits = [f for f in findings if isinstance(f, dict) and f.get("predecessor") == fid]
        require(len(hits) == 1, f"need exactly one finding recording predecessor {fid}")
        f = hits[0]
        require(str(f.get("disposition", "")).startswith("resolved"), f"{fid} is not resolved")
        require(
            f.get("severity") == "info", f"{fid}: a resolved predecessor finding has residual severity info"
        )
        require(f.get("predecessor_severity") == sev, f"{fid}: predecessor_severity must be {sev}")
        require(str(f.get("evidence", "")).strip(), f"{fid}: empty evidence")
    coverage = doc.get("coverage")
    require(isinstance(coverage, dict), "missing coverage")
    for section in SECTIONS:
        require(
            isinstance(coverage.get(section), str) and coverage[section].strip(), f"coverage lacks {section}"
        )
    outputs, logs = {}, set()
    for probe in PROBES:
        runs = [
            c
            for c in doc.get("checks") or []
            if isinstance(c, dict) and any(probe in str(a) for a in c.get("argv") or [])
        ]
        require(len(runs) == 1, f"need exactly one check running {probe}")
        named = {q for q in PROBES if any(q in str(a) for a in runs[0].get("argv") or [])}
        require(named == {probe}, f"the check running {probe} also names {sorted(named - {probe})}")
        require(runs[0].get("exit_code") == 0, f"{probe} check exited {runs[0].get('exit_code')}")
        log = (root / str(runs[0].get("log") or "")).resolve()
        require(log.is_relative_to(root) and log.is_file(), f"{probe}: missing local log")
        require(log not in logs, f"{probe}: shares its log with another probe check")
        logs.add(log)
        outputs[probe] = log.read_text(errors="replace")
    repaired(outputs, "acceptance probe logs")


def probes(artifacts, bundle):
    """Run the unmodified predecessor probes from the repository root (the check's cwd) and apply
    the after-repair rules to the captured output. Exit codes are recorded, not required: a probe
    that crashes before printing the required lines fails the rules. Writes runner-probes.log."""
    src = bundle / "references/predecessor/failed-safety-acceptance"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(["skills/momotron/scripts", "tests"])}
    outputs, log = {}, []
    for probe in PROBES:
        script = src / probe
        require(script.is_file(), f"missing predecessor probe {probe}")
        try:
            p = subprocess.run(
                [sys.executable, str(script)], capture_output=True, text=True, timeout=120, env=env
            )
        except subprocess.TimeoutExpired:
            raise ValueError(f"{probe} timed out") from None
        log.append(f"### {probe}\n{p.stdout.rstrip()}\n{p.stderr.rstrip()}\nexit_code: {p.returncode}\n")
        outputs[probe] = p.stdout
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "runner-probes.log").write_text("".join(log))
    repaired(outputs, "runner-executed predecessor probes")


def junit(path):
    root = ET.parse(path).getroot()
    seen = {}
    for case in root.iter("testcase"):
        key = (case.get("classname"), case.get("name"))
        bad = [c.tag for c in case if c.tag in ("skipped", "failure", "error")]
        seen[key] = bad
    missing = NAMED_TESTS - set(seen)
    require(not missing, f"named regression tests not run: {sorted(n for _, n in missing)}")
    extra = set(seen) - NAMED_TESTS
    require(not extra, f"unexpected test cases in the named run: {sorted(n for _, n in extra)}")
    bad = {k[1]: v for k, v in seen.items() if v}
    require(not bad, f"named regression tests not passed: {bad}")


def main():
    mode, target, *extra = sys.argv[1:]
    if mode == "repair":
        require(len(extra) == 1, "repair mode needs <artifact_dir> <bundle>")
        repair(Path(target).resolve(), Path(extra[0]).resolve())
    elif mode == "acceptance":
        acceptance(Path(target).resolve())
    elif mode == "probes":
        require(len(extra) == 1, "probes mode needs <artifact_dir> <bundle>")
        probes(Path(target).resolve(), Path(extra[0]).resolve())
    elif mode == "junit":
        junit(Path(target).resolve())
    else:
        raise ValueError(f"unknown mode {mode}")
    print(f"{mode} evidence ok")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, json.JSONDecodeError, IndexError, ET.ParseError) as exc:
        print(f"FAIL: {exc}")
        sys.exit(1)
