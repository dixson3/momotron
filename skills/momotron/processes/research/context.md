---
type: Context
okf_spec: MOMOTRON-PROCESS
description: The research process's stages, epistemic rules and output contract.
---
# Research process

Epistemic rules for every role: absence of evidence is a valid finding; prefer direct quotes
to paraphrase; make no uncited assertion. Each stage writes its artifacts into the attempt's
`artifact_dir` from the packet and lists them in its result.

Output contract: `package` writes `report.md` into its artifact directory. The report cites
sources inline as `[n]` and ends with a `## Sources` section listing each `[n]` with a
locator. The `citations` acceptance check enforces at least `min_sources` distinct cited
sources, all listed.
