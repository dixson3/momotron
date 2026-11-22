---
type: Architecture
okf_spec: MOMOTRON-DOC
description: Architecture decisions for portable planning, execution, supervision and review in Momotron.
---
# Momotron architecture decisions

Momotron runs a plan from files that can move with the work. The default YAML runner keeps its execution state in the plan bundle. The optional PIM runner uses a separate EDN workspace and delegates scheduling and state to PIM. Both give a worker an attempt-specific packet and evaluate the submitted result against acceptance checks. The authority for each decision depends on the backend.

## ADR-001 — Keep the contract traceable to executable evidence

Requirements: REQ-MOMO-001, REQ-MOMO-012, REQ-MOMO-013

The requirement IDs on these records also identify pytest markers. A coverage check associates the active set with tests. For a behavior claim, inspect the assertions and the configuration under which they ran. For example, relocation tests remove access to the original sources, installation tests run the installed skill and compare the two Python entry points, and end-to-end tests drive planning and review through separate CLI processes. Browser tests save, reload and re-render feedback. A fake adapter can establish receipt and recovery behavior. Live provider behavior requires separate evidence.

A reproducible handoff identifies the target and its baseline, the revision under test, commands, results, skips, limitations and outstanding operator decisions. Test success grants no publishing or rollout authority. [Coverage tests](../tests/test_coverage.py) · [Installation tests](../tests/test_installation.py) · [Lifecycle tests](../tests/test_e2e.py) · [Comment persistence tests](../tests/test_comments.py)

## ADR-002 — Distribute one skill tree and one Python runtime

Requirements: REQ-MOMO-002, REQ-MOMO-011

The installer can copy `skills/momotron/` alone. That directory holds the PEP 723 entry script, Python modules, generic role prompts, process catalog, schemas, templates and render assets. The wheel packages the same implementation and resources for the `momotron` console entry point. Resource lookup starts at the installed module. Python 3.12+ and PyYAML support the default CLI. Diagram provisioning and the native PIM binding have separate dependencies.

Installing the CLI, registering the skill with a harness, and initializing a project are distinct operations. The skill guides dispatch, submit, resume and human handoff. Process definitions own lifecycle order and process-specific prompts so a project can change its workflow without editing the skill. [Package configuration](../pyproject.toml) · [Skill guide](../skills/momotron/SKILL.md) · [Skill tests](../tests/test_skill.py)

## ADR-003 — Resolve configuration before freezing local process definitions

Requirements: REQ-MOMO-003, REQ-MOMO-004

Configuration resolves in ascending precedence from built-ins through user and project files to CLI overrides. `config show` exposes the supplying tier. A process entry replaces the whole entry with that ID. To compose processes, give a wrapper its own ID and reference its children. Resolve local paths relative to their owning configuration. The project root comes from `--project`, the Git root or the working directory. The default plans root is `Momotron/`. Loaders check input keys, types, duplicate YAML keys and graph structure. The version-1 equality check also accepts `true` and `1.0`.

`freeze` copies the transitive product and review process closure, including prompts and scripts, into `processes/` and records per-file SHA-256 digests in `closure.yaml`. Frozen execution reads those copies. Its definition digest covers `plan.yaml`, `plan-assets/` and `processes/`. Reviews, comments, logs, ledger updates and planning rounds can accumulate without invalidating approval. Validation checks pinned files and path containment. Machine-specific working directories are logical bindings recorded separately and can be rebound after relocation. The cache is disposable. [Bundle implementation](../skills/momotron/scripts/momotron_lib/bundle.py) · [Configuration tests](../tests/test_config.py) · [Relocation tests](../tests/test_portability.py)

## ADR-004 — Expand process instances into a finite execution graph

Requirements: REQ-MOMO-005

A process step binds typed parameters and expands between its instance start and end. Qualified IDs give repeated instances separate state. Supported elements are start, end, task, subprocess, exclusive gateway and human gate. Validation rejects recursive references, cycles, disconnected nodes, invalid outcome edges and ambiguous mixtures of conditional and external dependencies.

An exclusive selection disables the other arms. A node with only inactive inputs is skipped. A join waits for all active predecessors, so a common successor executes once. A declared outcome can end its path without an outgoing edge. Ready nodes follow declaration order, then ID. A retry creates another attempt of the same task within its rework budget. Human waits and external effects have separate recovery rules. [Graph implementation](../skills/momotron/scripts/momotron_lib/graph.py) · [Process tests](../tests/test_processes.py)

## ADR-005 — Commit attempts before dispatch and validate decisions in the runner

Requirements: REQ-MOMO-006, REQ-MOMO-007

For YAML execution, `execution/state.json` owns runs, attempts, receipts, decisions, gates and approvals. A writer locks `execution/.lock`, rereads state, checks any expected revision and commits by fsync and atomic replacement, including a directory fsync. Packets and results have immutable blob references. Readiness and status are derived. A claim persists before dispatch so a second claimant sees the existing attempt. After a crash, resume uses adapter evidence to reconcile the attempt. An ambiguous external effect blocks for human recovery.

`run` coordinates in the foreground and returns a JSON result at completion, a handoff, outstanding work or a human boundary. Product work requires current approval. Otherwise an active review takes precedence over a planning round. Each packet carries identity, dependencies, bindings, checks and a `write_scope` from which worker instructions and adapter prompts are rendered. Scope describes permissions in a trusted workspace. OS-level confinement belongs to the calling environment.

Submission records a typed result and runs the configured checks. The rules controller proposes acceptance or retry. An agent controller can propose a typed decision through the same runner path. The runner checks identity, digest, checks, declared outcomes and budgets before applying a decision. Exhausted rework blocks for recovery. Human gates require an explicit actor supplied by the harness. The first product claim locks the definition digest. A changed definition then requires a successor with provenance, fresh state and fresh approval. [Ledger tests](../tests/test_ledger.py) · [Runner tests](../tests/test_runner.py)

## ADR-006 — Give planning workflow and candidate separate identities

Requirements: REQ-MOMO-004, REQ-MOMO-007, REQ-MOMO-014

`plan start` can begin with an objective. It freezes planning and revision processes into `planning/workflow/` and binds each planning run to that workflow digest. The candidate has its own numbered revision, digest and provenance. Process selection and revision budgets are fixed at start. `--request` captures literal text and `--request-file` reads a file. Planning bindings come from frozen executor working directories and explicit declarations, allowing investigation before a product definition exists. A missing recorded directory requires rebinding. A startup error can follow the first ledger write, so inspect planning status before retrying.

A staging task drafts in its attempt directory. Submit freezes and validates a copy against current process configuration, so drafting a new candidate after relocation can still require the original custom sources. A runner-owned publish operation checks the accepted stage's base revision and the current definition for drift. It records a prepared intent and digest-checked old and new copies before replacing definition members. Recovery commits a matching result or rolls forward a recognizable mixture. Unrecognized contents preserve the evidence and block for a human. Publication takes the publish lock before the ledger lock. `freeze` shares the publish lock but releases the ledger read lock before replacing the closure. Run it separately from a first product claim. Planning graph validation checks stage and publish ancestry, which alone does not establish that every selected path traverses them.

Open questions block acceptance until a human answers. Later planning and review packets carry the answers. `review-candidate` waits for a digest-bound review with recorded human authorization. A revision request starts a separate acyclic revision run while budget remains. A rejection or exhausted budget awaits the operator. Cancelling the lifecycle also cancels its bound review. Only a human approval at the designated review gate followed by review completion grants product approval. A unique root gate offering `approve` can supply the designation. Ambiguous gates fail closed. The manual `new` → `freeze` → `review start` → `approve` path uses the same review authority.

**Proportionate review.** Review prompts classify findings as `BLOCKING`, `NONBLOCKING` or `DEFERRED`. A blocking finding identifies the requirement, reproducible failure, consequence, evidence and minimum fix. Only blocking findings route `revise`. A deferred finding names the later check. After a simplification, one fresh review decides whether it passes or needs an operator decision. This is review policy expressed in prompts. [Planning implementation](../skills/momotron/scripts/momotron_lib/planning.py) · [Publication and recovery tests](../tests/test_planning_safety.py) · [Planning input tests](../tests/test_planning_inputs.py) · [Review policy tests](../tests/test_review_policy.py)

## ADR-007 — Keep adapter sessions subordinate to durable attempts

Requirements: REQ-MOMO-008, REQ-MOMO-017

`current` hands the packet to the caller. `command` substitutes whole argv elements and launches with a timeout. `acpx` launches a named session in the background and records a receipt. Each adapter returns work through the attempt result contract. Runner-owned planning operations execute internally. For independent review, `current` relies on the calling harness to provide a fresh conversation and `command` relies on its configured launcher.

acpx defaults to a fresh session per attempt. Names derive from bundle UID and location, group, role and generation. Requested model or config values must be advertised and acknowledged on reread before dispatch. Receipts retain observed native IDs. A replaced or missing session cannot be cancelled by name. PID signalling requires a matching local process group and start-time fingerprint.

Opt-in persistent and bounded group policies serialize work within a group and role. Bounded groups require a task-count limit because usage can be unavailable. Review and independent acpx work use fresh sessions. Rotation occurs on the next dispatch and starts a new generation with a ledger-derived handoff. An unresolved interruption requires human recovery. Handoff hash comparison currently uses inline progress evidence only. [Adapter tests](../tests/test_adapters.py) · [acpx identity tests](../tests/test_acpx_sessions.py) · [Session policy tests](../tests/test_session_policy.py)

## ADR-008 — Observe progress separately from execution control

Requirements: REQ-MOMO-015, REQ-MOMO-016, REQ-MOMO-018, REQ-MOMO-019

Progress records distinguish three clocks. Heartbeats establish liveness. Worker milestones and check reports establish asserted progress. A runner-observed artifact hash or passing submission checks can advance verified progress. A hash establishes the observed bytes. Acceptance still requires a decision. The ledger serializes events against a running attempt and checks sequence and optional digest. Payloads are bounded and credential patterns redacted. Older events move to immutable blobs. Replay detection uses inline records and recent event IDs, so it cannot recognize every archived event or counted heartbeat.

`supervise run` takes a fenced lease for bounded foreground ticks. Health uses elapsed time since progress and subsequent evidence of liveness. Silence or a suspect clock yields `unknown`. The default policy reports. The active policy can request a checkpoint or escalate to a human. Execution, cancellation, recovery and approval stay with their existing actors. `status` presents the source and age of progress along with session identity, available usage and lease state.

The optional advisor runs only on explicit invocation. A successful probe requires valid backend output and absence of specific requested file, shell and launch effects. Its fingerprint covers argv and environment names. The temporary working directory and reduced environment provide limited isolation. Worker text may still contain paths. Rules-only supervision remains available on probe or backend failure. Proposals are validated against the packet revision and lease in a transaction. Cancel becomes a human escalation and rotation takes effect on a later dispatch. The advisor reserves a call before invoking the backend, but concurrent passes can read the same prior count. [Progress tests](../tests/test_progress.py) · [Supervisor tests](../tests/test_supervisor.py) · [Advisor tests](../tests/test_controller_supervision.py)

## ADR-009 — Account for trial authorization, time and prompts explicitly

Requirements: REQ-MOMO-019

Trial activation records operator gate evidence and limits in the ledger. The evaluator reserves each prompt before sending, records active and suspended intervals and reports costs when a monetary limit applies. Reservations survive failures. Ordinary adapter dispatch does not reserve automatically. A child-decision request records a wait for the evaluator to implement. The resolver compares the requested and supplied digests. The evaluator must check the current child definition, apply the actual gate and manage suspension and resumption. Actor strings record the caller's assertion of authority.

The manifest distinguishes a recorded failure, complete successful evidence and inconclusive evidence. A trial result and rollout authorization are separate decisions. Repair successors retain predecessor history. A third repair requires explicit re-scope evidence. [Trial implementation](../skills/momotron/scripts/momotron_lib/trial.py) · [Trial tests](../tests/test_trial_harness.py) · [Supervision CLI tests](../tests/test_supervision_cli.py)

## ADR-010 — Project graphs into portable HTML and persist comments in the page

Requirements: REQ-MOMO-009, REQ-MOMO-010

`render` takes validated topology and ledger status as inputs. A Mermaid dependency overview and BPMN process views place product work first, with planning, revision and review shown separately when available. Each process instance has its own view. Collapsed subprocess shapes open nested panels. Canonical node and edge IDs connect the diagram to execution state, keyboard-accessible details and comment targets. Human gates appear as user tasks. Display-only routes and terminals carry synthetic identities. The graph remains authoritative for active-path joins.

`diagrams setup` provisions the optional native rendering tools. A build uses them offline, caches SVG by source and renderer identity, rejects active or external SVG content, namespaces fragment references and overlays current state. Rendering escapes text, restricts links and runs no bundle scripts. The resulting HTML embeds SVG, downloadable diagram sources and interaction code. Reading it requires no renderer. A render failure preserves the existing page.

`serve` supplies the write path for a static page. Comment saves require a loopback server, launch token, matching Host and Origin, a size-limited body and current comments revision. The server acknowledges after atomic replacement. A stale save conflicts. Re-rendering preserves the embedded comments and marks missing targets as orphaned. `feedback import` snapshots them into `reviews/` with source provenance. [Render tests](../tests/test_render.py) · [Native diagram tests](../tests/test_native_diagrams.py) · [Comment tests](../tests/test_comments.py)

## ADR-011 — Delegate EDN scheduling and state to PIM through its document API

Requirements: REQ-MOMO-003, REQ-MOMO-005, REQ-MOMO-006, REQ-MOMO-007, REQ-MOMO-008

YAML is the default. `backend=pim` enables the separate `pim` workspace execution verbs. PIM's native Python binding validates and instantiates EDN, computes dependency readiness, routes process occurrences and owns process attempts and their retry budgets. Momotron builds packets, binds parameters, dispatches current-session or script work, runs checks and reports outcomes through `doc_*`. Plan-task attempts and their bounded retries are Momotron records stored in PIM. `pim convert` emits EDN for the supported subset and reports gaps. Planning, human review and approval, command/acpx dispatch, session reuse and supervision use the YAML path.

Frontier-checked writes reject stale coordination decisions. A plan step records its assignee and links a process invocation to its run. The holder can resume work with the same attempt ID. Distinct concurrent CLI workers need distinct claimants because separate invocations otherwise share a workspace claimant. Submission reconstructs executor checks, parameters and canonical attempt paths from PIM state. Editing a packet cannot redirect checks or results. `--as-holder` explicitly selects the holder recorded by PIM.

Takeover is an operator action. A plan-task takeover abandons the old attempt. A process takeover fails the old occurrence attempt and can exhaust its PIM retry budget. Status exposes orphan or abandoned runs when run creation and invocation recording diverge. `pim freeze` calls the binding for each instance in sequence and records the resulting workspace mode. Frozen resume depends on the binding producing the database files expected by the workspace. This differs from pinning the definition files in a YAML bundle. [PIM runtime](../skills/momotron/scripts/momotron_lib/pim_backend.py) · [Coordination tests](../tests/test_pim_coordination.py) · [Submission authority tests](../tests/test_pim_submit_contract.py) · [Backend parity tests](../tests/test_pim_parity.py)

The graph runtime (`momotron graph`, opt-in) keeps an issue-app plan in `.momotron/plans/<plan>/` and gives each run one pim Ladybug store. Starting a run checks the published pim capability manifest first, then validates the plan and mounts the pinned revision and its processes into the new store. It also records the input digests and tool versions. Resume reopens the same store. Only an explicit rerun creates another run and store. [Graph runtime](graph-runtime.md) · [Layout module](../skills/momotron/scripts/momotron_lib/graph_layout.py) · [Layout tests](../tests/test_graph_layout.py)

Graph process steps resolve tool ids only against the bundled registry in `skills/momotron/tools/`. The registry entry and script digests are pinned at run start, and a step whose tool, arguments or digest does not verify is refused before its occurrence is claimed. Tools run as uv PEP 723 scripts with structured argv. A write tool checks its postcondition before applying, so a replayed attempt changes nothing. Every outcome is submitted with pim attempt identity and a result digest, and pim acknowledges an identical replay without writing. [Tool steps](../skills/momotron/scripts/momotron_lib/graph_tools.py) · [Tool tests](../tests/test_graph_tools.py)
