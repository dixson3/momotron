# Configurable planning validation

The initial YAML implementation passed 236 tests on Python 3.13 and 3.12. Independent review subsequently found publication and cancellation defects. The [historical plan outcome](../plans/configurable-planning/plan.md) records that work. The command below checks the current graph implementation.

## Reproduce the checks

Run from the repository root.

```sh
uv run --frozen pytest -q tests/test_graph_planning.py tests/test_graph_policy.py tests/test_graph_e2e.py
```

| Suite | What it checks |
| --- | --- |
| `test_graph_planning.py` | Independent review rounds, revision dispositions, and operator interventions |
| `test_graph_policy.py` | Revision-bound policy resolution, sealing, and completion hooks |
| `test_graph_e2e.py` | Planning, execution, recovery, and publication through the CLI with a compatible PIM binding |

The tests use deterministic workers. Prompt quality with a live provider and recovery from physical power loss require separate evidence.
