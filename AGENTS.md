# AGENTS.md — `openwsg/wpapi-marketplace` (`v1.0.0`)

- Keep all marketplace Python below 960 lines total, zero `assert` statements, strict LF (`\n`) endings.
- Delegate bundle hashing, ELF/PE auditing, contract checks, ledger immutability, and hygiene directly to `openwsg/wpapi-sdk` (`wsg_sdk`) pinned by `sdk_lock.json`.
- Reject `TPL0`/`TPLM`/`TPLS` template placeholders, retired identities, `Win64/AVXProcessor.dll`, embedded plugin sources, and abolished legacy capability keys (`server_dsp_with_win_preview`, `passive_compute`).
- Never overwrite or reuse `(plugin_id, version)` in `ledger/releases.json`, and never leak local host paths into `evidence/`.
- Run before pushing:
  ```sh
  python3 -O -B tools/static_gate.py
  python3 -O -B tools/marketplace.py --sdk "$WPAPI_SDK" validate-registry
  python3 -O -B tools/marketplace.py --sdk "$WPAPI_SDK" render-catalog --check
  PYTHONPATH="$WPAPI_SDK" python3 -O -B -m wsg_sdk hygiene --repo . --tracked-only
  python3 -O -B tests/test_marketplace.py --sdk "$WPAPI_SDK"
  ```
