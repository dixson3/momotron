# Recover a parent after its child succeeds

This small experiment supports the [Momorun delivery proposal](../momorun-delivery-proposal.md). It uses the Python binding from [PIM 98a48af](https://github.com/dixson3/pim/tree/98a48af) and one local EDN store. Four separate Python processes share only the store, its mounted definition and a file containing the parent run ID.

| Invocation | Observed result |
| --- | --- |
| Start | The child returns a typed commit value. The parent is open with a claimed task and zero ready tasks. |
| Recover | The driver finds the original child via its parent occurrence. Changing the input revision gives `invocation_drift`. Accepting the original result releases one integration step. |
| Recover again | PIM returns `replayed = true` for the same parent attempt. The integration occurrence ID is unchanged. |
| Inspect | A new reader still finds that one integration occurrence. |

This checks [invocation identity](https://github.com/dixson3/pim/blob/98a48af/docs/adr/0016-invocation-bindings.md), output projection and settlement replay. The fixture manually drives observer tasks. It performs no Git actions and grants no execution rights. The production controller would have to validate the child's authority and real commit evidence. Separate Momotron plan stores still need a durable child-start binding.

## Repeat locally

The shell block assumes a built PIM Python binding in a sibling checkout. Run it from the Momotron root in Bash. It creates an isolated temporary directory, prints its location and leaves the EDN store there for inspection. The test used Python 3.13.15 and PIM contract v3.

```bash
(
set -eu
export PYTHONPATH="$(realpath ../pim/target/pim-py/site)"
test -d "$PYTHONPATH/pim"
case_dir=$(mktemp -d)
cd "$case_dir"
printf 'Case directory %s\n' "$PWD"
cat >outer.edn <<'EDN'
(pim {:format :pim/document :version 1 :role :definition :id "outer"}
  (namespace delivery {:app process}
    (process deliver {:title "Deliver one request"}
      (start begin)
      (task implementation {:executor {:kind :observer} :title "Collect implementation"})
      (task integrate {:executor {:kind :observer} :title "Integrate tested commit"})
      (task retain {:executor {:kind :observer} :title "Verify retained copy"})
      (task cleanup {:executor {:kind :observer} :title "Remove verified worktree"})
      (end done)
      (sequence-flow f1 begin implementation)
      (sequence-flow f2 implementation integrate)
      (sequence-flow f3 integrate retain)
      (sequence-flow f4 retain cleanup)
      (sequence-flow f5 cleanup done))
    (process child {:title "Example child"}
      (start begin)
      (task work {:executor {:kind :observer} :title "Do work" :accepts {:commit {:type :string :required true}}})
      (end done {:outputs {:commit {:type :string :from :work}}})
      (sequence-flow c1 begin work)
      (sequence-flow c2 work done))))
EDN
cat >recover.py <<'PY'
# /// script
# requires-python = ">=3.13,<3.14"
# dependencies = ["pydantic==2.14.3"]
# ///
import sys
from pathlib import Path
from pim import Pim, PimError

mode = sys.argv[1]
p = Pim(f"edn:{Path.cwd()}/case.edn", "delivery", actor="fixture", create=mode == "start", cwd=Path.cwd())

def run(op, target):
    return p.run("run", {"op": op, "target": target})

def invoke(owner, revision):
    return p.invoke("v1#child", owner=owner, hook="software", generation=1, params={"revision": revision})

if mode == "start":
    p.graph_mount({"file": "outer.edn", "as": "v1"})
    parent = run("start", "v1#deliver")["run"]
    Path("parent").write_text(parent)
    owner = run("ready", parent)["actionable"][0]["occurrence"]
    run("claim", owner)
    child = invoke(owner, "A")["run"]
    step = run("ready", child)["actionable"][0]["occurrence"]
    p.run_complete(step, attempt=run("claim", step)["attempt"], outputs={"commit": "tested-A"})
    assert p.run_outcome(child)["success"] and not run("ready", parent)["actionable"]
    print("Child succeeded. No new parent task ready.")
else:
    parent = Path("parent").read_text()
    if mode == "recover":
        row, = [r for r in run("show", parent)["occurrences"] if r["element"] == "v1#deliver/implementation"]
        owner = row["occurrence"]
        original, = p.invocations(owner)["invocations"]
        child = invoke(owner, "A")
        assert child["status"] == "existing" and child["run"] == original["run"]
        try:
            invoke(owner, "B")
        except PimError as e:
            assert "invocation_drift" in e.message
        else:
            raise AssertionError("changed inputs accepted")
        result = p.run_outcome(child["run"])
        assert result["success"] and result["outputs"]["commit"]["value"] == "tested-A"
        ack = p.run_complete(owner, attempt=row["attempts"][-1]["attempt"], outputs={})
        print("Replayed parent completion", ack["replayed"])
    action, = run("ready", parent)["actionable"]
    assert action["element"] == "v1#deliver/integrate"
    print(action["element"], action["occurrence"][:12])
PY
for mode in start recover recover inspect
do
    uv run --script recover.py "$mode"
done
)
```

The three lines naming `v1#deliver/integrate` should print the same ID prefix. The parent driver must examine unfinished claims even when its ready list is empty.
