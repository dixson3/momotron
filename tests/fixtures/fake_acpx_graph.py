# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Deterministic stand-in for acpx as a graph-runtime worker session. Every invocation's argv is
appended to FAKE_ACPX_LOG; sessions live in FAKE_ACPX_LOG + ".db.json" keyed by cwd + name.

`prompt -s NAME -f FILE` reads the packet and result paths from the prompt and writes a result:
work packets write `<owner>.txt` in the packet's workspace and report it as an artifact; hook
packets report an evidenced no-change. FAKE_GRAPH_FAIL (comma list of owners) reports failure.
Every prompt is recorded in the db under `prompts` with the session name and attempt."""

import json
import os
import re
import sys
import uuid

args = sys.argv[1:]
LOG = os.environ["FAKE_ACPX_LOG"]
with open(LOG, "a") as fh:
    fh.write(json.dumps(args) + "\n")
if args == ["--version"]:
    print("0.22.0-fake-graph")
    sys.exit(0)
DB = LOG + ".db.json"


def opt(name):
    return args[args.index(name) + 1] if name in args else None


def load():
    return json.load(open(DB)) if os.path.exists(DB) else {"sessions": {}, "prompts": []}


def save(db):
    json.dump(db, open(DB, "w"))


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
    text = open(opt("-f")).read()
    packet_path = re.search(r"context packet at: (.+)$", text, re.M).group(1).strip()
    result_path = re.search(r"write the result JSON to: (.+)$", text, re.M).group(1).strip()
    packet = json.load(open(packet_path))
    owner = packet["owner"]
    db["prompts"].append(
        {"session": name, "attempt": packet["attempt"], "owner": owner, "hook": packet.get("hook")}
    )
    save(db)
    if packet.get("hook"):
        reply = {
            "status": "succeeded",
            "outputs": {"route": "no-change", "decision": "nothing to record", "evidence": [f"read {owner}"]},
        }
    elif owner in (os.environ.get("FAKE_GRAPH_FAIL") or "").split(","):
        reply = {"status": "failed", "summary": f"cannot do {owner}"}
    else:
        with open(os.path.join(packet["workspace"], f"{owner}.txt"), "w") as out:
            out.write(packet["issue"]["title"] + "\n")
        reply = {
            "status": "succeeded",
            "summary": f"did {owner}",
            "outputs": {"summary": f"did {owner}", "artifacts": [f"{owner}.txt"]},
        }
    json.dump(reply, open(result_path, "w"))
    print(json.dumps({"type": "result", "stopReason": "end_turn"}))
    sys.exit(0)
sys.exit(2)
