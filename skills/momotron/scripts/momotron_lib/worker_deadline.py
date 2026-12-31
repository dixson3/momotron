"""Attempt-local prompt deadlines. The caller owns the attempt lock throughout."""

import ctypes
import errno
import hashlib
import json
import math
import os
import platform
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn

from . import child_argv
from .errors import MomoError
from .ledger import atomic_write

GRACE = 60


def read_record(path, limit=1024 * 1024):
    """Bound local evidence reads and refuse links, devices and pipes."""
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("unsafe record")
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("invalid record")
        raw = stream.read(limit + 1)
        if len(raw) != info.st_size:
            raise ValueError("record changed")
        return raw


# Darwin sys/proc_info.h, struct proc_bsdinfo. Read only status, PID and
# start timeval. Require the full ABI size before interpreting any field.
_BSD_INFO = struct.Struct("=4xI4xI104xQQ")


def _darwin_process(pid: int) -> tuple[int, bool]:
    proc_pidinfo = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True).proc_pidinfo
    proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    proc_pidinfo.restype = ctypes.c_int
    buf = ctypes.create_string_buffer(_BSD_INFO.size)
    ctypes.set_errno(0)
    count = proc_pidinfo(pid, 3, 0, buf, len(buf))  # PROC_PIDTBSDINFO
    if count != len(buf):
        if count <= 0 and ctypes.get_errno() == errno.ESRCH:
            raise ProcessLookupError(pid)
        raise ValueError("process identity unavailable")
    status, actual, seconds, micros = _BSD_INFO.unpack(buf.raw)
    if actual != pid or not seconds or micros >= 1_000_000:
        raise ValueError("invalid process identity")
    return seconds * 1_000_000 + micros, status == 5  # SZOMB


def _process_start(pid: int) -> tuple[int, bool]:
    if sys.platform == "darwin":
        return _darwin_process(pid)
    try:
        fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()
    except FileNotFoundError:
        if Path("/proc/self/stat").exists():
            raise ProcessLookupError(pid) from None
        raise
    return int(fields[19]), fields[0] in (b"Z", b"X")


def process_identity(pid):
    if type(pid) is not int or not 0 < pid <= 2**31 - 1:
        return None
    try:
        tick, dead = _process_start(pid)
        return None if dead else tick
    except (OSError, ValueError, IndexError, AttributeError):
        return None


def independent(data):
    return bool(data.get("native_launch") or data.get("agent_launch"))


class Turn:
    """Consume JSON lines without retaining message history or adapter output."""

    def __init__(self, pin):
        self.pin = pin
        self.buffer = bytearray()
        self.request = None
        self.complete = False
        self.invalid = False

    def feed(self, chunk):
        if self.invalid:
            return
        self.buffer.extend(chunk)
        while (end := self.buffer.find(b"\n")) >= 0:
            line = self.buffer[:end]
            del self.buffer[: end + 1]
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                self.invalid = True
                return
            if not isinstance(event, dict) or event.get("jsonrpc") != "2.0":
                self.invalid = True
                return
            key = event.get("id")
            if event.get("method") == "session/prompt":
                params = event.get("params")
                if (
                    self.request is not None
                    or type(key) not in (str, int)
                    or len(str(key)) > 256
                    or not isinstance(params, dict)
                    or params.get("sessionId") != self.pin["acp_session_id"]
                ):
                    self.invalid = True
                    return
                blocks = params.get("prompt")
                if (
                    not isinstance(blocks, list)
                    or len(blocks) != 1
                    or not isinstance(blocks[0], dict)
                    or blocks[0].get("type") != "text"
                    or not isinstance(blocks[0].get("text"), str)
                    or hashlib.sha256(blocks[0]["text"].encode()).hexdigest() != self.pin["prompt_sha256"]
                ):
                    self.invalid = True
                    return
                self.request = key
            elif self.request is not None and key == self.request and "method" not in event:
                result = event.get("result")
                if (
                    self.complete
                    or type(key) is not type(self.request)
                    or "error" in event
                    or not isinstance(result, dict)
                    or result.get("stopReason") != "end_turn"
                ):
                    self.invalid = True
                    return
                self.complete = True
        if len(self.buffer) > 1024 * 1024:
            self.invalid = True
            self.buffer.clear()

    def matches(self):
        return self.complete and not self.invalid and not self.buffer.strip()


def explicit_release(directory, data):
    token = directory / "worker-writer.done"
    return (
        data.get("ownership") == "delegated"
        and token.exists()
        and read_record(token, 128) == data["writer_id"].encode()
    )


def _read_mapping(path, limit=1024 * 1024) -> dict:
    try:
        value = json.loads(read_record(path, limit))
    except ValueError as exc:
        raise ValueError("invalid worker evidence") from exc
    if not isinstance(value, dict):
        raise ValueError("expected worker evidence object")
    return value


def ownership(path, data):
    reply = _read_mapping(path, 16 * 1024 * 1024)
    if (
        not isinstance(reply, dict)
        or type(reply.get("worker_version")) is not int
        or reply["worker_version"] != 1
        or reply.get("attempt") != data["attempt"]
        or reply.get("challenge") != data["writer_id"]
    ):
        return None
    return reply.get("ownership")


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
        raw = read_record(path, 16 * 1024 * 1024)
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
def prompt_output(turn=None):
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
            if turn is not None:
                turn.feed(chunk)
            else:
                tail.extend(chunk)
                del tail[:-65536]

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
    # Only this unreaped direct child is proven here. A new session or process
    # group does not transfer ownership of all its members to the dispatcher.
    if proc.poll() is None:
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


class PromptClock:
    """Only attempt-local evidence and process cleanup. No store access."""

    def __init__(self, path: Path, data: dict | None):
        self.path = path
        self.data = data

    def _evidence(self) -> dict[str, Any]:
        if self.data is None:
            blocked("worker start evidence unavailable")
        return self.data

    def save(self):
        atomic_write(self.path, (json.dumps(self._evidence(), sort_keys=True) + "\n").encode())

    def remaining(self) -> float:
        return self._evidence()["deadline"] - time.monotonic()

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


class Deadline(PromptClock):
    session: dict
    challenge: str
    service_scope: list | None = None

    def __init__(self, run, attempt, directory: Path, guard, read, write):
        self.run = run
        self.attempt = attempt
        from .observer_control import capture_generation

        # Receipt-only diagnostics can be detached from a run. They cannot launch.
        self.control_generation = capture_generation(run, read_only=True) if hasattr(run, "meta") else None
        self.path = directory / "worker-deadline.json"
        self.done = directory / "worker-writer.done"
        self.result = directory / "result.json"
        self.guard = guard
        self.read = read
        self.write = write
        self.native = False
        self.agent = False
        self.foreground = False
        self.data: dict[str, Any] | None = None
        # A previous observation cannot authorize a different manual submission after expiry.
        self._observed: str | None = None
        with guard():
            doc = read(run)
            try:
                starts = doc.get("worker_starts", {})
                if attempt not in starts and not os.path.lexists(self.path):
                    for name in (
                        "native-worker",
                        "agent-worker",
                        "worker-completion.json",
                        "worker-started",
                        "worker.log",
                        "worker-output.fifo",
                        self.done.name,
                    ):
                        if os.path.lexists(directory / name):
                            blocked("worker start evidence unavailable")
                    return
                pin = starts[attempt]
                if (directory / "agent-worker").exists() and not pin.get("agent_launch"):
                    blocked("agent proof missing")
                if (directory / "native-worker").exists() and not pin.get("native_launch"):
                    blocked(f"inspect attempt {attempt}: native proof missing")
                if not stat.S_ISREG(self.path.lstat().st_mode):
                    blocked("worker start evidence invalid")
                data = json.loads(read_record(self.path))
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
        if data.get("agent_launch") and not data.get("released"):
            # A released retry that exhausted its original budget has only a
            # controller-generated failure. It cannot support a new completion.
            if (
                data.get("retry_released")
                and data.get("expiry") == "worker-timeout"
                and data.get("writer_stopped_at")
                and data["deadline"] <= time.monotonic()
                and data.get("end_turn") is True
                and data.get("exit") == 0
                and explicit_release(self.path.parent, data)
            ):
                return
            if (
                self.foreground
                and not os.path.lexists(self.result)
                and (
                    data.get("retry_released")
                    or (data.get("expiry") == "worker-timeout" and data.get("writer_stopped_at"))
                )
            ):
                return
            if (
                data.get("retry_released") is True
                and data.get("end_turn") is True
                and data.get("exit") == 0
                and not os.path.lexists(self.result)
                and explicit_release(self.path.parent, data)
            ):
                return
            blocked("agent completion unconfirmed")
        if independent(data):
            self.verify_native(data)
            return
        # A synchronous acpx prompt has ended. Its idle queue can outlive the CLI.
        if data.get("terminated_at") and data.get("exit") == 0:
            if digest := data.get("terminal_sha256"):
                reply = terminal_result(self.result)
                if not reply or reply[0] != digest:
                    blocked("worker terminal reply changed")
                return
            if data.get("end_turn") is True and not os.path.lexists(self.result):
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

    def verify_native(self, data):
        def park(reason, **detail) -> NoReturn:
            raise MomoError(
                "controller-busy", f"inspect attempt {self.attempt}: {reason}", attempt=self.attempt, **detail
            )

        if not data.get("released"):
            park("writer live or completion unconfirmed")
        if independent(data) and (
            not data.get("launch_token")
            or (
                (sys.platform.startswith("linux") or sys.platform == "darwin")
                and any(
                    type(data.get(k)) is not int or data[k] <= 0
                    for k in ("dispatcher_tick", "adapter_tick", "waiter_tick")
                )
            )
        ):
            park("process identity unavailable")
        if (
            not all(data.get(k) for k in ("acpx_record_id", "acp_session_id", "session_name", "launch_token"))
            or type(data.get("request_id")) not in (int, str)
            or data.get("workspace_sha256")
            != hashlib.sha256(
                os.fsencode(
                    Path(
                        _read_mapping(self.path.with_name("packet.json"), 16 * 1024 * 1024)["workspace"]
                    ).resolve()
                )
            ).hexdigest()
        ):
            park("worker identity missing or changed")
        kind = ownership(self.result, data)
        if (
            kind != data.get("ownership")
            or kind not in ("direct", "delegated")
            or (kind == "direct" and os.path.lexists(self.done))
            or (
                kind == "delegated"
                and (
                    not explicit_release(self.path.parent, data)
                    or hashlib.sha256(read_record(self.done, 128)).hexdigest() != data.get("release_sha256")
                )
            )
        ):
            park("writer release missing or changed")
        if data.get("store_uuid") != self.run.meta["store"]["store_uuid"]:
            park("store identity changed")
        if (
            independent(data)
            and (sys.platform.startswith("linux") or sys.platform == "darwin")
            and any(
                process_state(data[key], data[tick]) == "unknown"
                for key, tick in (
                    ("dispatcher_pid", "dispatcher_tick"),
                    ("pgid", "waiter_tick"),
                    ("adapter_pid", "adapter_tick"),
                )
            )
        ):
            park("process identity changed")
        proof = self.path.with_name("worker-completion.json")
        if (
            proof.is_symlink()
            or not proof.is_file()
            or read_record(proof) != json.dumps(native_proof(data), sort_keys=True).encode()
        ):
            park("completion evidence missing or changed")
        if data.get("expiry") or data.get("exit") != 0 or not data.get("terminal_sha256"):
            park("inspect possible worker effects or expired deadline")
        found = terminal_result(self.result)
        if not found or found[0] != data["terminal_sha256"] or data["observed_sha256"] != found[0]:
            park("result missing or changed")
        packet = self.path.with_name("packet.json")
        if (
            packet.is_symlink()
            or hashlib.sha256(read_record(packet, 16 * 1024 * 1024)).hexdigest() != data["packet_sha256"]
        ):
            park("packet changed")
        if (
            not self.path.with_name("pending.json").exists()
            and artifact_fingerprint(self.path.parent) != data["artifacts_sha256"]
        ):
            park("declared artifact changed", evidence="released-artifact-mismatch")
        if (
            not data["start"] <= data["finished"] <= min(time.monotonic(), data["deadline"])
            or type(data["exit"]) is not int
            or data["released"] is not True
        ):
            park("late completion")
        if (
            max(found[1].st_mtime, found[1].st_ctime)
            >= datetime.fromisoformat(data["deadline_at"]).timestamp()
        ):
            park("late result write")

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
                if self.data and (self.data.get("native_launch") or self.data.get("released")):
                    blocked(f"inspect attempt {self.attempt}: already launched")
                if self.data is None:
                    start = time.monotonic()
                    utc = now()
                    self.data = dict(
                        control_generation=self.control_generation,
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
                from .observer_control import check_generation

                data = self.data
                check_generation(self.run, self.control_generation)
                check_generation(
                    self.run, data.get("control_generation", 1 if self.run.meta.get("control_version") else 0)
                )
                writer = self.challenge if self.native or self.agent else uuid.uuid4().hex
                data.update(writer_id=writer)
                supervised = self.native or self.agent
                if supervised:
                    if os.path.lexists(self.result):
                        blocked(f"inspect attempt {self.attempt}: result predates dispatch")
                    from . import graph_execute as X

                    packet = self.path.with_name("packet.json")
                    issued = X._bound_packet(self.run, self.attempt, doc=doc)
                    if issued is None:
                        blocked("missing issued packet")
                    check_generation(
                        self.run,
                        issued.get("control_generation", 1 if self.run.meta.get("control_version") else 0),
                    )
                    if any(
                        os.path.lexists(packet.with_name(name))
                        for name in ("pending.json", "ack.json", "native-submission.json")
                    ):
                        blocked("submission predates launch")
                    if not all(
                        self.session["native"].get(key) for key in ("acpx_record_id", "acp_session_id")
                    ):
                        blocked("worker session identity unavailable")
                    if self.native and (
                        doc.get("native", {}).get("phase") != "running" or doc["native"]["pid"] != os.getpid()
                    ):
                        blocked("native reservation no longer current")
                    if self.native:
                        from .supervision import permits_worker, require_effect, state_for, worker_scope

                        require_effect(self.run, self.attempt)
                        state = state_for(self.run)
                        scope = worker_scope(state, doc["native"], self.control_generation)
                        if self.service_scope and (
                            not scope or not permits_worker(state, self.attempt, self.service_scope, scope)
                        ):
                            raise MomoError("service-parked", "Worker authorization changed during setup")
                        if scope:
                            data["service_scope"] = scope
                        (self.path.parent / "native-worker").touch(exist_ok=False)
                        data["native_launch"] = doc["native"]["launch_id"]
                    else:
                        (self.path.parent / "agent-worker").touch(exist_ok=True)
                        data["agent_launch"] = (doc.get("prompt") or {}).get("prompt_id") or uuid.uuid4().hex
                    data.update(
                        session_name=self.session["session_name"],
                        acpx_record_id=self.session["native"]["acpx_record_id"],
                        acp_session_id=self.session["native"]["acp_session_id"],
                        workspace_sha256=hashlib.sha256(
                            os.fsencode(
                                Path(json.loads(read_record(packet, 16 * 1024 * 1024))["workspace"]).resolve()
                            )
                        ).hexdigest(),
                        prompt_sha256=hashlib.sha256(read_record(Path(argv[-1]))).hexdigest(),
                        dispatcher_pid=os.getpid(),
                        dispatcher_tick=process_identity(os.getpid()),
                        launch_token=doc.get("token"),
                        packet_sha256=hashlib.sha256(read_record(packet, 16 * 1024 * 1024)).hexdigest(),
                        store_uuid=self.run.meta["store"]["store_uuid"],
                    )

                for key in (
                    "adapter_pid",
                    "adapter_tick",
                    "finished",
                    "terminated_at",
                    "exit",
                    "writer_tick",
                    "writer_stopped_at",
                    "result_observed",
                    "observed_sha256",
                    "retry_released",
                    "ownership",
                    "request_id",
                    "end_turn",
                    "terminal_sha256",
                ):
                    data.pop(key, None)
                self.done.unlink(missing_ok=True)
                argv_seconds = max(1, math.ceil(self.remaining()))
                argv[argv.index("--timeout") + 1] = str(argv_seconds)
                try:
                    from .observer_shutdown import launch

                    proc = launch(
                        self.run,
                        "waiter",
                        lambda: subprocess.Popen(
                            child_argv("worker_deadline", "waiter_main", str(self.path.absolute()), *argv)
                            if supervised
                            else [sys.executable, "-c", gate, *argv],
                            cwd=cwd,
                            env={
                                **env,
                                **({"MOMOTRON_WORKER_RPC": "1"} if supervised else {}),
                                "MOMOTRON_WRITER_ID": writer,
                                "MOMOTRON_WRITER_DONE": str(self.done.absolute()),
                            },
                            stdin=subprocess.PIPE,
                            stdout=output.fileno(),
                            stderr=subprocess.DEVNULL,
                            start_new_session=True,
                        ),
                        turn=self.attempt,
                    )
                except (OSError, ValueError, subprocess.SubprocessError):
                    blocked("worker launch failed")
                if proc.stdin is None:
                    blocked("worker authorization channel unavailable")
                try:
                    data.update(
                        waiter_tick=process_identity(proc.pid),
                        pgid=proc.pid,
                        launched_at=now().isoformat(),
                        argv_seconds=argv_seconds,
                    )
                    doc["dispatch_attempt"] = self.attempt
                    doc.setdefault("worker_starts", {})[self.attempt] = data.copy()
                    self.write(self.run, doc)
                    (self.path.parent / "worker-started").touch()
                    self.save()
                    if self.remaining() > 0:
                        with self.guard():
                            if supervised:
                                from . import graph_execute as X

                                X._bound_packet(self.run, self.attempt)
                            proc.stdin.write(b"1")
                        authorized = True
                finally:
                    proc.stdin.close()
        except BaseException:
            if proc is not None:
                stop(proc, self._evidence())
            raise
        return proc, authorized

    def _park_unstarted(self, data):
        """The waiter exited before adapter intent. Retire only its own untouched launch pin."""
        with self.guard():
            doc = self.read(self.run)
            directory = self.path.parent
            if (
                doc.get("worker_starts", {}).get(self.attempt) != data
                or doc.get("dispatch_attempt") != self.attempt
                or doc.get("token") != data["launch_token"]
                or _read_mapping(self.path) != data
                or any(
                    os.path.lexists(directory / name)
                    for name in ("result.json", "worker-completion.json", "pending.json", "ack.json")
                )
            ):
                blocked("unstarted worker evidence changed")
            del doc["worker_starts"][self.attempt]
            self.write(self.run, doc)
            self.path.unlink()
            (directory / "worker-started").unlink()
            (directory / "native-worker").unlink()
        raise MomoError("service-parked", "Worker parked before adapter launch")

    def run_prompt(self, argv: list[str], cwd: str | Path, env: dict[str, str], seconds: int) -> int:
        with prompt_output() as (output, tail):
            proc, authorized = self._launch(argv, cwd, env, seconds, output)
            data = self._evidence()
            if independent(data):
                while proc.poll() is None:
                    try:
                        proc.wait(timeout=min(0.15, max(0, self.remaining()) + 2 * GRACE + 1))
                    except subprocess.TimeoutExpired:
                        state = json.loads(read_record(self.path))
                        if state.get("waiting_for_writer"):
                            blocked("writer release pending")
                try:
                    observed = json.loads(read_record(self.path))
                except (OSError, ValueError) as exc:
                    raise MomoError(
                        "controller-busy", "inspect worker completion evidence", attempt=self.attempt
                    ) from exc
                if not isinstance(observed, dict) or any(observed.get(k) != val for k, val in data.items()):
                    blocked(f"inspect attempt {self.attempt}: launch pin changed")
                if self.native and proc.returncode == os.EX_TEMPFAIL and observed == data:
                    self._park_unstarted(data)
                self.foreground = True
                self._check_writer(observed)
                self.data = observed
                return observed["exit"]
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


def artifact_fingerprint(directory: Path) -> str:
    """Hash the declared file set without putting paths or worker output in receipts."""
    try:
        packet = json.loads(read_record(directory / "packet.json", 16 * 1024 * 1024))
        reply = json.loads(read_record(directory / "result.json", 16 * 1024 * 1024))
    except (ValueError, OSError) as exc:
        raise MomoError(
            "controller-busy", "cannot verify worker artifact evidence", attempt=directory.name
        ) from exc
    root = Path(packet["workspace"]).resolve(strict=True)
    names = (
        (reply.get("outputs") or {}).get("artifacts", []) if isinstance(reply.get("outputs"), dict) else []
    )
    digest = hashlib.sha256()
    if isinstance(names, list):
        for name in names:
            if not isinstance(name, str):
                continue
            path = (root / name).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                digest.update(b"missing")
                continue
            with path.open("rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def native_proof(data):
    # Only portable evidence. No argv, environment, checkout path or prompt output.
    return {
        key: data[key]
        for key in (
            "run",
            "store_uuid",
            "attempt",
            "native_launch" if data.get("native_launch") else "agent_launch",
            *(
                (
                    "dispatcher_pid",
                    "dispatcher_tick",
                    "waiter_tick",
                    "adapter_tick",
                    "start",
                    "seconds",
                    "deadline_at",
                    "observed_sha256",
                    "argv_seconds",
                    "launch_token",
                )
                if "launch_token" in data
                else ()
            ),
            "session_name",
            "acpx_record_id",
            "acp_session_id",
            "workspace_sha256",
            "prompt_sha256",
            "request_id",
            "ownership",
            "packet_sha256",
            *(("release_sha256",) if data["ownership"] == "delegated" else ()),
            "host",
            "boot",
            "writer_id",
            "pgid",
            "adapter_pid",
            "artifacts_sha256",
            "finished",
            "deadline",
            "started_at",
            "terminated_at",
            "terminal_sha256",
            "exit",
            "released",
        )
    }


def _worker_gate(root, data):
    """Last adapter check under the run lock. No store, registry or attempt lock here."""
    from .supervision import permits_worker, worker_scope

    queued = data.get("service_scope")
    authority = root / "supervision.json"
    state = _read_mapping(authority) if os.path.lexists(authority) else None
    if state is None or state.get("desired") == "removed":
        return "launch" if queued is None else "fenced"
    if not data.get("native_launch") or state.get("desired") not in ("running", "suspended", "draining"):
        return "fenced"
    controller = _read_mapping(root / "controller.json")
    native = controller.get("native") or {}
    lease = controller.get("lease") or {}
    try:
        scope = worker_scope(state, native, data["control_generation"])
    except MomoError:
        return "fenced"
    if not (
        native.get("launch_id") == data["native_launch"]
        and native.get("phase") == "running"
        and native.get("ready")
        and native.get("owner") == lease.get("owner")
        and native.get("token") == lease.get("token") == controller.get("token") == data["launch_token"]
        and native.get("pid") == lease.get("pid") == data["dispatcher_pid"]
        and native.get("tick") == data["dispatcher_tick"] == process_identity(data["dispatcher_pid"])
        and lease.get("expires", 0) > time.time()
        and controller.get("dispatch_attempt") == data["attempt"]
        and controller.get("worker_starts", {}).get(data["attempt"]) == data
        and not (root / "attempts" / data["attempt"] / "ack.json").exists()
    ):
        return "fenced"
    if queued is not None and (queued[0] != state["id"] or queued[2] != data["control_generation"]):
        return "fenced"
    # An intervening adoption also needs a fresh handoff from the controller.
    return "launch" if permits_worker(state, data["attempt"], queued, scope) else "parked"


def waiter_main(filename, *argv):
    # Only the trusted waiter can report a pre-spawn refusal to its waiting parent.
    # Adapter exit codes and files in the worker workspace cannot authorize replay.
    if wait_native(filename, *argv) == "parked":
        raise SystemExit(os.EX_TEMPFAIL)


def wait_native(filename, *argv):
    """Own only the synchronous adapter and its deadline, even after dispatcher death."""
    if os.read(0, 1) != b"1":
        return
    path = Path(filename)
    try:
        data = json.loads(read_record(path))
    except (OSError, ValueError):
        return  # No trustworthy launch record, so leave the adapter unstarted.
    if (
        not isinstance(data, dict)
        or data.get("attempt") != path.parent.name
        or data["run"] != path.parents[2].name
        or data["pgid"] != os.getpid()
        or data["host"] != platform.node()
        or data["boot"] != boot()
    ):
        return
    deadline = PromptClock(path, data)
    if deadline.remaining() <= 0:
        return
    turn = Turn(data)
    from .graph_execute import _exclusive_lock

    with prompt_output(turn) as (output, _):
        root = path.parents[2]
        with _exclusive_lock(root):
            meta = _read_mapping(root / "run.json")
            if meta.get("control_version"):
                control = _read_mapping(root / "control.json")
                if (
                    control.get("stop")
                    or control.get("sealed")
                    or control.get("run_id") != data["run"]
                    or control.get("generation") != data.get("control_generation")
                ):
                    return
            from .observer_shutdown import intent, spawned

            decision = _worker_gate(root, data)
            if decision != "launch":
                return decision
            receipt = (
                intent(root, data["control_generation"], "adapter", data["attempt"])
                if meta.get("control_version")
                else None
            )
            # Keep the same PID across exec. A fast adapter could otherwise exit
            # while the parent fsyncs its ownership record, losing the start tick.
            # EOF before the durable pin means the adapter must never run.
            gate = (
                "import os,sys; "
                'approved=os.read(0,1)==b"1"; '
                "os.dup2(os.open(os.devnull,os.O_RDONLY),0); "
                "os.execvpe(sys.argv[1],sys.argv[1:],os.environ) if approved else sys.exit(125)"
            )
            proc = subprocess.Popen(
                [sys.executable, "-I", "-S", "-c", gate, *argv],
                stdin=subprocess.PIPE,
                stdout=output.fileno(),
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                env=os.environ,
            )
            try:
                if proc.stdin is None:
                    blocked("adapter authorization channel unavailable")
                with proc.stdin:
                    data.update(adapter_pid=proc.pid, adapter_tick=process_identity(proc.pid))
                    if receipt:
                        spawned(root, receipt, proc.pid)
                    deadline.save()
                    if data["adapter_tick"] and deadline.remaining() > 0:
                        proc.stdin.write(b"1")
            except BaseException:
                proc.kill()
                proc.wait()
                raise
        rc = deadline._wait(proc, data)
        data.update(exit=rc, terminated_at=now().isoformat(), finished=time.monotonic())
        if deadline.remaining() <= 0:
            data["expiry"] = "worker-timeout"
    if data.get("expiry") and not alive(proc.pid):
        data["writer_stopped_at"] = now().isoformat()
    reply = terminal_result(path.with_name("result.json"))
    if data.get("agent_launch") and not reply and data.get("exit") == 0 and not data.get("expiry"):
        # A normal foreground end_turn with no reply is handled by the dispatcher.
        data["end_turn"] = turn.matches()
        if turn.matches() and not os.path.lexists(path.with_name("result.json")):
            data.update(ownership="delegated", request_id=turn.request)
            data["retry_released"] = explicit_release(path.parent, data) and deadline.remaining() > 0
    if rc == 0 and reply and turn.matches() and not data.get("expiry"):
        result = path.with_name("result.json")
        data.update(request_id=turn.request, ownership=ownership(result, data))
        token = path.with_name("worker-writer.done")
        if data["ownership"] == "delegated":
            # An adapter may already have handed off before returning. Publishing a
            # transient wait here can park a controller despite a complete release.
            if not explicit_release(path.parent, data):
                data["waiting_for_writer"] = True
                deadline.save()
                while not token.exists() and deadline.remaining() > 0:
                    time.sleep(max(0, min(0.05, deadline.remaining())))
                if not explicit_release(path.parent, data):
                    return
                data.pop("waiting_for_writer")
            data["release_sha256"] = hashlib.sha256(read_record(token, 128)).hexdigest()
        elif data["ownership"] != "direct" or os.path.lexists(token):
            deadline.save()
            return
        if deadline.remaining() <= 0 or terminal_result(result) != reply:
            deadline.save()
            return
        if (
            hashlib.sha256(read_record(path.with_name("packet.json"), 16 * 1024 * 1024)).hexdigest()
            != data["packet_sha256"]
        ):
            deadline.save()
            return
        data.update(
            terminal_sha256=reply[0],
            observed_sha256=reply[0],
            result_observed=True,
            released=True,
            artifacts_sha256=artifact_fingerprint(path.parent),
        )
        data["finished"] = time.monotonic()
        if deadline.remaining() <= 0 or terminal_result(result) != reply:
            return
        atomic_write(
            path.with_name("worker-completion.json"), json.dumps(native_proof(data), sort_keys=True).encode()
        )
    deadline.save()


def process_state(pid, tick):
    if type(pid) is not int or pid <= 0 or pid > 2**31 - 1 or type(tick) is not int or tick <= 0:
        return "unknown"
    try:
        start, dead = _process_start(pid)
        if start != tick:
            return "unknown"
        return "dead" if dead else "live"
    except ProcessLookupError:
        return "dead"
    except (OSError, ValueError, IndexError, AttributeError):
        return "unknown"


def timely_result(directory, data):
    result = terminal_result(directory / "result.json")
    if not result or result[0] != data["terminal_sha256"] or result[0] != data["observed_sha256"]:
        return False
    return (
        max(result[1].st_mtime, result[1].st_ctime) < datetime.fromisoformat(data["deadline_at"]).timestamp()
    )


def activity(run, doc, live):
    """Observe just the current attempt. Settlement alone reads workspace artifacts."""
    current = doc.get("current") or {}
    if not isinstance(current, dict):
        return {}
    attempt = doc.get("dispatch_attempt") or (
        current.get("attempt") if doc.get("phase") == "dispatch" else None
    )
    if (
        not isinstance(attempt, str)
        or len(attempt) != 64
        or any(c not in "0123456789abcdef" for c in attempt)
    ):
        return {}
    directory = run.path / "attempts" / attempt
    claim = doc.get("dispatch_claim")
    if isinstance(claim, dict) and claim.get("tool") is True and claim.get("attempt") == attempt:
        if (
            directory.is_symlink()
            or directory.parent.is_symlink()
            or (
                os.path.lexists(directory / "native-effect")
                and not os.path.lexists(directory / "pending.json")
            )
        ):
            return dict(
                attempt=attempt,
                owner=claim.get("owner"),
                reason="uncertain-tool-effects",
                next_action="inspect with operator",
            )
        return {}
    if attempt not in (doc.get("worker_starts") or {}):
        if not doc.get("dispatch_attempt"):
            return {}
        if (
            not directory.is_symlink()
            and not directory.parent.is_symlink()
            and not any(
                os.path.lexists(directory / name)
                for name in (
                    "result.json",
                    "pending.json",
                    "worker-deadline.json",
                    "worker-completion.json",
                    "agent-worker",
                    "native-worker",
                    "worker-started",
                )
            )
        ):
            return {}
    info = dict(
        attempt=attempt,
        owner=current.get("owner"),
        dispatcher="unknown",
        worker="unknown",
        waiter="unknown",
        reason="unverified-worker",
        next_action="inspect with operator",
    )
    try:
        if directory.is_symlink() or directory.parent.is_symlink():
            return info
        if (directory / "ack.json").exists():
            ack = json.loads(read_record(directory / "ack.json"))["ack"]
            pending = json.loads(read_record(directory / "pending.json"))
            if (
                ack["attempt"] == pending["attempt"] == attempt
                and ack["result_sha256"] == pending["result_sha256"]
            ):
                return {}
            return info
        pin = doc["worker_starts"][attempt]
        data = json.loads(read_record(directory / "worker-deadline.json"))
        if (
            not isinstance(data, dict)
            or not isinstance(pin, dict)
            or any(type(data[k]) is not type(v) or data[k] != v for k, v in pin.items())
            or data["host"] != platform.node()
            or data["boot"] != boot()
            or not data["boot"]
            or data["run"] != run.run_id
            or data["attempt"] != attempt
            or not 0 <= data["start"] <= time.monotonic()
            or data["deadline"] != data["start"] + data["seconds"]
        ):
            return info
        if (
            not independent(pin)
            or type(pin.get("seconds")) is not int
            or pin["seconds"] <= 0
            or type(data["start"]) not in (int, float)
            or not data.get("writer_id")
            or not pin.get("launch_token")
        ):
            return info
        if (
            data["store_uuid"] != run.meta["store"]["store_uuid"]
            or not data.get("packet_sha256")
            or not data.get("deadline_at")
            or data.get("agent_launch")
            and data.get("native_launch")
        ):
            return info
        if (
            data.get("retry_released") is True
            and data.get("end_turn") is True
            and explicit_release(directory, data)
            and not os.path.lexists(directory / "result.json")
        ):
            return {}
        dispatcher = process_state(pin["dispatcher_pid"], pin["dispatcher_tick"])
        waiter = process_state(pin["pgid"], pin["waiter_tick"])
        worker = process_state(data.get("adapter_pid"), data.get("adapter_tick"))
        info.update(dispatcher=dispatcher, waiter=waiter, worker=worker)
        if "unknown" in (dispatcher, worker, waiter):
            return info
        if "live" in (dispatcher, waiter, worker):
            reason = (
                "dispatch-running"
                if live
                else "surviving-dispatch"
                if dispatcher == "live"
                else "orphan-worker"
            )
            info.update(reason=reason, next_action="wait and observe")
        elif (
            data.get("released") is True
            and type(data["exit"]) is int
            and data["exit"] == 0
            and not data.get("expiry")
            and data["start"] <= data["finished"] <= min(time.monotonic(), data["deadline"])
            and read_record(directory / "worker-completion.json")
            == json.dumps(native_proof(data), sort_keys=True).encode()
            and hashlib.sha256(read_record(directory / "packet.json")).hexdigest() == data["packet_sha256"]
            and timely_result(directory, data)
        ):
            info.update(
                worker="released",
                reason="completion-awaiting-validation",
                next_action="verify with resume, then graph execute PLAN --run ID --workspace DIR in the same project",
            )
        elif not os.path.lexists(directory / "result.json"):
            info.update(reason="worker-dead-without-result")
        else:
            info.update(reason="uncertain-worker-effects")
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
        RecursionError,
        MomoError,
    ):
        pass
    return info
