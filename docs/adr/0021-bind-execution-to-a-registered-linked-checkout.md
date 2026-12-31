# 0021 — Bind execution to a registered linked checkout

**ADR-021 · Accepted and implemented · Python CLI.** Retrospective verified 2026-12-31 against `99b23b1`. Original alternatives undocumented.

Requirements: REQ-MOMO-025

A path can be reused and a commit changes during delivery. Bind the registered directory pair, canonical root and local branch instead. A remote delivery receipt proves a different fact. Neither a branch name alone nor an offline copy authorizes dispatch.

Source: #47, `f15ea09`. See [launch and recovery](../graph-runtime.md#pin-a-linked-checkout).

## Contract and evidence

[checkout](../specs/checkout.md)

- [Guard linked workspaces across launches](../requirements-matrix.md#req-momo-025)

Related decisions · [ADR-003](0003-pin-the-inputs-of-each-run.md), [ADR-007](0007-pin-the-controller-protocol-and-scope-sessions-to-a-run.md), [ADR-022](0022-supervise-registered-native-runs-locally.md)

## Adoption and refusal

Both controllers may adopt an unbound checkout on explicit request if prior workspace evidence agrees. Resume rechecks an established binding even after the operator drops the flag. Changing commits on the same local branch is routine. Moving or recreating the checkout, detaching HEAD or switching refs requires intervention. Keep the local controller evidence. The portable receipt supports historical verification after delivery.

[Worktree probes](../../tests/test_worktree_identity.py) exercise both stores and modes. [Delivery checks](../../tests/test_momorun_worktree.py) apply the same guard before delegation.
