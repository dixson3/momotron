# /// script
# requires-python = ">=3.12,<3.15"
# dependencies = ["PyYAML==6.0.5"]
# ///
"""Optional dependency probe for the OKF tools."""

import hashlib
import json
import os
import sys
from pathlib import Path

import yaml

if __name__ == "__main__":
    if len(sys.argv) == 1:
        print(json.dumps({"version": yaml.__version__}))
    else:
        operation, directory, root, now, policy = sys.argv[1:]
        script, digest = {
            "scan": ("scan.py", "18b3d9914faa0248ad6d3dff255cd9c27959c819228ed099b5ffb41be7057e6d"),
            "validate": ("validate.py", "7f92df7d6a2118a5b7e5c388aa97de48f6ad31b942abc9e2fc7d344830661f49"),
        }[operation]
        target = Path(directory) / "scripts" / script
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            sys.exit(3)
        if operation == "scan" and policy == "lineage":
            import runpy

            reader = runpy.run_path(str(target))["read_frontmatter"]
            meta, problem = reader(Path(directory) / "concept.md")
            if problem:
                sys.exit(3)
            sources = meta.get("sources") or []
            if not isinstance(sources, list):
                sources = [sources]
            print(
                json.dumps(
                    [
                        {key: row.get(key) for key in ("id", "title", "resource")}
                        for row in sources
                        if isinstance(row, dict) and row.get("resource")
                    ]
                )
            )
            sys.exit(0)
        args = [sys.executable, "-I", "-B", str(target), root, "--json", "--now", now]
        if operation == "validate" and policy == "strict":
            args.append("--strict")
        os.execv(sys.executable, args)
