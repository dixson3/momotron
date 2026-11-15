---
type: Review
okf_spec: MOMOTRON-PLAN
description: Revision request from review-5 (verdict revise) of supervised-execution-repair-1, listing the definition changes needed for red-team concerns RT5-1 to RT5-5.
---

# Revision request: review-5

Source: [red-team-review-5-1.md](red-team-review-5-1.md) (route `revise`; 1 high, 1 medium,
3 low). Conformance: 0 concerns. Recorded by the drafting/execution session. The candidate under
review (digest `4b8969bd…`) was not edited during this review run.

| Concern | Severity | Definition change required | Proposed change |
| --- | --- | --- | --- |
| RT5-1 | high | Yes | Confirmed: `uv run ruff check .` reports 20 errors, all in red-team fixture scripts under `Momotron/supervised-execution-repair-1/execution/attempts/review-{3,4}@review~red-team#1/artifacts/`; with `--exclude Momotron` it passes. `tests/test_cli.py::test_ruff_clean` runs the same command. Plan bundles are data, and their review evidence must not be edited. Assign `safety-repair` one enabling change: add `extend-exclude = ["Momotron", ".momotron"]` under `[tool.ruff]` in `pyproject.toml`, so `ruff check .` and the full suite lint only application source and tests. |
| RT5-2 | medium | Yes | `check-repair.py probes <artifact_dir> <bundle>` runs the **unmodified predecessor probe scripts** from `references/predecessor/failed-safety-acceptance/` instead of worker-supplied copies, records every exit code in `runner-probes.log`, and applies the after-repair rules to the captured output. A probe exiting non-zero after printing the required lines is recorded, not fatal; the required refusal, `alive` and `'signalled': False` lines must still appear, so a probe that crashes early fails. Adapted copies remain allowed only for the worker's own `post-probes.log`. |
| RT5-3 | low | Yes | `named-regressions` writes `--junitxml {artifacts}/named-regressions.xml`; a following check, `check-repair.py junit`, requires exactly the six named test cases, each passed and none skipped, failed or errored. |
| RT5-4 | low | Partly | State where an earlier attempt's files are (`execution/attempts/product@safety-repair#<n>/artifacts/`). For attempt numbers above 1, `check-repair.py repair` requires the `# copied from product:safety-repair#1` first line and byte-identical copies of attempt 1's baseline files. That the first baseline was produced fresh is not machine-checkable; this is recorded as a limit, and the runner-executed probes check the after state independently. |
| RT5-5 | low | Yes | `acceptance` mode requires the four probe checks to use four distinct log files. |
