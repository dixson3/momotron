"""Acceptance check for a research report.

Usage: python check_citations.py <artifact_dir> <min_sources>. Exit 0 when report.md cites at
least <min_sources> distinct sources inline and lists every cited source under '## Sources'.
"""

import re
import sys
from pathlib import Path


def main() -> int:
    art, minimum = Path(sys.argv[1]), int(sys.argv[2])
    report = art / "report.md"
    if not report.is_file():
        print(f"missing {report}")
        return 1
    text = report.read_text()
    if "## Sources" not in text:
        print("no '## Sources' section")
        return 1
    body, sources = text.split("## Sources", 1)
    cited = set(re.findall(r"\[(\d+)\]", body))
    listed = set(re.findall(r"^\s*[-*]?\s*\[(\d+)\]", sources, re.M))
    if len(cited) < minimum:
        print(f"only {len(cited)} distinct sources cited; need {minimum}")
        return 1
    missing = cited - listed
    if missing:
        print(f"cited but not listed: {sorted(missing, key=int)}")
        return 1
    print(f"ok: {len(cited)} sources cited and listed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
