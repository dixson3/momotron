# Reproduction of A1/A2 from references/acceptance-reproductions.md (verbatim
# logic; output also prints JSON error codes).
# Run from repo root: uv run python <this file>
import json
import subprocess
import sys
import tempfile
from pathlib import Path

cli = Path("skills/momotron/scripts/momotron.py").resolve()
with tempfile.TemporaryDirectory(prefix="momo-request-review-") as d:
    p = subprocess.run(
        [
            sys.executable,
            str(cli),
            "plan",
            "start",
            "demo",
            "--objective",
            "Assess request",
            "--actor",
            "alice",
            "--request",
            "Please investigate the configuration and propose a durable implementation. " * 8,
        ],
        cwd=d,
        text=True,
        capture_output=True,
    )
    print("long request exit:", p.returncode)
    print(p.stderr.strip().splitlines()[-1] if p.stderr.strip() else p.stdout[:400])

with tempfile.TemporaryDirectory(prefix="momo-binding-review-") as d:
    for args in [
        ["init"],
        ["plan", "start", "demo", "--objective", "Inspect this checkout before drafting", "--actor", "alice"],
        ["run", "demo", "--bind", f"repo={d}"],
    ]:
        p = subprocess.run([sys.executable, str(cli), *args], cwd=d, text=True, capture_output=True)
        out = json.loads(p.stdout)
        print(args[0], p.returncode, json.dumps(out.get("result"))[:300], out.get("error"))
