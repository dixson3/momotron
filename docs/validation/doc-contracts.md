# Python contract audit · 2026-12-31

The source comparison uses `99b23b1`. Two later planning commits changed only planning metadata. The [decision guide](../adr/README.md) follows the PIM task index and store amendment at `98a48af550f51aee5c66c7ef9280d3328e76fdf9`. Consult the local records offline. A blame revision dates a source edit. Original deliberation dates and rejected alternatives remain unknown wherever the source omits them.

## Migration checks

Compare `git show 99b23b1:docs/architecture.md` with [the retained headings](../architecture.md). All 20 initial IDs retain their numbers, title strings and GitHub fragments. Both ADR-017 subsections retain their headings and link to the corresponding subheadings of the standalone record. The index checker reports 22 decisions, 25 total links including three guide links, zero problems. There are 22 nonempty numbered files. The two new entries follow the previous maximum.

The comparison split the old document on each level-two ADR heading, took the body below each title, removed the separate requirements line and rebased the runtime links by one directory. All 20 normalized bodies occur verbatim in their numbered records. This includes subsequent amendments and historical discussion. Compare the old and new header lists in order with the same regular expression `^##+ .*` in multiline mode. All 22 old headings match the first 22 new ones. Each overview link gives the exact new filename. [ADR-017](../architecture.md#adr-017--require-independent-evidence-approval-and-installation-records-for-okf-updates) also retains the two deep links.

The old [matrix](../requirements-matrix.md) had 24 IDs and 68 module pairs. All 68 remain. The new matrix has 31 IDs and 83 pairs across six [contracts](../specs/README.md). Module membership comes from a separate AST walk of literal pytest requirement markers. Fifteen modules lacked markers. Four knowledge suites extend requirement 020. Checkout, service, hook selection, name allocation and worker deadlines account for 025–031. No top-level pytest module needs an exemption. The standalone live-provider smoke remains outside the local scripted test scope.

## Findings and reader checks

- The old inline reader could lose all its links when the records moved. Follow each original heading in the [crosswalk](../architecture.md) to its four-digit file. Historical trial authorization and path rewriting had no standalone requirement lines. Their migration annotations point to related feedback and portable evidence. Trial authorization itself is historical. Use the numbered review-page decision for shipped behavior.
- The checkout guard shipped in `f15ea09` (#47). Follow [ADR-021](../adr/0021-bind-execution-to-a-registered-linked-checkout.md) to [SPEC-005](../specs/checkout.md) and [025](../requirements-matrix.md#req-momo-025). `test_guard` checks the local binding and portable receipt across modes and stores. The movement, missing-evidence, branch and delivery tests distinguish a new commit from a changed registration. The runtime and skill now explain legacy adoption and loss of local evidence.
- Local service delivery shipped in `0e0c2e1` (#49). Follow [ADR-022](../adr/0022-supervise-registered-native-runs-locally.md) to [SPEC-006](../specs/supervision.md) and [026](../requirements-matrix.md#req-momo-026), [027](../requirements-matrix.md#req-momo-027) and [028](../requirements-matrix.md#req-momo-028). Inspect the public test’s assertions on controller replacement, accepted attempts, private paths and independent archive verification. The registry tests exercise interrupted registration, pinned adoption and refusal. Policy and wait tests check budget and exact decisions. Effect tests revoke authority between checking work and starting it. The guide now describes adoption evidence and publication exclusions. [Prior local acceptance](local-supervision.md) supplies the unchanged two-project exercise and fixed budgets.
- [Graph runtime](../graph-runtime.md), [service operations](../local-supervision.md) and the packaged [skill](../../skills/momotron/SKILL.md) describe Python. The Momorun delivery proposal and Rust assessments remain proposals. The planning procedure, distribution and contributor updates belong to the dependent task.
- The [walkthrough](../how-momotron-works.md) and [attempt diagram](../diagrams/attempt-sequence.mmd) describe foreground execution shared by the controllers. Optional checkout and service registration occur outside that sequence. The existing [HTML](../how-momotron-works.html) contains the byte-identical base64 Markdown download. The embedded SVG parses with a nonempty viewBox and labels for Momotron, PIM, acpx and the worker. The narrative sources needed no revision. The slidetool scripts under `~/.agents/skills/slidetool` were unavailable. Browser rendering was unverified.

## Reproduction

Linux x86_64, uv 0.14.0, project Python 3.13.15, Node 24.20.0, acpx 0.27.4 and PIM 0.1.0. `graph binding` reported a clean supported contract version 3 at the revision above with both EDN and Ladybug true. Only the local scripted ACP worker ran. Use a disk-backed scratch fixture inside the checkout. An independent empty Git repository bounds discovery even for private service children that rebuild their environment. The trial under `.venv` inherited ignore rules. Using only a Git discovery ceiling left private probes resolving the outer checkout. An isolated bare fixture overlapped Git metadata. The ordinary disposable repository resolved those fixture failures. The first `command -v acpx` returned a delivery wrapper requiring an unset variable. The directly installed CLI passed both public cases.

```sh
export TMPDIR="$PWD/fixture-L6nQgXaQ"
git init --quiet "$TMPDIR"
export MOMOTRON_PIM_REQUIRE=1
export MOMOTRON_TEST_ACPX="$(type -a -p acpx | tail -1)"
uv run --frozen python skills/momotron/scripts/momotron.py graph binding
uv run --frozen pytest -q -rs tests/test_coverage.py tests/test_worktree_identity.py tests/test_momorun_worktree.py tests/test_service_*.py tests/test_supervisor_public.py
uv run --frozen python skills/momotron/tools/scripts/adr_index_check.py --index docs/adr/README.md --adr-dir docs/adr
git diff --check
```

The combined run passed 161 tests with zero skips, including two public cases. A separate public invocation `uv run --frozen pytest -q -rs tests/test_supervisor_public.py` passed both stores with zero skips. A transitional coverage run saw incomplete records. The intermediate 159-pass run had two public failures from the wrapper. The real CLI resolved both cases in the combined run. The completed matrix passed independently. The additional marker and handoff suites passed 142 tests with zero skips.

```sh
uv run --frozen pytest -q -rs tests/test_graph_policy.py tests/test_okf_{proposal,sync_scope,stage,review}.py tests/test_plan_allocation.py tests/test_plan_names.py tests/test_worker_deadline.py tests/test_handoff.py
```

## Publication fixture

The archive suites intentionally examine the absence of a Git worktree. Running them inside the service fixture exposed its Git ignore patterns and changed the expected provenance (13 failures, 43 passes). A separate disk directory with discovery bounded at its root restored the intended project context. All 56 tests passed with zero skips.

```sh
export TMPDIR="$PWD/doc-check-JbRpb3DJ"
mkdir -p "$TMPDIR"
export GIT_CEILING_DIRECTORIES="$TMPDIR"
uv run --frozen pytest -q -rs tests/test_graph_record.py tests/test_observer_publish.py tests/test_okf_env.py -x
```

The guide’s service budgets refer to the shipped defaults. The validation fixture uses a one-second poll. The private controller and service state remain local. The archive tests verify the copied record after changing location. All scratch checkouts, private homes and test output were disposable.
