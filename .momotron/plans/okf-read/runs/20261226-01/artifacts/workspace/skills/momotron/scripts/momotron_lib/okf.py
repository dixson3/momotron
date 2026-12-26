"""Resolve approved OKF resources without loading provider code."""

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

_LIBRARY = Path(__file__).resolve().parent
PACKAGE = (_LIBRARY / "_skill" if (_LIBRARY / "_skill").is_dir() else _LIBRARY.parents[1]) / "tools" / "okf"
_MANIFEST = "8f71938c386467cda2c63d8707a37c3f0dfbe8c10f4b2c4344cf6e5e9a1290d7"


@dataclass(frozen=True)
class Provider:
    source: str
    reason: str
    files: dict[str, bytes]


def _verified(root: Path, relative: str, digest: str) -> bytes:
    path = root
    for part in Path(relative).parts:
        path /= part
        if path.is_symlink():
            raise ValueError("symlink")
    if not path.is_file():
        raise ValueError("missing")
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError("digest-mismatch")
    return data


def resolve(capability: str) -> Provider:
    if capability not in ("consume", "generate"):
        raise ValueError("unknown-capability")
    manifest = json.loads(_verified(PACKAGE, "manifest.json", _MANIFEST))
    prefix = f"okf-{capability}/"
    entries = {
        key.removeprefix(prefix): row for key, row in manifest["files"].items() if key.startswith(prefix)
    }
    try:
        files = {
            key: _verified(Path.home(), ".agents/skills/" + prefix + key, row["sha256"])
            for key, row in entries.items()
        }
        return Provider("user", "approved", files)
    except ValueError as error:
        reason = str(error)
    except OSError:
        reason = "unreadable"
    files = {key: _verified(PACKAGE, row["path"], row["sha256"]) for key, row in entries.items()}
    return Provider("packaged", reason, files)
