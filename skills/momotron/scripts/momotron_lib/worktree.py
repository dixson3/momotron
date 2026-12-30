"""Local checkout evidence for guarded controller launches."""

import hashlib
import json
import os
from pathlib import Path

from .errors import MomoError
from .okf_sync import identity
from .plan_allocation import _git


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def probe(directory):
    def git(*args):
        result = _git(path, *args)
        lines = result.stdout.splitlines()
        if result.returncode or len(lines) != 1 or not lines[0]:
            raise ValueError("ambiguous Git output")
        return os.fsdecode(lines[0])

    try:
        path = Path(directory).resolve(strict=True)
        root = Path(git("rev-parse", "--show-toplevel")).resolve(strict=True)
        path.relative_to(root)
        private, common = [
            Path(git("rev-parse", "--path-format=absolute", option)).resolve(strict=True)
            for option in ("--git-dir", "--git-common-dir")
        ]
        if private == common:
            raise MomoError("worktree-primary", "Use a linked checkout created by git worktree add")
        marker = root / ".git"
        backlink = private / "gitdir"
        if (
            private.parent != common / "worktrees"
            or marker.is_symlink()
            or not marker.is_file()
            or backlink.is_symlink()
            or not backlink.is_file()
        ):
            raise ValueError("invalid registration")
        # Git supports absolute and worktree.useRelativePaths registrations.
        (target,) = backlink.read_text().splitlines()
        (pointer,) = marker.read_text().splitlines()
        if (
            not pointer.startswith("gitdir: ")
            or (root / pointer.removeprefix("gitdir: ")).resolve(strict=True) != private
            or (private / target).resolve(strict=True) != marker
        ):
            raise ValueError("inconsistent registration")
        if _git(path, "symbolic-ref", "-q", "HEAD").returncode == 1:
            raise MomoError("worktree-detached", "Switch to a local branch before launching")
        ref = git("symbolic-ref", "HEAD")
        if not ref.startswith("refs/heads/"):
            raise ValueError("invalid branch")
        pair = []
        for folder in (common, private):
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                pair.append(identity(fd))
            finally:
                os.close(fd)
        return dict(root=str(root), git_dir=str(private), ref=ref, identity_sha256=fingerprint(pair))
    except Exception as exc:
        if isinstance(exc, MomoError) and exc.code.startswith("worktree-"):
            raise
        raise MomoError(
            "worktree-unavailable", f"Check the linked checkout and Git registration at {directory}"
        ) from exc


def verify(run, workspace=None, *, doc=None, require=False):
    from . import graph_execute as X
    from .observer_control import check_workspace

    if doc is None:
        doc = X._controller_doc(run, allow_stopped=True)
    binding = doc.get("worktree")
    marked = {}
    current_pin = any(
        isinstance(doc.get(key), dict) and "worktree" in doc[key] for key in ("native", "prompt")
    )
    if current_pin and binding is None:
        raise MomoError("worktree-unavailable", "Missing controller worktree evidence")
    try:
        for file in (run.path / "controller").glob("*/receipt.json"):
            launch = json.loads(file.read_bytes())
            if "worktree" in launch:
                marked[file.parent.name] = launch["worktree"]
    except (ValueError, OSError, TypeError) as exc:
        if binding or require or marked:
            raise MomoError("worktree-unavailable", "Cannot read launch evidence") from exc
    if "worktree" not in doc and not marked and not require:
        return {}
    receipt = None
    if "worktree" in doc or marked:
        try:
            if not isinstance(binding, dict):
                raise ValueError
            receipt = binding["receipt"]
            if not isinstance(receipt, dict) or not isinstance(binding["ref"], str):
                raise ValueError
            if sorted(marked) != binding["launches"]:
                raise ValueError
            if (
                type(binding["project"]) is not bool
                or not Path(binding["root"]).is_absolute()
                or receipt["root_sha256"] != fingerprint(binding["root"])
                or receipt["ref_sha256"] != fingerprint(binding["ref"])
                or any(item != receipt for item in marked.values())
            ):
                raise ValueError
            for key in ("prompt", "native"):
                current = doc.get(key) or {}
                if "worktree" in current and current["worktree"] != receipt:
                    raise ValueError
                launch_id = current.get("launch_id") or current.get("prompt_id")
                if (launch_id in marked or "worktree" in current) and (
                    marked.get(launch_id) != receipt or current.get("worktree") != receipt
                ):
                    raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise MomoError("worktree-unavailable", "Check controller and launch worktree evidence") from exc
        if workspace is None:
            workspace = run.plan.project_root if binding["project"] else binding["root"]
    info = probe(workspace or run.plan.project_root)
    root = Path(info["root"])
    expected = dict(
        version=1,
        run_id=run.run_id,
        store_uuid=run.meta["store"]["store_uuid"],
        identity_sha256=info["identity_sha256"],
        root_sha256=fingerprint(info["root"]),
        ref_sha256=fingerprint(info["ref"]),
    )
    if receipt is not None and binding is not None:
        if not isinstance(receipt.get("identity_sha256"), str):
            raise MomoError("worktree-unavailable", "Missing checkout fingerprint")
        if receipt["identity_sha256"] != expected["identity_sha256"]:
            raise MomoError("worktree-mismatch", "Use the original linked checkout")
        if binding["root"] != info["root"]:
            raise MomoError("worktree-moved", "Restore the original checkout location")
        if binding["ref"] != info["ref"]:
            raise MomoError("branch-mismatch", f"Switch back to {binding['ref']}")
        if expected != receipt:
            raise MomoError("worktree-unavailable", "Check run and store evidence")
    else:
        check_workspace(run, doc, root)
        doc["worktree"] = dict(
            root=str(root),
            project=root == run.plan.project_root,
            launches=[],
            ref=info["ref"],
            receipt=expected,
        )
        X._write_controller_doc(run, doc)
    return {"worktree": expected}
