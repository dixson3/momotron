# Local supervision acceptance, 2026-12-31

The Python reference for [#49](https://github.com/dixson3/momotron/issues/49) is `330aefb7da18cbe02e036d6360fcac913a0a186e`. The original `supervisor/20261230-01` delivery at [revision 51f47c7](../../.momotron/plans/supervisor/plan.edn) closed five tasks. The next worker exited without completion evidence. That execution remains held and unpublished. The continuation preserved its changes and used the existing regression suites plus disposable CLI deliveries. The measurements below come from those deliveries.

## Reproduce the checks

Use Linux, uv 0.14.0, Python 3.13.15, acpx 0.27.4 and [PIM 0.1.0 at 98a48af](https://github.com/dixson3/pim/commit/98a48af550f51aee5c66c7ef9280d3328e76fdf9) with `pim-plan-contract` v3, EDN and Ladybug. Follow the [binding setup](../../README.md#install). Use a disk-backed temporary directory outside the checkout. The [local scripted ACP server](../../tests/scripted_acp.py) requires no provider account.

```sh
export MOMOTRON_PIM_REQUIRE=1
MOMOTRON_TEST_ACPX=$(command -v acpx) || exit 1
export MOMOTRON_TEST_ACPX
uv run --no-project -m tests.test_okf_env
uv run --frozen pytest -q -s tests/test_supervisor_public.py
uv run --frozen pytest -q tests/test_service_*.py tests/test_native_recovery.py \
  tests/test_surviving_dispatch.py tests/test_write_authority.py tests/test_observer_owner.py
```

The [fixed budgets](../../tests/fixtures/supervisor/contract.json) use a one-second qualification poll, five-second probe, 30-second startup, 60-second worker, 90-second caller and 180-second outer limit. The [public test](../../tests/test_supervisor_public.py) registers a running native controller, disconnects its waiting client, terminates the identified controller during dispatch, lets the worker release and restarts the service during persisted backoff. Exactly one replacement must use the original reservation. It must be ready within 60 seconds after both safety and backoff permit replacement.

| Store, run `exec/20261231-01` | Safe reservation | Backoff expires | Ready observed | Completed | Accepted workers |
| --- | ---: | ---: | ---: | ---: | ---: |
| EDN | 1.81 s | 7.14 s | 8.92 s | 15.60 s | 3 |
| Ladybug | 3.66 s | 8.90 s | 11.40 s | 24.56 s | 3 |

Times start at confirmed controller loss. Each run had two native receipts, one charged replacement, three timely releases and three matching pending and acknowledged digests. Neither shutdown reported detached controllers or unknown children. Both runs unregistered, published with drift refusal and verified after relocation without their stores or private adapter homes. An earlier check exposed a changing acpx queue lock in the archive. The index now skips the entire private home and run-local supervision state.

## Two projects and recovery boundaries

In a separate [operator exercise](../local-supervision.md), two projects registered the same `demo/20261231-01` under distinct IDs. Hold the first EDN prompt using the scripted server's `hold-prompt` barrier, wait for Ladybug's first output, then release EDN. Ladybug advanced after 6.94 seconds against a 60-second bound. The slowest cached inspection took 70 ms against a one-second bound. Changing records briefly produced unknown samples. Both runs completed and verified offline after deleting the original disposable projects. The final service inventory had no detached or unknown children. Both stores reported the same three worker digest prefixes, `1351f4f9be95d1e4`, `903694a8d18169eb` and `54a0162def19ad53`.

For PIM #126 and Momotron #78 and #79, reuse the tests and budgets above. Keep ownership checks, explicit human answers, deliberate stops and the original attempt identity. [Registration tests](../../tests/test_service_registry.py) cover competing supervisors and stop during launch. [Wait tests](../../tests/test_service_waits.py) cover decisions, deduplication and escalation. [Effect tests](../../tests/test_service_effects.py) cover suspended writes. [Dispatch tests](../../tests/test_surviving_dispatch.py) exercise copied turns, missing launches, live writers, modified artifacts and repeated recovery. These targeted cases use fixtures and existing recovery tests. Only the CLI exercises above used real acpx for this service proof. The results do not qualify a cloud provider, live macOS cleanup, holder transfer or a Rust implementation.

## Documentation audit

The [checkout audit](doc-contracts.md) repeats public delivery on both backends. It uses the scripted local worker from the test. Resolve the installed `acpx` executable before running these checks. If the first path is a delivery wrapper, point `MOMOTRON_TEST_ACPX` directly at the installed CLI. The [service contract](../specs/supervision.md) gives the default polling interval and worker deadline. The shorter qualification settings above belong to the fixture.
