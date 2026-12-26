"""Run the optional OKF environment independently of workspace configuration."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from . import skill_root

SCRIPT = skill_root() / "tools" / "okf_adapter.py"


def invoke(*args, setup=False, timeout=60, capture=None, script=None):
    allowed = (
        "PATH",
        "HOME",
        "UV_CACHE_DIR",
        "UV_PYTHON_INSTALL_DIR",
        "SYSTEMROOT",
        "LOCALAPPDATA",
        "XDG_CACHE_HOME",
        "SSL_CERT_FILE",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "NO_PROXY",
    )
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env.update(PYTHONNOUSERSITE="1", PYTHONSAFEPATH="1", PYTHONDONTWRITEBYTECODE="1")
    command = [
        "uv",
        "run",
        "--no-config",
        "--no-project",
        "--locked",
        "--no-python-downloads",
        "--python",
        sys.executable,
        "--default-index",
        "https://pypi.org/simple",
    ]
    if not setup or os.environ.get("UV_OFFLINE") == "1":
        command.append("--offline")
    with tempfile.TemporaryDirectory() as cwd:
        if script is not None:
            command.append("--no-build")
        argv = [*command, "--script", str(script or SCRIPT), *args]
        if capture is not None:
            return capture(argv, cwd, env, timeout)
        return subprocess.run(
            argv,
            cwd=cwd,
            env=env,
            capture_output=True,
            timeout=timeout,
            check=False,
        )


def probe(*, setup=False):
    code = "setup-failed" if setup else "setup-required"
    try:
        process = invoke(setup=setup)
        if process.returncode == 0 and json.loads(process.stdout)["version"] == "6.0.5":
            return {"result": "ok", "available": True, "version": "6.0.5", "code": "ready"}
    except FileNotFoundError:
        code = "uv-required"
    except subprocess.TimeoutExpired:
        code = "timeout"
    except (OSError, ValueError, KeyError, TypeError):
        code = "probe-failed"
    return {
        "result": "error",
        "available": False,
        "version": None,
        "code": code,
        "action": "Install uv" if code == "uv-required" else "momotron okf setup",
    }
