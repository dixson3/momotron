# SPEC-005 · Checkout

Requirements: REQ-MOMO-025

[Decisions and executable checks](../requirements-matrix.md#req-momo-025)

Use [the CLI examples and error codes](../graph-runtime.md#pin-a-linked-checkout). Run `momotron graph worktree-check --workspace "$WS"` before launch. A successful probe describes the current checkout. Only a launch under run authority can create a binding. The default accepts ordinary workspaces. With `--require-linked-worktree` the native and agent launchers canonicalize an existing nested directory to its registered linked root. The project supplies the plan and store. A manual lease blocks first binding.

For a legacy run without evidence, omission keeps ordinary behavior. Explicit adoption checks the existing workspace before recording version 1 identity. A marked launch with missing or corrupt controller evidence fails closed. Resume applies the saved binding even without the flag. New commits on the same local ref pass. Ref changes, detached HEAD, primary checkout, moved roots, replaced directories and a different store or run fail. Restore the original checkout and inspect before retrying. [Local and portable evidence](../adr/0021-bind-execution-to-a-registered-linked-checkout.md) serve distinct purposes. Offline verification checks the receipt digest. A historical delivery can survive later commits. It cannot authorize another launch.

## Decision and test lookup

- [REQ-MOMO-025 · Guard linked workspaces across launches](../requirements-matrix.md#req-momo-025) · [ADR-021](../adr/0021-bind-execution-to-a-registered-linked-checkout.md)

## Receipt checks

Use the [runtime procedure](../graph-runtime.md#pin-a-linked-checkout) for the exact linked-worktree flags. On the first guarded execution Git must identify a registered checkout with a private directory distinct from the common directory. Both need device, inode and birth-time evidence. Compare canonical root and the full local ref before dispatch. The version 1 receipt binds run ID and store UUID to SHA-256 fingerprints of the directory identity pair, canonical root and full ref. The controller retains the local root and whether the workspace was the project. Receipt validation can detect lost or substituted evidence. It cannot reconstruct the local checkout from hashes. A matching commit on a different branch still fails.

For a pre-binding manual lease, release the lease before attempting adoption. For a changed branch, restore the local ref before submitting work. For a moved checkout, restore the original path. For a replacement at the same path, inspect the original registration and preserve the failed attempt. Review [registration](supervision.md) separately if a service owns the launch.
