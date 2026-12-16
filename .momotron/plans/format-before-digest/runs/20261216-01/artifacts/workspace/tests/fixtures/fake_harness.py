"""Stand-in for a fresh harness session: fake_harness.py <packet> <result>.
FAKE_HARNESS_MODE: succeed | hang | noresult | decide-accept."""

import json
import os
import sys
import time

packet_path, result = sys.argv[1], sys.argv[2]
mode = os.environ.get("FAKE_HARNESS_MODE", "succeed")
with open(os.environ["FAKE_HARNESS_LOG"], "a") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd()}) + "\n")
packet = json.load(open(packet_path))
if mode == "hang":
    time.sleep(600)
if mode == "noresult":
    sys.exit(0)
if packet.get("schema") == "momotron-controller-packet/1":
    json.dump(
        {"decision": "accept", "reason": "agent controller verified", "evidence": ["fake"]}, open(result, "w")
    )
else:
    json.dump(
        {"status": "succeeded", "summary": f"fresh session did {packet['node']['id']}"}, open(result, "w")
    )
