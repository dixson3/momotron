# Proposal for OKF support in Momotron

**Decision requested** — Adopt the official OKF skills for project knowledge. Start with read-only research and validation. Add an explicit EDN task for updates once the read path works with and without installed skills. Keep `ekar-is/okf-skills` optional throughout.

## 1. What the official skills can replace

At Momotron `234c919`, there is no general OKF engine left to replace. Commit `3261003` removed `bundle.py` and the YAML plan engine. The [old plan and process profiles](okf-profile.md) describe historical archives. The [current runtime](./graph-runtime.md#layout) uses `plan.edn`, a PIM store and published run records. Keep those authoritative. Converting them would lose execution semantics and rewriting published evidence would invalidate digests.

| Responsibility | Proposed owner | Reason |
| --- | --- | --- |
| Find concepts, assess freshness and trust, cite sources | Official `okf-consume` and `scripts/scan.py` | The scanner returns metadata. The agent reads the relevant concepts and resolves conflicting claims. |
| Write or update concepts, provenance, indexes and logs | Official `okf-generate` in an agent role | It provides instructions and templates. Its only executable is a validator. |
| Check OKF v0.3 conformance | Official `okf-generate/scripts/validate.py` | JSON findings separate errors, warnings and information. Strict mode adds a warning gate. |
| Capture review comments, HTML digest and rendered revision | [Momotron feedback import](../skills/momotron/scripts/momotron_lib/serve.py#L211) | It creates a unique JSON and Markdown pair per import. Neither official script checks that contract. |
| Update a keyed Markdown line once, verify ADR coverage and check documentation links | Existing [ADR and documentation hooks](./graph-runtime.md#policy-adr-and-documentation-hooks) | Their checks and retry guarantees apply to ordinary project documentation, including repositories without OKF. |
| Validate plans, seal hooks, replay attempts and verify run archives | Momotron and PIM | These decisions require run state and accepted evidence. |

The only explicit runtime OKF markers are the two `okf_spec` fields in feedback import. Preserve both for compatibility. Keep the `MOMOTRON-DOC` metadata in existing guides and leave archived plans untouched. No bulk migration is needed.

### Evidence from this checkout

I ran the [official generator's validator](https://github.com/open-knowledge-format/open-knowledge-format/tree/dfef2d1572aba0f9a1b7d305f6cf02836b62cce1/skills/okf-generate) and [consumer's scanner](https://github.com/open-knowledge-format/open-knowledge-format/tree/dfef2d1572aba0f9a1b7d305f6cf02836b62cce1/skills/okf-consume) from the installed skills, both version `0.1.0`. Each top-level plan directory was a separate input. Both scripts used `--json --now 2026-12-26T17:00:00Z`. Validation used the default warning policy.

| Plan directories | Markdown files checked | Errors | Warnings | Concepts found |
| --- | ---: | ---: | ---: | ---: |
| 14 EDN plans | 199 | 0 | 261 | 21 |
| 4 archived YAML plans | 214 | 0 | 115 | 87 |

All 21 concepts under EDN plans were copies of three guides in `runs/*/artifacts/workspace/docs/`. Neither scanner nor validator inspected plan definitions. Under [OKF §3.2](https://github.com/open-knowledge-format/open-knowledge-format/blob/dfef2d1572aba0f9a1b7d305f6cf02836b62cce1/SPEC.md#32-concepts-assets-and-other-files), EDN, YAML and JSON are assets. A successful scan of `.momotron/plans` would give a misleading picture of the project's knowledge.

I also ran `serve.import_feedback` in a temporary plan. The scanner recognized the Markdown as a stable, unverified `Review`. Strict validation failed on the missing root index (`W125`). The legacy `okf_spec` field was informational (`I203`). After adding an index with `okf_version: "0.3"` and a dated log, strict validation passed even after removing the JSON snapshot. A separate draft review with a source, generation metadata and `x-momotron-revision` passed both validators and scanned as draft and unverified.

## 2. Adopt the official skills in two increments

### First change — read and validate

1. Let a planning question or task name a knowledge root inside the workspace. Offer `.okf/` when present. With no selection, leave normal planning and execution unchanged. Do not create a bundle during `init` or scan `.momotron/` by default.
2. Give the [research retriever](../skills/momotron/graph/processes/plan-research/agents/retriever.md) the official consumption instructions for selected bundles. Keep the existing `id`, `title` and `locator` source fields. Record the bundle-relative concept path, content digest, trust, status and freshness with the research evidence. Read the cited passages before answering. Exclude execution of bundle-supplied code from this read-only path.
3. Expose the official scanner and validator through small, read-only [registry tools](../skills/momotron/scripts/momotron_lib/graph_tools.py#L121). Allow only workspace-contained roots and reject escaping symlinks. Pin one evaluation time for `--now`, normalize absolute paths in JSON, bound output and retain findings on failure. Record a file manifest for the evaluated bundle. The dispatcher currently [hashes files only](../skills/momotron/scripts/momotron_lib/graph_tools.py#L618).
4. Test a valid bundle, malformed YAML, duplicate keys, stale and superseded concepts, missing optional fields and an escaping link. Verify unchanged research behavior without a bundle. Verify the same decision and citations after resume on another installation.

### Fallback and reproducibility

Package a reviewed snapshot of the two official skills as data under `skills/momotron/tools/`, including their guidance, references, scripts, Apache-2.0 notices and upstream revision. Avoid nested `SKILL.md` entry points that would register duplicate skills. This keeps one implementation of the format rules. Resolve each capability independently before a run. Prefer an installed copy matching the approved source and content digests. A missing, partial or untested installation selects the packaged copy. Do not execute a workspace script based on its name.

Pin the selected files and digests with the run inputs and include them in [archive verification](../skills/momotron/scripts/momotron_lib/graph_record.py#L99). Use the pinned copy on resume. Record the selection and reason. Keep executable entry points in the bundled registry. The registry currently pins each entry script, so any additional upstream files need explicit inclusion and verification. Never retry invalid content with a different validator.

**Offline test.** I copied both official scripts into a temporary directory and ran them through a PEP 723 wrapper with PyYAML `6.0.5` and `uv run --no-project --offline --script`. On a small draft bundle with a fixed evaluation time, both JSON results matched the installed originals. With an empty uv cache both failed before execution because PyYAML was unavailable. This tested the scripts in isolation. Distribution and graph replay still need integration tests.

Keep PyYAML out of the [base package](../tests/test_installation.py#L361). Declare the tested version in the tool environment and offer a one-time dependency setup before offline use. Test both the wheel and standalone skill with warm and empty caches. If the scanner cannot run, allow manual index reading and report the limitation. A required check must block with a setup diagnostic. Optional work can report `skipped`. Neither outcome counts as validation. Ordinary runs need no OKF dependencies.

### Second change — update a selected bundle

Pilot `okf-sync` as a normal task with `:process "okf-sync"`. A useful first case is one accepted change to a documented decision. Supply the bundle root and an explicit list of evidence files. Keep review comments and transcripts out of automatic publication.

```text
read selected sources → compare with existing concepts
  no change → record rationale and evidence
  update    → stage a draft → validate → review diff → apply once → verify
```

Use `okf-generate` to update the relevant concepts, indexes and dated log. Preserve human edits, unknown keys and verification history. Cite source IDs and use `x-momotron-*` only for extra metadata. A plan approval does not verify a concept. For feedback, check the original JSON and Markdown pair and recorded revision before producing a separate, sourced draft.

Keep editing inside a staging directory. Record the expected before and after digests for every file. A write tool can then use Momotron's [operation key and postcondition](./graph-runtime.md#steps-bundled-tools-and-agents) to resume a partial apply, recognize completed files, refuse unrelated concurrent edits and avoid duplicate log entries. Revalidate the final bytes. Return changed paths and evidence. Test lost acknowledgements, interrupted writes and concurrent edits.

Defer a policy hook until projects need automatic upkeep. [Hook registration, parameter passing and evidence collection](../skills/momotron/scripts/momotron_lib/graph_policy.py#L685) currently assume specific hooks and task outputs. An EDN task lets us test the behavior before changing guarded close.

## 3. What to take from the second bundle

The installed [ekar-is/okf-skills](https://github.com/ekar-is/okf-skills/tree/939e9c172391c28dbb1502e21716b3297903d9ed/skills) supplies `okf`, `validate`, `backfill` and `visualize`. **No runtime dependency is recommended.**

| Extension | Recommendation |
| --- | --- |
| `okf` scaffolding and upkeep | Reuse the idea of change-driven upkeep in `okf-sync`. Avoid creating placeholder concepts or relying on a host-specific Stop hook. Follow the official log guidance consistently. |
| `validate` | Keep `--lint`, warning budgets and migration as optional diagnostics or explicit maintenance operations. Its `--migrate` edits older OKF bundles in place. It cannot convert a Momotron YAML plan. |
| `backfill` | Best candidate for a later EDN process. Use bounded Git history and verified published records, analyze batches, then have one writer update drafts in chronological order. Preserve superseded decisions and resume from accepted batches. Exclude private sessions by default. Check each selected event against explicit source IDs or a recorded skip reason. The external checker accepts a seven-character commit prefix anywhere in Markdown. |
| `visualize` | Leave as an optional manual export. Its HTML viewer loads libraries from a CDN. Keep offline plan rendering independent. |

In the temporary feedback test, `ekar-is` strict mode accepted the missing root index and rejected a dangling index link. The official checker did the reverse. Both accepted the missing JSON and rejected duplicate `type` keys. Switching validators based on installation would change whether a task succeeds.

**Stop after the official integration** unless a real project needs historical reconstruction or additional diagnostics. Removing both external bundles must leave the same official validation decisions, the same source evidence and an unchanged graph lifecycle.
