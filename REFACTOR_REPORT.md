# OpenWSG `wpapi-marketplace` — v1.0.0 Baseline Summary

Baseline verification summary for **`openwsg/wpapi-marketplace` `v1.0.0`** (`GPL-3.0-or-later`).

- **Public example registry**: `registry/registry.json` registers the single open-source reference plugin (`SFFL` / `OpenWSG Mini Filter.bundle`) with an empty pre-release ledger (`ledger/releases.json`) and empty retired list.
- **Single-authority verification**: All bundle hashing, XML contract validation, ELF/PE inspection, and 26-hook `LD_PRELOAD` real-time replay are delegated to the commit pinned in `sdk_lock.json` (`openwsg/wpapi-sdk`).
- **Atomic ledger & catalog updates**: Cross-platform file locking (`flock` / `msvcrt.locking`) and atomic temp-file replacement keep `ledger/releases.json`, `evidence/`, and `CATALOG.md` consistent on write failures.
- **Verification**: `tools/static_gate.py`, `tools/validate_registry.py`, `tools/marketplace.py render-catalog --check`, `wsg_sdk hygiene`, and `tests/test_marketplace.py` run under `python3 -O -B` with zero `assert` statements and `< 960` total lines of Python.
