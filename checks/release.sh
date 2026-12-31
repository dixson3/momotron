#!/bin/sh
# Run from the Python checkout. Production always verifies the active policy.
set -eu
base=${1:?supply the reviewed integration base}
uv run --frozen python checks/contracts.py --base "$base"
uv run --frozen ruff check .
uv run --frozen ruff format --check .
git diff --check "$base"
