"""Repair-specific evidence checks for supervised-execution-repair-1 (see repair-contract.md).

Structural only: these checks make the repair and its acceptance able to fail when the
required evidence is absent or shows the defect. They do not prove the evidence true; tests
and the independent reviewer remain the substance.

    check-repair.py repair <artifact_dir> <bundle>
    check-repair.py acceptance <artifact_dir>/acceptance.json
"""

import json
import re
import sys
from pathlib import Path

CONFLICT_PROBES = ("probe_conflict.py", "probe_conflict_revise.py", "probe_conflict_followup.py")
CANCEL_PROBE = "probe_cancel_host.py"
PROBES = (*CONFLICT_PROBES, CANCEL_PROBE)
F1_LABELS = {"adopt", "cancel", "revise"}
ALLOWED = re.compile(r"^\s*(adopt|cancel|revise): ALLOWED\b", re.M)
REFUSED = re.compile(r"^\s*(adopt|cancel|revise): refused\b", re.M)
VICTIM = re.compile(r"^unrelated local process after cancel: (.*)$", re.M)
CANCEL_RESULT = re.compile(r"^cancel\(\) result: (.*)$", re.M)
EXIT = re.compile(r"exit_code: (-?\d+)")
SHA_LINE = re.compile(r"^[0-9a-f]{64}[ \t]+\*?(\S.*)$", re.M)
FINDINGS = ("F1", "F2", "F3")
SECTIONS = ("section-1", "section-2", "section-3")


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
    require(allowed == F1_LABELS, f"{name}: F1 not reproduced for all of adopt/cancel/revise: {sorted(allowed)}")
    victims = VICTIM.findall(outputs[CANCEL_PROBE])
    require(victims and all(v.startswith("KILLED rc=") for v in victims), f"{name}: F2 not reproduced")


def repaired(outputs, name):
    allowed = {m.group(1) for p in CONFLICT_PROBES for m in ALLOWED.finditer(outputs[p])}
    require(not allowed, f"{name}: still allowed during a publication conflict: {sorted(allowed)}")
    refused = {m.group(1) for p in CONFLICT_PROBES for m in REFUSED.finditer(outputs[p])}
    require(refused >= F1_LABELS, f"{name}: no refusal shown for {sorted(F1_LABELS - refused)}")
    victims = VICTIM.findall(outputs[CANCEL_PROBE])
    require(victims and all(v.strip() == "alive" for v in victims), f"{name}: unrelated process not shown alive")
    results = CANCEL_RESULT.findall(outputs[CANCEL_PROBE])
    require(results and all("'signalled': False" in r for r in results), f"{name}: cancel did not report signalled False")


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
    defect_reproduced(sections(read(artifacts / "baseline-probes.log"), "baseline-probes.log"), "baseline")
    repaired(sections(read(artifacts / "post-probes.log"), "post-probes.log"), "post-probes.log")


def acceptance(path):
    root = path.parent
    doc = json.loads(read(path))
    findings = doc.get("findings")
    require(isinstance(findings, list), "missing findings")
    for fid in FINDINGS:
        hits = [f for f in findings if isinstance(f, dict) and f.get("predecessor") == fid]
        require(len(hits) == 1, f"need exactly one finding recording predecessor {fid}")
        f = hits[0]
        require(str(f.get("disposition", "")).startswith("resolved"), f"{fid} is not resolved")
        require(f.get("severity") == "info", f"{fid}: a resolved predecessor finding has residual severity info")
        require(f.get("predecessor_severity") in ("low", "medium", "high"), f"{fid}: missing predecessor_severity")
    coverage = doc.get("coverage")
    require(isinstance(coverage, dict), "missing coverage")
    for section in SECTIONS:
        require(isinstance(coverage.get(section), str) and coverage[section].strip(), f"coverage lacks {section}")
    outputs = {}
    for probe in PROBES:
        runs = [c for c in doc.get("checks") or [] if isinstance(c, dict) and any(probe in str(a) for a in c.get("argv") or [])]
        require(len(runs) == 1, f"need exactly one check running {probe}")
        require(runs[0].get("exit_code") == 0, f"{probe} check exited {runs[0].get('exit_code')}")
        log = (root / str(runs[0].get("log") or "")).resolve()
        require(log.is_relative_to(root) and log.is_file(), f"{probe}: missing local log")
        outputs[probe] = log.read_text(errors="replace")
    repaired(outputs, "acceptance probe logs")


def main():
    mode, target, *extra = sys.argv[1:]
    if mode == "repair":
        require(len(extra) == 1, "repair mode needs <artifact_dir> <bundle>")
        repair(Path(target).resolve(), Path(extra[0]).resolve())
    elif mode == "acceptance":
        acceptance(Path(target).resolve())
    else:
        raise ValueError(f"unknown mode {mode}")
    print(f"{mode} evidence ok")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, json.JSONDecodeError, IndexError) as exc:
        print(f"FAIL: {exc}")
        sys.exit(1)
