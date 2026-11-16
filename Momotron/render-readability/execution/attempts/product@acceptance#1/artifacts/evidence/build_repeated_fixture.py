"""Acceptance fixture (independent of the integration tests): one process used three times in
the product, a nested process used twice inside it, gates whose reject/defer outcomes have no
successor, and partial execution so ledger statuses appear.

Usage: uv run python build_repeated_fixture.py <workdir>   (run from the repository root)
Prints the bundle path. Uses only the existing tests/helpers builders and the public runner.
"""

import json
import os
import sys
from pathlib import Path

sys.path[:0] = ["tests", "skills/momotron/scripts"]
from helpers import approve_plan, drive, make_bundle, make_project, ok_worker, plan_doc, process_doc  # noqa: E402
from momotron_lib import bundle as B  # noqa: E402


class Env:
    def setenv(self, k, v):
        os.environ[k] = v


CHECK = process_doc("check")  # start -> work -> end
STAGE = process_doc(
    "stage",
    nodes=[
        {"id": "start", "type": "start"},
        {
            "id": "prep",
            "type": "task",
            "title": "Prepare stage",
            "executor": {"kind": "agent", "role": "worker"},
        },
        {"id": "c1", "type": "subprocess", "process": "check"},
        {"id": "c2", "type": "subprocess", "process": "check", "title": "Second check"},
        {"id": "end", "type": "end"},
    ],
    edges=[
        {"from": "start", "to": "prep"},
        {"from": "prep", "to": "c1"},
        {"from": "c1", "to": "c2"},
        {"from": "c2", "to": "end"},
    ],
)


def main(work: Path) -> None:
    project = make_project(work, Env(), processes=[(CHECK, None), (STAGE, None)])
    plan = plan_doc(
        steps=[
            {"id": "alpha", "title": "Alpha stage", "type": "process", "process": "stage"},
            {
                "id": "beta",
                "title": "Beta stage",
                "type": "process",
                "process": "stage",
                "depends_on": ["alpha"],
            },
            {
                "id": "midgate",
                "title": "Continue after beta?",
                "type": "gate",
                "outcomes": ["approve", "reject"],
                "depends_on": ["beta"],
            },
            {
                "id": "gamma",
                "title": "Gamma stage",
                "type": "process",
                "process": "stage",
                "depends_on": ["midgate"],
            },
            {
                "id": "release",
                "title": "Release?",
                "type": "gate",
                "outcomes": ["approve", "reject", "defer"],
                "depends_on": ["gamma"],
            },
        ]
    )
    bundle, config = make_bundle(project, plan)
    B.freeze(bundle, config)
    approve_plan(bundle)
    out = drive(bundle, ok_worker)  # runs alpha and beta, then stops at the human gate
    print(json.dumps({"bundle": str(bundle.path), "project": str(project), "drive": out.get("result")}))


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
