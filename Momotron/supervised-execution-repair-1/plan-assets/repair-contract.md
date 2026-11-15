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
- No other behavior changes. Remaining work (progress events onward) belongs to its own tasks.

Mechanically checked by `plan-assets/check-repair.py repair <artifact_dir>`:

- `tree-baseline.txt`: sha256 of every file under `skills/` and `tests/` before any edit,
  compared against `references/predecessor/failed-safety-acceptance/tree-identity.txt` with any
  difference listed. Unexplained drift from the reviewed tree is reported, not silently absorbed.
- `baseline-probes.log` and `post-probes.log`: the four probes' outputs, each preceded by a
  line `### <probe file name>`. The baseline must show `adopt: ALLOWED`, `cancel: ALLOWED`,
  `revise: ALLOWED` and the unrelated process `KILLED`; the post log must show none of those
  mutations allowed and the unrelated process not killed. If the baseline does not reproduce
  the defects, the task returns failed with the evidence rather than editing.

The task's checks run these regression tests by node ID, so each must exist and pass:

- `tests/test_planning_safety.py::test_f1_pending_publication_refuses_cancel_revise_adopt`
- `tests/test_planning_safety.py::test_f1_conflict_refuses_cancel_revise_adopt_without_mutation`
- `tests/test_planning_safety.py::test_f1_recovery_still_lifts_conflict`
- `tests/test_acpx_sessions.py::test_f2_cancel_refuses_unverified_receipts`
- `tests/test_acpx_sessions.py::test_f2_cancel_signals_verified_local_process`
- `tests/test_acpx_sessions.py::test_f3_status_process_alive_requires_verification`

The full suite and lint also run at this task, not only at integration.

## Evidence required from `safety-acceptance`

In addition to evidence-format.md, `acceptance.json` carries (checked by
`check-repair.py acceptance`): one finding per predecessor finding with `predecessor` set to
`F1`, `F2` or `F3` and a `disposition` beginning `resolved` (F3 included, although low);
`coverage` with non-empty `section-1`, `section-2` and `section-3` entries describing what was
reviewed for each contract section; and at least one check whose argv runs the predecessor
probes, with exit code 0. The reviewer also confirms that its own packet's `write_scope` grants
only its result path and artifact directory (no working-directory edits).

## Stop policy

`safety-acceptance` and `final-acceptance` allow one attempt each. The schema's minimum rework
budget is 1, so the executing session enforces this: a failed acceptance result is submitted
and blocked, never re-dispatched. If this successor's acceptance fails, execution stops for the
operator. No further successor is created without new operator authorization.
