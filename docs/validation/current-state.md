---
type: Validation
okf_spec: MOMOTRON-DOC
description: Current local evidence, documentation reconciliation and known conformance gaps for Momotron 0.1.0.
---
# Current validation and implementation limits

Snapshot: **2026-11-15**, application baseline `fdd17684bc7bfa3f11b780368e3fecfb3ae65fa1`.
This report reconciles documentation with source and retained execution evidence. It does not
certify live-provider behavior or repair the implementation gaps listed below.

## Accepted execution and test evidence

`Momotron/supervised-execution-repair-2/execution/state.json` records a completed product run.
Its `probe-fix` and `final-acceptance` tasks succeeded. The operator rejected
`evaluation/authorize-live`; evaluation and rollout were skipped. Earlier failed acceptance
results remain in their predecessor bundles and are not rewritten as successes.

The final independent reviewer reported 390 full-suite tests, four installation tests and clean
Ruff, with no blocking findings in that acceptance scope. A fresh pre-push run also passed
**390 tests in 144.19 seconds** and `uv run ruff check .`. The four installation tests are included
in the 390, not an additional 394-test total. The advisor repair has 21 focused tests; the
original failing probe and seven extra reviewer edge cases passed.

Evidence: [final acceptance result](../../Momotron/supervised-execution-repair-2/execution/attempts/product@final-acceptance%231/result.json)
and [accepted repair result](../../Momotron/supervised-execution-repair-2/execution/attempts/product@probe-fix%231/result.json).
Earlier [bootstrap](bootstrap.md) and [configurable-planning](configurable-planning.md) reports
are historical snapshots, with different trees and test counts. Python 3.12 was tested at
bootstrap; it was not rerun for final supervised-execution acceptance. No new Python 3.12
certification follows from the interpreter floor in the package metadata.

## What the code review established

Two read-only reviews covered planning, schema/graph construction, publication, runner
transitions, progress, supervision, sessions, advisor, trial accounting and adapters. The
parent review checked the relevant implementations before reconciling the documentation.
This was not an exhaustive security audit. Passing tests demonstrate their exercised cases;
requirement markers alone do not prove every clause.

| Finding | Evidence and practical consequence | Status |
| :-- | :-- | :-- |
| Freeze exclusion window | `bundle.freeze` reads the ledger under the publication lock, then replaces the closure without holding the ledger lock across both operations. A concurrent first product claim could lock the earlier digest. | Static finding; not reproduced here. Do not freeze concurrently with execution transitions. SPEC 014.c1 remains the requirement. |
| Planning branch ordering | `graph._check_planning_contract` checks ancestor presence; `staging_source` selects a topological ancestor. An in-memory reviewer probe accepted a graph with a branch bypassing staging. Publication then lacks an accepted candidate. | Use an unavoidable staging → publication → review chain. Branch-aware validation remains open. |
| Candidate portability | `planning.validate_stage` resolves a new candidate's product/review closure using current config. Existing frozen workflow and definition loading remain local. | Keep custom process sources available when continuing drafting after relocation. |
| Startup partial effects | `plan start` creates planning state before validating bindings; request capture is later and skips an existing request file. | Inspect `plan status` after an error; fix bindings on `run` rather than blindly restarting. |
| Schema-version types | `_const` compares equality without an integer-type check. Reviewer in-memory probes accepted `true` and `1.0` as version 1. | Strict-type conformance gap, SPEC 003.d. |
| Recovery guidance | Publication conflict text recommends `plan adopt`, but the conflict guard correctly refuses adoption. | Reconcile the publication through human recovery first; do not rely on the adoption suggestion while the conflict remains. |
| Progress replay | `progress.emit` does not keep inline heartbeat records or search archived events, and retains only 200 event IDs. | Replay guarantees are narrower than SPEC 015.b. |
| Handoff proof retention | `sessions.build_handoff` compares earlier hashes from inline events only. | Archived verification does not protect the later handoff comparison; SPEC 017.c gap. |
| Advisor boundaries | `_run_backend` is an ordinary subprocess with a temporary CWD, `HOME` and `PATH`; `compact_packet` includes worker event data. | No OS sandbox. Event text can expose paths. A successful canary probe proves only the tested behavior, not general confinement. |
| Advisor call counter | `advisor.run` reserves calls using a snapshot read before the transaction. | Concurrent calls can lose a counter update; retained acceptance finding N1. |
| Trial integration | Request/resolve APIs record decisions; adapters do not automatically reserve sends, suspend a parent, verify a child's current definition or apply its gate. | Evaluator integration must do these operations; SPEC 019.b remains broader than automatic enforcement. |
| Trial reservation identifier | The reservation path can accept a missing identifier. | Retained acceptance finding N2; supply explicit unique IDs. |
| Review-policy enforcement | Roles instruct BLOCKING/NONBLOCKING/DEFERRED classification and a simplification escape; tests mainly inspect wording. | Guidance, not a semantic classifier or globally enforced one-review cap; retained N3. |

The findings above were not repaired as part of the documentation task. The advisor probe's
previous timeout/crash certification defect **was** repaired and independently accepted. Do not
confuse that fixed defect with the remaining isolation and concurrency limitations.

## Operational boundaries

- `run` advances until a caller, worker or human action is needed. There is no installed daemon
  or automatic polling service. A submitted PASS can remain `awaiting-decision` until the caller
  drives the next runner transition.
- `current` uses the caller's conversation. A fresh independent reviewer must be arranged by the
  harness. acpx review runs and independent steps choose fresh sessions; command-adapter freshness
  depends on the configured command.
- Human actor labels are provenance supplied by a trusted caller, not authenticated identities.
  Anyone with local write access is outside a hostile-worker isolation guarantee.
- The advisor is a separately invoked optional pass. Default supervision is rules-only. Its
  proposal application is constrained, while its configured subprocess needs independently
  restricted tools.
- `supervised-live` is a frozen process in the repository's execution bundles, not a built-in
  installed catalog process. Authorization, valid evidence and rollout approval are separate.
  A valid report can describe an unsuccessful or inconclusive experiment.
- Live comparative efficacy, provider resilience, power-loss durability and current-version
  Python 3.12 validation remain unestablished by the final acceptance evidence.

## Documentation reconciliation

README now distinguishes installation scopes and the repeated `run`/submit/decision loop.
SPEC retains normative requirements with an explicit conformance register. Architecture names
actual authority and portability boundaries, and corrects retry exhaustion, event entry paths
and session freshness. The [narrative](../how-momotron-works.md) explains these mechanisms using
BPMN 2.0 models rendered by bpmn-js and UML views rendered by Mermaid. These documentation
models do not add BPMN XML import to Momotron's runtime or imply an OS sandbox or automatic scheduler.
