---
type: Review
okf_spec: MOMOTRON-PLAN
description: Revision request from review-2 (verdict revise) of supervised-execution-repair-1, listing the definition changes needed for red-team concerns RT2-1 to RT2-8.
---

# Revision request: review-2

Source: [red-team-review-2-1.md](red-team-review-2-1.md) (route `revise`; 1 high, 2 medium,
5 low). Conformance: 0 concerns. Recorded by the drafting/execution session. The candidate
under review (digest `56326952…`) was not edited during this review run; the changes below are
applied afterwards as a new candidate that needs a fresh review.

| Concern | Severity | Definition change required | Proposed change |
| --- | --- | --- | --- |
| RT2-1 | high | Yes | `repair-contract.md`: in `acceptance.json`, `severity` records the residual severity after review, and the predecessor rating goes in `predecessor_severity`; a resolved predecessor finding has `severity: info`. Include a JSON example. `check-repair.py acceptance` requires exactly one record per F1/F2/F3 with `predecessor_severity` and `severity: info` when resolved, so it can no longer contradict `check-evidence.py review`. |
| RT2-2 | medium | Yes | `check-repair.py acceptance`: require exactly one check per predecessor probe whose argv names the probe file, with exit code 0 and a local log, and apply the same after-repair rules used for `post-probes.log` to those logs. |
| RT2-3 | medium | Yes | Probe logs: each probe section ends with a harness line `exit_code: <n>`, which must be 0. The post log must show a `<label>: refused` line for each of adopt, cancel and revise, the unrelated process `alive`, and `'signalled': False` in the cancel result. |
| RT2-4 | low | Yes | Detect the killed process with `KILLED rc=` instead of a bare `KILLED` substring. |
| RT2-5 | low | Yes | `check-repair.py repair <artifact_dir> <bundle>`: enforce that `tree-baseline.txt` lists every path in the predecessor `tree-identity.txt`, and reword the contract to match (the plan check passes `{bundle}`). |
| RT2-6 | low | No (documented) | Record in the contract as an accepted structural limit: coverage text and `resolved` wording cannot be machine-judged. Coverage entries are asked to name the source files, tests and probes reviewed. |
| RT2-7 | low | No (documented) | State in the contract that F3 has no probe and its evidence is the named test `test_f3_status_process_alive_requires_verification`. |
| RT2-8 | low | Yes (contract text) | State that normal `__pycache__`/pytest cache files are exempt from the reviewer's no-edit rule, matching the reviewer role, and allow `PYTHONDONTWRITEBYTECODE=1` with `-p no:cacheprovider`. |

The remaining plan (tasks from `progress-events` onward, criteria text, execution contract,
evidence format, roles, processes, live gates) needs no change.
