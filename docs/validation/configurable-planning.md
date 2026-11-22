# Configurable planning validation

The initial implementation passed 236 tests on Python 3.13 and 3.12. Independent review subsequently found publication and cancellation defects outside those tests. The checks below include their regression coverage. [Plan outcome](../plans/configurable-planning/plan.md).

## Reproduce the checks

Run from the repository root.

```sh
uv run --frozen pytest -q tests/test_planning.py tests/test_planning_inputs.py tests/test_planning_safety.py tests/test_acpx_sessions.py
uv run --frozen pytest -q tests/test_e2e.py::test_planning_lifecycle_through_the_cli
```

| Suite | What it checks |
| --- | --- |
| `test_planning.py` | Objective-only start, custom processes, human answers, staged revisions, review authority and relocation |
| `test_planning_inputs.py` | Literal requests and files, pre-draft bindings, rebinding after relocation, write permissions in packets and adapter prompts |
| `test_planning_safety.py` | Competing transitions during publication, cross-process exclusion, cancellation of bound reviews and recovery after publisher interruption |
| `test_acpx_sessions.py` | Session identity and reuse with the fixture adapter |
| `test_planning_lifecycle_through_the_cli` | Separate CLI invocations drive revision, approval and relocation |

The tests use deterministic workers. Prompt quality with a live provider and recovery from physical power loss require separate evidence.
