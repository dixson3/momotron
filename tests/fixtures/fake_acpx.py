"""Deterministic stand-in for the acpx CLI. Behaviour via FAKE_ACPX_MODE:
succeed | hang | crash | nosession. Every invocation's argv is appended to FAKE_ACPX_LOG.

Sessions are kept in FAKE_ACPX_DB (default: next to the log), keyed by cwd + name, with
acpx-shaped `sessions show --format json` records. Extra knobs:
FAKE_ACPX_MODELS (comma list; default "m-default,m-alt"), FAKE_ACPX_NOMODEL=1 (no model
option advertised), FAKE_ACPX_SHOW=fail (show unavailable), FAKE_ACPX_SET=ignore (set exits 0
but does not change the value), FAKE_ACPX_SET=fail (set exits 1)."""

import json
import os
import re
import sys
import time
import uuid

args = sys.argv[1:]
with open(os.environ["FAKE_ACPX_LOG"], "a") as fh:
    fh.write(json.dumps(args) + "\n")
if args == ["--version"]:
    print("0.22.0-fake")
    sys.exit(0)
mode = os.environ.get("FAKE_ACPX_MODE", "succeed")
DB = os.environ.get("FAKE_ACPX_DB") or os.environ["FAKE_ACPX_LOG"] + ".db.json"
MODELS = os.environ.get("FAKE_ACPX_MODELS", "m-default,m-alt").split(",")


def opt(name):
    return args[args.index(name) + 1] if name in args else None


def load():
    return json.load(open(DB)) if os.path.exists(DB) else {}


def save(db):
    json.dump(db, open(DB, "w"))


cwd = opt("--cwd") or os.getcwd()
# the subcommand words after the agent name (skip global options and their values)
rest, i = [], 0
while i < len(args):
    a = args[i]
    if a in ("--cwd", "--format", "--non-interactive-permissions", "--timeout", "--model"):
        i += 2
        continue
    if a.startswith("--"):
        i += 1
        continue
    rest.append(a)
    i += 1
words = rest[1:]  # rest[0] is the agent


def record(name):
    db = load()
    return db.get(f"{cwd}\0{name}")


def show_doc(rec):
    options = (
        []
        if os.environ.get("FAKE_ACPX_NOMODEL")
        else [
            {
                "type": "select",
                "id": "model",
                "category": "model",
                "name": "Model",
                "currentValue": rec["model"],
                "options": [{"value": m, "name": m} for m in MODELS],
            }
        ]
    )
    options.append(
        {
            "type": "select",
            "id": "effort",
            "category": "thought_level",
            "currentValue": rec.get("effort", "low"),
            "options": [{"value": v} for v in ("low", "high")],
        }
    )
    usage = os.environ.get("FAKE_ACPX_USAGE")  # reported total tokens, when set
    return {
        **({"cumulative_token_usage": {"total_tokens": int(usage)}} if usage else {}),
        "schema": "acpx.session.v1",
        "acpxRecordId": rec["record"],
        "acpSessionId": rec["acp"],
        "name": rec["name"],
        "cwd": cwd,
        "closed": rec.get("closed", False),
        "acpx": {
            "current_model_id": rec["model"],
            "available_models": MODELS,
            "model_control": None if os.environ.get("FAKE_ACPX_NOMODEL") else "config_option",
            "config_options": options,
        },
    }


if words[:1] == ["sessions"]:
    if mode == "nosession":
        sys.exit(3)
    sub = words[1] if len(words) > 1 else "list"
    if sub == "new":
        name = opt("-s") or opt("--name")
        db = load()
        db[f"{cwd}\0{name}"] = {
            "name": name,
            "record": str(uuid.uuid4()),
            "acp": str(uuid.uuid4()),
            "model": MODELS[0],
        }
        save(db)
        sys.exit(0)
    if sub == "show":
        rec = record(words[2])
        if rec is None or os.environ.get("FAKE_ACPX_SHOW") == "fail":
            print("no such session", file=sys.stderr)
            sys.exit(4)
        print(json.dumps(show_doc(rec)))
        sys.exit(0)
    if sub == "close":
        db = load()
        k = f"{cwd}\0{words[2]}"
        if k in db:
            db[k]["closed"] = True
            save(db)
        sys.exit(0)
    sys.exit(0)
if words[:1] == ["set"]:
    name, key, value = opt("-s"), words[-2], words[-1]
    if os.environ.get("FAKE_ACPX_SET") == "fail":
        print("rejected", file=sys.stderr)
        sys.exit(1)
    if os.environ.get("FAKE_ACPX_SET") != "ignore":
        db = load()
        k = f"{cwd}\0{name}"
        db[k]["model" if key == "model" else key] = value
        save(db)
    sys.exit(0)
if words[:1] == ["status"]:
    print(json.dumps({"status": "fake"}))
    sys.exit(0)
if words[:1] == ["cancel"]:
    print("cancelled")
    sys.exit(0)
if words[:1] == ["prompt"]:
    text = open(args[args.index("-f") + 1]).read()

    def grab(pattern):
        m = re.search(pattern, text)
        if m is None:
            sys.exit(5)  # malformed prompt: no result is written
        return m.group(1)

    result = grab(r"write the result JSON to: (\S+)")
    packet = json.load(open(grab(r"context packet at: (\S+)")))
    if mode == "hang":
        time.sleep(600)
    if mode == "crash":
        sys.exit(1)
    if packet.get("artifact_dir"):
        os.makedirs(packet["artifact_dir"], exist_ok=True)
        with open(os.path.join(packet["artifact_dir"], "summary.md"), "w") as out:
            out.write(f"# Summary of {packet['node']['id']}\n")
    json.dump(
        {
            "status": "succeeded",
            "summary": f"acpx did {packet['node']['id']}",
            "outputs": {"cwd": os.getcwd()},
        },
        open(result, "w"),
    )
    sys.exit(0)
sys.exit(2)
