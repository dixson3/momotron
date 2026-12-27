"""Bound official OKF processes and separate research data from public evidence."""

import json
import os
import re
import selectors
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from . import okf_env
from .okf import resolve


@dataclass
class Result:
    evidence: dict
    candidates: list = field(default_factory=list, repr=False)


def capture(argv, cwd, env, timeout, stdout_limit=4 << 20, stderr_limit=65536, *, stdin=subprocess.DEVNULL):
    deadline = time.monotonic() + timeout
    output = bytearray()
    with (
        selectors.DefaultSelector() as selector,
        subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            stdin=stdin,
        ) as child,
    ):
        try:
            assert child.stdout is not None and child.stderr is not None
            selector.register(child.stdout, selectors.EVENT_READ, stdout_limit)
            selector.register(child.stderr, selectors.EVENT_READ, stderr_limit)
            while selector.get_map():
                left = deadline - time.monotonic()
                if left <= 0 or not (events := selector.select(left)):
                    raise TimeoutError
                for key, _ in events:
                    chunk = os.read(key.fd, min(65536, key.data + 1))
                    if not chunk:
                        selector.unregister(key.fileobj)
                    elif len(chunk) > key.data:
                        raise OverflowError("stdout-limit" if key.fileobj is child.stdout else "stderr-limit")
                    else:
                        selector.modify(key.fileobj, selectors.EVENT_READ, key.data - len(chunk))
                        if key.fileobj is child.stdout:
                            output.extend(chunk)
            return subprocess.CompletedProcess(
                argv, child.wait(timeout=deadline - time.monotonic()), bytes(output)
            )
        finally:
            if child.returncode is None:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def require(condition):
    if not condition:
        raise ValueError("invalid-output")


def normalize(operation, tree, process, strict, evidence):
    data = json.loads(process.stdout)
    names = {member.name for member in tree.members} | {"."}
    if operation == "scan":
        require(data["bundle"]["path"] == str(tree.root) and process.returncode == 0)
        summary = data["summary"]
        counts = {
            key: summary[key]
            for key in ("concepts", "selected", "not_concepts", "stale", "deprecated", "draft", "not_current")
        }
        concepts = data["concepts"]
        require(isinstance(concepts, list) and isinstance(data["not_concepts"], list))
        require(counts["selected"] == counts["concepts"] == len(concepts))
        require(counts["not_concepts"] == len(data["not_concepts"]))
        require(datetime.fromisoformat(data["now"]) == datetime.fromisoformat(evidence["now"]))
        paths = [item["path"] for item in concepts + data["not_concepts"]]
        require(len(set(paths)) == len(paths) and set(paths) <= names)
        candidates = [
            {
                key: item[key]
                for key in (
                    "path",
                    "id",
                    "title",
                    "type",
                    "description",
                    "tags",
                    "trust",
                    "status",
                    "current",
                    "stale",
                    "replacement_id",
                    "superseded_by",
                    "generated_at",
                    "verified_before_change",
                    "stale_after",
                )
            }
            for item in concepts
        ]
        require(len(json.dumps(candidates)) <= 512 * 1024)
        findings = []
        failed = False
    else:
        require(data["bundle"] == str(tree.root))
        counts = {key: data[key] for key in ("files_checked", "errors", "warnings", "info")}
        findings = []
        candidates = []
        require(isinstance(data["findings"], list))
        for item in data["findings"]:
            level = item["level"]
            require(level in ("error", "warning", "info") and item["path"] in names)
            require(re.fullmatch(level[0].upper() + r"\d{3}", item["code"]))
            require(item["line"] is None or type(item["line"]) is int and item["line"] > 0)
            findings.append({key: item[key] for key in ("path", "line", "level", "code")})
        for level, key in [("error", "errors"), ("warning", "warnings"), ("info", "info")]:
            require(counts[key] == sum(f["level"] == level for f in findings))
        failed = bool(counts["errors"] or (strict and counts["warnings"]))
        require(process.returncode == int(failed))
    require(all(type(n) is int and n >= 0 for n in counts.values()))
    return Result(
        dict(
            evidence,
            counts=counts,
            findings=findings,
            verdict="fail" if failed else "pass",
            code="nonconformant" if failed else "ok",
        ),
        candidates,
    )


def run(operation, tree, now, *, strict=False, provider=None, timeout=60, adapter=None, limit=4 << 20):
    capability, script = {"scan": ("consume", "scan.py"), "validate": ("generate", "validate.py")}[operation]
    if datetime.fromisoformat(now).utcoffset() != UTC.utcoffset(None):
        raise ValueError("UTC required")
    policy = "strict" if strict and operation == "validate" else "default"
    evidence = {"operation": operation, "now": now, "policy": policy, "exit": None, "verdict": "fail"}
    try:
        selected = provider or resolve(capability)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "scripts" / script
            target.parent.mkdir()
            target.write_bytes(selected.files["scripts/" + script])

            def bounded(argv, cwd, env, seconds):
                return capture(argv, cwd, env, seconds, limit, min(limit, 65536))

            process = okf_env.invoke(
                operation,
                directory,
                str(tree.root),
                now,
                policy,
                capture=bounded,
                timeout=timeout,
                script=adapter,
            )
        evidence["exit"] = process.returncode
        if process.returncode == 2:
            code = "usage-error"
        elif process.returncode not in (0, 1):
            code = "execution-failed"
        elif process.returncode == 1 and not process.stdout:
            probe = okf_env.invoke(capture=bounded, timeout=timeout, script=adapter)
            code = "execution-failed" if probe.returncode == 0 else "setup-required"
        else:
            return normalize(operation, tree, process, policy == "strict", evidence)
    except (TimeoutError, subprocess.TimeoutExpired):
        code = "timeout"
    except OverflowError as error:
        code = str(error) if str(error) in ("stdout-limit", "stderr-limit") else "invalid-output"
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        code = "invalid-output"
    except OSError:
        code = "execution-failed"
    return Result(dict(evidence, code=code))
