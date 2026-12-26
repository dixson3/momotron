import json
import os
import subprocess
import sys

import pytest

from skills.momotron.scripts.momotron_lib import okf
from skills.momotron.scripts.momotron_lib import okf_protocol as protocol
from skills.momotron.scripts.momotron_lib.okf_boundary import snapshot
from tests.test_okf_env import CACHE

pytestmark = pytest.mark.req("REQ-MOMO-020")

NOW = "2026-12-26T00:00:00Z"


@pytest.mark.parametrize("user", [False, True])
def test_official(tmp_path, monkeypatch, user):
    if not CACHE.is_dir():
        pytest.skip("Run uv run --no-project -m tests.test_okf_env to prepare the offline fixture")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("UV_CACHE_DIR", str(CACHE))
    if user:
        for capability in ("consume", "generate"):
            for key, data in okf.resolve(capability).files.items():
                path = tmp_path / ".agents/skills" / f"okf-{capability}" / key
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            assert okf.resolve(capability).source == "user"
    root = tmp_path / ".okf"
    root.mkdir()
    index = root / "index.md"
    index.write_text('---\nokf_version: "0.3"\n---\n# Index\n')
    page = root / "a.md"
    header = "type: concept\ntitle: A\ndescription: SENTINEL\nx-test: yes\n"
    for extra, expected in [
        ("", None),
        ("okf_spec: SENTINEL\n", "I203"),
        ("title: SENTINEL\n", "E007"),
        ("bad: [SENTINEL\n", "E002"),
        ("nested", "E004"),
        ("missing", "W125"),
    ]:
        if extra == "nested":
            (root / "sub").mkdir()
            (root / "sub/index.md").write_text("---\ntitle: A\n---\n")
            extra = ""
        if extra == "missing":
            (root / "sub/index.md").unlink()
            index.unlink()
            extra = ""
        page.write_text(f"---\n{header}{extra}---\n# A\n")
        before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
        with snapshot(tmp_path, ".okf") as tree:
            if expected is None:
                scan = protocol.run("scan", tree, NOW)
                assert scan.candidates[0]["description"] == "SENTINEL"
                assert "SENTINEL" not in repr(scan)
            for strict in (True, False):
                evidence = protocol.run("validate", tree, NOW, strict=strict).evidence
                assert "SENTINEL" not in json.dumps(evidence) and str(tree.root) not in json.dumps(evidence)
                assert {item["code"] for item in evidence["findings"]} == ({expected} if expected else set())
                failed = expected in ("E007", "E002", "E004") or (expected == "W125" and strict)
                assert evidence["exit"] == int(failed)
                assert evidence["verdict"] == ("fail" if failed else "pass")
        assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("stream", ["stdout", "stderr", "timeout"])
def test_capture(tmp_path, stream):
    program = (
        "import time,sys; time.sleep(10)"
        if stream == "timeout"
        else f'import sys; sys.{stream}.write("x"*1000000)'
    )
    with pytest.raises(TimeoutError if stream == "timeout" else OverflowError):
        protocol.capture([sys.executable, "-I", "-c", program], tmp_path, os.environ, 0.3, 128, 128)


@pytest.mark.parametrize(
    "status,body,code",
    [
        (2, b"", "usage-error"),
        (-9, b"", "execution-failed"),
        (0, b"SENTINEL", "invalid-output"),
        (1, b"{}", "invalid-output"),
    ],
)
def test_failures(tmp_path, monkeypatch, status, body, code):
    (tmp_path / "bundle").mkdir()
    process = subprocess.CompletedProcess([], status, body, b"SENTINEL")
    monkeypatch.setattr(protocol.okf_env, "invoke", lambda *args, **kwargs: process)
    with snapshot(tmp_path, "bundle") as tree:
        result = protocol.run("validate", tree, NOW)
        assert result.evidence["code"] == code
        assert "SENTINEL" not in repr(result)
