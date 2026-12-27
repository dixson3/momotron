# RFC 2 · Port the proven orchestrator to Rust and embed PIM

**Proposed for review** · [Python reference](./independent-controller-proposal.md) · [Controller port #78](https://github.com/dixson3/momotron/issues/78) · [Service port #79](https://github.com/dixson3/momotron/issues/79)

## Direction and scope

First complete and prove the Python controller and supervisor in [#49](https://github.com/dixson3/momotron/issues/49). The Rust port inherits their operational behavior, CLI contracts, acceptance thresholds and failure fixtures. Embed PIM for local execution. Preserve Momorun, acpx and the existing deterministic tools. Keep Python available to finish pinned runs and as a rollback path during migration.

Treat the diagram below as the eventual architecture. This RFC delivers the Rust controller and local service. The [provider and integration RFC](./pim-bpim-convergence.md) follows their qualification. The Rig worker is a later experiment after OKF delivery. No model library or credentials should be required to recover a run or perform a guarded close.

## What the experiment established

I built an isolated Rust 2024 executable against [PIM `98a48af`](https://github.com/dixson3/pim/tree/98a48af550f51aee5c66c7ef9280d3328e76fdf9/crates/pim-embed) and [Rig 0.47.2](https://github.com/0xPlaygrounds/rig/tree/681638ff4d5d9dc84b115568947da9396a055a5c/crates/rig-agent). The test used Rust 1.101.0, `pim-embed` with default features disabled and an optional `rig-agent` with default features disabled. It worked offline after dependency resolution. Both builds used copies of published graphs from [Momotron `5794b65`](https://github.com/dixson3/momotron/tree/5794b65bb5892e77c85565fadc7448a9530690f0).

| Check | PIM only | PIM and Rig |
| --- | --- | --- |
| [#66 graph](../.momotron/plans/okf-read/runs/20261226-01/graph.edn) import, read and export | Byte-identical | Byte-identical |
| [#67 graph](../.momotron/plans/okf-sync/runs/20261226-01/graph.edn) import, read and export | Byte-identical | Byte-identical |
| Serialize and restore a new `AgentRun`, advance to its first model call | — | Passed |
| Distinct packages in the normal dependency graph, including the test executable | 59 | 142 |

The restored store IDs matched the published `run.json` values. PIM advertised `pim-plan-contract` v3 and all eight capabilities [required by Momotron](../skills/momotron/scripts/momotron_lib/graph_layout.py), including version 2 invocation, attempt identity and guarded close. The experiment used `graph_import_value`, `Pim::open`, `store_identity`, `read_session` and `graph_export_value`. Package counts come from `cargo tree -e normal` with duplicate name/version pairs removed. They describe this minimal build only.

This verifies library compatibility and graph round trips. It leaves live scheduling, Ladybug, full archive verification, service recovery, provider calls, bpim interoperability and performance unmeasured. The Rig test did not send a prompt. A checkpoint taken after a tool changes files is a separate test.

## Proposed component boundaries

```mermaid
flowchart TD
    UI[CLI, Momorun or operator UI] --> S[Optional Rust supervisor]
    UI -->|direct launch| C[Per-run Rust controller]
    S -->|monitor and recover| C
    C -->|one authority per run| A{Run binding}
    A -->|local| P[pim-embed]
    P --> E[(EDN or optional Ladybug)]
    A -->|shared| B[Typed bpim client]
    B -->|authenticated protocol| V[bpim service]
    V --> D[(PostgreSQL)]
    C -->|one assigned attempt| W{Worker adapter}
    W --> X[Existing acpx coding worker]
    W --> R[Optional Rig model worker]
    C --> T[Registered deterministic tools]
```

Use the same execution library behind `momotron run`, detached execution and supervised launches. Start with one OS process per active run so a hung adapter or native store call can be isolated. The supervisor can be another mode of the same binary. Tokio handles timers, process I/O, cancellation requests and bounded concurrency. A dedicated blocking thread can own each local PIM handle and receive bounded requests. `Pim` is `Send` and not `Sync`. Keep EDN read sessions short and refresh them after writes. A caller timeout on blocking work does not prove the operation stopped. Reconcile an unknown outcome before allowing another writer.

### Local PIM

Use the [public embedding API](https://github.com/dixson3/pim/blob/98a48af550f51aee5c66c7ef9280d3328e76fdf9/crates/pim-embed/README.md) and its document and namespace operations. Pin the PIM source revision and check the [consumer contract](https://github.com/dixson3/pim/blob/98a48af550f51aee5c66c7ef9280d3328e76fdf9/docs/adr/0020-consumer-contract.md) at launch. Keep the EDN-only build small. Qualify the Ladybug owner, engine distribution and recovery separately before promising backend parity.

Today [Momotron already uses a native binding](./pim-backend.md) in-process. Direct Rust removes Python extension discovery, interpreter compatibility and binding-specific glue from the ported path. It retains PIM's store locks, capability checks, snapshot invalidation, version compatibility and recovery semantics. JSON-shaped operations still need validation. Measure startup and per-step latency before predicting a speedup.

### Shared bpim

The [current bpim prototype](https://github.com/dixson3/bpim/blob/0cb9a485c19b732ae6b90f9b0f463567088bb5ab/README.md) is a Python HTTP service backed by PostgreSQL. It has dedicated workflow operations and limited BDP Core coverage. There is no equivalent of `pim-embed` for bpim today. A Rust client can own the connection, typed requests and recovery. The provider must still authenticate principals, recheck eligibility, fence claims and commit evidence and outcomes together. Direct SQL would bypass those guarantees.

Bind a shared run to one provider, Casefile, revision, generation and acquisition. Never mirror a second writable graph locally. Keep local execution evidence and an outbox for exact request replay. If a response is lost, look up the receipt or replay the same authorized request with the same key. If authority is uncertain, pause. A local process lease cannot extend a remote acquisition.

Use [PIM #126](https://github.com/dixson3/pim/issues/126) for common behavioral fixtures and [bpim #7](https://github.com/dixson3/bpim/issues/7) for the versioned remote contract. Share behavior at the level of claim, invocation, acceptance, intervention and close. Avoid forcing a remote transaction into a series of local-style read and write calls. The [current fixture adaptation](https://github.com/dixson3/bpim/blob/0cb9a485c19b732ae6b90f9b0f463567088bb5ab/docs/issue-3-definitions.md#momotron-adaptation) dropped result validation and output projection. Require the original [story trial](https://github.com/dixson3/bpim/issues/5) to pass, or refuse unsupported workflows before starting. Embedding a future Rust bpim provider would require its own authority and isolation review.

### Rig and existing workers

[Rig](https://www.rig.rs/) provides model clients, streaming, structured extraction and tool interfaces. Its [agent run protocol](https://github.com/0xPlaygrounds/rig/blob/681638ff4d5d9dc84b115568947da9396a055a5c/crates/rig-agent/README.md#the-run-protocol) can pause for a model or tool call and serialize the conversation. That is useful for a bounded reviewer or a research agent. Keeping an acpx adapter preserves existing Pi sessions, skills, tool behavior and model selection while the controller changes.

| Question | Owner |
| --- | --- |
| Which plan task may run, and who may close it? | PIM or the qualified bpim provider |
| Is a worker alive, and may we redispatch it? | Momotron controller under the current authority |
| What model step or tool call does this agent need next? | Rig inside one assigned attempt |
| May this tool change the workspace? | Momotron policy, human gates and the guarded tool executor |

Persist a Rig checkpoint privately under the attempt with its version and input digest. Checkpoints can contain full conversations and raw provider responses. Rig advises same-version resume. Keep secrets and raw checkpoints out of published archives. Require an operation key and postcondition for external effects. Disable provider-hosted side effects where Momotron cannot enforce policy. Keep the provider retry budget visible to Momotron. An interrupted model loop cannot grant a task retry, an approval or permission to repeat a write.

## Trade-offs and implementation order

| Choice | Main gain | Main cost |
| --- | --- | --- |
| Deterministic Python controller | Fastest route to closing #14 and #15 using current handlers and fixtures | Retains Python installation, native binding and process packaging |
| Rust supervisor driving existing Python verbs | Tests independent recovery early with low semantic change | Two runtimes and a process protocol. Repeated CLI calls still reopen stores. Give this bridge a retirement test. |
| Rust controller with embedded PIM | One native execution implementation, direct store access, typed lifecycle and process ownership | Port and maintain policy, evidence, secrets handling, OKF gates, receipt compatibility and publishing. Native builds and release matrices become project obligations. |
| Optional Rig worker | Direct model access, structured results and resumable model steps | Provider credentials, larger dependency graph, checkpoint compatibility and a second worker integration to qualify |

1. **Freeze the reference.** Start after #49 and [PIM #126](https://github.com/dixson3/pim/issues/126). Use the Python proof commit and run IDs. Approve comparison thresholds before measuring performance. Keep EDN and Ladybug store support explicit in each build.
2. **Port one controller in #78.** Starting with a Python-validated plan, run the original plan-task through embedded PIM with a scripted worker, then acpx. Use disposable stores, one writer per copy. Kill the controller after the result arrives and after acceptance. Require one prompt for a recoverable attempt, one accepted digest, guarded closure and offline verification by the Python CLI. The graph round trips above remain regression fixtures.
3. **Complete the service port in #79.** Share the execution library across direct and supervised entry points. Preserve the register, suspend, resume, drain, stop and operator contracts. Compare installation, cold launch, idle memory, step latency, restart time, process inventory and failure outcomes. Exercise both supported backends, negative cases, OKF foreground work, exact reviewed writes and secret handling. Do not silently fall back to another backend.
4. **Qualify the cutover.** Publish a parity matrix, known exclusions and an upgrade rehearsal. Missing evidence, duplicate external effects, bypassed policy or lost capabilities hold the cutover regardless of speed. Roll out to fresh launches. Drain existing Python runs on their pinned runtime. Demonstrate rollback before retiring any entry point. Preserve Python tools that still serve independent workflows.

## Boundary for later work

Begin BDP qualification and the bpim port after the Rust service passes. Validate shared behavior before integrating a provider through [#50](https://github.com/dixson3/momotron/issues/50). Resume the remaining [OKF program](https://github.com/dixson3/momotron/issues/68) after integration. Only then evaluate [Rig #80](https://github.com/dixson3/momotron/issues/80) with a bounded read-only assignment, a pinned same-version checkpoint and a matched acpx baseline.
