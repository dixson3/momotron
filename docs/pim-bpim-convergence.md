# RFC 3 · Combine PIM and bpim functionality for Momotron

**Proposed for review** · [Program order](https://github.com/dixson3/momotron/issues/54) · [Rust orchestrator prerequisite](https://github.com/dixson3/momotron/issues/79) · [PIM contract and implementation](https://github.com/dixson3/pim/issues/128)

## Decision requested

After the independent Python service has proven its behavior and the Rust orchestrator has matched it with embedded PIM, qualify the existing bpim service against the Beads Protocol (BDP). Port the qualified provider to Rust. Consolidate the execution semantics PIM and bpim have in common. Then connect Momotron to that implementation and verify the original user story.

The target is one execution contract with a local and a shared deployment. Keep the choice of repository, package layout and amount of shared implementation open until the provider tests show which responsibilities can safely move. Preserve the alternatives and unresolved decisions in [PIM #125](https://github.com/dixson3/pim/issues/125) and [PIM #110](https://github.com/dixson3/pim/issues/110).

## Why the order matters

The [bpim prototype](https://github.com/dixson3/bpim/blob/0cb9a485c19b732ae6b90f9b0f463567088bb5ab/README.md) supports a subset of BDP reads and separate workflow operations. Its [adapted task](https://github.com/dixson3/bpim/blob/0cb9a485c19b732ae6b90f9b0f463567088bb5ab/docs/issue-3-definitions.md#momotron-adaptation) drops both the original result schema and the output projection. A successful run of that adaptation cannot establish that Momotron's normal task works. Porting it without a conformance baseline risks preserving those gaps and making their origin harder to identify.

The provider and the orchestrator have independent acceptance tests. A conformant BDP implementation may still lack the Casefile operations Momotron needs. A working Casefile client can also depend on private operations that a standard BDP client cannot use. Report both results and keep [Gas City compatibility](https://github.com/dixson3/bpim/issues/8) a third qualification.

## Delivery gates

| Deliverable | Evidence required to advance |
| --- | --- |
| [bpim #6](https://github.com/dixson3/bpim/issues/6) and [#7](https://github.com/dixson3/bpim/issues/7) | Pin the [BDP baseline](https://github.com/dixson3/bdp/tree/8d9cab6765af898f67e88cd91fd2e09aa3767eaa) and publish tests covering every mandatory and advertised capability against the actual service. Separately qualify discovery, access control, generation fences, replay and restore for the Casefile extension. Report exclusions and fork-specific behavior. |
| [bpim #9](https://github.com/dixson3/bpim/issues/9) | Run those same tests against the Rust provider and PostgreSQL. Rehearse migration, rollback, lost responses, stale acquisitions and retrieval of previously sealed evidence. Keep the reference server available for comparison. |
| [PIM #128](https://github.com/dixson3/pim/issues/128) | Implement a shared Rust contract and reusable rules. Publish an ADR locating the enforcement of each invariant. Run the [consumer fixtures](https://github.com/dixson3/pim/issues/126) against local and shared providers. Resolve any failure of a required operation before enabling the integration. |
| [Momotron #50](https://github.com/dixson3/momotron/issues/50) | Select and persist one authoritative provider per run. Exercise the normal plan, process, intervention, acceptance and publication paths. Show that a client cannot silently switch providers or weaken a required guard. |
| [bpim #5](https://github.com/dixson3/bpim/issues/5) | Repeat the full story through the released integration against a real PostgreSQL deployment, including amendment, interrupted acceptance, cleanup, restoration on a fresh deployment and independent inspection. Publish the trial result and unresolved gaps. |

## Where the functionality belongs

| Responsibility | Common behavior | Deployment-specific enforcement |
| --- | --- | --- |
| Process semantics | Plan revision, invocation, attempt, schema, output projection and guarded close | Local PIM uses its public embedding API. The shared provider checks the same rules within the authorized transaction. |
| Identity and ownership | Stable case and run identities, generation checks, result digest and conflict outcome | Local leases protect the checkout. The remote provider authenticates the principal and verifies the live acquisition and team scope. |
| Recovery | Exact request replay, stale result refusal and inspectable receipts | Reconcile EDN or Ladybug through PIM. Query or replay an authenticated remote operation using its original key. |
| Evidence | References, hashes, redaction, provenance and offline inspection | Shared cases also require access controls, selective export and verified restoration into a fresh generation. |
| Orchestration | Momotron chooses the next legal action, dispatches workers and reports operator decisions | A local supervisor cannot grant remote approval, renew expired authority by itself or change the case's provider. |

Share validation, data types and conformance tests first. Extract common Rust behavior where local and shared guarantees agree. Keep an atomic remote claim or acceptance as one operation even if a local adapter implements the same outcome differently. Preserve the [Casefile requirements](https://github.com/dixson3/pim/issues/102) for isolation, independent handoff and external waits. No part of this program requires combining repository histories or allowing a client to modify provider tables directly.

## Failure to rehearse

A worker submits the correct result, the provider commits it, and the reply is lost. A replacement controller opens the same case after a human has approved a newer revision.

1. Locate the original request using its case, revision, generation, acquisition, attempt and operation key. Verify the evidence digest and accepted outcome. Replay only the exact original request when the provider permits it.
2. Retain the result under its original revision. A conflicting payload fails. A stale holder cannot complete the new revision or satisfy its review gate.
3. Prove one accepted result, no repeat of the external effect and an inspectable history of the old and new decisions. If the provider is unavailable, pause with durable pending evidence. Keep local caches read-only for the affected operation.
4. Restore a sealed copy in a disposable deployment. Verify that the original credentials cannot claim work in the restored generation and that the evidence survives deletion of the checkout.

## Release and next work

Record the conformance reports, exact releases, migration procedure, rollback rehearsal and comparison results in the linked issues. Use new runs for a change of provider. Keep old runs bound to their original store and compatible runtime. If the proposed common implementation cannot preserve an invariant, stop adoption and record the specific design decision still needed.

Keep the existing OKF support from [#66](https://github.com/dixson3/momotron/issues/66) and [#67](https://github.com/dixson3/momotron/issues/67) working throughout. After the integration trial passes, resume [the nine OKF workflows](https://github.com/dixson3/momotron/issues/68) with [exploration](https://github.com/dixson3/momotron/issues/70) and [checks](https://github.com/dixson3/momotron/issues/72). Evaluate [Rig](https://github.com/dixson3/momotron/issues/80) only after that program passes its installed walkthrough. This order is a delivery priority. Local OKF use must remain independent of bpim and Rig.
