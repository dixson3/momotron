# PIM integration outcome

Merge `3c84835` brought the optional PIM backend into `main` with parents `eaa4a69` and `296cc44`. Existing YAML bundles keep their default backend. The native binding is built separately. See [PIM setup and supported operations](../../pim-backend.md) and the [architecture decisions](../../architecture.md).

Review found that submission trusted a worker-editable packet for acceptance checks and file locations. The merged implementation derives checks, parameters and paths from PIM state and canonical attempt locations. `--as-holder` reads the holder from PIM. The regression suite covers both plan tasks and process occurrences. Workers retain their operating-system write permissions.

The repaired tree passed 520 tests with the native binding enabled. Independent verification reran 74 focused PIM tests, Ruff and diff checks. Wheel contents and operation without the optional binding were checked on the pre-repair candidate. The slow suite and the no-binding run were not repeated after repair.

To repeat the focused check, set `MOMOTRON_PIM_SITE` to the built binding's site directory and run from the repository root:

```sh
MOMOTRON_PIM_REQUIRE=1 uv run --frozen pytest -q tests/test_pim_backend.py tests/test_pim_convert.py tests/test_pim_coordination.py tests/test_pim_parity.py tests/test_pim_submit_contract.py
```

Freeze requires quiescent workers and closed handles. Partial failure can leave some stores frozen before the mode changes. Back up before freezing and restore before retrying a partial freeze.
