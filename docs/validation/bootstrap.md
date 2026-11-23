# Bootstrap validation

The original bootstrap of the YAML runner passed 210 tests on uv-managed Python 3.13.11 and 3.12.12. Ruff passed. The bootstrap recorded a local skill install through the `skills` CLI and a `uvx` wheel install from the checkout. The first checkout is identified in the [target binding receipt](target-binding.md).

## Reproduce the checks

Run from the repository root with a PIM binding that supports the graph runtime. The original YAML lifecycle check is available in the bootstrap revision linked above.

```sh
uv run --frozen pytest -q -rs tests/test_graph_e2e.py::test_fresh_plans_use_the_graph_runtime_end_to_end tests/test_installation.py
uv run --frozen ruff check .
```

The end-to-end check exercises graph planning and execution through the CLI. The installation tests exercise skill discovery, a copied installation and CLI parity. The adapter checks use deterministic fixtures. The bootstrap did not exercise a paid provider or authenticated remote installation.
