# Feasibility and contract review

Decision requested: approve the six issues in [plan.edn](plan.edn) for implementation in the pim repository. Both proposals live here for joint review. This document records design evidence, not an execution result.

## What exists

Assessment used Momotron `789b31a`, sibling pim `e26aad7`, installed `pim 0.1.0` and `acpx 0.22.0`. Source references below are relative to the pim checkout. The installed skill's SQLite/TOML introduction predates the current EDN document and Ladybug store commands.

| Question | Finding and evidence |
|---|---|
| Can a plan be an issue graph? | Yes. `crates/pim-document/tests/fixtures/valid/issue-plan.edn` models a plan as a root epic, child work and directed prerequisites. `file:` addresses EDN documents. Document commands also accept filesystem paths. |
| Can the same process run twice? | Yes. `doc run-start` twice on one instantiated `research-process.edn` produced distinct runs with distinct first `research/retrieve` occurrences. Runs already provide the isolation wanted from wisps. The missing operation binds the right run to the right caller, parameters and generation. |
| Can a controller drive it? | Yes. A frozen Ladybug store accepted `run start`; `run ready`, `claim`, `complete` and `fail` expose activation and attempt control. Task properties carry executor and check data. Exclusive gateways read predecessor `outputs.route`. See `docs/tutorial/process.md`, `apps/process.app.edn` and `crates/pim-app/src/process.rs`. |
| Can it settle review findings in a cycle? | Task failure supports bounded retries. Editing `docs/tutorial/publication.edn` so `revise` returns to `inspect` caused `doc validate` to return `process_cycle_unsupported`. A failed attempt can exhaust its retries and leave a running process with no actionable work. A bounded child round with a recorded decision and an exception end supplies the missing semantics. |
| Can a hook enforce closure? | `examples/calculator/demo.py` links an issue gate to an external run and explicitly resolves it. On a fresh issue fixture, `doc ready` omitted `decide`, but `doc close` closed both `decide` and its epic `e1` while prerequisite `research` was open. Containment, eligibility to start, and permission to close are separate contracts. |
| Can we capture policy and evidence? | Yes. The guidance app recalls active scoped rules and supports supersession. The provenance app records claims, sources and evidence. See `docs/tutorial/guidance.md` and `docs/tutorial/provenance.md`. A typed policy selector, its precedence, the exact selected rules and artifact verification belong to Momotron. |
| Can we archive the whole store? | `graph export file:…` produced EDN. Import into a fresh store and re-export produced the same SHA-256. With the original physical identity still registered, the restored store refused a live `run show` with `duplicate_identity`. Restoring under fresh owner state and runtime directories recovered the original run ID, `running` status and actionable `research/retrieve`. Support isolated inspection and define a supported same-host restore or fork path before advertising concurrent writable copies. Artifact bytes need their own manifest. |

## Scope of the pim change

Use one persistent store with issue, process, guidance and provenance namespaces. Keep definitions immutable by digest. An invocation adds a run of the existing definition, its caller, typed inputs and expected outputs. Whole-journal import is for restore. Loading a reusable definition into an already active plan needs additive, namespaced semantics. Try the existing lowering APIs first. Implement the smallest public operation satisfying the mount contract. Avoid a second formula interpreter.

Define a guarded completion operation independent of start readiness. Close succeeds only if the expected owner revision still matches, the current hook set is sealed, required children have closed, and every required invocation succeeded on this revision with accepted evidence. Registering zero hooks is an explicit policy result. Use one atomic boundary for validation and close. Reopening or revising the subject starts a new generation. Late completions remain visible as historical evidence. Document raw administrative writes as outside validated guarantees.

## Review dispositions

An independent review of both issue graphs found four changes required before implementation. Both plans now bind an invocation by owner, hook and generation, with immutable digest and inputs. Hook selection precedes dispatch and closes against a sealed requirement set. The pim deliverable publishes a versioned capability manifest the Momotron binding must verify. Worker submission carries an explicit attempt identity and digest so a lost acknowledgement can be replayed safely. The archive probe added a fifth acceptance condition covering duplicate physical identities.

## Verification boundary

Both proposed definitions can be validated and instantiated with the existing issue app. Descriptive acceptance fields state future tests. They do not implement the proposed cross-app semantics. These probes exercised the CLI and inspected the Python adapter source. Binding parity, concurrent crash recovery, live ACPX execution and same-host writable restore remain implementation tests.
