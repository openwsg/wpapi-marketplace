#!/usr/bin/env python3
"""OpenWSG v1.0 marketplace policy, common to the static gate and locked-SDK verification."""

import argparse, json, re
from pathlib import Path
from typing import Any
from uuid import UUID

from marketplace_io import DEFAULT_LOCK_PATH, ROOT, read_json, registry_digest, require as _req
from sdk_locate import verify_sdk

FOURCC = re.compile(r"[ -~]{4}")
_OPENWSG_REPO_RE = re.compile(r"^openwsg/[a-z0-9][a-z0-9._-]*\Z")
PLACEHOLDER_FOURCCS = frozenset({"TPL0", "TPLM", "TPLS"})
_ALLOWED_PLUGIN_KEYS = frozenset({"repository", "family", "bundle", "guid", "components", "capabilities", "reserved"})
_ALLOWED_RETIRED_KEYS = frozenset({"family", "components", "guid", "bundle", "repository", "reason", "retired_utc"})
_ALLOWED_BOOL_CAPS = frozenset({"sidechain", "cue_link", "stateful", "async_compute"})
_ABOLISHED_CAPS = frozenset({"server_dsp_with_win_preview", "passive_compute"})
_POLICIES = {
    "sample_block": ("bypass_dry", "mute_smooth"),
    "causal_window": ("bypass_dry", "mute_smooth"),
    "cross_instance_coeff": ("hold_safe_coeffs",),
    "waveform_stream": ("bypass_dry",),
}

def _claim_fourcc(code: Any, label: str, seen: set[str], *, forbid_placeholder: bool = True) -> str:
    _req(isinstance(code, str) and bool(FOURCC.fullmatch(code)), f"{label}: invalid FourCC {code!r}")
    _req(not (forbid_placeholder and code in PLACEHOLDER_FOURCCS), f"{label}: template placeholder FourCC {code!r} cannot be registered")
    _req(code not in seen, f"{label}: duplicate or colliding FourCC {code!r}")
    seen.add(code)
    return code

def _claim_bundle(bundle: Any, label: str, seen: set[str]) -> None:
    _req(isinstance(bundle, str) and bool(bundle.strip()) and "/" not in bundle and "\\" not in bundle and ".." not in bundle and bundle == bundle.strip(), f"{label}: invalid bundle filename {bundle!r}")
    folded = bundle.casefold()
    _req(folded.endswith(".bundle") and len(folded) > 7 and folded not in seen, f"{label}: invalid or colliding bundle {bundle!r}")
    seen.add(folded)

def _claim_guid(raw: Any, label: str, seen: set[UUID]) -> None:
    _req(isinstance(raw, str) and (val := UUID(raw)) not in seen, f"{label}: invalid or colliding LicenseGUID {raw!r}")
    seen.add(val)

def _validate_static_only(doc: Any) -> dict[str, Any]:
    _req(isinstance(doc, dict) and set(doc) == {"schema", "plugins", "retired"} and type(doc["schema"]) is int and doc["schema"] == 1 and isinstance(doc["plugins"], list) and bool(doc["plugins"]) and isinstance(doc["retired"], list),
         "Registry must define exact schema 1 with non-empty 'plugins' and 'retired' lists")
    by_family: dict[str, dict[str, Any]] = {}
    seen_fourccs, seen_guids, seen_bundles = set(), set(), set()
    for row in doc["plugins"]:
        _req(isinstance(row, dict) and set(row) <= _ALLOWED_PLUGIN_KEYS, f"Invalid active plugin entry or keys: {row!r}")
        fam = _claim_fourcc(row.get("family"), "family", seen_fourccs)
        comps, caps = row.get("components"), row.get("capabilities")
        _req(isinstance(comps, dict) and bool(comps) and all(isinstance(v, str) and v.strip() for v in comps.values()), f"{fam}: 'components' must map FourCCs to non-empty entry symbols")
        for c in comps:
            _claim_fourcc(c, fam, seen_fourccs)
        _claim_guid(row.get("guid"), fam, seen_guids)
        _claim_bundle(row.get("bundle"), fam, seen_bundles)
        _req(isinstance(caps, dict), f"{fam}: invalid capabilities {caps!r}")
        if bad_caps := sorted(_ABOLISHED_CAPS & set(caps)):
            raise ValueError(f"{fam}: abolished legacy capability {bad_caps[0]!r} present (use 'async_compute' where applicable)")
        t, policy = caps.get("topology"), caps.get("fault_policy")
        _req(isinstance(t, str) and t in _POLICIES, f"{fam}: invalid topology {t!r}")
        _req(policy in _POLICIES[t], f"{fam}: invalid fault_policy {policy!r} for {t}")
        for k in caps.keys() - {"topology", "fault_policy"}:
            v = caps[k]
            _req((type(v) is int and 8000 <= v <= 192000) if k == "fixed_sample_rate" else (k in _ALLOWED_BOOL_CAPS and type(v) is bool), f"{fam}: invalid capability {k}={v!r}")
        if t in ("sample_block", "waveform_stream"):
            _req(caps.get("async_compute", False) == (t == "waveform_stream"), f"{fam}: invalid async_compute for {t}")
        reserved, repo = row.get("reserved", False), row.get("repository")
        _req(type(reserved) is bool and not ((repo is not None or not reserved) and (not isinstance(repo, str) or not _OPENWSG_REPO_RE.fullmatch(repo))), f"{fam}: invalid reserved/repository binding {repo!r}")
        by_family[fam] = row
    for idx, entry in enumerate(doc["retired"]):
        label, raw_c = f"retired[{idx}]", entry.get("components") if isinstance(entry, dict) else None
        _req(isinstance(entry, dict) and set(entry) <= _ALLOWED_RETIRED_KEYS and isinstance(entry.get("reason"), str) and bool(entry["reason"].strip()), f"{label}: invalid retired entry, keys, or reason")
        _req(raw_c is None or (isinstance(raw_c, (dict, list)) and bool(raw_c)), f"{label}: 'components' must be a non-empty list or object")
        codes = ([entry["family"]] if entry.get("family") is not None else []) + (list(raw_c) if raw_c else [])
        for c in codes:
            _claim_fourcc(c, label, seen_fourccs, forbid_placeholder=False)
        if entry.get("guid") is not None:
            _claim_guid(entry["guid"], label, seen_guids)
        if entry.get("bundle") is not None:
            _claim_bundle(entry["bundle"], label, seen_bundles)
        _req(entry.get("repository") is None or (isinstance(entry["repository"], str) and bool(_OPENWSG_REPO_RE.fullmatch(entry["repository"]))), f"{label}: invalid retired repository {entry.get('repository')!r}")
        _req(bool(codes or entry.get("guid") is not None or entry.get("bundle") is not None), f"{label}: retired entry must freeze at least one of family, components, guid, or bundle")
    return {"status": "passed", "mode": "static_only", "registry_sha256": registry_digest(doc), "plugins": by_family, "retired": doc["retired"], "active_families": sorted(by_family), "active_count": len(by_family), "retired_count": len(doc["retired"])}

def validate_registry_file(registry_path: Path, *, sdk_path=None, lock_path=DEFAULT_LOCK_PATH, static_only=False):
    info = _validate_static_only(read_json(registry_path))
    lock = verify_sdk(sdk_path, lock_path, static_only=static_only)
    if not static_only:
        from wsg_sdk.model import load_registry
        _req(load_registry(registry_path) == (info["plugins"], info["registry_sha256"]), "SDK registry mismatch")
        info["mode"] = "sdk_verified"
    return {**info, "locked_sdk_commit": lock["sdk_commit"]}

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate openwsg/wpapi-marketplace registry/registry.json.")
    ap.add_argument("--sdk", dest="sdk_path", type=Path)
    ap.add_argument("--lock", dest="lock_path", type=Path, default=DEFAULT_LOCK_PATH)
    ap.add_argument("--registry", dest="registry_path", type=Path, default=ROOT / "registry/registry.json")
    ap.add_argument("--static-only", action="store_true")
    try:
        info = validate_registry_file(**vars(ap.parse_args(argv)))
    except Exception as exc:
        info = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps({k: v for k, v in info.items() if k not in ("plugins", "retired", "locked_sdk_commit")}, indent=2))
    return int(info["status"] != "passed")

if __name__ == "__main__":
    raise SystemExit(main())
