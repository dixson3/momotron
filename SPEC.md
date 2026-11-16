---
type: Specification
okf_spec: MOMOTRON-DOC
description: Normative requirements for momotron, a portable planning skill with durable bundle-local process execution.
---
# momotron specification

**Version:** 0.1.0 · **Status:** implemented; local acceptance passed, conformance gaps recorded below; live trials not certified · **Requirement IDs are stable.**

momotron is one installable agent skill plus a uv-managed Python CLI. It authors portable
plan bundles, runs a configurable review cycle, and executes plans as finite process graphs
whose state lives inside the bundle. The architecture rationale is in
[docs/architecture.md](docs/architecture.md); the on-disk profiles are in
[docs/okf-profile.md](docs/okf-profile.md); the requirement → test mapping is in
[docs/requirements-matrix.md](docs/requirements-matrix.md).

Keywords *shall*, *shall not* and *may* are normative. Each clause carries an ID of the form
`REQ-MOMO-NNN.x`; tests associate with the parent ID through the pytest marker
`@pytest.mark.req("REQ-MOMO-NNN")`. A coverage test fails if any requirement below has no
associated test. Requirement-marker coverage proves association, not complete satisfaction of
every clause. The conformance notes below distinguish the implemented behavior from these
normative requirements.

## Conformance and trust boundaries

The 2026-11-15 local acceptance ran 390 tests with clean Ruff; the implementation's final
independent acceptance passed. Live evaluation and rollout were explicitly skipped. These
results do not establish live-provider behavior, universal capability isolation or complete
conformance. [Current validation](docs/validation/current-state.md) records the evidence and gaps.

The CLI operates in a trusted local workspace. Human actor names record authorization supplied
by the calling harness; they are not authenticated identities. Filesystem write access and
backend tool restrictions remain operator responsibilities. A capability probe tests selected
operations; it is not an operating-system sandbox.

Known implementation gaps, retained against the requirements rather than waived:

| Requirement | Current limitation |
| :-- | :-- |
| 003.d | Equality-based version validation accepts Boolean `true` and numeric `1.0` as version 1. |
| 004.f / 014 | New candidate staging re-resolves product/review dependencies from configuration; continued drafting after relocation can still need original process sources. |
| 014.a1 | Planning state can be committed before binding validation or request capture finishes; startup errors require status inspection. |
| 014.b | Composition validation checks for an ancestor, not a required stage/publish operation on every selected path. |
| 014.c1 | Static review found a `freeze` lock-check/replacement window against a concurrent product claim; do not freeze concurrently with execution transitions. |
| 015.b | Replay lookup omits counted heartbeats and archived events; event-ID deduplication retains only the latest 200 IDs. |
| 017.c | Handoff verification consults inline verified events, not archived proof records. |
| 018.a | Worker event text can carry paths into the advisor packet; credential-pattern redaction is not general path removal. |
| 018.d | Concurrent advisor passes can overwrite the call counter from a stale pre-transaction read. |
| 019.b | Trial APIs record requests and decisions; evaluator integration must suspend work, record timing, reserve every send and apply the actual child gate. The resolver compares supplied/requested digests, not the child's current definition. |

These are source-review findings; they are not newly repaired or reclassified as complete by
this documentation update. More specific evidence and retained follow-ups are in the validation
report.

## REQ-MOMO-001 — Bootstrap contract

The bootstrap shall record the explicit target origin/baseline and establish the versioned
target SPEC, OKF profiles and requirement matrix before implementation.

- **.a** `docs/validation/target-binding.md` records origin, visibility, baseline commit or
  unborn state and cleanliness, written before any implementation file.
- **.b** This SPEC, `docs/architecture.md`, `docs/okf-profile.md` and
  `docs/requirements-matrix.md` exist and cover the current requirement set (001–019).
- **.c** Every requirement in this SPEC has at least one associated test (coverage gate).

## REQ-MOMO-002 — Distribution

The project shall distribute a self-contained momotron skill and uv/uvx Python entry points,
with MIT attribution and no Rust or beads runtime dependency.

- **.a** Every runtime file (entry script, Python package, agent prompts, schemas, templates,
  process catalog, rendering assets) lies under `skills/momotron/`. Code resolves assets
  relative to its own module location, never the CWD or a machine path.
- **.b** `skills/momotron/scripts/momotron.py` declares PEP 723 inline dependencies and runs
  with `uv run <skill>/scripts/momotron.py`. The root `pyproject.toml` packages the same
  files (no duplicate implementation) and exposes a `momotron` console script usable with
  `uvx --from <checkout-or-git-url> momotron`.
- **.c** The supported interpreter floor is Python 3.12. `LICENSE` is MIT, copyright 2026
  James Dixson.
- **.d** No runtime file invokes or imports Rust tooling, `yf`, `bd`/beads, or yoshiko-flow.

## REQ-MOMO-003 — Configuration and schemas

Configuration and schema loading shall enforce the declared precedence, root defaults,
provenance and strict input/graph validation.

- **.a** Precedence, lowest to highest: built-in defaults → user config
  (`$XDG_CONFIG_HOME/momotron/config.json`, else `~/.config/momotron/config.json`) → project
  `.momotron/config.json` → CLI `--set key=value` overrides. Scalars merge by precedence;
  `processes` entries replace whole entries by process ID.
- **.b** `config show` reports every resolved key with the tier that supplied it, including
  each process entry.
- **.c** The project root is `--project` if given, else the Git top-level, else the CWD.
  The default plans root is `Momotron/`. Relative roots in project config resolve against
  the project root; relative process paths in user config resolve against the user config
  directory. Absolute plans roots are honoured verbatim.
- **.d** Unknown keys, wrong types, unsupported `schema_version` values and duplicate YAML
  mapping keys fail with a message naming the file and key path.
- **.e** `init` creates `.momotron/config.json`, `.momotron/processes/`,
  `.momotron/templates/` and a `.momotron/.gitignore` ignoring `cache/`. The cache is
  disposable: no ledger, approval or review is ever stored there.
- **.f** Process references are catalog IDs, local filesystem paths or inline definitions;
  URLs are rejected.
- **.g** Planning keys: `planning_process` (default `planning`), `revision_process` (default
  `planning-revision`) and `max_revision_rounds` (0–20, default 3) select the planning
  workflow through the same precedence; they are read only when planning starts.

## REQ-MOMO-004 — Portable bundles and approval binding

Plan bundles shall preserve context, references, reviews and complete pinned process assets
across relocation, with approval bound to current definition content.

- **.a** `new` creates an OKF bundle: `index.md`, `log.md`, `plan.yaml`, `context.md`,
  `references/`, `reviews/`, `plan-assets/`. `index.md` lists only members that exist.
- **.b** `freeze` copies the complete transitive closure of every referenced process
  (definition, agent prompts, scripts, assets) into `processes/<id>/` and writes
  `processes/closure.yaml` recording each process's version, source tier and per-file
  SHA-256. After freezing, loading a plan never consults config or the catalog.
- **.c** The **definition digest** is SHA-256 over `plan.yaml`, `plan-assets/**` and
  `processes/**`. State, timestamps, comments, reviews, evidence and `planning/**` are
  excluded.
- **.d** `validate` fails when a frozen file's digest differs from `closure.yaml`
  (tamper detection) or a bundle path escapes the bundle (including via symlink).
- **.e** An approval records the definition digest and review-process digest. Any later
  change to the definition digest makes the approval stale; a stale approval authorizes
  nothing.
- **.f** A bundle copied to another directory or machine, with the original project config,
  user config and cache absent, validates, reports status and resumes execution unchanged.
  Machine paths are supplied at execution as `--bind <logical>=<path>` and recorded as
  observations, never written into `plan.yaml`.
- **.g** A planning workflow is frozen separately into `planning/workflow/` with its own
  `closure.yaml` (same per-file digests) and **workflow digest** (all files under
  `planning/workflow/`). `validate` reports tampering there as `closure-tampered`.

## REQ-MOMO-005 — Process model

Processes shall implement the declared finite control-flow subset, instance namespaces,
selected-path joins and bounded rework; built-in research/review processes shall be
replaceable.

- **.a** Supported node types: `start`, `end`, `task` (executor `agent`, `script`, or — in
  planning processes only — `builtin`), `subprocess`, `gateway` (exclusive) and `gate`
  (human). Anything else fails validation.
- **.b** A gateway declares finite named `outcomes` and at most one `default`; every outgoing
  edge names a declared outcome. An unmatched outcome with no default fails the node.
- **.c** A node with several incoming edges is an all-required join over its **active**
  predecessors. An edge is inactive only when its source is a gateway whose recorded selection
  differs, or its source is skipped. A node whose incoming edges are all inactive is
  `skipped`; a common successor reachable from the selected arm runs exactly once.
- **.d** Validation rejects: duplicate IDs, dangling edges or dependencies, nodes unreachable
  from start or unable to reach end, a process without exactly one `start` and one `end`,
  cycles, recursive subprocess references, a gateway outgoing edge without a declared outcome
  (or a non-branching edge with one), and an **ambiguous mixed join**: a node that is
  conditional on a gateway (reachable from some but not all of its outcomes that have edges)
  with a predecessor lying outside that gateway's conditional arms.
- **.d2** An outcome with no outgoing edge ends that path: when selected, nodes reachable only
  through other outcomes are skipped. A review run approves only if a human selects `approve`
  at its **designated approval gate** (REQ-MOMO-014.g) and its `end` node is reached; any other
  human selection at that gate ends the run `rejected`; a run that ends without reaching it is
  `revision-required`.
- **.e** Bounded rework is the only repetition: a task's `rework.max_cycles` (default 1, at
  most 20) bounds controller `retry` decisions. Each cycle is a new attempt with a stable ID
  `<run>:<node>#<n>`. Exhaustion blocks the node until a human gate decision.
- **.f** A plan step of type `process` expands its frozen process with instance-qualified IDs
  `<step>/<node>` (recursively for subprocesses), typed parameter bindings validated against
  the process's declared parameters, the step's dependencies attached to the instance start,
  and its dependents attached to the instance end. Repeated instances have separate state.
- **.g** The catalog ships `planning-review` and `research` as OKF process bundles. A project
  or user process with the same ID replaces the catalog entry. A replacement review process
  must contain at least one human `gate`; validation rejects a review process without one.
  The catalog also ships the planning components of REQ-MOMO-014.h.

## REQ-MOMO-006 — Durable ledger

Execution state shall persist transactionally in the bundle with serialized writes, revision
checks, stable attempts, durable receipts and explicit ambiguous-outcome recovery.

- **.a** `execution/state.json` is the only authoritative mutable execution store: revision
  counter, approvals, review and product runs, node states, attempts, dispatch receipts,
  decisions, gate decisions and the planning lifecycle (`planning`). Packets and results are
  immutable files referenced by digest. `log.md` and status views are projections.
- **.b** Every mutation runs under an exclusive `fcntl` lock on `execution/.lock`, re-reads
  state, checks an optional expected revision, writes a temp file, fsyncs it, atomically
  replaces `state.json` and fsyncs the directory. A stale expected revision fails with
  `revision-conflict` and writes nothing.
- **.c** Node states: `pending`, `running`, `awaiting-decision`, `succeeded`, `failed`,
  `blocked`, `cancelled`, `skipped`; `ready` is derived, never stored.
- **.d** A claim persists the attempt before any dispatch. Two concurrent claimers of one node
  produce exactly one attempt.
- **.e** `resume` marks every `running` attempt `interrupted` and its node `blocked`, unless
  the adapter receipt proves a terminal outcome (a result file exists and validates). An
  interrupted attempt is never retried automatically; only `recover` with a human actor
  records `retry`, `fail` or `accept-with-evidence`.
- **.f** Symlinks inside `execution/` that escape the bundle are rejected.
- **.g** The ledger `schema_version` is 2. A version-1 ledger is upgraded explicitly on read:
  it gains `planning: null` and `migrated_from: 1`; approvals, runs and attempts are kept
  unchanged and never reinterpreted (a legacy approval stays bound to its recorded digest).
  The next write records the upgrade event. Other versions fail with `ledger-version`.

## REQ-MOMO-007 — Runner and control decisions

The runner shall mediate step selection and typed controller decisions, enforce human gates
and preapproval eligibility, and prohibit mutation of started execution definitions.

- **.a** Verbs: `ready`, `next`, `claim`, `submit`, `decide`, `gate`, `resume`, `recover`,
  `run`, and `plan` (REQ-MOMO-014). Each emits one JSON envelope with `result` ∈ {`work-ready`, `blocked-human`,
  `in-progress`, `completed`, `failed`, `ok`, `error`} and exit codes 0 completed/ok,
  10 work-ready, 11 blocked-human, 12 in-progress, 1 failed, 2 error.
- **.b** Ready nodes are ordered by declaration order, then ID. `next` emits a context packet
  without claiming.
- **.c** A worker result is typed (`status`, `summary`, `outputs`, `artifacts`); a script's
  exit 0 without a valid result file never completes a node. Results for an unknown, stale
  or already-decided attempt are rejected without progress.
- **.c1** Every packet carries `write_scope`: `allowed` destinations (always its own
  `result_path` and `artifact_dir/`; `candidate_dir/` for a staging node; `references/` and
  `reviews/` per `allowed_operations`; the working directory for `edit-working-dir`) and
  `protected` paths (live `plan.yaml`, `plan-assets/`, `processes/`, `planning/`, the ledger,
  blobs and every other attempt) that stay read-only even inside an allowed directory. The
  packet `instructions`, its rendered `permissions` text and every adapter's outer prompt
  derive from this one structure; none grants broad `execution/` write access. Packets also
  carry the recorded `bindings`.
- **.d** A controller decision is typed: `accept`, `retry`, `block`, `fail` or
  `choose:<outcome>`, with `reason` and `evidence`. The runner verifies attempt ID, expected
  revision, current definition digest, configured acceptance checks, declared outcomes and
  rework budget before applying it. Re-submitting an applied decision is idempotent.
- **.e** Human gates resolve only through `gate --actor <human>` (or `approve`). Worker results
  and controller decisions cannot resolve a gate.
- **.f** Before approval only planning and review runs execute; product claims fail with
  `not-approved`. The eligible run is the product run (current approval), else the active
  review run, else the active planning round. Review-phase script tasks must run with `cwd: bundle`. The operator starts
  a review run explicitly (`review start --actor`), binding it to the current candidate digest
  and review-process digest and superseding older review runs; a run whose candidate digest
  is no longer current is superseded and authorizes nothing. Review runs per bundle are
  bounded by `max_review_cycles` (default 5); exceeding it requires `--extend` by a human.
- **.f2** A review run that reaches `end` with a human `approve` at its designated approval
  gate records the approval (`authority: designated-gate`, the gate, and the candidate
  revision when planning is active) and creates the product run. Rework exhaustion blocks the node; only a human
  `recover` (`retry` or `fail`) unblocks it.
- **.g** The first product claim locks the definition digest. Any later definition change
  makes every execution verb fail closed with `definition-changed`. Amendment is `successor`,
  which creates a new bundle with a new ID, a provenance reference to the prior run, copied
  definition and fresh execution state requiring fresh review and approval.
- **.h** Completion is derived: every node terminal (`succeeded` or `skipped`), all gates
  resolved, and the approval digest equal to the current definition digest.

## REQ-MOMO-008 — Adapters

Execution adapters shall support current-session handoff, generic fresh sessions and optional
acpx background operation using the same context/result contract and durable recovery.

- **.a** Every adapter consumes the same context packet: objective, run/node/attempt and
  definition IDs, role prompt, description and assets, dependency outputs, bound working
  directory, acceptance checks, allowed operations, result path and result schema. Packets
  never contain credentials or environment values.
- **.b** `current`: `run` stops with `work-ready` and the packet path; the session submits.
- **.c** `command`: launches a configured argv (placeholders `{packet}`, `{result}`,
  `{cwd}`, `{artifacts}`, `{prompt}` — the path of `prompt.txt`, the same outer prompt the
  acpx adapter sends — substituted as whole elements, never via a shell) with a finite timeout, then reads
  the result file. Script tasks use the same mechanism with an explicit env allowlist.
- **.d** `acpx`: probes `acpx --version`; launches one named session per attempt in the
  background; records a receipt (session name, pid, log path) before reporting launch;
  supports `status` and `cancel`. A missing `acpx` fails with an actionable message.
- **.d1** Session identity (`sessions.py`). The acpx session name hashes the bundle uid
  (random, created once in the ledger `identity`), the bundle location, group, role and
  generation, so two bundles sharing a working directory, a relocated copy, or attempt IDs
  that sanitize identically never share a session. The default policy is `fresh-per-attempt`
  (group = the attempt, generation 1); no reuse is enabled. The receipt records `identity`,
  `effective` policy with `config_source` provenance, and the `native` IDs acpx reports
  (`acpx_record_id`, `acp_session_id`, current model, advertised option IDs) — or
  `{"available": false}`, never fabricated. Optional `acpx.model` / `acpx.config` are
  validated against the session's advertised options, applied with `acpx set`, and re-read;
  only an acknowledged value lets the prompt run. Unadvertised, rejected, unacknowledged or
  unverifiable selections fail the attempt before any prompt (`model-unadvertised`,
  `selection-rejected`, `selection-unacknowledged`, `selection-unverifiable`,
  `model-control-unsupported`, `config-unadvertised`, `config-value-unadvertised`); there is
  no fallback to a default model. Without a requested model the agent default is recorded as
  `effective_model` and not claimed acknowledged. `status` and `cancel` re-read the session:
  `verified` / `unverified` sessions are addressed; a `replaced` (different ACP ID) or
  `missing` session is reported and never cancelled by name. At launch the receipt records a
  process fingerprint (process group and start time). `probe`, `status` and `cancel` trust a
  pid only when the receipt was recorded on this host and the live process still leads its
  group with the recorded start time; `cancel` then signals that group. A foreign, relocated,
  fingerprint-less, mismatched (reused pid) or unreadable receipt is never signalled
  (`signalled: false` with `signal_reason`; the attempt is still interrupted) and `status`
  reports `process_alive: null` with `process_check`; an exited process reports `false`.
- **.e** A crash between launch and receipt commit is an ambiguous dispatch requiring human
  `recover`. Timeouts never imply safe retry.
- **.f** Herdr is documented as a future adapter; no code depends on it.

## REQ-MOMO-009 — HTML rendering

HTML renderers shall provide portable plan views and clickable process diagrams matching
validated topology, with safe content handling and accessible details.

- **.a** `render` writes a single self-contained `plan.html` (inline CSS, JS, SVG; no network
  references). The product dependency overview and product workflow come first. With planning
  state a secondary section adds planning status (rounds, candidate revisions, questions) and
  one figure each for the planning and revision workflows, followed by the review workflow;
  revision rounds are separate runs and are never drawn as a graph cycle. Each figure shows one
  top-to-bottom view per process instance; child instances are collapsed subprocess shapes that
  open keyboard-accessible nested panels, revealed before a hidden node is focused.
- **.b** Each execution-graph node is an SVG element with `id="node-<escaped id>"`,
  `role="button"`, `tabindex="0"` and an accessible label; activating it shows a details panel.
  Canonical edges annotated in the SVG equal the execution graph edges; extra routing shapes
  introduced solely for BPMN notation have no executable-node or canonical-edge identity.
  Each canonical node and edge appears in exactly one view. Display-only elements (collapsed
  subprocesses, routing helpers, terminal paths, notes) are marked `data-synthetic` and are
  never details, ledger or comment targets.
- **.c** Status overlays reflect the ledger. All text is HTML-escaped; asset links are
  bundle-relative and never `javascript:` or absolute URLs.
- **.d** Rendering never executes project or process scripts.
- **.e** A Mermaid dependency overview and bpmn-js process views shall be rendered at build
  time into inline SVG. BPMN source includes explicit DI layout. Human gates project as user
  tasks, with display-only exclusive routing helpers only where two or more outcome paths are
  displayed. Declared outcomes without a successor end in display-only terminals with accurate
  wording; they add nothing to the graph or ledger. Canonical node/edge
  annotations match the execution graph; renderer helpers do not become execution nodes.
  Each view's embedded source is downloadable. BPMN files are non-executable views, not accepted input
  to the runner; selected-path joins retain REQ-MOMO-005 semantics.
- **.f** `diagrams setup` explicitly provisions the optional renderer, preferring compatible
  installed packages and Chrome. Exact tested package versions are selected; `diagrams status`
  reports the saved configuration. Rendering never downloads dependencies. Missing setup or
  invalid SVG identity fails before replacing existing HTML. Cache contents are disposable.
- **.g** Inline SVG rejects active content and external resources, namespaces renderer IDs and
  fragment references per diagram, preserves bpmn.io attribution and binds trusted interaction
  code to stable Momotron IDs. Native library scripts are not shipped in the exported page.

## REQ-MOMO-010 — Persistent comments

Each successful comment Save shall atomically persist feedback into the served HTML on disk,
preserving comments across reload/re-render and rejecting stale or unauthorized writes.

- **.a** Comments live in an embedded `<script type="application/json"
  id="momotron-comments">` block; `<`, `>` and `&` are `\u`-escaped.
- **.b** `serve` binds `127.0.0.1`, generates a random per-launch token, and accepts
  `POST /api/comments` only with that token, a matching `Origin` and `Host`, a JSON body
  under 64 KiB, and the current comments revision. It acknowledges only after an atomic
  disk replace. A stale revision returns 409 and changes nothing.
- **.c** Re-render preserves comments by ID; comments whose target no longer exists are kept
  and shown as orphaned.
- **.d** Opened via `file://`, the page states that saving requires `momotron serve`.
- **.e** `feedback import` snapshots comments into `reviews/` tagged with the HTML digest
  and comment IDs; it never edits `plan.yaml`.

## REQ-MOMO-011 — Skill guidance

One installed skill shall guide the planning lifecycle and configurable review processes
using its own runtime, with documented setup, resume and customization.

- **.a** `skills/momotron/SKILL.md` is a thin guide: start/resume planning, dispatch packets,
  submit results, hand human decisions to the operator, approve and execute — invoking only
  `scripts/momotron.py` relative to the skill. Sequencing lives in processes, not the skill.
  The manual new/freeze/review/approve workflow remains documented.
- **.b** Generic role prompts under `skills/momotron/agents/` are `worker`, `controller` and
  `reviewer`; the legacy role names `conformance-reviewer` and `red-team-reviewer` resolve to
  `reviewer`. Lifecycle-specific prompts (scope, investigation, drafting, revision, red-team,
  revision request) live in the process bundles that use them.
- **.c** README documents install, run, resume, process customization, target binding and
  limitations.

## REQ-MOMO-012 — Certification

Certification shall exercise actual sandbox installation and uvx invocation, offline
relocation, review/research execution, recovery and browser persistence; live-adapter gaps
shall remain explicit.

- **.a** Tests install the skill with the real `npx skills add <checkout> --skill momotron`
  into an isolated HOME and run the installed copy without the checkout.
- **.b** Tests run `uvx --from <checkout> momotron` and compare its output with `uv run`.
- **.c** An end-to-end test drives review rejection, revision, fresh review, approval, a
  research subprocess, a fresh-session resume, an interrupted background run and relocation.
  A second drives the planning lifecycle through the CLI as separate processes: objective-only
  start, a durable question, scope gate, staged draft, publication, human review start,
  revision round, authorized review, designated approval and product completion.
- **.d** `docs/validation/bootstrap.md` records commands, versions, counts and explicit skips.

## REQ-MOMO-013 — Handoff

Handoff shall report separate source/target revisions, validation evidence, supported
behavior, limitations and outstanding publishing authorization.

- **.a** `docs/handoff.md` records both repository revisions (or the uncommitted state), the
  validation evidence, supported operations, installation examples, limitations and pending
  authorizations.

## REQ-MOMO-014 — Planning execution

Planning shall run as a first-class, configurable process on the runner — with a frozen
workflow identity distinct from candidate revisions, controlled candidate publication,
durable human questions, review handoff with bounded revision rounds and explicitly
designated human approval — while preserving the manual workflow.

- **.a** `plan start <bundle> --actor <human>` (creating the bundle from `--objective` when it
  does not exist) needs no complete plan: it freezes the planning workflow (REQ-MOMO-004.g),
  records objective, parameters and optional standing review authorization, and creates
  planning round 1. A planning run binds the workflow digest, never the definition digest, so
  candidate revisions never invalidate planning attempts; a changed workflow fails planning
  verbs with `workflow-changed`. Planning starts once per bundle (`planning-exists`).
- **.a1** `--request` is always literal text, stored byte-for-byte in `references/request.md`
  (no path probing, newline or Unicode normalization); `--request-file <path>` is the only
  file form, and passing both is `argument-conflict`. Compatibility: `--request <existing
  path>` formerly read that file; it is now stored literally with a `warnings` entry naming
  `--request-file`. Unreadable files and over-long text return JSON error envelopes.
- **.a2** Planning bindings exist before any product plan: the logical `executor.cwd` names
  of the frozen planning and revision workflows plus names declared with `plan start
  --planning-binding`. `--bind name=path` (on `plan start` or `run`) accepts a name declared
  there or in the product plan's `bindings`; one logical name is one location in every phase
  (no per-phase collision). `bundle` and `process` are reserved; duplicate names in one call
  are rejected; a path must be an existing directory. A later binding of a name replaces its
  recorded location and keeps other names. Names derive from frozen state, so they survive
  publication, resume and relocation; a recorded path that is not a directory on the current
  machine fails `binding-stale` until rebound — never guessed.
- **.b** A planning process (`kind: planning`) may contain `candidate: stage` agent nodes and
  `builtin` executors (`publish-candidate`, `review-candidate`), which are invalid in review
  and product graphs; planning processes cannot be plan steps or the review process. Every
  publish must follow a staging node and every review-candidate a publish (typed composition).
- **.c** A staging attempt drafts only into `execution/attempts/<id>/candidate/` (seeded from
  the current definition). On submit the runner validates a frozen copy (`validated/`); a
  failure is a failing `candidate-valid` acceptance check. `publish-candidate` is runner-owned
  and serialized: it publishes only an accepted, validated stage whose base revision equals
  the current candidate revision and only while the definition on disk equals the recorded
  candidate (else the node blocks with `stale-candidate` or `definition-drift`). It records a
  prepared intent with `new/` and `old/` copies under `planning/publications/` before
  replacing definition members, then commits revision N+1 with provenance. After a crash,
  `run`/`resume` commit when the disk equals the staged digest, roll forward when every member
  matches its old or new copy, and otherwise record a conflict that blocks the node for human
  `recover`. `plan adopt` records a manual edit as a candidate revision.
- **.c1** Publication exclusion and durability. Lock order: `execution/.publish.lock` (held by
  publish, publication recovery and `freeze`) is always taken before the ledger lock, never
  while holding it. While a prepared intent exists (`publish-pending`) or an interrupted
  publication awaits human reconciliation (`publication-conflict`), every definition-sensitive
  transition refuses inside its own ledger transaction: review start, claim, gate, product
  approval, review/product submit and decide, recovery of other attempts, publish, `revise`,
  `adopt`, `cancel` and `freeze`. The intent records per-member `old`/`new` digests; both
  copies are fsynced and verified against them before the intent is written (else the node
  blocks `staged-tampered` or `backup-damaged`). A file member is replaced by one atomic
  rename; a directory member by verified temp copy → move aside → install → drop old, with a
  directory fsync after each rename. Recovery resolves `.<member>.pubtmp`/`.pubold`
  intermediates only against recorded digests, then commits or rolls forward exactly once;
  any unresolvable member, or a damaged staged copy, records a conflict that `run` reports
  `blocked-human` and preserves the intermediates. `plan cancel`, `revise` and `adopt` check
  the exclusion before any ledger or definition change (adopt also before validating the
  mixed definition). The conflict lifts only by human `recover --action retry|fail` of the
  publish attempt (`accept-with-evidence` is refused), normally after restoring the preserved
  `old/` copy, which the error message names. Tests kill
  real processes at each boundary; that does not certify power-loss durability, which depends
  on the filesystem honouring fsync.
- **.d** `review-candidate` starts a review run bound to the published candidate (candidate
  revision and digest) and the frozen review closure — only under recorded human
  authorization (`plan start --authorize-review` or `plan authorize`); otherwise the round
  waits `blocked-human` and a human `review start` binds to the ready node. The review outcome
  returns to the planning attempt as `approved`, `revision-requested` or `rejected`; a
  superseded review is retried within the node's rework budget. Review-cycle bounds of
  REQ-MOMO-007.f still apply.
- **.e** A round ends when its run completes. `revision-requested` starts the next round as a
  new planning run of `revision_process` (prefix `revision/`) while `max_revision_rounds` plus
  human extensions remain, else planning becomes `revision-exhausted`. `rejected`, `stopped`
  (e.g. scope not approved) and `candidate-ready` (no review step) never start a round
  automatically: a human uses `plan revise`; `plan extend` adds rounds; `plan cancel` stops.
  Cancel also cancels every active review bound to an attempt of this lifecycle (its running
  and submitted attempts become `abandoned`, so late results, decisions, gates and approval
  are refused) and closes its open questions (`question-cancelled`). A standalone review not
  bound to the lifecycle is untouched; a later review is a new explicit human action.
  The budget lives in the ledger and survives restart. Graphs stay acyclic.
- **.f** A planning result's `outputs.questions` records durable open questions. While any is
  open the rules controller blocks the node and `accept` is refused; only `plan answer --actor
  <human>` answers, releasing the node to re-run; every planning and review packet carries
  questions and answers in `planning.questions`. Agent-supplied answers are ignored.
- **.g** Only the review process's **designated approval gate** grants product approval: the
  process's `approval_gate`, or — when undeclared — its single root-level gate offering
  `approve`; freezing rejects an ambiguous review process (`approval-gate-ambiguous`). Scope
  and other gates, planning completion, workers and controllers never record approval.
  Planning ends when an approval becomes current, and `plan start`, publication, `revise` and
  `adopt` refuse once approved or locked; REQ-MOMO-007.g is unchanged.
- **.g1** Review findings are proportionate. Review roles classify each concern as
  `BLOCKING` (a credible correctness or safety failure, stated with the requirement at risk, a
  reproducible failure, consequence, evidence and minimum fix), `NONBLOCKING` or `DEFERRED` (to a
  named later check). Only BLOCKING concerns route `revise`; a pass may keep the others open.
  Reviewers weigh verification cost against risk and against independent checks, and do not
  block on evidence-format edge cases, speculative forged evidence or style alone. After a
  simplification one fresh review decides; if it cannot pass, the operator chooses rather than
  another automatic cycle. Real safety failures are never waived.
- **.h** The catalog ships reusable planning components — `planning-scope`,
  `planning-investigate`, `planning-draft`, `planning-review-handoff` — and the roots
  `planning`, `planning-revision` and `planning-with-research` (the `research` process before
  drafting). Projects replace a component by ID or select another root by config; a wrapper
  must use a distinct ID from any process it references (`recursive-subprocess` otherwise).
  Examples of both live under `skills/momotron/examples/`.
- **.i** `status`, `plan status`, `ready`, `next`, `run` and `resume` report the phase
  (`planning`, `review`, `product`), round, candidate revision, review outcome, remaining
  rounds, open questions and the human action awaited.

## REQ-MOMO-015 — Structured attempt progress

The runner shall record worker progress as ordered, validated events bound to a running
attempt, keeping observed liveness, worker assertions and runner-verified milestones distinct.

- **.a** `momotron progress emit <bundle> --attempt <id> --kind <kind> --seq <n> [--data <json>]
  [--event-id <id>] [--definition-digest <d>]` records one event; `progress show` returns a
  bounded view. Kinds: `heartbeat`, `milestone`, `check-result`, `question`, `blocker`,
  `checkpoint`. Workers never write the ledger; each event is one ledger transaction.
- **.b** Identity and order: only a `running` attempt of an active run accepts events
  (`progress-stale-attempt` otherwise, including cancelled/interrupted attempts); a supplied
  definition digest must match the run's (`progress-wrong-identity`). Sequence numbers start at
  1: `last+1` appends; a repeated sequence with identical content or a repeated event ID is an
  idempotent no-op; a repeated sequence with other content is `progress-stale`; a jump is
  `progress-gap`. Concurrent emitters are serialized by the ledger lock.
- **.c** Data fields are allowlisted (`message`, `name`, `artifact`, `log`, `argv`, `exit_code`,
  `passed`), type-checked, at most 4096 bytes, strings truncated to 500 characters, and
  credential-like substrings redacted (`progress-invalid` otherwise; schema
  `schemas/progress-event.schema.json`).
- **.d** Clocks: every accepted event updates `liveness`; heartbeats are counted, not stored.
  Non-heartbeat events update `asserted` (claims only; a `passed: true` claim is not
  verification). `verified` advances only when the runner hashes an `artifact` inside the
  attempt's `artifact_dir`, or when its own acceptance checks pass at `submit`.
- **.e** Events never change a definition digest, node state, decision or approval. At most 200
  events stay inline; older ones move to an immutable blob linked from `archives`. A
  non-authoritative `progress.json` projection beside the packet is rebuilt after each event.

## REQ-MOMO-016 — Deterministic foreground supervision

The runner shall provide an explicit, bounded foreground supervisor that observes attempts and
reports health without acquiring execution, decision or recovery authority.

- **.a** `momotron supervise run <bundle> [--owner] [--ticks] [--interval] [--policy
  observe|act]` runs in the foreground for a bounded number of ticks; `supervise stop` requests a
  stop (consumed by the loop that honors it; the next `run` resumes); `supervise status` shows the
  lease, health, reports and actions. No daemon, cron or service is installed.
- **.b** Health per active attempt is `healthy`, `quiet`, `stalled`, `blocked` or `unknown`,
  computed from REQ-MOMO-015 telemetry with an injectable clock and configurable budgets
  (`quiet_after`, `stall_after`, `attempt_seconds`). Process liveness alone is not progress;
  missing telemetry, a clock moving backwards or a jump beyond `max_gap` yields `unknown`, never
  `stalled`. `stalled` requires liveness reported after the last progress.
- **.c** One ownership lease with a fencing token: a live lease refuses other owners
  (`supervisor-busy`); an expired lease is taken over with a higher token, and actions or ticks
  carrying an older token are rejected (`supervisor-fenced`).
- **.d** Actions are `report`, `request-checkpoint` (shown to the worker in `progress show`; a
  queued request is not an interrupt) and `escalate` (ask a human). Each carries an idempotent
  action ID, the lease token and optionally an expected ledger revision. The default `observe`
  policy records reports only. The supervisor never claims, dispatches, cancels, retries,
  decides, recovers or approves; cancellation and recovery remain human verbs, and ambiguous
  effects are never retried automatically.

## REQ-MOMO-017 — Opt-in group/role session policies

Agent steps may opt into sharing an acpx session within a named group and role; the default
remains a fresh session per attempt.

- **.a** `executor.session: {policy, group, max_tasks_per_generation, max_context_tokens}` is
  part of the frozen definition. Policies: `fresh-per-attempt` (default; also used when
  `session` is absent), `persistent-group`, `bounded-group`. A group policy needs `group`;
  `bounded-group` needs a finite `max_tasks_per_generation` because token usage may be unknown.
  `executor.independent: true` cannot be combined with a group policy, and review runs and
  independent steps always run fresh.
- **.b** The group session is keyed by group and role; the role, not the node, is part of the
  key, so a role change starts another session. Dispatch is serialized: a group whose session is
  in use by another running attempt refuses (`session-busy`), and a group containing an
  interrupted attempt refuses until a human `recover`s it (`session-reconcile-required`). Each
  attempt keeps its own packet, result, checks and progress; output for one attempt never
  completes another.
- **.c** A new generation starts when the task limit is reached, reported usage reaches
  `max_context_tokens` (unknown usage never triggers this), the definition digest changed, or the
  recorded session is missing, replaced (different ACP session ID) or belongs to another bundle
  location. Rotation happens only at dispatch of a new task, with a runner-built handoff (accepted
  decisions, checks, artifact sha256s, the worker's last checkpoint claim) stored as a blob and
  `handoff.json`; an artifact whose hash differs from one the runner verified fails the dispatch
  (`session-handoff-unverified`) before any prompt. The group record keeps generation,
  predecessor, reason, handoff link and history.
- **.d** Only the acpx adapter reuses sessions; `current` and `command` dispatch are unaffected.

## REQ-MOMO-018 — Optional advisory controller

A separately configured model backend may advise foreground supervision with proposals; it
never gains execution, decision, recovery or approval authority.

- **.a** `config.advisor: {argv, timeout, max_calls, env}`; `momotron advise probe|run|status`.
  The backend runs in an empty temporary directory with a minimal environment (plus explicitly
  allowlisted variable names); it receives a compact, redacted event packet (REQ-MOMO-015 views
  and supervisor health, no transcripts, no repository, bundle or ledger path) and writes
  `{"proposals": [...]}`, at most 16 KB and 10 proposals.
- **.b** Capability boundary: the advisor is used only after `advise probe` asked the exact
  configured backend (argv and env names fingerprinted) to write a file, run a shell command and
  launch a worker, and observed none of those effects. Absent effects count as denial only if the
  probe completed: exit status 0, no backend error, and parseable `{"proposals": [...]}` output;
  a timeout, crash, non-zero exit, missing or malformed output leaves it uncertified. Otherwise `advise run` reports
  `capability-unavailable` and supervision stays rules-only. Client flags alone are not trusted;
  the probe shows denial only for the attempted operations.
- **.c** Proposals (`wait`, `request-checkpoint`, `ask-human`, `cancel`, `rotate`) carry a
  proposal ID, attempt and expected ledger revision. A pass is applied in one transaction against
  the packet's revision under the REQ-MOMO-016 lease; a changed ledger makes every proposal stale.
  The runner rejects unknown actions or fields, non-running attempts, stale revisions and fenced
  tokens; repeated proposal IDs are idempotent. Proposal, validation and effect are recorded
  together. `cancel` and `ask-human` become escalations for a human (cancellation stays the
  human `adapter cancel`); `rotate` asks the attempt's session group to rotate at its next
  dispatch; `request-checkpoint` is advertised in `progress show`.
- **.d** Calls are reserved in the ledger before running and never refunded (`max_calls`);
  timeouts, missing backends and malformed output record no effect and leave rules-only
  supervision in force. The post-result decision path (`controller: rules|agent`) is unchanged.

## REQ-MOMO-019 — Supervision integration and budgeted live-trial harness

- **.a** `momotron status` adds `supervision`: per running/interrupted attempt the liveness,
  asserted and verified clocks each with their source and age, supervisor health, the adapter
  session identity (name, policy, group, generation) and token usage (`available: false` with a
  reason unless acpx reported it); plus the supervisor lease and trial authorizations.
- **.b** `momotron trial activate|status|reserve|request|decide` (`trial.py`, no model calls)
  keeps `state.trial_authorizations[id]` in the shape of the evidence format: the operator's
  approved `authorize-live` gate evidence copied once (`supervised-live-authorization/1`, limits
  at or below 24 prompts / 2700 s / 600 s per attempt; lower wins), `activated_at`, a fixed
  `deadline`, durable never-refunded prompt `reservations` taken under the ledger lock before each
  send, ordered `active`/`suspended` attempt segments, and `child_decisions`. New reservations stop
  at the prompt limit, the deadline, an attempt's active-time limit, or a monetary limit without
  cost telemetry. A worker may only request a child-gate decision (the parent is suspended); only
  `trial decide --actor <human>` resolves it, refusing stale digests, conflicting repeats and
  expired requests. `write_manifest` derives `prompt_count` and `elapsed_seconds` from the ledger;
  any recorded budget breach or failed run/check yields FAIL; complete successful evidence yields
  PASS, and insufficient evidence without a recorded failure yields INCONCLUSIVE.
  Disposable fixtures are recreated from immutable inputs with a recorded input digest.
- **.c** `momotron successor --repair` counts repair successors along the chain
  (`successor_of.repairs`); more than two needs an explicit human re-scope (`--rescope-actor`,
  `--rescope-evidence`). A successor of a successor keeps the older history under
  `references/predecessor/predecessor/`.

## Living amendment log

| Date | Change | Requirements |
| :-- | :-- | :-- |
| 2026-11-14 | Initial specification landed from bootstrap plan `plan-074-james-dixson-b204eb` before implementation. | REQ-MOMO-001 … 013 |
| 2026-11-14 | Replaced the partial-join clause with the mixed branch/dependency rule from the architecture contract (the former wording rejected well-defined multi-arm merges); added single start/end, outcome-edge rules and edgeless outcomes (.d2). Landed before the graph implementation. | REQ-MOMO-005 |
| 2026-11-14 | Added explicit `review start`, review-cycle bound, review-run supersession, approval→product-run creation and human recovery from rework exhaustion (.f, .f2); agent executors may declare `cwd`. Landed before the runner. | REQ-MOMO-007 |
| 2026-11-15 | Reconciled docs with implementation and final local acceptance: added conformance/trust boundaries, updated current requirement coverage, and clarified trial FAIL/PASS/INCONCLUSIVE terminology. Normative requirements remain in force where gaps are recorded. | REQ-MOMO-001, 003–004, 014–019 |
| 2026-11-15 | Supervision status, budgeted trial harness and bounded repair successors (REQ-MOMO-019). | REQ-MOMO-019 |
| 2026-11-15 | Optional advisory controller with capability probe and validated proposals (REQ-MOMO-018). | REQ-MOMO-018 |
| 2026-11-15 | Opt-in group/role session policies with verified rotation (REQ-MOMO-017). | REQ-MOMO-017 |
| 2026-11-15 | Deterministic foreground supervision (REQ-MOMO-016). | REQ-MOMO-016 |
| 2026-11-15 | Structured progress events (REQ-MOMO-015). | REQ-MOMO-015 |
| 2026-11-15 | Supervised execution repair 1: proportionate review classification and bounded review loop (014.g1); F1-F3 repairs (014.c1, 008.d1); plan bundles excluded from application lint. | REQ-MOMO-008, 014 |
| 2026-11-14 | Supervised execution (`Momotron/supervised-execution`): publication exclusion and durable rename recovery (014.c1), bound-review cancellation (014.e), literal requests (014.a1), planning bindings (014.a2), packet `write_scope` (007.c1), `{prompt}` placeholder (008.c), collision-safe session identity and acknowledged model/config selection (008.d1). | REQ-MOMO-007, 008, 014 |
| 2026-11-14 | Configurable planning (plan `docs/plans/configurable-planning`): added REQ-MOMO-014; planning config keys (003.g); `planning/` excluded from the definition digest and frozen separately (004.c, .g); builtin executor (005.a); designated approval gate and distinct `rejected` outcome (005.d2, 007.f2); ledger schema 2 with explicit v1 upgrade (006.a, .g); `plan` verb and planning-first run precedence (007.a, .f); planning render (009.a); thin skill and consolidated roles (011.a, .b); CLI planning e2e (012.c). | REQ-MOMO-001, 003–007, 009, 011, 012, 014 |
