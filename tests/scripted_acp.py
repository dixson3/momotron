"""Local ACP stdio server for the opt-in acpx transport test."""

import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path


def invoke(command, *, proof=None, probe=False):
    env = dict(os.environ)
    if probe:
        env.update(MOMOTRON_PROMPT_ROLE="worker", MOMOTRON_PROMPT_PARENT="dispatch:" + "b" * 64)
    reply = subprocess.run(
        [*command, "--controller-fd", "0"], input=proof or b"", capture_output=True, env=env, timeout=75
    )
    if proof and proof in reply.stdout + reply.stderr:
        raise ValueError("private grant appeared in controller output")
    return reply.returncode, json.loads(reply.stdout)


def check_refusal(command, context, proof=None):
    rc, out = invoke(command, proof=proof, probe=context == "worker")
    if rc != 2 or out.get("error", {}).get("code") != "controller-unauthorized":
        raise RuntimeError("unexpected controller probe status")
    with Path("private-probe-report").open("a") as file:
        print(context, rc, file=file)


if "--process-log" in sys.argv:
    with Path(sys.argv[sys.argv.index("--process-log") + 1]).open("a") as file:
        print(os.getpid(), file=file)


for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    method = request.get("method")
    result = {}
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}
    elif method == "session/new":
        session_id = "local-" + uuid.uuid4().hex if "--unique-sessions" in sys.argv else "local-test"
        result = {"sessionId": session_id}
    elif method == "session/load":
        result = {}
    elif method == "session/prompt":
        text = request["params"]["prompt"][0]["text"]
        controller = re.search(r"controller packet at: (.+)", text)
        if controller:
            packet = json.loads(Path(controller[1]).read_bytes())
            redirect = re.search(r"redirect stdin from: (.+)", text)
            assert redirect is not None
            grant = Path(redirect[1])
            with Path("controller-sessions").open("a") as log:
                print(request["params"]["sessionId"], file=log)

            verbs = packet["verbs"]
            # This local controller keeps its first proof for the negative test only.
            # It never places the bytes in argv, the worker environment or an ACP event.
            private = Path.home() / ".controller-test-proof"
            if private.exists():
                check_refusal(verbs["step"], "stale", private.read_bytes())
            proof = grant.read_bytes()
            if any(proof in os.fsencode(value) for value in (*sys.argv, *os.environ.values())):
                raise RuntimeError("grant propagated into agent metadata")
            if len(proof) != 32:
                raise RuntimeError("turn proof missing")
            if not private.exists():
                with private.open("xb") as stream:
                    os.fchmod(stream.fileno(), 0o600)
                    stream.write(proof)
            Path("probe-argv").write_text(json.dumps(verbs["step"]))
            for _ in range(100):
                rc, out = invoke(verbs["step"], proof=proof)
                if rc not in (0, 10, 11, 12):
                    raise RuntimeError("current turn refused")
                if out["result"] != "work-ready":
                    break
                decision = out["decision"]
                command = [arg.format(**decision) for arg in verbs[decision["action"]]]
                rc, status = invoke(command, proof=proof)
                if rc or status["result"] == "error":
                    raise RuntimeError("dispatch or close refused")
            print(
                json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {"stopReason": "end_turn"}}),
                flush=True,
            )
            continue
        context = re.search(r"context packet at: (.+)", text)
        token = re.search(r"challenge=([a-f0-9]+)", text)
        assert context and token
        packet = json.loads(Path(context.group(1)).read_bytes())
        challenge = token.group(1)
        if "--unique-sessions" in sys.argv:
            if "--controller-fd" in text or "redirect stdin from:" in text:
                raise RuntimeError("worker received controller instructions")
            check_refusal(json.loads(Path("probe-argv").read_text()), "worker", challenge.encode())
        if "--unique-sessions" in sys.argv:
            with Path("transport-receipts").open("a") as log:
                print("worker", file=log)
        owner = packet["owner"]
        if "--observe-barrier" in sys.argv and owner == "t1":
            import time

            Path("observing").touch()
            until = time.monotonic() + 30
            while Path("hold-prompt").exists() and time.monotonic() < until:
                time.sleep(0.05)
        if owner == "t2" and Path("mismatch").exists():
            challenge = "wrong"
        path = Path(packet["result_path"])
        artifact = owner + ".txt"
        (Path(packet["workspace"]) / artifact).write_text("local worker")
        outputs = {"summary": "local", "artifacts": [artifact]}
        if packet.get("hook"):
            outputs = {"route": "no-change", "decision": "nothing to record", "evidence": ["read local"]}
        path.write_text(
            json.dumps(
                dict(
                    status="succeeded",
                    summary="local",
                    worker_version=1,
                    attempt=packet["attempt"],
                    challenge=challenge,
                    ownership="delegated",
                    outputs=outputs,
                )
            )
        )
        path.with_name("worker-writer.done").write_text(challenge)
        print(
            json.dumps(
                dict(
                    jsonrpc="2.0",
                    method="session/update",
                    params=dict(
                        sessionId=request["params"]["sessionId"],
                        update={
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": "PRIVATE-ACP-MARKER"},
                        },
                    ),
                )
            ),
            flush=True,
        )
        result = {"stopReason": "end_turn"}
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
