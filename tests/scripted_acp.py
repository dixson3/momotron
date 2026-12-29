"""Local ACP stdio server for the opt-in acpx transport test."""

import json
import re
import sys
from pathlib import Path

for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    method = request.get("method")
    result = {}
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}
    elif method == "session/new":
        result = {"sessionId": "local-test"}
    elif method == "session/prompt":
        text = request["params"]["prompt"][0]["text"]
        context = re.search(r"context packet at: (.+)", text)
        token = re.search(r"challenge=([a-f0-9]+)", text)
        assert context and token
        packet = json.loads(Path(context.group(1)).read_bytes())
        challenge = token.group(1)
        owner = packet["owner"]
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
                        sessionId="local-test",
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
