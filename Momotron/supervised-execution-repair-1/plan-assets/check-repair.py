"""Repair-specific evidence checks for supervised-execution-repair-1 (see repair-contract.md).

Structural only: these checks make the repair and its acceptance able to fail when the
required evidence is absent. They do not prove the evidence true; tests and the independent
reviewer remain the substance.

    check-repair.py repair <artifact_dir>
    check-repair.py acceptance <artifact_dir>/acceptance.json
"""

import json
import re
import sys
from pathlib import Path

PROBES = ("probe_conflict.py", "probe_conflict_revise.py", "probe_conflict_followup.py", "probe_cancel_host.py")
ALLOWED_MUTATION = re.compile(r"^\s*(adopt|cancel|revise): ALLOWED", re.M)
VICTIM = re.compile(r"^unrelated local process after cancel: (.*)$", re.M)
FINDINGS = ("F1", "F2", "F3")
SECTIONS = ("section-1", "section-2", "section-3")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    require(path.is_file(), f"missing {path.name}")
    return path.read_text(errors="replace")


def probe_sections(text, name):
    for probe in PROBES:
        require(f"### {probe}" in text, f"{name} lacks the output of {probe}")


def repair(artifacts):
    base = read(artifacts / "baseline-probes.log")
    post = read(artifacts / "post-probes.log")
    read(artifacts / "tree-baseline.txt")
    probe_sections(base, "baseline-probes.log")
    probe_sections(post, "post-probes.log")
    mutated = {m.group(1) for m in ALLOWED_MUTATION.finditer(base)}
    require(mutated == {"adopt", "cancel", "revise"}, f"baseline did not reproduce F1 for all of adopt/cancel/revise: {sorted(mutated)}")
    victims = VICTIM.findall(base)
    require(victims and all("KILLED" in v for v in victims), "baseline did not reproduce F2")
    require(not ALLOWED_MUTATION.search(post), "after repair a mutation is still allowed during a publication conflict")
    victims = VICTIM.findall(post)
    require(victims and not any("KILLED" in v for v in victims), "after repair cancel still signals the unrelated process")


def acceptance(path):
    doc = json.loads(read(path))
    findings = doc.get("findings")
    require(isinstance(findings, list), "missing findings")
    for fid in FINDINGS:
        hits = [f for f in findings if isinstance(f, dict) and f.get("predecessor") == fid]
        require(hits, f"no finding records the disposition of predecessor {fid}")
        require(all(str(f.get("disposition", "")).startswith("resolved") for f in hits), f"{fid} is not resolved")
    coverage = doc.get("coverage")
    require(isinstance(coverage, dict), "missing coverage")
    for section in SECTIONS:
        require(isinstance(coverage.get(section), str) and coverage[section].strip(), f"coverage lacks {section}")
    probes = [c for c in doc.get("checks") or [] if isinstance(c, dict) and any("probe" in str(a) for a in c.get("argv") or [])]
    require(probes and all(c.get("exit_code") == 0 for c in probes), "predecessor probes were not rerun successfully")


def main():
    mode, target = sys.argv[1:3]
    path = Path(target).resolve()
    if mode == "repair":
        repair(path)
    elif mode == "acceptance":
        acceptance(path)
    else:
        raise ValueError(f"unknown mode {mode}")
    print(f"{mode} evidence ok")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, json.JSONDecodeError, IndexError) as exc:
        print(f"FAIL: {exc}")
        sys.exit(1)
