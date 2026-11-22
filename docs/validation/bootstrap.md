# Bootstrap validation

The original bootstrap of the YAML runner passed 210 tests on uv-managed Python 3.13.11 and 3.12.12. Ruff passed. The bootstrap recorded a local skill install through the `skills` CLI and a `uvx` wheel install from the checkout. The first checkout is identified in the [target binding receipt](target-binding.md).

## Reproduce the checks

Run from the repository root. Inspect pytest's skip summary for installation prerequisites.

```sh
uv run --frozen pytest -q -rs tests/test_e2e.py::test_full_lifecycle tests/test_installation.py
uv run --frozen ruff check .
```

The lifecycle test drives separate CLI processes through review, revision, approval, script execution, interruption, recovery and completion from a relocated bundle. Installation tests exercise skill discovery, a copied installation and CLI parity. The adapter checks use deterministic fixtures. The bootstrap did not exercise a paid provider or authenticated remote installation.
