# PIM integration merge plan

Status: reviewing. James Dixson requested review, a merge plan and execution of the merge through acpx with Opus 5.5. A local merge is authorized; push and redeployment are not included in this request.

## Inputs and scope

- Target: Momotron `main`, initially `3b1c4197faf8909482962987e25e6d5288f8216a`.
- Source: `pim-edn-p7`, commit `296cc44`, in sibling worktree `momotron-pim-edn-p7`.
- Common ancestor: `fdd17684bc7bfa3f11b780368e3fecfb3ae65fa1`.
- One integration commit introduces the optional PIM document API backend, EDN conversion, CLI, fixtures and coordination/parity tests. YAML remains the default.
- Trial merge (`git merge-tree --write-tree`) reported no conflicts.
- Existing PIM checkout has unrelated uncommitted work. Treat it as read-only; use its existing native binding at `pim/target/pim-py/site`.

## Execution

1. **Review:** an acpx Pi session pinned to `magpie/claude/claude-opus-5-5` reviews the branch, its API assumptions, coordination, tests and packaging. Record concrete findings and distinguish documented unsupported features.
2. **Resolve:** assess review findings before merging. Any necessary implementation fixes must be explicit, covered by relevant regression tests and made through the requested Opus/acpx worker.
3. **Integrate:** use a separate integration worktree based on current main. Have Opus perform a non-fast-forward merge of the pinned source commit, preserving renderer changes and existing branch history.
4. **Validate:** run the full Momotron suite with `MOMOTRON_PIM_REQUIRE=1` and the explicit native binding site, plus Ruff and diff checks. Verify optional dependency/install behavior and source/wheel inclusion of new Python/EDN assets. Do not mutate live stores or existing plan ledgers.
5. **Finish:** inspect the actual merge/fix commits and recorded checks, then fast-forward main to the validated integration result. Update this record and report remaining limitations. Do not push or redeploy as part of this request.

## Boundaries

No migration of existing YAML bundles; no changes to frozen plans or execution history; no edits to the PIM project; no deletion of its integration worktree. Documented PIM gaps (including human review/approval, supervision and acpx dispatch) remain explicit unless review proves a concrete blocking defect within supported behavior.
