# OpenWSG WPAPI Marketplace (`v1.0.0`)

English | [简体中文](README.zh-CN.md)

OpenWSG WPAPI Marketplace is the central plugin identity registry, capability gatekeeper, and immutable release ledger for Waves SoundGrid V17+ plugins built with **`openwsg/wpapi-sdk`**.

In a distributed multi-developer (and AI-assisted) plugin workflow, plugins are developed in their own repositories while this marketplace ensures two things before any build is accepted: **identities never collide** (FourCCs, `LicenseGUID`s, bundle names) and **every published release artifact is independently verified** against real-time audio safety and cryptographic provenance—without ever storing plugin source code or binaries in the marketplace repo.

> **Status:** Early release (`v1.0.0`) under active development. Registry policy, evidence schemas, and admission gates are still evolving and are not yet production-stable. Contributions, issue reports, and test feedback across more SoundGrid hardware and Waves V17+ setups are welcome.
>
> **Scope:** This repository contains only the open-source marketplace tooling, registry schema, and an open-source example plugin entry (`SFFL` / `OpenWSG Mini Filter.bundle`). It does **not** contain commercial third-party plugin binaries or any Waves / eMotion LV1 licensing, activation, DRM, or authorization bypass code.

## Architecture

```text
Independent Plugin Repo (e.g. openwsg/wpapi-sdk ref_block or your plugin repo)
  └── wsg_sdk build --pack-zip ──► <Plugin>-release.zip + provenance.json
                                           │
                                           │  tools/marketplace.py admit / publish
                                           ▼
openwsg/wpapi-marketplace (stores metadata & sanitized evidence only — zero plugin source/binaries)
  ├── sdk_lock.json                 Pins exact openwsg/wpapi-sdk verifier commit
  ├── registry/registry.json        Global FourCC / GUID / bundle / capability registry + retired freeze list
  ├── delegates 6-gate admission ──► wsg_sdk.admit.verify_candidate (ELF/PE + 26-hook LD_PRELOAD RT replay)
  ├── ledger/releases.json          Append-only immutable (plugin_id, version) -> zip_sha256 ledger
  ├── evidence/<ID>/<VER>.json      Sanitized verification report (zero host paths)
  └── CATALOG.md                    Deterministically rendered catalog & rollback state
```

- **Source & binary isolation**: The marketplace never clones plugin source trees and never commits plugin `.zip` or `.bundle` binaries. It evaluates submitted release archives in isolation and records only cryptographic digests and sanitized admission reports.
- **Single-authority verification**: Rather than re-implementing ELF/PE parsing or hashing, `tools/marketplace.py` and `tools/validate_registry.py` delegate directly to `wsg_sdk` at the commit locked in `sdk_lock.json`.
- **Two-tier CI**: Pull requests run a fast zero-secret static gate (`tools/static_gate.py`, `--static-only` registry & catalog checks), followed by full Linux + MinGW end-to-end verification against the locked `openwsg/wpapi-sdk`.

## Features

- **Global Identity & Collision Prevention (`registry/registry.json`)**: enforces unique 4-character family/component FourCCs, unique UUID `LicenseGUID`s, unique `.bundle` names, rejects template placeholders (`TPL0`/`TPLM`/`TPLS`), and permanently freezes any identity moved to `"retired"`.
- **Capability Policy Matrix**: requires every registered plugin to declare a valid `topology` and `fault_policy`, and rejects abolished legacy flags (`server_dsp_with_win_preview`, `passive_compute`):

| `topology` | Allowed `fault_policy` | `async_compute` |
| --- | --- | --- |
| `sample_block` | `bypass_dry`, `mute_smooth` | absent or `false` |
| `causal_window` | `bypass_dry`, `mute_smooth` | optional |
| `cross_instance_coeff` | `hold_safe_coeffs` | optional |
| `waveform_stream` | `bypass_dry` | `true` |

- **12-Field Verified Provenance Chain**: `admit` and `publish` require `qualification_stage == "release_verified"` and bind `plugin_id`, `version`, `source_commit`, `sdk_commit`, `build_profile`, `bundle_sha256`, `zip_sha256`, `contract_sha256`, `fixtures_sha256`, `verifier_sha`, `policy_rev`, and `registry_sha256`, alongside the verified `compatibility` block (`min_waves_version`, `waveslib_profile`, `sgs_abi`).
- **Immutable Releases, Withdrawal & Rollback**: once `(plugin_id, version)` is published in `ledger/releases.json`, it can never be overwritten with a different ZIP. `withdraw` permanently blocks a faulty version from reuse; `rollback` withdraws newer releases and restores a prior verified version as the active target.
- **Atomic Updates & Deterministic Catalog**: cross-platform file locking (`flock` on POSIX, `msvcrt.locking` on Windows) and atomic temp-file replacement keep `evidence/`, `CATALOG.md`, and `ledger/releases.json` consistent even on mid-write I/O errors.

## Usage

Run on Linux x86-64 with Python 3.11+ (`-O -B`) and a checkout of `openwsg/wpapi-sdk` matching `sdk_lock.json`:

```sh
# 1. Validate registry, sdk_lock.json, and release ledger
python3 -O -B tools/marketplace.py --sdk "$WPAPI_SDK" validate-registry

# 2. Dry-run independent 6-gate admission on a candidate release ZIP (read-only)
python3 -O -B tools/marketplace.py --sdk "$WPAPI_SDK" admit \
  --zip <Plugin-release.zip> --provenance <provenance.json>

# 3. Admit and publish into ledger/releases.json, evidence/, and CATALOG.md
python3 -O -B tools/marketplace.py --sdk "$WPAPI_SDK" publish \
  --zip <Plugin-release.zip> --provenance <provenance.json>

# 4. Withdraw a faulty version or roll back to a prior active release
python3 -O -B tools/marketplace.py --sdk "$WPAPI_SDK" withdraw \
  --plugin-id SFFL --version 17.2.0.2 --reason "regression"
python3 -O -B tools/marketplace.py --sdk "$WPAPI_SDK" rollback \
  --plugin-id SFFL --to-version 17.2.0.1 --reason "restore 17.2.0.1"

# 5. Verify deterministic CATALOG.md
python3 -O -B tools/marketplace.py --sdk "$WPAPI_SDK" render-catalog --check
```

Run hygiene and the full Linux + MinGW E2E test suite (13 test cases, 234 checks covering real builds, multi-`WavesLib` profiles, tampering, duplicate JSON keys, corrupt ZIPs, atomic rollback, and `TPL0` rejection):

```sh
PYTHONPATH="$WPAPI_SDK" python3 -O -B -m wsg_sdk hygiene --repo . --tracked-only
python3 -O -B tests/test_marketplace.py --sdk "$WPAPI_SDK"
```

## Repository Layout & Companion Repositories

- `registry/registry.json` — Active plugin identities (currently ships with the open-source example `SFFL` / `OpenWSG Mini Filter.bundle`) and retired-ID freeze list.
- `ledger/releases.json` — Append-only release ledger (`evidence/` stores sanitized admission reports).
- `CATALOG.md` — Deterministically rendered catalog.
- `tools/` — `marketplace.py`, `validate_registry.py`, `marketplace_io.py`, `sdk_locate.py`, `static_gate.py`.
- `tests/test_marketplace.py` — End-to-end positive and counterexample test suite.

Companion OpenWSG repositories (`v1.0.0`, `GPL-3.0-or-later`): **`openwsg/wpapi-sdk`**, **`openwsg/wpapi-plugin-template`**, **`openwsg/wsg-firmware`**.

## Contributing & Hardware Testing

PRs, bug reports, and real-world test reports across additional SoundGrid servers and LV1/SuperRack builds are welcome. Keep all Python files zero-`assert`, LF-only, and within the 960-line total budget, and run `tools/static_gate.py` plus `tests/test_marketplace.py --sdk "$WPAPI_SDK"` before opening a PR.

## License

Licensed under **GPL-3.0-or-later**; see [LICENSE](LICENSE).

*Waves*, *SoundGrid*, *eMotion LV1*, and *SuperRack* are trademarks of Waves Audio Ltd. This project is independent and not affiliated with or endorsed by Waves Audio Ltd.
