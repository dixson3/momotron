"""Capture a bounded OKF tree and resolve references against its inventory."""

import hashlib
import json
import os
import stat
import tempfile
import time
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit


@dataclass(frozen=True)
class Member:
    name: str
    kind: str
    size: int
    sha256: str | None


@dataclass(frozen=True)
class Snapshot:
    root: Path
    members: tuple[Member, ...]
    digest: str

    def target(self, source: str, value: str, *, legacy_field=False, resource=False):
        """Return (status, member name). Enable legacy_field only for pre-0.3 fields."""
        if resource and " " in value:
            return "scope", None
        try:
            url = urlsplit(value)
            path = unquote(url.path, errors="strict")
        except ValueError:
            return "invalid", None
        if url.scheme or url.netloc or value.startswith("//"):
            return "external", None
        if "\\" in path or "\x00" in path:
            return "invalid", None
        names = {entry.name for entry in self.members} | {""}
        if not path:
            return ("found" if source in names else "gap"), source
        parts = [] if path.startswith("/") else source.split("/")[:-1]
        for part in path.split("/"):
            if part == "..":
                if not parts:
                    return "external", None
                parts.pop()
            elif part and part != ".":
                parts.append(part)
        name = "/".join(parts)
        if name in names:
            return "found", name
        if legacy_field and not path.startswith("/"):
            return self.target("", "/" + value)
        return "gap", name


def _copy_file(fd, destination, remaining, check):
    digest = hashlib.sha256()
    size = 0
    with destination.open("xb") as output:
        while True:
            check()
            chunk = os.read(fd, min(65536, remaining - size + 1))
            if not chunk:
                break
            size += len(chunk)
            if size > remaining:
                raise ValueError("byte-limit")
            digest.update(chunk)
            output.write(chunk)
    return size, digest.hexdigest()


@contextmanager
def snapshot(
    workspace,
    raw_root,
    *,
    sync=False,
    owned_entries=frozenset(),
    max_entries=10000,
    max_depth=64,
    max_bytes=128 * 1024 * 1024,
    timeout=30,
):
    """Keep the private copy alive only for the duration of the caller's with block."""
    parts = os.fspath(raw_root).split("/")
    if any(part in ("", ".", "..", ".momotron") or "\\" in part for part in parts):
        raise ValueError("invalid-root")
    if len(parts) > max_depth:
        raise ValueError("depth-limit")
    deadline = time.monotonic() + timeout
    members = []
    remaining = max_bytes
    count = 0
    directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    def check():
        if time.monotonic() >= deadline:
            raise ValueError("time-limit")

    def visit(parent, destination, prefix, depth):
        nonlocal remaining, count
        check()
        with os.scandir(parent) as entries:
            for entry in entries:
                check()
                count += 1
                if count > max_entries:
                    raise ValueError("entry-limit")
                if entry.name.startswith(".") and prefix + entry.name in owned_entries:
                    continue
                if entry.name.startswith("."):
                    if sync:
                        raise ValueError("hidden-destination")
                    continue
                if depth > max_depth:
                    raise ValueError("depth-limit")
                name = prefix + entry.name
                target = destination / entry.name
                before = entry.stat(follow_symlinks=False)
                is_dir = stat.S_ISDIR(before.st_mode)
                if not is_dir and not stat.S_ISREG(before.st_mode):
                    raise ValueError("unsafe-entry")
                flags = directory if is_dir else os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                fd = os.open(entry.name, flags, dir_fd=parent)
                try:
                    current = os.fstat(fd)
                    if not os.path.samestat(before, current) or before.st_mode != current.st_mode:
                        raise ValueError("entry-changed")
                    if is_dir:
                        target.mkdir()
                        members.append(Member(name, "directory", 0, None))
                        visit(fd, target, name + "/", depth + 1)
                    else:
                        if sync and current.st_nlink != 1:
                            raise ValueError("aliased-destination")
                        if current.st_size > remaining:
                            raise ValueError("byte-limit")
                        size, digest = _copy_file(fd, target, remaining, check)
                        remaining -= size
                        members.append(Member(name, "file", size, digest))
                finally:
                    os.close(fd)

    with ExitStack() as stack:
        check()
        parent = os.open(workspace, directory)
        stack.callback(os.close, parent)
        for part in parts:
            parent = os.open(part, directory, dir_fd=parent)
            stack.callback(os.close, parent)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="okf-")))
        visit(parent, root, "", 1)
        members.sort(key=lambda member: member.name)
        encoded = json.dumps([asdict(member) for member in members], separators=(",", ":")).encode()
        check()
        yield Snapshot(root, tuple(members), hashlib.sha256(encoded).hexdigest())
