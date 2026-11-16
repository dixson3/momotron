---
type: Handoff
okf_spec: MOMOTRON-DOC
description: Current implementation handoff for Momotron 0.1.0, with accepted execution and explicit limits.
---
# Implementation handoff

As of **2026-11-15**, Momotron 0.1.0 implements configurable planning, durable review and
execution, structured progress, deterministic supervision, optional acpx session reuse,
advisory proposals and live-trial accounting. The application was committed and pushed to
`origin/main` as `fdd1768`. This documentation reconciliation records newly identified gaps;
it does not change the accepted runtime implementation.

## Execution outcome

The final successor, `Momotron/supervised-execution-repair-2`, is ledger-completed. Its probe
repair and fresh independent final acceptance passed. The operator chose to skip live evaluation,
which also skipped rollout. Earlier acceptance failures remain in the predecessor bundles.

Verification: **390 tests passed and Ruff was clean**, including four installation tests.
See [current validation and implementation limits](validation/current-state.md) for the exact
scope, evidence and source-review findings. Local acceptance is not live-provider certification.

The external progress monitor used during development is disabled. Momotron itself installs no
monitoring daemon or schedule. No plan node remains running in the completed successor.

## Installation state

In the development checkout, `uv sync` provides an editable CLI in `.venv`. The skill source is
under `skills/momotron/`; the development session used that source directly. At inspection,
there was no separate Momotron skill in the usual user or project agent-discovery directories,
and no user-wide `uv tool` installation. These are machine observations, not repository defaults.

Use the [README installation choices](../README.md#install) to install the skill for an agent or
the CLI across projects. A project-local skills install was exercised in the test suite's
disposable sandbox; that does not install the skill for this user's normal sessions.

## Operating the runner

Use `status` to inspect, then `run` to advance. With the current adapter, execute the returned
packet, submit its result and run again. With acpx, run again to collect a completed background
result. A live process and a reviewer PASS are not equivalent to an accepted ledger transition.
Use `resume` for suspected interruptions; human recovery resolves ambiguous effects.

Default sessions are fresh per attempt for acpx. Group reuse is opt-in. The current adapter
uses the caller's conversation, so the calling harness must provide fresh independent reviewers.
The advisor stays rules-only without an accepted probe and must be backed by independently
restricted tools: the probe itself is not a sandbox.

## Remaining work and boundaries

The [validation report](validation/current-state.md) records implementation gaps including freeze
concurrency, planning branch validation, progress replay, archived handoff proofs, advisor packet
redaction/call accounting and live-trial integration. These are explicit follow-ups, not completed
repairs. Do not freeze concurrently with execution transitions. Keep custom process sources
available when drafting new candidates after relocation.

Live comparative testing, power-loss durability and current Python 3.12 coverage remain
unestablished. There is no authorization in this handoff to perform live trials, enable rollout,
install user-wide tools or publish to PyPI.

## Historical records

The original bootstrap came from yoshiko-flow plan `plan-074-james-dixson-b204eb`; its tracker
and beads remain outside this repository's runtime. The [bootstrap validation](validation/bootstrap.md)
and [configurable-planning validation](validation/configurable-planning.md) preserve their original
scope and counts. Their statements about an unborn branch or uncommitted code describe those
historical snapshots and are superseded by this handoff.
