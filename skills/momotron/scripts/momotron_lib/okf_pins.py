"""Run-local approved OKF inputs. No environment setup or bundle access."""

import json
from hashlib import sha256
from pathlib import Path

from . import okf
from .errors import MomoError

APPROVALS = {
    "manifest.json": okf._MANIFEST,
    "adapter/okf_adapter.py": "6058a7b447d16d5aa05fad2223406737a68af920cd2990ae9bf085da109322a7",
    "adapter/okf_adapter.py.lock": "e7fb6a0699d1ebe1f63cecf1366ba4c5ba16abfff049e614baa3391299fdd653",
}


def inventory(manifest):
    return {**APPROVALS, **{name: row["sha256"] for name, row in manifest["files"].items()}}


def pin(inputs: Path):
    root = inputs / "okf"
    try:
        files = {"manifest.json": okf._verified(okf.PACKAGE, "manifest.json", okf._MANIFEST)}
        manifest = json.loads(files["manifest.json"])
        files["LICENSE.md"] = okf._verified(
            okf.PACKAGE, "LICENSE.md", manifest["files"]["LICENSE.md"]["sha256"]
        )
        for name, digest in APPROVALS.items():
            if name.startswith("adapter/"):
                files[name] = okf._verified(okf.PACKAGE.parent, Path(name).name, digest)
        selections = {}
        for capability in ("consume", "generate"):
            provider = okf.resolve(capability)
            prefix = f"okf-{capability}/"
            paths = [prefix + name for name in sorted(provider.files)]
            selections[capability] = dict(
                source=provider.source, reason=provider.reason, version=manifest["version"], paths=paths
            )
            files.update({prefix + key: value for key, value in provider.files.items()})
        hashes = inventory(manifest)
        for name, digest in hashes.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(files[name])
            okf._verified(root, name, digest)
        return dict(
            capabilities=selections,
            files=hashes,
            revision=manifest["revision"],
            origin=manifest["origin"],
            pyyaml="6.0.5",
        )
    except (OSError, ValueError, KeyError) as error:
        raise MomoError("okf-pin-failed", "Cannot pin approved OKF dependencies") from error


def verify(run_dir: Path, *, required=False):
    inputs = run_dir / "inputs"
    try:
        meta = json.loads((run_dir / "run.json").read_bytes())
        raw = okf._verified(run_dir, "inputs/manifest.json", meta["inputs_manifest_sha256"])
        tools = json.loads(raw)["bundled_tools"]
        if "okf" not in tools:
            if required:
                raise MomoError("okf-unpinned", "Start a new run to use OKF research")
            return {}
        pins = tools["okf"]
        root = inputs / "okf"
        manifest = json.loads(okf._verified(inputs, "okf/manifest.json", okf._MANIFEST))
        hashes = inventory(manifest)
        if pins["files"] != hashes:
            raise ValueError("inventory")
        for name, digest in hashes.items():
            okf._verified(root, name, digest)
        return pins
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise MomoError("inputs-tampered", "Run inputs do not match sealed OKF dependencies") from error


def provider(run_dir: Path, capability: str):
    pins = verify(run_dir, required=True)
    selection = pins["capabilities"][capability]
    prefix = f"okf-{capability}/"
    files = {
        name.removeprefix(prefix): okf._verified(run_dir / "inputs/okf", name, digest)
        for name, digest in pins["files"].items()
        if name.startswith(prefix)
    }
    return okf.Provider(selection["source"], selection["reason"], files)
