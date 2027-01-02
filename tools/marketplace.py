#!/usr/bin/env python3
"""OpenWSG Pure SoundGrid Server Marketplace Authority CLI (`tools/marketplace.py`)."""

import argparse, json, os, re
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from marketplace_io import COMMIT, DEFAULT_LOCK_PATH, ROOT, SHA256, inspect_zip, read_json, replace_file, require, write_json
from sdk_locate import verify_sdk
from validate_registry import FOURCC, PLACEHOLDER_FOURCCS, validate_registry_file

REQUIRED_EVIDENCE_FIELDS: tuple[str, ...] = (
    "plugin_id", "version", "source_commit", "sdk_commit", "build_profile", "bundle_sha256",
    "zip_sha256", "contract_sha256", "fixtures_sha256", "verifier_sha", "policy_rev", "registry_sha256",
)
PURE_SERVER_REQUIRED_CHECKS: tuple[str, ...] = (
    "no_plugin_source_in_release_zip", "build_provenance_binding", "registry_and_ledger_policy",
    "contract_and_fixture_binding", "elf_and_pe_static_gate", "linux_rt_preload_and_tempo_replay",
)
_SHA256_FIELDS = frozenset({"bundle_sha256", "zip_sha256", "contract_sha256", "fixtures_sha256", "verifier_sha", "registry_sha256"})
_SAFE_VER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_LOCAL_PATH = re.compile(r"""(?:[A-Za-z]:[\\/]|\\\\|(?<![\w./-])/(?=\S))[^"'\r\n]*""")

def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def _ordered_releases(releases: list[dict[str, Any]], plugin_id: str) -> list[dict[str, Any]]:
    def key(row):
        parts = row["version"].split(".")
        return (1, tuple(map(int, parts))) if all(p.isdigit() for p in parts) else (0, row["version"])
    return sorted((r for r in releases if r["plugin_id"] == plugin_id), key=key)

def _validate_version(version: Any) -> str:
    if not isinstance(version, str) or not (ver := version.strip()) or ver.lower() == "unknown" or ".." in ver or not _SAFE_VER_RE.fullmatch(ver):
        raise ValueError(f"invalid version identifier: {version!r}")
    return ver

def _validate_12_fields(rec: dict[str, Any], label: str) -> None:
    for f in REQUIRED_EVIDENCE_FIELDS:
        v = rec.get(f)
        require(isinstance(v, str) and v and v == v.strip(), f"{label}: invalid required evidence field {f!r}")
    pid = rec["plugin_id"]
    require(re.fullmatch("[A-Za-z0-9]{4}", pid) and pid not in PLACEHOLDER_FOURCCS, f"{label}: invalid or placeholder plugin_id {pid!r}")
    _validate_version(rec["version"])
    require(rec["build_profile"] == "release", f"{label}: non-release build_profile {rec['build_profile']!r} rejected")
    if any(not SHA256.fullmatch(rec[f]) for f in _SHA256_FIELDS) or any(not COMMIT.fullmatch(rec[f]) for f in ("source_commit", "sdk_commit")):
        raise ValueError(f"{label}: invalid hex digest in provenance fields")

def _validate_compatibility(block: Any, *, static_only: bool = False) -> None:
    profile = block.get("waveslib_profile") if isinstance(block, dict) else None
    if not isinstance(profile, str) or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", profile):
        raise ValueError("Missing or invalid compatibility.waveslib_profile")
    expected = dict(min_waves_version="17.1.42", waveslib_profile=profile, sgs_abi="sg17", tested_hosts=[])
    require(tuple(map(int, profile.split("."))) >= (17, 1, 42) and block == expected, "Invalid WavesLib or SoundGrid compatibility metadata")
    if not static_only:
        from wsg_sdk.model import waveslib_profile
        waveslib_profile(profile)

def load_and_validate_ledger(ledger_path, *, sdk_path=None, lock_path=DEFAULT_LOCK_PATH, static_only=False):
    verify_sdk(sdk_path, lock_path, static_only=static_only)
    return _read_ledger(ledger_path, static_only)

def _read_ledger(ledger_path: Path, static_only=False):
    doc = read_json(ledger_path)
    if not isinstance(doc, dict) or set(doc) != {"schema", "releases"} or type(doc["schema"]) is not int or doc["schema"] != 1 or not isinstance(doc["releases"], list):
        raise ValueError("Ledger must have exact top-level schema {'schema': 1, 'releases': [...]}")
    entries: dict[tuple[str, str], dict[str, Any]] = {}
    for idx, entry in enumerate(doc["releases"]):
        label = f"releases[{idx}]"
        require(isinstance(entry, dict), f"{label}: must be an object")
        _validate_12_fields(entry, label)
        _validate_compatibility(entry.get("compatibility"), static_only=static_only)
        key = (entry["plugin_id"], entry["version"])
        require(key not in entries, f"{label}: duplicate (plugin_id, version) entry {key}")
        require(entry.get("qualification_stage") == "release_verified", f"{label}: unverified release")
        require(entry.get("evidence_path") == f"evidence/{key[0]}/{key[1]}.json", f"{label}: invalid evidence path")
        entries[key] = entry
        st, reason = entry.get("status"), entry.get("withdrawn_reason")
        if st not in ("active", "withdrawn") or (st == "active" and reason is not None) or (st == "withdrawn" and (not isinstance(reason, str) or not reason.strip())):
            raise ValueError(f"{label}: invalid status/withdrawn_reason ({st!r}, {reason!r})")
    require(len({r["evidence_path"].casefold() for r in entries.values()}) == len(entries), "Colliding evidence paths")
    if not static_only:
        from wsg_sdk.model import load_ledger
        require(load_ledger(ledger_path) == entries, "SDK release ledger mismatch")
    return doc, entries

def resolve_plugin_state(releases: list[dict[str, Any]], plugin_id: str) -> dict[str, Any]:
    ordered = _ordered_releases(releases, plugin_id)
    active, withdrawn = [r for r in ordered if r["status"] == "active"], [r for r in ordered if r["status"] == "withdrawn"]
    latest = active[-1] if active else None
    rolled_from = ordered[-1]["version"] if ordered and ordered[-1]["status"] == "withdrawn" else None
    rb_target = (latest["version"] if latest else None) if rolled_from else (active[-2]["version"] if len(active) >= 2 else None)
    return dict(plugin_id=plugin_id, total_releases=len(ordered), rollback_target=rb_target, rolled_back_from=rolled_from,
                active_versions=[r["version"] for r in active], withdrawn_versions=[r["version"] for r in withdrawn],
                latest_active_version=latest and latest["version"], latest_active_zip_sha256=latest and latest["zip_sha256"])

def _sanitize(val: Any) -> Any:
    if isinstance(val, str):
        return _LOCAL_PATH.sub("<redacted-local-path>", val)
    if isinstance(val, dict):
        return {k: _sanitize(v) for k, v in val.items()}
    return [_sanitize(x) for x in val] if isinstance(val, list) else val

def _build_sanitized_evidence(ev_12: dict[str, str], report: dict[str, Any], repo: str, bundle: str, archive: str) -> dict[str, Any]:
    prov = report["provenance"]
    verification = {k: report[k] for k in ("admitted", "qualification_stage", "stage_qualified", "physical", "summary", "checks")}
    verification.update({k: prov[k] for k in ("verification_scope", "author_contract_sha256", "processor_contract_sha256")})
    verification.update(evaluated_utc=_now_utc(), repository=repo, bundle_name=bundle, archive_name=archive)
    doc = dict(schema=3, architecture=report["architecture"], evidence=ev_12,
               compatibility=report["compatibility"], verification=_sanitize(verification))
    if _LOCAL_PATH.search(json.dumps(doc, ensure_ascii=False)):
        raise RuntimeError("Sanitized evidence still contains a local host path")
    return doc

def render_catalog_markdown(reg_info: dict[str, Any], ledger_doc: dict[str, Any]) -> str:
    releases, plugins, retired = ledger_doc["releases"], reg_info["plugins"], reg_info["retired"]
    lines = [
        "# OpenWSG WPAPI Marketplace Catalog", "",
        "- **Architecture**: `openwsg-pure-server` (v1.0 marketplace policy)",
        f"- **Registry Schema**: `1` (`registry_sha256`: `{reg_info['registry_sha256']}`)",
        f"- **Registered Plugins**: `{len(plugins)}` active, `{len(retired)}` retired",
        f"- **Recorded Ledger Releases**: `{len(releases)}`", "",
        "## Registered Plugins & Rollback Resolution", "",
        "| Family | Bundle | Repository | Capabilities | Latest Active | Rollback Target | Active / Withdrawn |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for family in sorted(plugins):
        row, st = plugins[family], resolve_plugin_state(releases, family)
        caps = [f"{k}={v}" if not isinstance(v, bool) else k for k, v in sorted(row["capabilities"].items()) if v]
        caps_str = ", ".join(f"`{c}`" for c in caps) if caps else "`none`"
        latest_str = f"`{st['latest_active_version']}`" if st["latest_active_version"] else "`none`"
        if st["rolled_back_from"]:
            rb_str = f"`{st['rollback_target']}` (from withdrawn `{st['rolled_back_from']}`)" if st["rollback_target"] else f"`none` (withdrew `{st['rolled_back_from']}`)"
        else:
            rb_str = f"`{st['rollback_target']}`" if st["rollback_target"] else "`none`"
        lines.append(f"| `{family}` | `{row['bundle']}` | `{row.get('repository', 'reserved')}` | {caps_str} | {latest_str} | {rb_str} | `{len(st['active_versions'])}` / `{len(st['withdrawn_versions'])}` |")

    lines.extend(["", "## Immutable Release Ledger", ""])
    if not releases:
        lines.append("_No releases admitted yet._")
    else:
        lines.extend(["| Plugin | Version | Status | ZIP SHA-256 | Bundle SHA-256 | Source Commit | SDK Commit | Withdrawn Reason |", "| --- | --- | --- | --- | --- | --- | --- | --- |"])
        for r in releases:
            lines.append(f"| `{r['plugin_id']}` | `{r['version']}` | `{r['status']}` | `{r['zip_sha256'][:16]}…` | `{r['bundle_sha256'][:16]}…` | `{r['source_commit'][:12]}` | `{r['sdk_commit'][:12]}` | {r['withdrawn_reason'] if r['status'] == 'withdrawn' else '—'} |")

    lines.extend(["", "## Permanently Retired Identities", ""])
    if not retired:
        lines.append("_No retired identities._")
    else:
        lines.extend(["| Family | Components | Bundle | GUID | Reason |", "| --- | --- | --- | --- | --- |"])
        cell = lambda v: f"`{v}`" if v else "—"
        for e in retired:
            comps = ", ".join(f"`{c}`" for c in e["components"]) if isinstance(e.get("components"), (dict, list)) else "—"
            lines.append(f"| {cell(e.get('family'))} | {comps} | {cell(e.get('bundle'))} | {cell(e.get('guid'))} | {e['reason']} |")
    return "\n".join(lines) + "\n"

def _load_state(root, sdk_path, static_only=False):
    reg = validate_registry_file(root / "registry/registry.json", sdk_path=sdk_path, lock_path=root / "sdk_lock.json", static_only=static_only)
    return reg, _read_ledger(root / "ledger/releases.json", static_only)[0]

def _commit_state(root, reg, ledger, evidence=None):
    # Promote the ledger last; roll back completed renames on any write or sync failure.
    with ExitStack() as undo:
        if evidence:
            write_json(root / ledger["releases"][-1]["evidence_path"], evidence, undo=undo)
        replace_file(root / "CATALOG.md", render_catalog_markdown(reg, ledger).encode(), undo=undo)
        write_json(root / "ledger/releases.json", ledger, validate=_read_ledger, undo=undo)
        undo.pop_all()

def _evaluate_candidate(*, root: Path, sdk_path: Path | str | None, zip_path: Path, provenance_path: Path, publishing: bool,
                        physical_sgs: bool = False, peak_recheck: bool = True):
    reg_info, ledger_doc = _load_state(root, sdk_path)
    ledger_path = root / "ledger/releases.json"
    from wsg_sdk import PROVENANCE_12_FIELDS
    from wsg_sdk.admit import validate_rt_evidence, verify_candidate
    from wsg_sdk.model import check_ledger_immutability, sha256_file

    if PROVENANCE_12_FIELDS != REQUIRED_EVIDENCE_FIELDS or len(set(PROVENANCE_12_FIELDS)) != 12:
        raise RuntimeError("PROVENANCE_12_FIELDS drift between marketplace and wsg_sdk")
    inspect_zip(zip_path)
    ext_prov = read_json(provenance_path)
    require(isinstance(ext_prov, dict), "Provenance JSON must be an object")

    actual_zip_sha = sha256_file(zip_path)
    report = verify_candidate(zip_path, provenance_path=provenance_path, registry_path=root / "registry/registry.json",
                              ledger_path=ledger_path, require_ledger=True, physical_sgs=physical_sgs, peak_recheck=peak_recheck)
    prov = report.get("provenance") or {}
    pid, ver = str(prov.get("plugin_id") or ""), str(prov.get("version") or "")
    if pid in PLACEHOLDER_FOURCCS or prov.get("verification_scope") == "baseline_template":
        raise ValueError("template_placeholder_rejected: TPL0 placeholder identity cannot be admitted")
    ok_imm, reason_imm = check_ledger_immutability(ledger_path, pid, ver, actual_zip_sha)
    require(ok_imm, f"ledger_immutability_rejected: {reason_imm}")
    if publishing and reason_imm == "identical_zip_idempotent":
        raise ValueError(f"duplicate_version_publish: ({pid}, {ver}) is already published in ledger")

    chks = {c["id"]: c for c in report.get("checks", [])}
    for cid in PURE_SERVER_REQUIRED_CHECKS:
        if not (chk := chks.get(cid)) or chk.get("status") != "passed":
            raise ValueError(f"required_check_failed ({cid}): {chk.get('summary', 'missing') if chk else 'missing'}")
    s = report.get("summary") or {}
    if report.get("admitted") is not True or report.get("qualification_stage") != "release_verified" or s.get("failed", 1) or s.get("blocked", 1) or s.get("required_not_passed"):
        raise ValueError(f"admission_rejected: {s}")
    validate_rt_evidence(report)

    m12 = {k: prov.get(k) for k in REQUIRED_EVIDENCE_FIELDS}
    _validate_12_fields(m12, "verified_provenance")
    if m12["zip_sha256"] != actual_zip_sha or m12["registry_sha256"] != reg_info["registry_sha256"] or m12["sdk_commit"] != reg_info["locked_sdk_commit"] or pid not in reg_info["plugins"]:
        raise ValueError("Verified provenance disagrees with zip_sha256, registry_sha256, sdk_lock, or registry")
    if bad := [f for f in REQUIRED_EVIDENCE_FIELDS if f in ext_prov and ext_prov[f] != m12[f]]:
        raise ValueError(f"evidence_mismatch: {bad}")
    _validate_compatibility(report.get("compatibility"))
    if "compatibility" in ext_prov and ext_prov["compatibility"] != report["compatibility"]:
        raise ValueError("Unverified compatibility claim in provenance")
    return reg_info, ledger_doc, report, m12, reason_imm

def _process_candidate(*, root, zip_path, publishing, out_path=None, **candidate):
    if out_path:
        managed = ("ledger", "registry", "evidence", "CATALOG.md", "sdk_lock.json")
        dest = out_path.resolve()
        require(dest not in (zip_path.resolve(), candidate["provenance_path"].resolve()), "Admission output would overwrite input")
        require(not any(dest.is_relative_to((root / p).resolve()) for p in managed), "Admission output would overwrite marketplace state")
    reg, ledger, report, fields, reason = _evaluate_candidate(root=root, zip_path=zip_path, publishing=publishing, **candidate)
    pid, ver = fields["plugin_id"], fields["version"]
    row = reg["plugins"][pid]
    result = dict(status="passed", qualification_stage="release_verified", plugin_id=pid, version=ver,
                  provenance=fields, compatibility=report["compatibility"])
    if publishing or out_path:
        evidence = _build_sanitized_evidence(fields, report, row["repository"], row["bundle"], zip_path.name)
    if not publishing:
        if out_path:
            write_json(out_path, evidence)
        return dict(result, action="admit", admitted=True, immutability=reason)
    rel_ev = f"evidence/{pid}/{ver}.json"
    ledger["releases"].append({
        **fields, "compatibility": report["compatibility"], "qualification_stage": "release_verified",
        "stage_qualified": False, "status": "active", "withdrawn_reason": None, "admitted_utc": _now_utc(),
        "withdrawn_utc": None, "evidence_path": rel_ev,
    })
    _commit_state(root, reg, ledger, evidence)
    return dict(result, action="publish", evidence_path=rel_ev, plugin_state=resolve_plugin_state(ledger["releases"], pid),
                **{k: fields[k] for k in ("source_commit", "sdk_commit", "zip_sha256", "bundle_sha256")})

def withdraw_release(*, root: Path, sdk_path: Path | str | None, plugin_id: str, version: str, reason: str) -> dict[str, Any]:
    clean_reason = reason.strip() if isinstance(reason, str) else ""
    if not clean_reason or not isinstance(plugin_id, str) or not FOURCC.fullmatch(plugin_id):
        raise ValueError("Withdrawal requires valid 4-char --plugin-id and non-empty --reason")
    ver = _validate_version(version)
    reg_info, ledger_doc = _load_state(root, sdk_path)
    target = next((r for r in ledger_doc["releases"] if r["plugin_id"] == plugin_id and r["version"] == ver), None)
    if target is None or target["status"] == "withdrawn":
        raise ValueError(f"Release ({plugin_id}, {ver}) missing or already withdrawn")
    target.update(status="withdrawn", withdrawn_reason=clean_reason, withdrawn_utc=_now_utc())
    _commit_state(root, reg_info, ledger_doc)
    return {"status": "passed", "action": "withdraw", "plugin_id": plugin_id, "withdrawn_version": ver, "withdrawn_reason": clean_reason, "plugin_state": resolve_plugin_state(ledger_doc["releases"], plugin_id)}

def rollback_release(*, root: Path, sdk_path: Path | str | None, plugin_id: str, to_version: str | None = None, reason: str | None = None) -> dict[str, Any]:
    require(isinstance(plugin_id, str) and FOURCC.fullmatch(plugin_id), f"Invalid plugin_id FourCC: {plugin_id!r}")
    reg_info, ledger_doc = _load_state(root, sdk_path)
    ordered = _ordered_releases(ledger_doc["releases"], plugin_id)
    if not ordered:
        raise KeyError(f"No releases recorded for {plugin_id}")
    active = {r["version"]: i for i, r in enumerate(ordered) if r["status"] == "active"}
    if to_version is None:
        to_version = next((v for v in reversed(active) if v != ordered[-1]["version"]), None)
        require(to_version, f"No prior active version available to restore for {plugin_id}")
    pos = active.get(_validate_version(to_version))
    require(pos is not None, f"Target rollback version ({plugin_id}, {to_version}) missing or withdrawn")
    target, now, withdrawn_now = ordered[pos], _now_utc(), []
    clean_reason = (reason or "").strip() or f"rollback to {target['version']}"
    for newer in ordered[pos + 1:]:
        if newer["status"] == "active":
            newer.update(status="withdrawn", withdrawn_reason=clean_reason, withdrawn_utc=now)
            withdrawn_now.append(newer["version"])
    if not (root / target["evidence_path"]).is_file():
        raise FileNotFoundError(f"Restored release evidence missing: {target['evidence_path']}")
    _commit_state(root, reg_info, ledger_doc)
    return {"status": "passed", "action": "rollback", "plugin_id": plugin_id, "restored_version": target["version"], "restored_zip_sha256": target["zip_sha256"], "restored_bundle_sha256": target["bundle_sha256"], "withdrawn_versions_now": withdrawn_now, "plugin_state": resolve_plugin_state(ledger_doc["releases"], plugin_id)}

def render_or_check_catalog(*, root: Path, sdk_path: Path | str | None, check_only: bool = False, static_only: bool = False) -> dict[str, Any]:
    require(check_only or not static_only, "--static-only is permitted only with render-catalog --check")
    reg_info, ledger_doc = _load_state(root, sdk_path, static_only=static_only)
    rendered, catalog_path = render_catalog_markdown(reg_info, ledger_doc), root / "CATALOG.md"
    if check_only:
        require(catalog_path.is_file() and catalog_path.read_bytes() == rendered.encode(), "CATALOG.md is missing or out of date")
    else:
        replace_file(catalog_path, rendered.encode())
    return {"status": "passed", "action": "check-catalog" if check_only else "render-catalog", "mode": reg_info["mode"], "registry_sha256": reg_info["registry_sha256"], "releases_count": len(ledger_doc["releases"])}

def build_parser():
    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument("--sdk", type=Path, dest="sdk_path")
    common.add_argument("--root", type=Path)
    ap = argparse.ArgumentParser(description=__doc__, parents=[common])
    sub = ap.add_subparsers(dest="command", required=True)
    for cmd in ("admit", "publish", "withdraw", "rollback", "validate-registry", "render-catalog"):
        p = sub.add_parser(cmd, parents=[common])
        if cmd in ("admit", "publish"):
            p.add_argument("candidate", nargs="?", type=Path)
            p.add_argument("--zip", type=Path)
            p.add_argument("--provenance", dest="provenance_path", type=Path, required=True)
            p.add_argument("--physical-sgs", action="store_true")
            p.add_argument("--no-peak-recheck", dest="peak_recheck", action="store_false")
            if cmd == "admit":
                p.add_argument("--out", dest="out_path", type=Path)
        elif cmd in ("withdraw", "rollback"):
            p.add_argument("--plugin-id", required=True)
            p.add_argument("--version" if cmd == "withdraw" else "--to-version", required=cmd == "withdraw")
            p.add_argument("--reason", required=cmd == "withdraw")
        else:
            p.add_argument("--static-only", action="store_true")
            if cmd == "render-catalog":
                p.add_argument("--check", dest="check_only", action="store_true")
    return ap

def _run(command, **args):
    if command == "validate-registry":
        reg, ledger = _load_state(**args)
        keys = ("status", "mode", "locked_sdk_commit", "registry_sha256", "active_families", "retired_count")
        return dict(action=command, releases_count=len(ledger["releases"]), **{k: reg[k] for k in keys})
    if command in ("admit", "publish"):
        paths = {args.pop("candidate"), args.pop("zip")} - {None}
        require(len(paths) == 1, "Missing or conflicting positional candidate ZIP and --zip paths")
        return _process_candidate(zip_path=paths.pop(), publishing=command == "publish", **args)
    handlers = {"withdraw": withdraw_release, "rollback": rollback_release, "render-catalog": render_or_check_catalog}
    return handlers[command](**args)

def main(argv=None):
    args = dict(root=ROOT, sdk_path=None) | vars(build_parser().parse_args(argv))
    try:
        pin = args["root"] / "sdk_lock.json"
        require(pin.is_file(), f"Expected SDK lock file: {pin}")
        reader = args["command"] in ("validate-registry", "admit") or args.get("check_only")
        with pin.open("rb") as lock:
            if os.name == "nt" and not reader:
                import msvcrt
                lock.seek(1 << 30); msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            elif os.name != "nt":
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_SH if reader else fcntl.LOCK_EX)
            try:
                res = _run(**args)
            finally:
                if os.name == "nt" and not reader:
                    lock.seek(1 << 30); msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    except Exception as exc:
        res = dict(status="failed", action=args["command"], error_type=type(exc).__name__, error=str(exc))
    print(json.dumps(res, indent=2))
    return int(res["status"] != "passed")

if __name__ == "__main__":
    raise SystemExit(main())
