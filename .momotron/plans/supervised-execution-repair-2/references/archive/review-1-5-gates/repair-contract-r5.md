# Repair contract: supervised-execution-repair-1

This plan is the first repair successor of `supervised-execution` (definition digest
`c44fc3203fb9bff5d77b96eecb5a4c2c58bd56bb9752bf918be4a40bb6337e70`). The predecessor is
immutable blocked history. Its execution ledger is not reused, edited or replayed. This file
adds to `execution-contract.md`; every other section of that contract still applies unchanged.

## Provenance (not successor results)

The predecessor runner accepted `lifecycle-safety`, `planning-inputs` and `adapter-identity`
(decisions `accept`, ledger revision 69). Their checkpoints are copied to
`references/predecessor/accepted-checkpoints/`. Its independent `safety-acceptance#1` returned
FAIL and was blocked; the evidence, reviewer probes and logs are in
`references/predecessor/failed-safety-acceptance/`. This successor contains no task that
reports those nodes as successful again. Their code is in the bound checkout and is re-verified
by this plan's fresh `safety-acceptance`, which must review all of contract sections 1-3, not
only the repairs.

## Assigned repairs (task `safety-repair`)

F1 (medium). `planning.py` `cancel`, `revise` and `adopt` check only a pending publication
intent. Each must refuse, before any ledger or definition mutation, while either a pending
publication intent or an unresolved publication conflict exists (`L.publication_block`).
SPEC 014.c1 already lists them as refused. The conflict error message must name only the
recovery path that actually works: restore the prior definition from the preserved `old/`
copy, then `recover --action retry|fail` on the publish attempt. Keep that recovery path
working. After recovery lifts the block, adopt/revise/cancel behave as before. Tests must show
refusal with ledger revision and definition digest unchanged, for both the pending and the
conflict states, including a mixed (partly published) definition on disk.

F2 (medium). `adapters_ext.AcpxAdapter.cancel` signals the receipt pid's process group without
verifying it. Before any signal or process-group termination it must verify that the receipt
was recorded on this host, that the pid is alive, and that it is the same process that was
launched. Process identity comes from a fingerprint recorded at launch (e.g. process start
time plus process-group id, obtained without a shell) and compared at cancel time. A foreign or
relocated receipt, missing host, missing or mismatched fingerprint, reused pid or any
uncertainty means: no signal is sent; the attempt is still marked interrupted with the refusal
reason; the result reports `signalled: false` and why. A legitimate local cancellation of the
launched process still works. Races (process exits between check and signal) are handled
conservatively: never signal a group whose leader no longer matches.

F3 (low). `AcpxAdapter.status` reports `process_alive` without a host check. Apply the same
host and fingerprint verification; report `process_alive: null` with a reason when it cannot be
verified.

## Evidence required from `safety-repair`

- Run the reviewer probes from `references/predecessor/failed-safety-acceptance/`
  (`probe_conflict*.py`, `probe_cancel_host.py`) against the unrepaired checkout before
  editing, and save their output as baseline logs. They demonstrate the defects. After the
  repair, run them again (adapt only harness details, never the scenario) and save the output
  showing refusal and no signal.
- Convert the probe scenarios into assertions in `tests/test_planning_safety.py` and
  `tests/test_acpx_sessions.py`. Signal tests use only disposable child processes the test
  creates and kills.
- Update SPEC.md (014.c1, 008.d1) and docs/architecture.md to match.
- One enabling change (review-5 RT5-1): add `extend-exclude = ["Momotron", ".momotron"]` under
  `[tool.ruff]` in `pyproject.toml`. Plan bundles are data whose review evidence (including
  reviewers' fixture scripts) must not be edited; without the exclusion `ruff check .` and
  `tests/test_cli.py::test_ruff_clean` fail on those scripts regardless of the repair.
- No other behavior changes. Remaining work (progress events onward) belongs to its own tasks.

Mechanically checked by `plan-assets/check-repair.py repair <artifact_dir> <bundle>`:

- `tree-baseline.txt`: `sha256  path` lines (`shasum -a 256` format, repository-relative paths)
  taken before any edit, covering at least every path in
  `references/predecessor/failed-safety-acceptance/tree-identity.txt` (the checker enforces
  this; only lines beginning with a 64-hex sha256 are read, so tool-version and commit lines
  are ignored), followed by a note listing any hash that differs from that file. Unexplained drift from
  the reviewed tree is reported in the checkpoint, not silently absorbed.
- `baseline-probes.log` (before editing) and `post-probes.log` (after the repair): for each of
  `probe_conflict.py`, `probe_conflict_revise.py`, `probe_conflict_followup.py` and
  `probe_cancel_host.py`, a header line `### <probe file name>`, the probe's output, then a
  final line `exit_code: <n>` written by the harness. Every probe must exit 0 (a crashed probe
  proves nothing). The baseline must show `adopt: ALLOWED`, `cancel: ALLOWED` and
  `revise: ALLOWED` and the unrelated process `KILLED rc=…`; otherwise the task returns failed
  with that evidence instead of editing. The post log must show no such ALLOWED line, a
  `<label>: refused publication-conflict` (or `publish-pending`) line for each of adopt, cancel
  and revise (a refusal for any other reason, such as `planning-active`, does not count), the unrelated process
  `alive`, and the `cancel() result:` line containing `'signalled': False`. Adapt only probe
  harness details (imports, fixture helpers), never the scenario or these output lines.
  Wrapping a post-fix call in a probe's existing `try_` reporting helper, so that a refusal
  prints `<label>: refused <code>` instead of raising, is an allowed harness change; the
  scenario order and the asserted output lines stay the same.
- Each probe section appears once; a repeated `### <probe>` header fails.
- Runner-executed probes: the check `check-repair.py probes <artifact_dir> <bundle>` runs the
  **unmodified** predecessor probe scripts from
  `references/predecessor/failed-safety-acceptance/` itself, from the repository root
  (PYTHONPATH `skills/momotron/scripts:tests`, 120 s each), writes `runner-probes.log` with every
  exit code, and applies the after-repair rules to the output it captured. A non-zero exit after
  the required lines have printed is recorded, not fatal (later calls in the original probes may
  now raise); a probe that fails before printing them fails the rules. The repair must make the
  original probes print the required lines; adapted copies count only for the worker's own
  `post-probes.log`.
- Retries: if `safety-repair` is retried after an earlier attempt already edited the checkout,
  the retry cannot reproduce the defects again. It copies `tree-baseline.txt` and
  `baseline-probes.log` from attempt 1's artifact directory
  (`execution/attempts/product@safety-repair#1/artifacts/`), byte for byte, and adds a first line
  `# copied from product:safety-repair#1` to `tree-baseline.txt`; the checker compares both files
  with attempt 1's. That attempt 1's baseline was produced fresh is not machine-checkable; the
  runner-executed probes check the after state independently.
- F3 has no probe; its evidence is the named test below.
- `plan-assets/check-repair-selftest.py <bundle>` runs as a check: it builds fixtures from the
  predecessor's real files and requires the checker's positive cases (including a plain
  `shasum` tree baseline) to pass and its negative cases to fail.

Known drift (review-3 RT3-2, review-4 RT4-4): after the predecessor review ended, `planning.py`,
`tests/test_planning_inputs.py` and `tests/test_acpx_sessions.py` (hashed in
`tree-identity.txt`, so three hashes differ) and `tests/test_adapters.py` (never hashed) were
rewritten (2026-11-14 21:24:56) and are now `ruff format` clean, which points to a formatter run;
equivalence to the reviewed bytes cannot be proven. `safety-repair` lists the
differing hashes in `tree-baseline.txt`, and `safety-acceptance` reviews the current files,
not the predecessor's hashes, and records the drift it examined in `coverage`.

The task's checks run these regression tests by node ID with `-p no:skipping` (skip and xfail
markers are ignored) and `--junitxml <artifact_dir>/named-regressions.xml`; `check-repair.py junit`
then requires exactly these six cases, each passed, none skipped, failed or errored:

- `tests/test_planning_safety.py::test_f1_pending_publication_refuses_cancel_revise_adopt`
- `tests/test_planning_safety.py::test_f1_conflict_refuses_cancel_revise_adopt_without_mutation`
- `tests/test_planning_safety.py::test_f1_recovery_still_lifts_conflict`
- `tests/test_acpx_sessions.py::test_f2_cancel_refuses_unverified_receipts`
- `tests/test_acpx_sessions.py::test_f2_cancel_signals_verified_local_process`
- `tests/test_acpx_sessions.py::test_f3_status_process_alive_requires_verification`

The full suite and lint also run at this task, not only at integration.

## Evidence required from `safety-acceptance`

`acceptance.json` follows evidence-format.md and must also pass
`check-repair.py acceptance`. Because `check-evidence.py review` rejects any finding whose
`severity` is medium or high, `severity` always records the **residual** severity after this
review, and the predecessor's rating goes in `predecessor_severity`. Exactly one finding per
predecessor finding, with `predecessor_severity` equal to the predecessor's rating (F1 and F2
`medium`, F3 `low`) and non-empty `evidence`:

```json
{"predecessor": "F1", "predecessor_severity": "medium", "severity": "info",
 "evidence": "probe-conflict-followup.log: adopt refused publication-conflict; test …",
 "impact": "none remaining", "disposition": "resolved: cancel/revise/adopt refuse during conflict"}
```

A predecessor finding that is not resolved keeps its real residual severity (for example
`medium`), which correctly fails acceptance. Also required: `coverage` with non-empty
`section-1`, `section-2` and `section-3` entries naming what was reviewed for each contract
section (source files, tests and probes); and exactly one check per predecessor probe whose
argv names that probe file and no other probe, with exit code 0 and its own local log (four
distinct files) holding that probe's output. The checker applies the same after-repair rules as
for `post-probes.log` to those logs. Independently, the `acceptance-probes` check runs the
unmodified predecessor probes itself (`check-repair.py probes`). The reviewer
also confirms its own packet's `write_scope` grants only its result path and artifact directory.

Accepted structural limits: the checker cannot judge whether coverage text or a `resolved`
disposition is truthful; that remains the reviewer's responsibility. Running pytest and the
probes in the checkout may write `__pycache__`/pytest cache files there; these normal test
caches are exempt from the reviewer's no-edit rule (as the reviewer role states), and the
reviewer may set `PYTHONDONTWRITEBYTECODE=1` and `-p no:cacheprovider` to avoid them.

## Stop policy

`safety-acceptance` and `final-acceptance` allow one attempt each. The schema's minimum rework
budget is 1, so the executing session enforces this: a failed acceptance result is submitted
and blocked, never re-dispatched. If this successor's acceptance fails, execution stops for the
operator. No further successor is created without new operator authorization.
