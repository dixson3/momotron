"""Attempt-local prompt deadlines. The caller owns the attempt lock throughout."""

import ctypes
import hashlib
import json
import math
import os
import platform
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn

from .errors import MomoError
from .ledger import atomic_write

GRACE = 60


def now():
    return datetime.now(UTC)


def blocked(reason: str) -> NoReturn:
    raise MomoError("controller-busy", reason) from None


def boot() -> str:
    """A stable boot session ID, independent of wall-clock adjustments."""
    try:
        if sys.platform == "darwin":
            buf = ctypes.create_string_buffer(64)
            size = ctypes.c_size_t(len(buf))
            if ctypes.CDLL(None).sysctlbyname(b"kern.bootsessionuuid", buf, ctypes.byref(size), None, 0):
                blocked("worker boot session unavailable")
            value = buf.value.decode("ascii")
        else:
            value = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii")
        return str(uuid.UUID(value.strip()))
    except (AttributeError, OSError, ValueError):
        blocked("worker boot session unavailable")


def alive(group: int) -> bool:
    if type(group) is not int or group <= 1:
        blocked("worker process group invalid")
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError):
        blocked("worker process group cannot be verified")
    return True


def writer_present(directory: Path) -> bool:
    # Older launches used an inherited FIFO. Its absence alone never proves detachment safe.
    pipe = directory / "worker-output.fifo"
    try:
        mode = pipe.lstat().st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISFIFO(mode):
        blocked("worker output channel invalid")
    fd = os.open(pipe, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        return os.read(fd, 1) != b""
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def terminal_result(path: Path) -> tuple[str, os.stat_result] | None:
    """Identify a completed reply without copying any reply content into the receipt."""
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            blocked("worker result is not a regular file")
        raw = path.read_bytes()
        after = path.lstat()
        # Reading the file itself may advance atime.
        if (
            not os.path.samestat(before, after)
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns
        ):
            blocked("worker result changed during observation")
        reply = json.loads(raw)
        if isinstance(reply, dict) and reply.get("status") in ("succeeded", "failed"):
            return hashlib.sha256(raw).hexdigest(), after
    except (FileNotFoundError, ValueError):
        return None
    except OSError:
        blocked("worker result unreadable")
    return None


@contextmanager
def prompt_output():
    """Keep only a bounded suffix in memory. A queue may hold stdout open after exit."""
    tail = bytearray()
    done = threading.Event()
    reader, writer = socket.socketpair()

    def drain():
        reader.settimeout(0.05)
        while True:
            try:
                chunk = reader.recv(65536)
            except TimeoutError:
                if done.is_set():
                    return
                continue
            except OSError:
                return
            if not chunk:
                return
            tail.extend(chunk)
            del tail[:-65536]
            if done.is_set():
                return

    with reader, writer:
        thread = threading.Thread(target=drain)
        thread.start()
        try:
            yield writer, tail
        finally:
            writer.close()
            done.set()
            thread.join()


def ended_turn(tail: bytearray) -> bool:
    # Accept an explicit terminal ACP response, never a substring in a message or log.
    try:
        event = json.loads(tail.rstrip().rsplit(b"\n", 1)[-1])
    except (ValueError, RecursionError):
        return False
    if not isinstance(event, dict):
        return False
    if event.get("jsonrpc") == "2.0" and "id" in event:
        result = event.get("result")
        return isinstance(result, dict) and result.get("stopReason") == "end_turn"
    return event.get("type") == "result" and event.get("stopReason") == "end_turn"


def stop(proc: subprocess.Popen, data: dict) -> int:
    """Bound cleanup even on a launch or evidence-write error. Never expose adapter arguments."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        proc.kill()
    try:
        return proc.wait(timeout=GRACE)
    except subprocess.TimeoutExpired:
        data["cleanup_expiry"] = "cleanup-timeout"
        raise MomoError(
            "controller-busy",
            "cleanup-timeout",
            expiry="cleanup-timeout",
            worker_expiry=data.get("expiry"),
        ) from None


class Deadline:
    def __init__(self, run, attempt, directory: Path, guard, read, write):
        self.run = run
        self.attempt = attempt
        self.path = directory / "worker-deadline.json"
        self.done = directory / "worker-writer.done"
        self.result = directory / "result.json"
        self.guard = guard
        self.read = read
        self.write = write
        self.data: dict[str, Any] | None = None
        # A previous observation cannot authorize a different manual submission after expiry.
        self._observed: str | None = None
        with guard():
            doc = read(run)
            try:
                starts = doc.get("worker_starts", {})
                if attempt not in starts and not os.path.lexists(self.path):
                    for name in ("worker-started", "worker.log", "worker-output.fifo", self.done.name):
                        if os.path.lexists(directory / name):
                            blocked("worker start evidence unavailable")
                    return
                pin = starts[attempt]
                if not stat.S_ISREG(self.path.lstat().st_mode):
                    blocked("worker start evidence invalid")
                data = json.loads(self.path.read_text(encoding="utf-8"))
                required = {
                    "run",
                    "attempt",
                    "host",
                    "boot",
                    "start",
                    "deadline",
                    "seconds",
                    "started_at",
                    "writer_id",
                }
                if (
                    not required.issubset(pin)
                    or any(type(data[k]) is not type(v) or data[k] != v for k, v in pin.items())
                    or data["run"] != run.run_id
                    or data["attempt"] != attempt
                    or not isinstance(data["writer_id"], str)
                    or not data["writer_id"]
                ):
                    blocked("worker start evidence mismatch")
                if not data["host"] or data["host"] != platform.node() or data["boot"] != boot():
                    blocked("worker host or boot changed")
                if (
                    type(data["seconds"]) is not int
                    or data["seconds"] <= 0
                    or type(data["start"]) not in (int, float)
                    or not 0 <= data["start"] <= time.monotonic()
                    or data["deadline"] != data["start"] + data["seconds"]
                    or datetime.fromisoformat(data["started_at"]).tzinfo is None
                ):
                    blocked("worker timing uncertain")
                legacy = "writer_tick" in pin
                if not legacy and not {"pgid", "launched_at", "argv_seconds", "deadline_at"}.issubset(pin):
                    blocked("worker launch evidence incomplete")
                self._check_writer(data, legacy=legacy)
                self.data = data
            except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
                blocked("worker start evidence unreadable")

    def _check_writer(self, data: dict, *, legacy=False) -> None:
        # A synchronous acpx prompt has ended. Its idle queue can outlive the CLI.
        if data.get("terminated_at") and data.get("exit") == 0:
            if digest := data.get("terminal_sha256"):
                reply = terminal_result(self.result)
                if not reply or reply[0] != digest:
                    blocked("worker terminal reply changed")
                return
            if data.get("end_turn") is True:
                return
        if alive(data["pgid"]) or writer_present(self.path.parent):
            blocked("worker process group still live or unknown")
        if data.get("writer_stopped_at") and data.get("expiry") == "worker-timeout":
            return
        if legacy and data.get("terminated_at"):
            return  # Completed legacy receipt, with the original process group and FIFO both quiet.
        # A writer can setsid() and redirect all streams. Absence of a process
        # group does not prove completion after an interrupted or delegated turn.
        token = data["writer_id"].encode()
        if self.done.is_file() and not self.done.is_symlink() and self.done.stat().st_size == len(token):
            if self.done.read_bytes() == token:
                return
        blocked("worker completion unconfirmed")

    def _evidence(self) -> dict[str, Any]:
        if self.data is None:
            blocked("worker start evidence unavailable")
        return self.data

    def save(self):
        atomic_write(self.path, (json.dumps(self._evidence(), sort_keys=True) + "\n").encode())

    def remaining(self) -> float:
        return self._evidence()["deadline"] - time.monotonic()

    def observe_result(self, path: Path):
        if not self.data or self.data.get("expiry"):
            return
        self._observed = None
        reply = terminal_result(path)
        if not reply:
            return
        digest, info = reply
        if self.remaining() <= 0 and self.data.get("observed_sha256") != digest:
            # Require consistent wall and monotonic clocks and reject backdated late writes.
            started = datetime.fromisoformat(self.data["started_at"]).timestamp()
            wall = time.time()
            remaining = self.remaining()
            end = started + self.data["seconds"]
            if (
                abs((wall + remaining) - end) >= 1
                or info.st_mtime < started
                or max(info.st_mtime, info.st_ctime) >= min(end, wall + remaining)
            ):
                return
        self._observed = digest
        if self.data.get("observed_sha256") != digest:
            self.data.update(result_observed=True, observed_sha256=digest)
            self.save()

    def expired(self) -> bool:
        return self.data is not None and (
            bool(self.data.get("expiry")) or (self._observed is None and self.remaining() <= 0)
        )

    def failure(self):
        with self.guard():
            self._evidence().update(writer_stopped_at=now().isoformat(), expiry="worker-timeout")
            self.save()
        (self.path.parent / "worker-output.fifo").unlink(missing_ok=True)
        return {"status": "failed", "summary": "worker-timeout"}

    def _launch(
        self, argv: list[str], cwd: str | Path, env: dict[str, str], seconds: int, output: socket.socket
    ):
        # EOF before authorization makes the child exit without executing the adapter.
        gate = 'import os,sys\nif os.read(0,1)==b"1": os.execvp(sys.argv[1], sys.argv[1:])'
        proc = None
        authorized = False
        try:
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
                        start=start,
                        deadline=start + seconds,
                        started_at=utc.isoformat(),
                        deadline_at=(utc + timedelta(seconds=seconds)).isoformat(),
                    )
                data = self.data
                writer = uuid.uuid4().hex
                data.update(writer_id=writer)
                for key in (
                    "terminated_at",
                    "exit",
                    "writer_tick",
                    "writer_stopped_at",
                    "result_observed",
                    "observed_sha256",
                    "end_turn",
                    "terminal_sha256",
                ):
                    data.pop(key, None)
                self.done.unlink(missing_ok=True)
                argv_seconds = max(1, math.ceil(self.remaining()))
                argv[argv.index("--timeout") + 1] = str(argv_seconds)
                try:
                    proc = subprocess.Popen(
                        [sys.executable, "-c", gate, *argv],
                        cwd=cwd,
                        env={
                            **env,
                            "MOMOTRON_WRITER_ID": writer,
                            "MOMOTRON_WRITER_DONE": str(self.done.absolute()),
                        },
                        stdin=subprocess.PIPE,
                        stdout=output.fileno(),
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                except (OSError, ValueError, subprocess.SubprocessError):
                    blocked("worker launch failed")
                if proc.stdin is None:
                    blocked("worker authorization channel unavailable")
                try:
                    data.update(pgid=proc.pid, launched_at=now().isoformat(), argv_seconds=argv_seconds)
                    doc.setdefault("worker_starts", {})[self.attempt] = data.copy()
                    self.write(self.run, doc)
                    (self.path.parent / "worker-started").touch()
                    self.save()
                    if self.remaining() > 0:
                        proc.stdin.write(b"1")
                        authorized = True
                finally:
                    proc.stdin.close()
        except BaseException:
            if proc is not None:
                stop(proc, self._evidence())
            raise
        return proc, authorized

    def _wait(self, proc: subprocess.Popen, data: dict) -> int:
        try:
            return proc.wait(timeout=max(0, self.remaining()))
        except subprocess.TimeoutExpired:
            data.update(expiry="worker-timeout", cleanup_started_at=now().isoformat())
            try:
                self.save()
            finally:
                try:
                    rc = stop(proc, data)
                except MomoError:
                    self.save()
                    raise
            return rc
        except BaseException:
            stop(proc, data)
            raise

    def run_prompt(self, argv: list[str], cwd: str | Path, env: dict[str, str], seconds: int) -> int:
        with prompt_output() as (output, tail):
            proc, authorized = self._launch(argv, cwd, env, seconds, output)
            data = self._evidence()
            rc = self._wait(proc, data)
            data.update(exit=rc, terminated_at=now().isoformat())
            if not authorized or self.remaining() <= 0:
                data["expiry"] = "worker-timeout"
        if authorized and rc == 0:
            if reply := terminal_result(self.result):
                data["terminal_sha256"] = reply[0]
            elif ended_turn(tail):
                data["end_turn"] = True
        if data.get("expiry") and not alive(proc.pid):
            data["writer_stopped_at"] = now().isoformat()
        self.save()
        self._check_writer(data)
        return rc
