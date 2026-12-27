"""Attempt-local prompt deadlines. The caller owns the attempt lock throughout."""

import json
import math
import os
import platform
import signal
import stat
import subprocess
import sys
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .errors import MomoError
from .ledger import atomic_write

GRACE = 60


def now():
    return datetime.now(UTC)


def boot():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def blocked(reason):
    raise MomoError("controller-busy", reason)


def alive(group):
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except OSError:
        blocked("worker process group cannot be verified")
    return True


def delegated_writer(token, earliest_tick):
    """Look for a session owner that detached and redirected all three streams."""
    if not token:
        blocked("worker writer identity missing")
    marker = b"MOMOTRON_WRITER_ID=" + token.encode("ascii")
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
            if int(fields[19]) < earliest_tick or fields[0] == "Z":
                continue
            if marker in (proc / "environ").read_bytes().split(b"\0"):
                return True
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            blocked("worker writer identity uncertain")
    return False


def writer_present(directory):
    # An inherited output descriptor also covers writers that start a new session.
    pipe = directory / "worker-output.fifo"
    if not pipe.exists():
        return False
    if not stat.S_ISFIFO(pipe.lstat().st_mode):
        blocked("worker output channel invalid")
    fd = os.open(pipe, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        return os.read(fd, 1) != b""
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def drain(fd):
    with os.fdopen(fd, "rb", buffering=0) as stream:
        while stream.read(65536):
            continue


class Deadline:
    def __init__(self, run, attempt, directory, guard, read, write):
        self.run = run
        self.attempt = attempt
        self.path = directory / "worker-deadline.json"
        self.guard = guard
        self.read = read
        self.write = write
        self.data = None
        with guard():
            doc = read(run)
            try:
                pin = doc.get("worker_starts", {}).get(attempt)
                if not self.path.exists() and pin is None:
                    if (directory / "worker-started").exists() or (directory / "worker.log").exists():
                        blocked("worker start evidence unavailable")
                    return
                data = json.loads(self.path.read_text())
                if (
                    not pin
                    or any(data[k] != v for k, v in pin.items())
                    or data["run"] != run.run_id
                    or data["attempt"] != attempt
                ):
                    blocked("worker start evidence mismatch")
                if data["host"] != platform.node() or data["boot"] != boot() or not data["boot"]:
                    blocked("worker host or boot changed")
                if (
                    data["deadline"] != data["start"] + data["seconds"]
                    or not data["start"] <= time.monotonic()
                    or type(data["seconds"]) is not int
                    or data["seconds"] <= 0
                ):
                    blocked("worker timing uncertain")
                if (
                    not data.get("terminated_at")
                    and not data.get("writer_stopped_at")
                    and not (directory / "worker-output.fifo").exists()
                ):
                    blocked("worker output channel missing")
                if (
                    writer_present(directory)
                    or delegated_writer(data["writer_id"], data["writer_tick"])
                    or type(data["pgid"]) is not int
                    or data["pgid"] <= 1
                    or alive(data["pgid"])
                ):
                    blocked("worker process group still live or unknown")
                self.data = data
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                blocked("worker start evidence unreadable")

    def save(self):
        atomic_write(self.path, (json.dumps(self.data, sort_keys=True) + "\n").encode())

    def remaining(self):
        return self.data["deadline"] - time.monotonic()

    def observe_result(self, path):
        if not self.data or self.data.get("expiry") or self.data.get("result_observed"):
            return
        if self.remaining() > 0:
            self.data["result_observed"] = True
        elif path.exists():
            # A completed file can survive the dispatcher. Require consistent wall and boot clocks.
            started = datetime.fromisoformat(self.data["started_at"]).timestamp()
            elapsed = time.monotonic() - self.data["start"]
            written = path.stat().st_mtime
            if (
                abs(time.time() - started - elapsed) < 1
                and started <= written < started + self.data["seconds"]
            ):
                self.data["result_observed"] = True
        self.save()

    def expired(self):
        return self.data is not None and (
            self.data.get("expiry") or (not self.data.get("result_observed") and self.remaining() <= 0)
        )

    def failure(self):
        with self.guard():
            self.data["writer_stopped_at"] = now().isoformat()
            self.data["expiry"] = "worker-timeout"
            self.save()
        (self.path.parent / "worker-output.fifo").unlink(missing_ok=True)
        return {"status": "failed", "summary": "worker-timeout"}

    def run_prompt(self, argv, cwd, env, seconds):
        # EOF before authorization makes the child exit without executing the adapter.
        gate = 'import os,sys\nif os.read(0,1)==b"1": os.execvp(sys.argv[1], sys.argv[1:])'
        with self.guard():
            doc = self.read(self.run)
            if self.data is None:
                start = time.monotonic()
                utc = now()
                self.data = dict(
                    run=self.run.run_id,
                    attempt=self.attempt,
                    prompt_id=(doc.get("prompt") or {}).get("prompt_id"),
                    seconds=seconds,
                    host=platform.node(),
                    boot=boot(),
                    writer_id=uuid.uuid4().hex,
                    writer_tick=int(time.clock_gettime(time.CLOCK_BOOTTIME) * os.sysconf("SC_CLK_TCK")),
                    start=start,
                    deadline=start + seconds,
                    started_at=utc.isoformat(),
                    deadline_at=(utc + timedelta(seconds=seconds)).isoformat(),
                )
                doc.setdefault("worker_starts", {})[self.attempt] = self.data.copy()
                self.write(self.run, doc)
                (self.path.parent / "worker-started").touch()
            if self.remaining() <= 0:
                self.data.update(expiry="worker-timeout", pgid=self.data.get("pgid"))
                self.save()
                return 124
            argv[argv.index("--timeout") + 1] = str(max(1, math.ceil(self.remaining())))
            pipe = self.path.parent / "worker-output.fifo"
            if not pipe.exists():
                os.mkfifo(pipe, 0o600)
            if not stat.S_ISFIFO(pipe.lstat().st_mode):
                blocked("worker output channel invalid")
            reader = os.open(pipe, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            try:
                with pipe.open("wb", buffering=0) as output:
                    os.set_blocking(reader, True)
                    proc = subprocess.Popen(
                        [sys.executable, "-c", gate, *argv],
                        cwd=cwd,
                        env={**env, "MOMOTRON_WRITER_ID": self.data["writer_id"]},
                        stdin=subprocess.PIPE,
                        stdout=output,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
                    threading.Thread(target=drain, args=(reader,), daemon=True).start()
            except BaseException:
                os.close(reader)
                raise
            try:
                for field in ("terminated_at", "exit"):
                    self.data.pop(field, None)
                self.data.update(
                    pgid=proc.pid,
                    launched_at=now().isoformat(),
                    argv_seconds=int(argv[argv.index("--timeout") + 1]),
                )
                doc["worker_starts"][self.attempt].update(pgid=proc.pid, launched_at=self.data["launched_at"])
                self.write(self.run, doc)
                self.save()
                if self.remaining() > 0:
                    proc.stdin.write(b"1")
            finally:
                proc.stdin.close()
        try:
            rc = proc.wait(timeout=max(0, self.remaining()))
        except subprocess.TimeoutExpired:
            self.data["expiry"] = "worker-timeout"
            self.data["cleanup_started_at"] = now().isoformat()
            self.save()
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                rc = proc.wait(timeout=GRACE)
            except subprocess.TimeoutExpired:
                self.data["cleanup_expiry"] = "cleanup-timeout"
                self.save()
                raise MomoError(
                    "controller-busy",
                    "cleanup-timeout",
                    expiry="cleanup-timeout",
                    worker_expiry="worker-timeout",
                ) from None
        self.data.update(exit=rc, terminated_at=now().isoformat())
        if self.remaining() <= 0:
            self.data["expiry"] = "worker-timeout"
        self.save()
        if (
            alive(proc.pid)
            or writer_present(self.path.parent)
            or delegated_writer(self.data["writer_id"], self.data["writer_tick"])
        ):
            blocked("worker process group still live")
        pipe.unlink(missing_ok=True)
        return rc
