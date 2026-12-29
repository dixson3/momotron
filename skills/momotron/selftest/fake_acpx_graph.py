# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Deterministic stand-in for acpx as a graph-runtime worker session. Every invocation's argv is
appended to FAKE_ACPX_LOG; sessions live in FAKE_ACPX_LOG + ".db.json" keyed by cwd + name.

`prompt -s NAME -f FILE` reads the packet and result paths from the prompt and writes a result:
work packets write `<owner>.txt` in the packet's workspace and report it as an artifact; hook
packets report an evidenced no-change. FAKE_GRAPH_FAIL (comma list of owners) reports failure.
Every prompt is recorded in the db under `prompts` (order, session name, record id, the
MOMOTRON_PROMPT_ROLE / MOMOTRON_PROMPT_PARENT markers Momotron set, parent pid).
FAKE_GRAPH_HOOK_UPDATE (comma list of `owner:hook`): that hook packet routes `update` with an
entry linking a missing file, so the hook's link check fails.

A prompt naming a *controller packet* plays the controller agent: it loops the packet's verbs
(`step`, then `dispatch` or `close` per decision) as subprocesses until `completed`,
`blocked-human` or an error, recording each verb in the db under `controller`. Knobs:
FAKE_CONTROLLER_PAUSE (a marker file: wait while it exists before each step),
FAKE_CONTROLLER_CRASH (`<verb>=<MOMOTRON_EXEC_CRASH spec>`: that verb runs with the crash
injected, and when it dies with exit 70 the fake controller dies too)."""

import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

args = sys.argv[1:]
LOG = os.environ["FAKE_ACPX_LOG"]
try:
    with open(LOG, "a") as fh:
        fh.write(json.dumps(args) + "\n")
except OSError as exc:
    sys.exit(f"cannot log fake acpx invocation: {exc}")
if args == ["--version"]:
    print("0.22.0-fake-graph")
    sys.exit(0)
DB = LOG + ".db.json"


def read_object(path):
    try:
        return json.loads(Path(path).read_bytes())
    except (OSError, ValueError, RecursionError) as exc:
        sys.exit(f"invalid fake acpx input {path}: {exc}")


def opt(name):
    return args[args.index(name) + 1] if name in args else None


def load():
    return read_object(DB) if os.path.exists(DB) else {"sessions": {}, "prompts": []}


def save(db):
    tmp = f"{DB}.{os.getpid()}.tmp"
    Path(tmp).write_text(json.dumps(db))
    os.replace(tmp, DB)


def record_prompt(db, name, **kw):
    db["prompts"].append(
        {
            "order": len(db["prompts"]) + 1,
            "argv": sys.argv[1:],
            "session": name,
            "record": db["sessions"][f"{cwd}\0{name}"]["record"],
            "role_env": os.environ.get("MOMOTRON_PROMPT_ROLE"),
            "parent_env": os.environ.get("MOMOTRON_PROMPT_PARENT"),
            "ppid": os.getppid(),
            "pid": os.getpid(),
            **kw,
        }
    )
    save(db)


def controller(name, packet_path):
    packet = read_object(packet_path)
    grant = (
        Path(packet_path).with_name("prompt.md").read_text().split("redirect stdin from: ")[1].splitlines()[0]
    )
    for _ in range(200):
        if Path(grant).is_file():
            break
        time.sleep(0.05)
    before = os.environ.get("FAKE_CONTROLLER_BEFORE")
    while before and os.path.exists(before):
        time.sleep(0.05)
    verbs = packet["verbs"]
    pause = os.environ.get("FAKE_CONTROLLER_PAUSE")
    crash = os.environ.get("FAKE_CONTROLLER_CRASH") or ""
    last = None

    def run(verb, argv) -> Any:
        argv = [*argv, "--controller-fd", "0"]
        env = dict(os.environ)
        env.pop("MOMOTRON_PROMPT_ROLE", None)
        env.pop("MOMOTRON_PROMPT_PARENT", None)
        if crash.split("=", 1)[0] == verb:
            env["MOMOTRON_EXEC_CRASH"] = crash.split("=", 1)[1]
        if verb == "dispatch" and (barrier := os.environ.get("FAKE_BACKGROUND_DISPATCH")):
            child = subprocess.Popen(
                argv,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=Path(grant).open("rb"),
                env=env,
                start_new_session=True,
            )
            Path(barrier).write_text(str(child.pid))
            for _ in range(300):
                if Path(barrier + ".ready").exists():
                    sys.exit(0)
                time.sleep(0.05)
            sys.exit(71)
        with Path(grant).open("rb") as proof:
            p = subprocess.run(argv, stdin=proof, capture_output=True, text=True, env=env, timeout=600)
        db = load()
        try:
            out = json.loads(p.stdout)
        except ValueError:
            out = {"result": "error", "stderr": p.stderr[-1500:]}
        db.setdefault("controller", []).append(
            {"prompt": packet["prompt_id"], "verb": verb, "exit": p.returncode, "out": out}
        )
        save(db)
        if p.returncode == 70 or p.returncode == -9:
            os._exit(70)
        return out

    for i in range(300):
        last = run("step", verbs["step"])
        if last.get("result") != "work-ready":
            break
        while not i and pause and os.path.exists(pause):
            time.sleep(0.1)
        d = last["decision"]
        if d["action"] == "dispatch":
            command = [a.replace("{attempt}", d["attempt"]) for a in verbs["dispatch"]]
            if os.environ.get("FAKE_DISPATCH_PROBES"):
                conflict = command.copy()
                conflict[conflict.index("--timeout") + 1] = "99"
                run("conflict", conflict)
                stale = command.copy()
                stale[stale.index("--launch-prompt-id") + 1] = "prompt-001"
                run("stale", stale)
                index = command.index("--timeout")
                del command[index : index + 2]
            r = run("dispatch", command)
        else:
            r = run("close", [a.replace("{owner}", d["owner"]) for a in verbs["close"]])
        if r.get("result") == "error":
            last = r
            break
    print(json.dumps({"type": "result", "stopReason": "end_turn", "controller": last}))
    sys.exit(0)


cwd = opt("--cwd") or os.getcwd()
rest, i = [], 0
while i < len(args):
    a = args[i]
    if a in ("--cwd", "--format", "--non-interactive-permissions", "--timeout", "--model", "-s", "-f"):
        i += 2
        continue
    if a.startswith("-"):
        i += 1
        continue
    rest.append(a)
    i += 1
words = rest[1:]  # rest[0] is the agent

if words[:1] == ["sessions"]:
    db = load()
    if words[1] == "new":
        name = opt("-s")
        db["sessions"][f"{cwd}\0{name}"] = {
            "name": name,
            "record": str(uuid.uuid4()),
            "acp": str(uuid.uuid4()),
        }
        save(db)
        sys.exit(0)
    if words[1] == "show":
        rec = db["sessions"].get(f"{cwd}\0{words[2]}")
        if rec is None:
            print("no such session", file=sys.stderr)
            sys.exit(4)
        print(
            json.dumps(
                {
                    "schema": "acpx.session.v1",
                    "acpxRecordId": rec["record"],
                    "acpSessionId": rec["acp"],
                    "name": rec["name"],
                    "cwd": cwd,
                    "closed": False,
                    "acpx": {"current_model_id": "m-default", "available_models": ["m-default"]},
                }
            )
        )
        sys.exit(0)
    sys.exit(0)

if words[:1] == ["prompt"]:
    name = opt("-s")
    db = load()
    if f"{cwd}\0{name}" not in db["sessions"]:
        print("no such session", file=sys.stderr)
        sys.exit(4)
    try:
        text = Path(str(opt("-f"))).read_text()
    except (OSError, UnicodeError) as exc:
        sys.exit(f"invalid fake acpx prompt: {exc}")
    m = re.search(r"controller packet at: (.+)$", text, re.M)
    if os.environ.get("FAKE_GRAPH_ECHO_PATHS"):
        if m:
            print(text, end="")
        else:
            event = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"data": text}}
            print(json.dumps(event, ensure_ascii=False))
    if m:
        record_prompt(db, name, role="controller", packet=m.group(1).strip())
        controller(name, m.group(1).strip())
    pm = re.search(r"context packet at: (.+)$", text, re.M)
    rm = re.search(r"write the result JSON to: (.+)$", text, re.M)
    if pm is None or rm is None:
        sys.exit(5)  # malformed prompt: no result is written
    packet_path, result_path = pm.group(1).strip(), rm.group(1).strip()
    packet = read_object(packet_path)
    owner = packet["owner"]
    record_prompt(db, name, role="worker", attempt=packet["attempt"], owner=owner, hook=packet.get("hook"))
    challenge_match = re.search(r"challenge=([a-f0-9]+)", text)
    if challenge_match is None:
        sys.exit(5)
    challenge = challenge_match.group(1)
    session = db["sessions"][f"{cwd}\0{name}"]["acp"]
    fault = os.environ.get("FAKE_TURN_FAULT") if owner == "t2" else None
    params = {
        "sessionId": "other" if fault == "session" else session,
        "prompt": [{"type": "text", "text": text}],
    }
    print(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "session/prompt", "params": params}), flush=True)
    response = {"jsonrpc": "2.0", "id": 2 if fault == "request" else 1, "result": {"stopReason": "end_turn"}}
    if os.environ.get("FAKE_UNCERTAIN_TURN"):
        Path(result_path).write_text(
            json.dumps({"status": "succeeded", "summary": "unverified", "outputs": {"summary": "unverified"}})
        )
        print(json.dumps({"type": "result", "stopReason": "end_turn"}), flush=True)
        os.kill(os.getppid(), 9)  # Remove the waiter without writing a release.
        sys.exit(0)
    if gate := os.environ.get("FAKE_DETACHED_WRITER"):
        artifact = Path(packet["workspace"]) / f"{owner}.txt"
        artifact.write_text("initial")
        Path(result_path).write_text(
            json.dumps(
                dict(
                    status="succeeded",
                    summary="writer finished",
                    outputs={"summary": "writer finished", "artifacts": [artifact.name]},
                    worker_version=1,
                    attempt=packet["attempt"],
                    challenge=challenge,
                    ownership="delegated",
                )
            )
        )
        print(json.dumps(response), flush=True)
        subprocess.Popen(
            [
                sys.executable,
                "-c",
                """import os, sys
from pathlib import Path
with open(sys.argv[2], "a") as artifact:
    Path(sys.argv[1] + ".ready").touch()
    import select
    with open(sys.argv[1], "rb", opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK)) as gate:
        if not select.select([gate], [], [], 20)[0] or gate.read(1) != b"1":
            sys.exit(1)
    artifact.write(" final")
mode = os.environ.get("FAKE_RELEASE", "valid")
if mode not in ("missing",):
    Path(os.environ["MOMOTRON_WRITER_DONE"]).write_text(os.environ["MOMOTRON_WRITER_ID"] if mode in ("valid", "late") else "wrong")
Path(sys.argv[1] + ".finished").touch()
""",
                gate,
                str(artifact),
            ],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        sys.exit(0)
    if os.environ.get("FAKE_INTERRUPT_DISPATCH"):
        # This prompt has no delegated work. Release this launch before killing its dispatcher.
        Path(os.environ["MOMOTRON_WRITER_DONE"]).write_text(os.environ["MOMOTRON_WRITER_ID"])
        try:
            pin = read_object(Path(packet["result_path"]).with_name("worker-deadline.json"))
            target = pin.get("dispatcher_pid", os.getppid())
            if type(target) is not int or target <= 1:
                sys.exit(71)
            os.kill(target, 9)
        except (OSError, ValueError):
            sys.exit(71)
        if not os.environ.get("FAKE_TIMELY_REPLY"):
            print(json.dumps(response), flush=True)
            sys.exit(0)
    if barrier := os.environ.get("FAKE_BACKGROUND_DISPATCH"):
        Path(barrier + ".ready").write_text(str(os.getpid()))
    marker = os.environ.get("FAKE_WORKER_PAUSE")
    while marker and os.path.exists(marker):
        time.sleep(0.1)
    reply: dict
    if f"{owner}:{packet.get('hook')}" in (os.environ.get("FAKE_GRAPH_HOOK_UPDATE") or "").split(","):
        reply = {
            "status": "succeeded",
            "outputs": {
                "route": "update",
                "decision": f"record {owner}",
                "key": owner,
                "text": f"[{owner}](missing-{owner}.md) changes",
                "evidence": ["decision log"],
            },
        }
    elif packet.get("hook"):
        reply = {
            "status": "succeeded",
            "outputs": {"route": "no-change", "decision": "nothing to record", "evidence": [f"read {owner}"]},
        }
    elif owner in (os.environ.get("FAKE_GRAPH_FAIL") or "").split(","):
        reply = {"status": "failed", "summary": f"cannot do {owner}"}
    else:
        (Path(packet["workspace"]) / f"{owner}.txt").write_text(packet["issue"]["title"] + "\n")
        reply = {
            "status": "succeeded",
            "summary": f"did {owner}",
            "outputs": {"summary": f"did {owner}", "artifacts": [f"{owner}.txt"]},
        }
    reply.update(worker_version=1, attempt=packet["attempt"], challenge=challenge, ownership="direct")
    if os.environ.get("FAKE_TIMELY_REPLY"):
        reply["ownership"] = "delegated"
    if fault == "copy":
        first = next(p for p in db["prompts"] if p.get("owner") == "t1")
        previous = Path(result_path).parent.parent / first["attempt"] / "result.json"
        Path(result_path).write_bytes(previous.read_bytes())
        os.kill(read_object(Path(result_path).with_name("worker-deadline.json"))["dispatcher_pid"], 9)
    elif fault != "missing":
        Path(result_path).write_text(json.dumps(reply))
    print(json.dumps(response))
    sys.exit(0)
sys.exit(2)
