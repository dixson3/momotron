# Deploy and publication — pim a143f3a

- Pushed: pim main e26aad7..a143f3a to origin (https://github.com/dixson3/pim).
- Release: ~/.local/share/pim/releases/a143f3a980f1/ — pim-cli/bin/{pim,libssl.4.dylib,libcrypto.4.dylib}; pim-py/site/pim (unpacked wheel with bundled pim-owner + manifest); wheel, node tgz, platform-native-manifest.json, SOURCE_REVISION. Built by `PIM_SOURCE_REVISION=<HEAD> uv run --no-project scripts/ladybug-packages/package.py`.
- Launcher: ~/.cargo/bin/pim → exec .../releases/a143f3a980f1/pim-cli/bin/pim. Previous launcher backed up to ~/.local/share/pim/backups/pim-20261122-015911/pim.launcher.
- Prior releases kept: e26aad707e78 (previous launcher target), journal-authority-16c69e269889, a114c10a2faa (interim build of a114c10; superseded because packaging regenerated index.d.ts and HEAD moved to a143f3a).
- Python binding for consumers: MOMOTRON_PIM_SITE=~/.local/share/pim/releases/a143f3a980f1/pim-py/site
- Installed verification (fresh stores):
  - `pim --json capabilities`: contract 1, source_revision a143f3a980f1e2f594de1df7fd44666b4bf3016d, source_dirty false, sha256 f18f07e013b3b5c8284b4a395896a89812b850c8964e75f92b877e53fd216680; installed Python `pim.capabilities()` sha256 identical.
  - `PIM=~/.cargo/bin/pim uv run docs/tutorial/verify.py`: all tutorials (issues, provenance, guidance, process, contract) + calculator demo passed.
  - `PIM_PY_NO_BUILD=1 PYTHONPATH=<release>/pim-py/site pytest crates/pim-py/tests`: 44 passed against the installed binding.
  - Legacy probe (evidence/legacy-probe.sh) with OLD=release e26aad707e78, NEW=installed launcher: passed.
- Rollback: restore the backed-up launcher (points at e26aad707e78).
