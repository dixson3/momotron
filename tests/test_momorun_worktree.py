import json
import os
import subprocess
from pathlib import Path

from test_worktree_identity import git, linked  # noqa: F401

import pytest

pytestmark = pytest.mark.req("REQ-MOMO-025")

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "momorun" / "scripts"


def test_delivery_guard(linked, tmp_path):  # noqa: F811
    calls = tmp_path / "calls"
    for name, command in [
        (
            "pi",
            'echo lookup >> "$CALLS"\nif [ -n "$FAIL_LOOKUP" ]; then exit 7; fi\necho magpie codex/gpt-6.10-sol',
        ),
        ("acpx", "echo confidential\nexit 17"),
    ]:
        tool = tmp_path / name
        tool.write_text("#!/bin/sh\n" + command + "\n")
        tool.chmod(0o755)
    cli = tmp_path / "adapter.py"
    cli.write_text("""import json, os, subprocess, sys
with open(os.environ['CALLS'], 'a') as log:
    print(sys.argv[2], file=log)
if sys.argv[2] == 'worktree-check':
    if os.getenv('BAD'):
        print(os.environ['BAD'])
        sys.exit(0)
    os.execv(sys.executable, [sys.executable, os.environ['REAL'], *sys.argv[1:]])
p = subprocess.run(['acpx', 'pi', 'prompt'], capture_output=True, text=True)
print(json.dumps([sys.argv[1:], os.getcwd(), p.stdout, p.returncode]))
sys.exit(13)
""")
    env = dict(
        os.environ,
        MOMOTRON_WORKER_RPC="0",
        MOMOTRON_CLI=str(cli),
        REAL=str(SCRIPTS.parents[1] / "momotron/scripts/momotron.py"),
        CALLS=str(calls),
        PATH=f"{tmp_path}:{os.environ['PATH']}",
    )

    def launch(path, **extra):
        return subprocess.run(
            [SCRIPTS / "execute", "demo", path],
            cwd=tmp_path,
            env={**env, **extra},
            text=True,
            capture_output=True,
            timeout=30,
        )

    git(linked, "switch", "--detach")
    for path in [tmp_path / "primary", linked]:
        refused = launch(path)
        assert refused.returncode == 2 and "linked worktree" in refused.stderr, refused
    git(linked, "switch", "delivery")
    for bad in ["invalid", "{}", '{"result":"error"}']:
        assert launch(linked, BAD=bad).returncode != 0
    assert calls.read_text().splitlines() == ["worktree-check"] * 5
    assert not list(tmp_path.rglob("momorun-sol-*"))
    failed = launch(linked, FAIL_LOOKUP="yes")
    assert failed.returncode == 1 and "Cannot read pi" in failed.stderr
    assert calls.read_text().splitlines()[5:] == ["worktree-check", "lookup"]
    assert not list(tmp_path.rglob("momorun-sol-*"))
    for _ in range(2):
        result = launch(linked / "nested")
        assert result.returncode == 13, result
        assert json.loads(result.stdout) == [
            [
                "graph",
                "execute",
                "demo",
                "--workspace",
                str(linked),
                "--require-linked-worktree",
                "--acpx-agent",
                "pi",
                "--model",
                "magpie/codex/gpt-6.10-sol",
                "--controller",
                "agent",
                "--timeout",
                "3600",
                "--controller-timeout",
                "3600",
            ],
            str(linked),
            "acpx prompt exit 17\n",
            17,
        ]
    assert calls.read_text().splitlines()[7:] == [
        "worktree-check",
        "lookup",
        "execute",
        "worktree-check",
        "execute",
    ]
    assert len(list((tmp_path / "primary/.git/worktrees").glob("*/momorun-sol-*"))) == 1
