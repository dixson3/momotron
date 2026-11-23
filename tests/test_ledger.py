"""Regression checks for durable graph artifact writes."""

import pytest
from momotron_lib import ledger as artifacts
from momotron_lib.errors import MomoError

pytestmark = pytest.mark.req("REQ-MOMO-006")


def test_failed_replace_preserves_previous_artifact(tmp_path, monkeypatch):
    path = tmp_path / "artifact.json"
    artifacts.atomic_write(path, b"original")

    def fail(*_args):
        raise OSError("replace failed")

    monkeypatch.setattr(artifacts.os, "replace", fail)
    with pytest.raises(OSError, match="replace failed"):
        artifacts.atomic_write(path, b"replacement")
    assert path.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("result", [[], {"status": "done"}, {"status": "failed", "outputs": []}])
def test_invalid_worker_result_is_rejected(result):
    with pytest.raises(MomoError, match="result"):
        artifacts.validate_result(result)
