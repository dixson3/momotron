# 0017 — Require independent evidence, approval and installation records for OKF updates

**ADR-017 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-020

A local definition can outlive both its sources and the human review that verified it. A later edit can also arrive while the controller waits for permission. Treat each `okf-sync` invocation as a fresh comparison between selected evidence and one physical bundle. The parameterized process is opt-in. The CLI catalog includes the built-in process. Only the catalog entry with built-in provenance and its exact packaged path may satisfy the reserved ID. A project, user, or command-line process replacement cannot supply the writer. The wheel and standalone skill carry the same process, role, helper, dependency lock, registry, guides and example. Starting a normal plan requires neither a local bundle nor a warm validation cache.

### What each participant can authorize

The run pins the approved consumer and generator independently. A missing or changed external copy falls back to the packaged provider at pin time. Each run stores its selection in `inputs/manifest.json` alongside provider hashes. The installation test checks cold refusal before `okf setup`, then compares live verification and receipt evidence in both offline deployments. Later provider removal cannot redirect an existing run. Execution verifies the recorded bytes. The issue selects the bundle, selection file, selection digest and validation strictness. The dispatcher derives the destination binding, scope, proposal and staged manifest digests from PIM-accepted outputs. This prevents a caller from choosing a different stage or manufacturing an input by setting an extra parameter.

Only the foreground comparison sees the permitted view. Feedback verification uses the original HTML and EDN with the matching JSON and Markdown privately. The worker gets the accepted statement and evidence references. It can submit structured claims and a rationale. The controller checks them against the pinned comparison. The private tree combines deterministic edits with the base, validates and scans the complete tree, checks links and records the exact diff and verification changes. Formatting rules selecting a protected path block work before mutation. The operator can stop before a large tree is staged, then accept or reject the exact report. A request binds the store, mount, owner generation, occurrence, destination identities, inputs, policy, helper and report. The first human reply is sealed against that subject. A fresh invocation cannot inherit it.

### What survives a failure

The writer takes a controller lease guard and an exclusive advisory lock on the verified directory descriptor. It repeats identity and policy checks under that lock. It durably records the original files, modes and absent paths in private storage before placing an exclusive, operation-bound intent in the bundle. It installs reviewed bytes one file at a time and updates the log last. Competing stores see the intent even during discovery. Advisory locking depends on cooperating writers and filesystem support. It provides no atomic multi-file view to readers. A replacement directory containing identical bytes remains a different destination.

After installation the writer reopens the live tree and repeats validation, scan, membership and binding checks. The receipt identifies the operation, decision, evidence and actual file hashes. The result includes these artifacts before PIM computes its digest. No-change uses a separate deterministic receipt and leaves the bundle untouched. On restart the controller checks the running attempt against its original evidence under the destination lock through PIM acceptance. If PIM already accepted the same payload, acknowledgement replay reads that accepted result without consulting or changing the destination. Publish-time drift detection still compares the declared file hashes.

An unfinished intent fences the destination. The same attempt can continue over the recorded old or installed states. A third state needs review of the observed hashes and inverse operations. A human reconciliation answer authorizes only that restore list. The writer first preserves affected current bytes, durably revokes the operation, restores matching proven installs and retains external edits. It verifies the result before removing the intent and settling the old attempt as failed. All revised work needs a fresh accepted proposal and review. The [operator steps](../graph-runtime.md#review-and-apply-a-selected-okf-revision) describe backups, refusal, recovery and offline verification.

## Contract and evidence

[verification](../specs/verification.md)

- [Bind OKF evidence and authorize updates](../requirements-matrix.md#req-momo-020)

Related decisions · [ADR-016](0016-bind-optional-knowledge-evidence-to-its-invoking-revision.md)

Source history for the migrated text (Git blame at the migration base) · `95c03ea7a6`.
