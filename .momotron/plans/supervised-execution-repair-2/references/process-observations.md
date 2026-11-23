# Implementation process observations

Observation cutoff: 2026-11-15T01:11:29Z. Read-only observation of the implementation session; this note does not change its assignment.

## Purpose and comparison boundary

The operator asked to record the current implementation process so it can be compared with execution under Momotron's configurable planning workflow. This is an observational baseline, not a controlled experiment and not a completed-run evaluation.

The current run is one persistent acpx Pi session on `magpie/claude/claude-opus-5-5`, named `momotron-configurable-planning`. It received the complete implementation plan as one assignment. The plan has implementation stages and acceptance criteria, but those stages are not separately claimed, verified and advanced by a process runner. The agent controls sequencing, context management and progress reporting within one long turn. Project source was initially untracked; file presence and modification times establish activity, not correctness or attribution of every line.

## Observed sequence

| Checkpoint | Evidence | Limits |
| --- | --- | --- |
| Launch | ACP accepted the full Opus 5.5 model ID; prompt queued; session reported alive. | Queue-owner health is not evidence of productive model work. |
| About 6 minutes | Agent reported baseline 207 tests passing, three installation errors involving npx skills@1.8.1, and clean lint. It was reading source and designing lifecycle state. | Parent did not independently rerun this baseline. npm incompatibility was the agent's diagnosis, not established causation. |
| About 16 minutes | Schema/configuration, bundle and graph edits existed; transcript repeatedly returned to checking prior edits and reestablishing context. | No complete feature or validated milestone yet. |
| About 31 minutes | Ledger and runner edits existed. planning.py was absent. SPEC.md and architecture.md modification times were unchanged. | Source edits alone do not establish functional integration. |
| About 38 minutes | planning.py existed (841 lines), runner.py was 935 lines, and adapters.py had recent changes. verbs_plan.py was still absent. SPEC.md and architecture.md were unchanged; execution log still held only the handoff. | Agent reported 205 passing tests on a reduced suite excluding installation tests and a lifecycle test. This is not full-suite certification or verification of the new planning feature. |

Evidence sources: acpx status snapshots and session-history previews; direct filesystem presence, line counts and modification times. A retrieved assistant preview at this cutoff contained 67,076 characters, 27 occurrences of `pasted`, and 11 occurrences of `disk state`. These are lexical counts within that preview, not counts of actual restarts, compactions, wasted tool calls or full-session events. Temporary capture: /tmp/momotron-observation-history.json (machine-local, not durable evidence).

Representative transcript phrases included “I'll continue ... where the pasted session stopped,” “First I'll check what's on disk,” and repeated statements that planning.py was the next operation before it was eventually written. These establish repeated reorientation; they do not establish its underlying cause.

## Inefficiencies and possible process remedies

| Observation | Practical effect | What a durable process could improve | What it would not guarantee |
| --- | --- | --- | --- |
| Repeated reorientation and disk-state checks | Re-reading source and reconstructing next actions consumes time between edits. Some recovery checks are appropriate. | Persist the current node, accepted outputs, relevant files, decisions and next operation; supply a focused context packet on resume. | Elimination of provider/harness replay, compaction, model behavior or tool-output problems. |
| Broad assignment in one long session | Design, code, documentation and validation remain in one context; implementation progress is difficult to delimit. | Separate design decisions, runtime changes, integration, documentation and certification into dependency-linked nodes with explicit outputs. | Smaller tasks automatically being well-scoped, or agents never revisiting decisions. |
| Repeated narration of decisions before durable records | Later context must reconstruct design choices from conversation. | Require a decision artifact from the design node and pass it to dependent nodes. | That a recorded design is correct; review is still necessary. |
| Long-output truncation and attempts to reread via different tools | Exploration spent time adapting to output limits. | Narrow packets and file references reduce how much must be loaded repeatedly. | Repair of context-mode configuration or transport limits; investigate those separately if needed. |
| Repeated reduced-suite runs and type-check side work | Regression checks give useful signals but do not establish the feature's acceptance criteria; import diagnostics prompted extra configuration work. | Give each node a targeted validation recipe and require a distinct final full-suite certification node. | All diagnostics being relevant or all tests being sufficient. Avoid discouraging justified regression checks. |
| Plan log unchanged while code changed | Status queries required transcript reading and filesystem inference. | Runner-owned node/attempt status and verified milestones become the source for progress reports. | Automatic truthfulness from agent summaries; checks and artifacts must be verified. |
| Agent updated an existing rejection expectation during implementation | May correctly reflect the intentional separation of rejection from revision; still needs review against the contract. | Independent acceptance review can compare changed tests to the approved behavior and check for lost coverage. | Changed tests are not automatically invalid, and unchanged tests do not prove correctness. |

## What “deterministic” should mean here

Momotron can deterministically govern eligibility, dispatch boundaries, input identities, accepted results, retry/revision budgets and human gates. Agent drafting, design and coding remain probabilistic. A process definition is not a guarantee of predictable duration or correct output. Configurable planning helps produce and review the plan; durable product execution must then use appropriately scoped nodes to obtain the execution benefits described here. Merely generating this same broad assignment and handing it to one agent would preserve much of the current problem.

The strongest expected improvement is bounded reconstruction: after interruption or fresh-session dispatch, an agent needs to reconstruct one node from its packet and accepted dependencies, not the whole implementation conversation. There is a tradeoff: more nodes incur dispatch, artifact and validation overhead. Measure the net effect rather than assuming it is positive.

## Proposed comparison method

Use a comparable scoped change, with the same model/provider, repository baseline, tools and validation requirements. Record any differences and the effects of warm caches or prior design knowledge. A repeat of this exact implementation is confounded by the code and decisions it already produced. Treat one pair of runs as illustrative, not statistical evidence.

| Metric | Record for both approaches |
| --- | --- |
| Delivery | Wall time to first verified milestone and to all acceptance criteria passing. |
| Cost | Input/output/cache tokens and cost when the provider exposes them; unavailable values stay unavailable. |
| Reconstruction | Time/tool calls spent restoring context; repeated reads and repeated settled decisions, sampled with explicit classification. |
| Productive work | Accepted milestones and artifacts, not changed-line counts or session uptime. |
| Validation | Tests selected, exclusions, new behavioral coverage, regressions, failures and independent final verification. |
| Recovery | Interrupt a task at a known boundary; measure correct next-node selection, lost/repeated work and human reconciliation required. |
| Portability | Resume the bundle in a fresh session/location with equivalent bindings and verify identity preservation. |
| Oversight | Human status requests, clarification requests, interventions and manual status reconstruction effort. |
| Safety | Stale results rejected, approval integrity, bounded retries and absence of duplicate external effects. |
| Process overhead | Dispatch latency, artifact preparation and verification time introduced by decomposition. |

At completion, append actual full-suite results, elapsed time, remaining defects, model-reported usage if available, and a review of whether runtime changes, documentation and acceptance criteria agree. Do not replace the observations above with a retrospective success narrative.

## Post-completion evidence: persistent session and context growth

The implementation ended at 2026-11-15T01:33:07Z, about 59 minutes after its prompt began. The parent independently reran the final formatted tree: 236 tests passed in 83.57 seconds; Ruff passed. This establishes the recorded suite result, not acceptance of every requirement. See the separate acceptance review for contract defects and remaining gaps.

Local retained records were inspected after completion:

- ACP journal `~/.acpx/sessions/6ba948fd-88c1-493e-82b5-e642af99559c.stream.ndjson`: exactly one initialize, one session/load and one session/prompt in the retained journal, plus one completed turn reported by the investigator. The journal does not cover original session creation.
- Pi transcript `~/.pi/agent/sessions/--Users-james-workspace-dixson3-momotron--/2026-11-15T00-31-52-578Z_01a1dc9e-1f02-7079-8020-b69972ae7844.jsonl`: one user message, 177 assistant messages, 200 tool results and zero compaction entries. Parent independently counted these entries.
- First response reported totalTokens 46,873; final response reported 412,176, including 410,576 cache-read tokens. These are recorded provider usage figures, not independently measured model context or billed cost.
- The investigator located a connection close at 01:38:09Z, after completion; it does not explain earlier repeated reorientation. An internal Pi header ID differs from its filename/ACP ID; the cause is unestablished.

The observed run already used one persistent session. There is no recorded restart or Pi compaction corresponding to the repeated “pasted transcript” statements. Those statements should therefore not be treated as evidence of restart. Provider-side transformation and model behavior remain possible explanations, but this investigation did not establish causation.

Revised hypothesis: bounded group/role session reuse may reduce repeated setup across tasks, but persistence alone is insufficient and can accumulate a large history. Compare per-attempt sessions, unbounded group persistence and bounded group persistence with verified checkpoint handoffs. Record actual load/new/compaction events, context usage, verified milestone latency and repeated reads; do not infer session lifecycle from model prose.

