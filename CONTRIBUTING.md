# Reviewing a Momotron change

At intake ask **Which observed behavior or design choice changes, and where can a reader verify it?** Name the capabilities, likely ADR, SPEC, requirement, test and operator changes in the issue. Apply this to fixes, migrations, configuration, documentation, direct pushes and work outside Momorun. A harmless copy edit can use one line such as `No contract change because only the spelling in the install heading changed and its inbound links still resolve.`

## Local check

From the repository root with the frozen development environment, choose the actual integration base. This example checks out no files in the delivery repository. It runs the checkout parser and test infrastructure, so use reviewed sources. The command needs Git, Python and cached uv dependencies. The parser inspection uses a temporary source copy and loads no PIM binding. Use a disk-backed private `TMPDIR` for temporary projects.

```sh
BASE=$(git merge-base HEAD origin/main)  # on a delivery branch before integration
uv run --frozen python checks/contracts.py --base "$BASE"
```

Use `--inventory` to print the candidate digest and changed parser paths during preparation. Inventory alone gives no approval. For pre-activation proof only append `--candidate-policy checks/policy.candidate.json`. The standard gate reads the enabled `.momotron/policy.json`. A reviewer must check the policy bytes before activation. A maintainer can then copy the reviewed candidate over the active path outside a live delivery and verify from a fresh planning session. Preserve prior resolutions, policies pinned by runs and published evidence.

## Independent check

The reviewer reads the acceptance criteria, examines `git diff "$BASE"`, inspects untracked additions with `git ls-files --others --exclude-standard` and exercises the resulting interface. Compare the declaration with the parser inventory, API calls, defaults, error and refusal paths, configuration, migration, tests, examples, operator steps, figures, downloadable reader and release evidence. Check whether the assertions actually demonstrate the behavior. For each area in [the impact record](checks/impact.json), cite the update or explain why the observed diff and probe leave it unaffected. Reject absent behavior mappings and unsupported claims. Record optional editorial preferences separately. The program checks references and freshness. A human judges completeness, authority and the quality of the evidence.

A changed CLI path in `surface` needs a three-item list with its SPEC ID, requirement and marked test module. Write the literal invocation in the contract and test it through the public entry point. Verify every mapping before recording the candidate digest. For a harmless edit use `harmless` with the reason and file evidence instead of the area table. The verifier owns `owner`, `environment`, `evidence` and the digest. Keep the exact record in the issue, PR or handoff with exclusions, unresolved work and owners. Use `--review PATH` for an external, independently prepared JSON copy outside the checkout. The checked-in record is the default. The digest covers the base, effective policy and tracked and unignored candidate content, excluding the review itself and private graph state. Preserve the review separately with its own digest. Reuse it only for the identical candidate. Repeat affected checks and independent assessment after corrections, rebases and integration.

For `harmless`, include every exact edited Markdown path in the single sentence. The check compares tracked edits and unignored additions with the given base. Removing files or changing code requires the full assessment. A reviewer verifies the spelling or formatting rationale and checks that instructions and anchors still work. Naming a file alone cannot establish harmlessness. Each capability mapping must point to a specific contract page in the matrix. The invocation and requirement must occur there together. A mention in the index cannot satisfy this test.

## Scope and qualification

The Markdown checker scans all of `docs`. The extra fragment check skips the two frozen plan snapshots under `docs/plans/` and the archived execution paths they cite. The old architecture headings are compared to the fixed migration source. Prefer a permanent numeric ADR filename and an indexed matching title. Record a replacement with `Supersedes: [ADR-NNN](NNNN-topic.md)` and `Superseded by: [ADR-NNN](NNNN-topic.md)` on opposite records. Use `Amends` and `Amended by` for amendments. Verify diagram source and the base64 SVG together after rebuilding with the [rendering instructions](docs/diagrams/README.md). The offline comparison verifies byte identity. Inspect the visual result separately with the browser tools.

Run the isolated negative controls and the heavier PIM exercise separately. Point `PROOF_SKILL` at the installed tree for the installation check and leave it unset for checkout definitions. The smoke test uses scripted replies and copies locally referenced evidence into a disposable project. It requires a supported PIM site. See [release checks](docs/handoff.md#release-check).

```sh
uv run --frozen pytest -q -rs tests/contract_mutations.py
MOMOTRON_PIM_REQUIRE=1 uv run --frozen pytest -q -s tests/contract_hooks.py
```
