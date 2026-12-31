# Repository check for #104

The pre-activation check targets the [candidate](../../checks/policy.candidate.json). The active policy and the current resolution stay pinned. [Review](../../CONTRIBUTING.md) controls activation. See the [contract migration](doc-contracts.md) for the two-store Python behavior and narrative inputs reused here.

## Scope

The mandatory hooks run once per selected epic boundary. The decision check reads `docs/adr/README.md` and `docs/adr`. The documentation check starts at `docs/specs/README.md` and checks the full `docs` tree. The policy asks the comparison step to assess SPEC impact. It does not infer that review from successful Markdown links. The project-local verifier adds status, replacement, fragment, requirement and generated-reader checks.

The public inventory builds the Python argument parser at the actual base and in the checkout. It walks subparsers, positional choices and options independently from the matrix. The reviewer checks aliases implemented in handlers, conditional defaults, errors, Python APIs and examples with substitutions manually. The frozen plan snapshots retain their historical dialect. No standalone PIM checkout, installed skill or provider is needed by the routine gate.

## Evidence ownership

The [impact declaration](../../checks/impact.json) covers the checkout before activation. A separate reviewer must evaluate the original criteria, exclusions and observed diff before accepting it. Use a fresh base and digest after integration. The prerequisite owner has the README development paragraph in [the proposed insertion](../../checks/readme-development.patch). That file and the import order of `tests/test_momorun_worktree.py` need owner reconciliation. `tests/test_graph_policy.py` assigns its module markers twice, overwriting the runtime requirement marker. The current equality test sees the first call in the AST. Combine both markers in one list and check the collected marks when refreshing the prerequisite. The operator owns activation and the post-integration rerun.

## Frozen local evidence

Run at base `99b23b1` with the existing uncommitted prerequisite files. The planning commits above the base contain only excluded run metadata. Linux x86_64, Python 3.13.15 and uv 0.14.0 used the checkout environment. The PIM binding supported version 3. The installed skill reports 0.1.0. Its copied installation has no revision metadata, so the following hashes identify the exact process definitions and registry. Each run pinned two required hooks for each of three epics. The two copies produced these values.

```text
installed registry 1b4c47d227d76bcc50d35b1b7c80211fa182ba34a3f1d7daa83f72ec42bc96dd
installed adr-sync definition c59535e27b7d6b782180f87ef433794afd7058bda0d41e9f2fa9dfbdc2ca2765
  authored 3f8b21b6f4efe0f8fa2a4be0615f33d9281379802fd02f429f421f7862f956ae
  updated  8ab0cfccd586adda5b18a81d2f5b19ed27170e4d830d5cfe500943d118ffdc5b
installed docs-sync definition b04938311adbeb6aed1e93e4067abd5ec74ed6a452f97c27b1e4f5f841adf383
  authored 701786a501210c169a12e8345100193040b708aec53541032c2ead6bbb4cace6
  updated  b82ae52a735aba8fcae36bf1bee3eab2ed777d911b16a9a1206813f20b4bb05f
checkout registry 1b4c47d227d76bcc50d35b1b7c80211fa182ba34a3f1d7daa83f72ec42bc96dd
checkout adr-sync definition c59535e27b7d6b782180f87ef433794afd7058bda0d41e9f2fa9dfbdc2ca2765
  authored 3f8b21b6f4efe0f8fa2a4be0615f33d9281379802fd02f429f421f7862f956ae
  updated  b6bf2a90c5bfd037306759045905031f4206b35ced1924002752850990f1e6d3
checkout docs-sync definition b04938311adbeb6aed1e93e4067abd5ec74ed6a452f97c27b1e4f5f841adf383
  authored 701786a501210c169a12e8345100193040b708aec53541032c2ead6bbb4cace6
  updated  6c6cb347c779a7a36ef7c10e38769b07adb1e86a745dd4a07fe123a8a54ed8f9
```

Each first epic added a linked entry to each authored index. The worker retried the acknowledged step through the dispatcher. The tool reported `already-applied`, PIM replayed the acknowledgement and both bytes and modification time stayed identical. The second epic cited the current guide hash and kept the resulting bytes. The third epic introduced a missing link in each guide. Both tool routes exhausted and refused closure until correction and fresh evidence. The ADR and SPEC guides remained distinct. Direct policy and replay checks passed 8 selected cases with 30 deselected and zero skips. The ordinary offline gate checks the 22 numbered records and invokes the original matrix test. The installed exercise and the checkout exercise each passed one case with zero skips.

```sh
export TMPDIR="$PWD/.venv/hooks104"
mkdir -p "$TMPDIR"
export GIT_CEILING_DIRECTORIES="$TMPDIR" MOMOTRON_PIM_REQUIRE=1 PYTHONDONTWRITEBYTECODE=1
uv run --frozen pytest -q -rs tests/test_graph_policy.py tests/test_graph_tools.py -k 'hook or policy or lost_acknowledgement or never_submitted'
PROOF_SKILL="$HOME/.agents/skills/momotron" uv run --frozen pytest -q -rs -s tests/contract_hooks.py
uv run --frozen pytest -q -rs -s tests/contract_hooks.py
uv run --frozen pytest -q -rs tests/contract_mutations.py
uv run --frozen python checks/contracts.py --base 99b23b1 --candidate-policy checks/policy.candidate.json
uv run --frozen ruff check .
uv run --frozen ruff format --check .
git diff --check
```

The disposable parser test adds `momotron --contract-proof`. The old equality check still passes. The separate inventory requires the exact new path, its contract, requirement and public assertion. Reverting the unreviewed option restores equality. The no-impact test accepts an evidenced spelling change and rejects the earlier review after a digest change. Sparse IDs 0001 and 0022 work together with the intervening files absent. Negative tests require specific diagnostics for an empty inventory, orphan, duplicate, invalid status, mismatched heading, asymmetric replacement, invalid fragment, missing requirement, stale example, stale reader, changed figure and disabled policy. The operator still needs a rendering environment for visual sign-off when sources change.

## Operator procedure

After the prerequisite owner repairs the preserved inputs and an independent reviewer verifies the revised diff, refresh the impact digest. The activation command is for the authorized maintainer in a fresh checkout. First confirm the policy digest matches this review. Hold the active configuration of ongoing work fixed. Once the candidate is installed, use a fresh resolution against the integrated revision. Verify the actual policy with the ordinary command and a frozen hook run before releasing.

```sh
sha256sum checks/policy.candidate.json
cp checks/policy.candidate.json .momotron/policy.json
uv run --frozen python checks/contracts.py --base "$BASE"
sh checks/release.sh "$BASE"
```

Reviewed candidate SHA-256 `f1106057adfb12f86692cf6af81762ee4388a03610479db3269435fd190312a7`.

## Verification boundaries

The routine run used base `99b23b1` including the prerequisite working tree. All 14 isolated controls passed with zero skips, the existing coverage test passed, and both bundled checkers accepted the working corpus. The public `--help` output of the modified scratch CLI contained the new option. Inventory on the real candidate showed zero parser changes. The ordinary command rejected the current disabled policy as required. The explicit candidate path passed. The normal gate will keep requiring activation plus refreshed proof on any subsequent change.

`uv run --frozen ruff format --check .` reported 235 formatted files. `git diff --check` passed. `uv run --frozen ruff check .` reported one existing I001 on the predecessor’s import block. The new files pass the scoped Ruff check. No tracked CI definition was present. The executable release script runs the same command as the handoff. A renderer and external installation qualification remain separate release checks. The candidate has no live-policy effect until the operator acts.

The installed and checkout probes used the following bundled script SHA-256 values.

- `index_entry.py` · `b7952bbbf8c8e66738593a6996f3063a25b5c4b367f5435c9e4d84c5bfb6fcfd`
- `adr_index_check.py` · `109f8b4af928a0c7b4d84df51ee277f27ed3d436b4973c36fc07eafc28dba369`
- `md_link_check.py` · `e59e414fb5f83ff565fe2dcee0884a04383b795acb3e2f3508d2afd0504e58d3`

## Recheck after the prerequisite report

The second proof also checked the exact SPEC page chosen by the reviewed row. Adding the option to the index alone failed, and placing it with its requirement on the linked capability page passed. An unchanged candidate accepted a one-line explanation for `README.md`. The same claim failed when the diff also contained another page or program code. An edited candidate digest invalidated the earlier receipt. These checks establish structural coverage. A reviewer still verifies whether a linked assertion actually exercises the capability.

The accepted README still lacks the intake paragraph. `git apply --check checks/readme-development.patch` passed. The acceptance owner can incorporate the text during prerequisite correction. Run `uv run --frozen ruff check checks tests/contract_hooks.py tests/contract_mutations.py` to distinguish the adoption files from the existing I001 finding. Keep the release blocked until the owner reruns the full lint and the actual review inputs are refreshed.
