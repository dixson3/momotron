# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Review-bound installation and receipt verification under the destination lock."""

import fcntl
import os
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import okf_boundary as B
from . import okf_review as R
from . import okf_stage as A
from . import okf_sync as S
from .errors import MomoError
from .okf_sync import canonical, digest, require

INTENT = ".okf-sync-intent"
FINISH = "okf-sync#sync/finish"


def load(folder, name, sha):
    with ExitStack() as stack:
        fd = S.directory(stack, None, [folder])
        return S.parse(S.read(fd, name, sha, 8 << 20))


def present(fd, name):
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def checked_file(fd, name):
    info = present(fd, name)
    if info is None:
        return None, None
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= S.MAX)
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as stream:
        require(os.path.samestat(info, os.fstat(stream.fileno())))
        raw = stream.read(S.MAX + 1)
    require(len(raw) == info.st_size and os.path.samestat(info, S.required(present(fd, name))))
    return raw, stat.S_IMODE(info.st_mode)


def exclusive(fd, name, data, mode):
    with os.fdopen(
        os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd), "wb"
    ) as f:
        f.write(data)
        f.flush()
        os.fchmod(f.fileno(), mode)
        os.fsync(f.fileno())
    os.fsync(fd)


def sha(raw):
    return None if raw is None else digest(raw)


def expect(path, expected, observed):
    if observed != expected:
        raise MomoError(
            "okf-destination-drift",
            "Restore the recorded bytes and resume the same attempt",
            path=path,
            expected=expected,
            observed=observed,
        )


class Installation:
    def __init__(self, d, step, attempt, folder, pin, bound, ws, root):
        self.d = d
        self.step = step
        self.attempt = attempt
        self.root = root
        self.ws = ws
        self.destination = pin["destination"]
        self.args = step.call.args
        self.bundle = d.params["bundle"]
        require(bound == self.args["destination_binding_sha256"])
        self.key = d.operation_key(step, step.call)
        self.owner = dict(
            invocation=pin["key"],
            attempt=attempt,
            operation=self.key,
            occurrence=step.occurrence,
            **{name: self.args[name] for name in R.FIELDS},
        )
        self.folder = folder
        self.scope = load(folder, self.args["scope_sha256"] + ".json", self.args["scope_sha256"])
        self.stage = folder / self.args["staged_manifest_sha256"]
        self.backup = folder / ("backup-" + self.key)
        self.receipts = R.artifact_dir(d.run)
        self.receipt = self.receipts / (self.key + ".receipt.json")
        self.proposal = S.required(R.output(d.show(step.pr), R.Q.COMPARE))
        require(digest(canonical(self.proposal)) == self.args["proposal_sha256"])
        self.update = self.proposal["route"] == "update"
        self.manifest = load(self.stage, "manifest.json", self.stage.name) if self.update else {}
        self.entries = {e["path"]: e for e in self.manifest.get("changes", [])}
        self.paths = self.manifest.get("order", [])
        require(self.paths == sorted(self.entries, key=lambda p: (p == "log.md", p)))
        self.base = {m["name"]: m["sha256"] for m in self.scope["members"]}
        self.final = dict(self.base)
        self.dirs = []
        for path in self.paths:
            parts = S.path_parts(path)
            for i in range(1, len(parts)):
                parent = "/".join(parts[:i])
                if parent not in self.final:
                    self.dirs.append(parent)
                    self.final[parent] = None
            self.final[path] = self.entries[path]["after_sha256"]
        require(self.scope["params"] == d.params and self.scope["invocation"] == pin["key"])
        require(self.scope["destination_binding_sha256"] == bound)
        if self.update:
            require(self.manifest["before"] == self.scope["membership"])
            require(self.manifest["proposal_sha256"] == self.args["proposal_sha256"])
            require(self.manifest["scope_sha256"] == self.args["scope_sha256"])
            require(self.manifest["destination_binding_sha256"] == bound)
            require(self.manifest["invocation"] == pin["key"])
        require(self.scope["process_sha256"] == d.manifest["processes"][R.PID]["mount_sha256"])
        require(self.scope["registry_sha256"] == d.manifest["bundled_tools"]["registry_sha256"])
        self.recheck()

    def recheck(self):
        require(S.binding(self.d.workspace, self.bundle) == self.destination)
        require(
            S.identity(self.root) == self.destination["bundle_identity"]
            and S.identity(self.ws) == self.destination["workspace_identity"]
        )
        require(S.selection(self.ws, self.d.params) == self.scope["selection"])
        with ExitStack() as stack:
            require(S.identity(S.workspace_fd(stack, self.d.raw_workspace)) == S.identity(self.ws))
        require(S.okf_pins.verify(self.d.run.inputs_dir.parent, required=True) == self.scope["providers"])
        R.identity(self.d, self.step.pr)
        if self.update:
            require(A.policy(self.d.planner, self.manifest["planned"]) == self.manifest["policy_sha256"])
            require(load(self.stage, "manifest.json", self.stage.name) == self.manifest)
            with B.snapshot(self.stage, "tree", sync=True) as tree:
                require(tree.digest == self.manifest["after"])

    @contextmanager
    def parent(self, path):
        parts = S.path_parts(path)
        with ExitStack() as stack:
            parent = S.directory(stack, self.root, parts[:-1])
            yield parent, parts[-1]

    def private_names(self):
        if present(self.root, INTENT) is None:
            return frozenset()
        require(checked_file(self.root, INTENT)[0] == (self.backup / "intent.json").read_bytes())
        names = {INTENT}
        for path in self.paths:
            marker = "installed-" + digest(path.encode())
            if not (self.backup / marker).exists():
                continue
            tmp = ".okf-" + self.key + "-" + digest(path.encode())
            with self.parent(path) as (fd, name):
                if present(fd, tmp) is not None:
                    self.verify_install(path, fd, tmp)
                    require(sha(checked_file(fd, tmp)[0]) == self.final[path])
                    names.add(str(Path(path).with_name(tmp)))
        return frozenset(names)

    def inspect(self, *, restoring=()):
        names = set(self.private_names())
        for record in restoring:
            if record["action"] != "restore":
                continue
            path = record["path"]
            tmp = ".okf-restore-" + digest(path.encode())
            with self.parent(path) as (fd, name):
                if present(fd, tmp) is None:
                    continue
                # Only the reviewed inverse transaction may reuse a synced restore temp.
                self.verify_install(path, fd, name)
                expect(path, record["installed"], sha(checked_file(fd, name)[0]))
                expect(path, record["before"], sha(checked_file(fd, tmp)[0]))
                names.add(str(Path(path).with_name(tmp)))
        with B.snapshot(self.d.workspace, self.bundle, sync=True, owned_entries=frozenset(names)) as tree:
            return {m.name: m.sha256 for m in tree.members}, tree.digest

    def prepare(self, approval):
        self.recheck()
        members, base = self.inspect()
        require(base == self.scope["membership"] and members == self.base)
        S.private(self.backup)
        with ExitStack() as stack:
            os.fsync(S.required(S.directory(stack, None, [self.folder])))
        saved = {}
        for path in self.paths:
            entry = self.entries[path]
            before = entry["before_sha256"]
            require(self.base.get(path) == before)
            mode = None
            if before:
                with self.parent(path) as (fd, name):
                    raw, mode = checked_file(fd, name)
                    expect(path, before, sha(raw))
                    require(mode is not None and mode <= 0o777)
                    R.publish(self.backup, before, raw)
            saved[path] = dict(sha256=before, mode=mode)
        data = canonical(dict(owner=self.owner, approval=approval, saved=saved, directories=self.dirs))
        R.publish(self.backup, "backup.json", data)
        intent = canonical(dict(**self.owner, backup_sha256=digest(data)))
        R.publish(self.backup, "intent.json", intent)
        self.recheck()
        require(self.inspect() == (members, base))
        for path in self.paths:
            if self.entries[path]["before_sha256"]:
                with self.parent(path) as (fd, name):
                    data, mode = checked_file(fd, name)
                    require(mode == saved[path]["mode"] and sha(data) == saved[path]["sha256"])
        self.preflight()
        exclusive(self.root, INTENT, intent, 0o600)

    def journal(self):
        raw, _ = checked_file(self.root, INTENT)
        saved = (self.backup / "intent.json").read_bytes()
        require(raw is None or raw == saved)
        intent = S.parse(saved)
        require(intent == dict(**self.owner, backup_sha256=intent["backup_sha256"]))
        info = load(self.backup, "backup.json", intent["backup_sha256"])
        require(info["owner"] == self.owner and info["directories"] == self.dirs)
        with ExitStack() as stack:
            fd = S.directory(stack, None, [self.backup])
            for path, entry in self.entries.items():
                original = info["saved"][path]["sha256"]
                require(original == entry["before_sha256"])
                if original:
                    S.read(fd, original, original)
        return info

    def preflight(self):
        observed, _ = self.inspect()
        for path in sorted(set(observed) | set(self.final)):
            if path in self.entries:
                if observed.get(path) == self.final[path]:
                    with self.parent(path) as (fd, name):
                        self.verify_install(path, fd, name)
                if observed.get(path) not in (self.entries[path]["before_sha256"], self.final[path]):
                    expect(path, self.final[path], observed.get(path))
            elif path not in self.dirs or path in observed:
                require(path in observed and path in self.final)
                expect(path, self.final[path], observed[path])
        return observed

    def cleanup_temporaries(self, info):
        # A crash can leave either an unpublished temp or both names of a new inode.
        for path in self.paths:
            marker = ".okf-" + self.key + "-" + digest(path.encode())
            try:
                with self.parent(path) as (fd, name):
                    tmp = present(fd, marker)
                    if tmp is None:
                        continue
                    expected = self.final[path]
                    target = present(fd, name)
                    linked = target is not None and os.path.samestat(tmp, target)
                    require(stat.S_ISREG(tmp.st_mode) and tmp.st_nlink == (2 if linked else 1))
                    require(not linked or info["saved"][path]["sha256"] is None)
                    with os.fdopen(
                        os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb"
                    ) as data:
                        require(os.path.samestat(tmp, os.fstat(data.fileno())))
                        require(digest(data.read(S.MAX + 1)) == expected)
                    self.recheck()
                    require(checked_file(self.root, INTENT)[0] == (self.backup / "intent.json").read_bytes())
                    require(os.path.samestat(tmp, S.required(present(fd, marker))))
                    if linked:
                        self.verify_install(path, fd, name)
                    else:
                        # Preserve a fully written temporary across restarts. The membership
                        # check excludes it only after rechecking name, bytes and mode.
                        require(
                            stat.S_IMODE(tmp.st_mode)
                            == (
                                info["saved"][path]["mode"]
                                if info["saved"][path]["mode"] is not None
                                else 0o644
                            )
                        )
                        marker_name, stamp = self.installed_identity(path, fd, marker)
                        if not (self.backup / marker_name).exists():
                            R.publish(self.backup, marker_name, stamp)
                        self.verify_install(path, fd, marker)
                        continue
                    os.unlink(marker, dir_fd=fd)
                    os.fsync(fd)
            except FileNotFoundError:
                require(any(path.startswith(p + "/") for p in self.dirs))

    def installed_identity(self, path, fd, name):
        marker = "installed-" + digest(path.encode())
        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as stream:
            require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode))
            return marker, canonical(S.identity(stream.fileno()))

    def verify_install(self, path, fd, name):
        marker, identity = self.installed_identity(path, fd, name)
        require(load_bytes(self.backup, marker, digest(identity)) == identity)

    def install(self, info):
        self.cleanup_temporaries(info)
        self.preflight()
        for path in self.dirs:
            with self.parent(path) as (fd, name):
                marker = "dir-" + digest(path.encode())
                self.recheck()
                require(checked_file(self.root, INTENT)[0] == (self.backup / "intent.json").read_bytes())
                if present(fd, name) is None:
                    os.mkdir(name, 0o755, dir_fd=fd)
                    os.fsync(fd)
                    with ExitStack() as stack:
                        R.publish(self.backup, marker, canonical(S.identity(S.directory(stack, fd, [name]))))
                with ExitStack() as stack:
                    require(
                        (self.backup / marker).read_bytes()
                        == canonical(S.identity(S.directory(stack, fd, [name])))
                    )
        with ExitStack() as stack:
            src = S.directory(stack, None, [self.stage, "tree"])
            for path in self.paths:
                entry = self.entries[path]
                data = S.read(src, path, entry["after_sha256"])
                with self.parent(path) as (fd, name):
                    prior = info["saved"][path]
                    mode = prior["mode"] if prior["mode"] is not None else 0o644
                    current, actual = checked_file(fd, name)
                    if sha(current) == entry["after_sha256"]:
                        self.verify_install(path, fd, name)
                        require(actual == mode)
                        continue
                    expect(path, prior["sha256"], sha(current))
                    require(actual == prior["mode"])
                    tmp = ".okf-" + self.key + "-" + digest(path.encode())
                    self.recheck()
                    if present(fd, tmp) is None:
                        exclusive(fd, tmp, data, mode)
                    require(checked_file(fd, tmp) == (data, mode))
                    marker, identity = self.installed_identity(path, fd, tmp)
                    R.publish(self.backup, marker, identity)
                    with self.parent(path) as (again, _):
                        require(S.identity(again) == S.identity(fd))
                        self.recheck()
                        require(
                            checked_file(self.root, INTENT)[0] == (self.backup / "intent.json").read_bytes()
                        )
                        require(checked_file(fd, name) == (current, actual))
                        self.verify_install(path, fd, tmp)
                        if current is None:
                            os.link(tmp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                            os.unlink(tmp, dir_fd=fd)
                        else:
                            os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
                        os.fsync(fd)
                        require(checked_file(fd, name) == (data, mode))

    def evidence(self, approval):
        self.recheck()
        observed, membership = self.inspect()
        require(observed == self.final and membership == self.manifest.get("after", self.scope["membership"]))
        checks = {}
        for tool in ("okf-validate", "okf-scan"):
            result = A.report(self.d, self.d.workspace, self.bundle, self.scope["now"], tool, membership)
            checks[tool] = digest(canonical(result.evidence))
            if self.update:
                approved = (
                    self.manifest["validation"]["sha256"]
                    if tool == "okf-validate"
                    else self.manifest["scan_sha256"]
                )
                require(checks[tool] == approved)
        with B.snapshot(self.d.workspace, self.bundle, sync=True, owned_entries=self.private_names()) as live:
            require(live.digest == membership)
            files = {m.name: (live.root / m.name).read_bytes() for m in live.members if m.kind == "file"}
            if self.update:
                # Every link was checked in the reviewed tree. Compare all file bytes and
                # directory names, including files outside the edit list, with that tree.
                with B.snapshot(self.stage, "tree", sync=True) as tree:
                    require(live.members == tree.members)
                    require(all(digest(data) == self.final[path] for path, data in files.items()))
        require(self.inspect() == (observed, membership))
        self.recheck()
        artifacts = {self.bundle + "/" + p: observed[p] for p in self.paths}
        proof: dict[str, object] = dict(
            owner=self.owner,
            approval=approval,
            checks=checks,
            membership=membership,
            artifacts=artifacts,
            disposition="updated" if self.update else "no-change",
        )
        if self.update:
            require(self.private_names() <= {INTENT})
            proof["order"] = self.paths
            proof["created_directories"] = self.dirs
            proof["changes"] = self.manifest["changes"]
            proof["backup_sha256"] = digest((self.backup / "backup.json").read_bytes())
            proof["intent_path"] = self.bundle + "/" + INTENT
            proof["trust"] = self.manifest["trust"]
        else:
            proof["proposal"] = self.proposal
        return canonical(proof), artifacts

    def finish(self, approval, *, verify_only=False):
        intent = present(self.root, INTENT)
        require(present(self.root, INTENT) is None or self.update)
        require(not (self.backup / "revoked.json").exists())
        exists = self.receipt.exists() or self.receipt.is_symlink()
        if verify_only:
            require(exists and intent is None)
        if self.update:
            if not exists and intent is None:
                require(not (self.d.attempt_dir(self.attempt) / "pending.json").exists())
                self.prepare(approval)
            info = self.journal()
            require(info["approval"] == approval)
            if not exists:
                self.install(info)
            for path in self.paths:
                with self.parent(path) as (fd, name):
                    content, mode = checked_file(fd, name)
                    expect(path, self.final[path], sha(content))
                    self.verify_install(path, fd, name)
                    original = info["saved"][path]["mode"]
                    require(mode == (original if original is not None else 0o644))
            for path in self.dirs:
                with self.parent(path) as (fd, name), ExitStack() as stack:
                    owned = S.identity(S.directory(stack, fd, [name]))
                    require((self.backup / ("dir-" + digest(path.encode()))).read_bytes() == canonical(owned))
        else:
            require(intent is None)
        raw, artifacts = self.evidence(approval)
        if exists:
            require(load(self.receipts, self.receipt.name, digest(raw)) == S.parse(raw))
        else:
            require(not (self.d.attempt_dir(self.attempt) / "pending.json").exists())
            R.publish(self.receipts, self.receipt.name, raw)
            require(load(self.receipts, self.receipt.name, digest(raw)) == S.parse(raw))
        if present(self.root, INTENT) is not None:
            require(self.update and not verify_only)
            self.recheck()
            require(checked_file(self.root, INTENT)[0] == (self.backup / "intent.json").read_bytes())
            os.unlink(INTENT, dir_fd=self.root)
            os.fsync(self.root)
        return dict(disposition=S.parse(raw)["disposition"], receipt_sha256=digest(raw)), artifacts


@contextmanager
def locked(d, step, attempt):
    with ExitStack() as stack:
        ws = S.workspace_fd(stack, d.workspace)
        root = S.required(S.directory(stack, ws, S.path_parts(d.params["bundle"])))
        fcntl.flock(root, fcntl.LOCK_EX)
        with S.pinned(d, step.pr) as (folder, pin, bound):
            job = Installation(d, step, attempt, folder, pin, bound, ws, root)
        yield job


def recovery(d, step, *, issue=False):
    """A partially installed tree cannot satisfy the original scope predicate."""
    row = d.occurrence(step.pr, step.occurrence)
    if row["status"] != "running":
        return None
    attempt = row["attempts"][-1]["attempt"]
    with locked(d, step, attempt) as job:
        if not job.update:
            require(present(job.root, INTENT) is None)
            return None
        if (job.backup / "revoked.json").exists():
            require(not (d.attempt_dir(attempt) / "pending.json").exists())
            restore(job)
        if not job.receipt.exists() and present(job.root, INTENT) is None:
            require(not (job.d.attempt_dir(attempt) / "pending.json").exists())
            return None
        approval = job.journal()["approval"]
        iv = next(i for i in d.planner.interventions() if i["request_id"] == approval["request_id"])
        R.approved(iv, d.run)
        require(iv["hook"] == R.HOOKS[1])
        require(iv["subject"] == approval["subject"] and R.answer_hash(iv) == approval["approval_sha256"])
        binding = iv["okf_binding"]
        require(digest(canonical(binding)) == iv["subject"] and binding["operation_key"] == job.key)
        require(all(binding[k] == v for k, v in job.owner["invocation"].items()))
        require(all(binding[k] == job.args[k] for k in R.FIELDS))
        require(binding["policy_sha256"] == job.manifest["policy_sha256"])
        require(binding["script_sha256"] == step.call.script_sha256)
        require(binding["occurrence"] == step.occurrence)
        require(R.live(d.planner, iv))
        for field, path in [("review_sha256", "review_path"), ("report_sha256", "report_path")]:
            load_bytes(d.run.path, iv[path], binding[field])
        load_bytes(job.receipts, job.stage.name + ".manifest.json", job.stage.name)
        if not job.receipt.exists():
            require(not (job.d.attempt_dir(attempt) / "pending.json").exists())
            for request in d.planner.interventions():
                if request["hook"] == R.HOOKS[2] and request["okf_binding"].get("attempt") == attempt:
                    if request["status"] == "open" or request.get("action") != "reconcile":
                        raise R.Waiting(request)
                    plan_recovery(job, iv, issue=True)
            try:
                job.cleanup_temporaries(job.journal())
                job.preflight()
            except (ValueError, MomoError):
                require(issue and not (d.attempt_dir(attempt) / "pending.json").exists())
                plan_recovery(job, iv, issue=True)
        return approval


def load_bytes(root, path, expected):
    with ExitStack() as stack:
        return S.read(S.directory(stack, None, [root]), path, expected, 8 << 20)


def run(d, step, approval, *, verify_only=False):
    """A competing store can invalidate a previously reviewed base while we wait for the lock."""
    try:
        attempt = d.occurrence(step.pr, step.occurrence)["attempts"][-1]["attempt"]
        with locked(d, step, attempt) as job:
            row = d.require_current(step.pr, step.occurrence, attempt)
            require(row["status"] == "running" and row["attempts"][-1]["actor"] == d.claimant)
            require(d.operation_key(step, step.call) == job.key)
            return job.finish(approval, verify_only=verify_only)
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
        raise MomoError(
            "okf-install-blocked",
            "Recheck the destination, receipt and pinned inputs before resuming this attempt",
        ) from exc


class Restored(MomoError):
    """A durable revocation must settle as a failed attempt, even after restart."""


def observations(job):
    observed, membership = job.inspect()
    records = []
    for path in reversed(job.paths):
        before = job.entries[path]["before_sha256"]
        after = job.final[path]
        current = observed.get(path)
        action = "retain"
        if current == after:
            with job.parent(path) as (fd, name):
                job.verify_install(path, fd, name)
            action = "restore" if before else "remove"
        records.append(dict(path=path, before=before, installed=after, observed=current, action=action))
    return dict(
        operation=job.key,
        membership=membership,
        observed=observed,
        restore=records,
        directories=list(reversed(job.dirs)),
        instruction="Reconcile only matching installed files. Preserve human changes. Start a fresh sync after restoration.",
    )


def plan_recovery(job, iv, *, issue):
    binding = iv["okf_binding"]
    subject = {k: v for k, v in binding.items() if k not in ("phase", "report_sha256", "review_sha256")}
    subject.update(
        intent_sha256=digest(checked_file(job.root, INTENT)[0]),
        approval_id=iv["request_id"],
        attempt=job.attempt,
    )
    doc = observations(job)
    if not issue:
        return subject, doc
    answer = R.intervention(job.d, job.step, R.HOOKS[2], subject, doc, issue=True)
    require(doc == observations(job))
    R.publish(job.backup, "revoked.json", canonical(dict(answer=answer, doc=doc)))
    restore(job)


def restore(job):
    """Resume only the inverse operations sealed by the reconciliation answer."""
    require(not job.receipt.exists() and not job.receipt.is_symlink())
    revoked = (job.backup / "revoked.json").read_bytes()
    state = S.parse(revoked)
    answer = state["answer"]
    iv = next(i for i in job.d.planner.interventions() if i["request_id"] == answer["request_id"])
    R.approved(iv, job.d.run)
    require(iv["hook"] == R.HOOKS[2] and R.live(job.d.planner, iv))
    require(iv["okf_binding"]["occurrence"] == job.step.occurrence)
    require(iv["okf_binding"]["approval_id"] == job.journal()["approval"]["request_id"])
    require(iv["subject"] == answer["subject"] == digest(canonical(iv["okf_binding"])))
    require(iv["okf_binding"]["operation_key"] == job.key and iv["okf_binding"]["attempt"] == job.attempt)
    original = state["doc"]
    require(digest(canonical(original)) == iv["okf_binding"]["report_sha256"])
    info = job.journal()
    intent = (job.backup / "intent.json").read_bytes()
    require(digest(intent) == iv["okf_binding"]["intent_sha256"])
    require(not (job.d.attempt_dir(job.attempt) / "pending.json").exists())
    if (job.backup / "restored.json").exists():
        record = S.parse((job.backup / "restored.json").read_bytes())
        require(record["revoked"] == digest(revoked) and record["observed"] == job.inspect()[0])
    else:
        require(checked_file(job.root, INTENT)[0] == intent)
        observed = job.inspect(restoring=original["restore"])[0]
        require(set(observed) <= set(original["observed"]))
        for p, value in original["observed"].items():
            if p not in job.entries and p not in job.dirs:
                require(p in observed and observed[p] == value)
        current = S.private(job.backup / "current")
        with ExitStack() as stack:
            source = S.directory(stack, None, [job.backup])
            for record in original["restore"]:
                p = record["path"]
                require(
                    record["installed"] == job.final[p]
                    and record["before"] == job.entries[p]["before_sha256"]
                )
                require(record["observed"] == original["observed"].get(p))
                if record["action"] == "retain":
                    expect(p, record["observed"], observed.get(p))
                    continue
                require(record["installed"] == record["observed"])
                if observed.get(p) == record["before"]:
                    load_bytes(current, record["installed"], record["installed"])
                    continue
                with job.parent(p) as (fd, name):
                    data, mode = checked_file(fd, name)
                    expect(p, record["installed"], sha(data))
                    job.verify_install(p, fd, name)
                    R.publish(current, record["installed"], data)
            R.publish(current, "restore.json", revoked)
            expected = dict(original["observed"])
            for record in original["restore"]:
                p = record["path"]
                if record["action"] == "retain":
                    continue
                before = record["before"]
                if before:
                    expected[p] = before
                else:
                    expected.pop(p, None)
                if observed.get(p) == before:
                    continue
                with job.parent(p) as (fd, name):
                    job.recheck()
                    require(checked_file(job.root, INTENT)[0] == intent)
                    expect(p, record["installed"], sha(checked_file(fd, name)[0]))
                    job.verify_install(p, fd, name)
                    if before:
                        data = S.read(source, before, before)
                        mode = info["saved"][p]["mode"]
                        tmp = ".okf-restore-" + digest(p.encode())
                        if present(fd, tmp) is None:
                            exclusive(fd, tmp, data, mode)
                        require(checked_file(fd, tmp) == (data, mode))
                        expect(p, record["installed"], sha(checked_file(fd, name)[0]))
                        job.verify_install(p, fd, name)
                        job.recheck()
                        require(checked_file(job.root, INTENT)[0] == intent)
                        os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
                    else:
                        os.unlink(name, dir_fd=fd)
                    os.fsync(fd)
            for p in reversed(job.dirs):
                if p not in expected or any(name.startswith(p + "/") for name in expected):
                    continue
                if p in observed:
                    with job.parent(p) as (fd, name), ExitStack() as stack2:
                        job.recheck()
                        child = S.directory(stack2, fd, [name])
                        require(
                            (job.backup / ("dir-" + digest(p.encode()))).read_bytes()
                            == canonical(S.identity(child))
                        )
                        require(not os.listdir(child))
                        os.rmdir(name, dir_fd=fd)
                        os.fsync(fd)
                expected.pop(p)
        require(job.inspect()[0] == expected)
        for record in original["restore"]:
            if record["action"] == "restore":
                path = record["path"]
                with job.parent(path) as (fd, name):
                    data, mode = checked_file(fd, name)
                    require(sha(data) == record["before"] and mode == info["saved"][path]["mode"])
        R.publish(job.backup, "restored.json", canonical(dict(revoked=digest(revoked), observed=expected)))
    job.recheck()
    if present(job.root, INTENT):
        require(checked_file(job.root, INTENT)[0] == intent)
        os.unlink(INTENT, dir_fd=job.root)
        os.fsync(job.root)
    raise Restored("okf-reconciled", "Installation revoked. Start with fresh scope and review.")
