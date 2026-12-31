#!/usr/bin/env python3
"""Linux `-O -B` E2E & Counterexample Verification Suite for `openwsg/wpapi-marketplace`."""

import argparse, json, os, shutil, subprocess, sys, tempfile, unittest, warnings, zipfile
from unittest.mock import patch
from contextlib import contextmanager
from itertools import product
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

MARKETPLACE_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = MARKETPLACE_ROOT / "tools"
sys.path.insert(0, str(TOOLS_DIR))

from marketplace import PURE_SERVER_REQUIRED_CHECKS, REQUIRED_EVIDENCE_FIELDS, load_and_validate_ledger, withdraw_release
from marketplace_io import DEFAULT_LOCK_PATH, read_json, write_json
from sdk_locate import verify_sdk
from validate_registry import validate_registry_file

SNGN_REPO, SNGN_GUID, SNGN_BUNDLE = "openwsg/native-gain", "f9422f27-b528-497a-835c-3255c9def9c9", "OpenWSG Native Gain.bundle"
EXPECTED_REGISTRY_SHA256 = "57e72f1485699903c97ac8e09d81891e6e9569f3fdbbff8f1a9c19809fe0d33b"
PYTHON_LINE_BUDGET = 960
DIRECT = {"topology": "sample_block", "fault_policy": "bypass_dry"}
SYNTHETIC_RETIRED = {"repository": "openwsg/retired-example", "family": "OLDX", "bundle": "Retired Example.bundle",
                     "guid": "11111111-2222-4333-8444-555555555555", "components": ["OLDM", "OLDS"], "reason": "test tombstone"}

def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise RuntimeError(msg)

def _git_commit(repo_dir: Path, msg: str, *, init: bool = False) -> None:
    init_cmds = [["git", "init", "-b", "main"], ["git", "config", "user.email", "ci@openwsg.local"], ["git", "config", "user.name", "OpenWSG CI"]]
    for cmd in (init_cmds if init else []) + [["git", "add", "-A"], ["git", "commit", "-m", msg]]:
        subprocess.run(cmd, cwd=repo_dir, capture_output=True, check=True, timeout=60)

def _set_project_version(proj_dir: Path, version: str) -> None:
    for rel, xpath in (("Contents/Info.xml", "Versions/PluginExternalVersion"), ("Contents/Resources/Presets/1000.xml", ".//PluginVersion")):
        tree = ET.parse(proj_dir / rel)
        nodes = tree.findall(xpath)
        _require(bool(nodes), f"Missing {xpath} in {rel}")
        for n in nodes:
            n.text = version
        ET.indent(tree)
        tree.write(proj_dir / rel, encoding="utf-8", xml_declaration=True)
    mf = proj_dir / "Contents/manifest.yaml"
    mf.write_text("\n".join(f"  version: {version}" if ln.strip().startswith("version:") else ln for ln in mf.read_text(encoding="utf-8").splitlines()) + "\n", encoding="utf-8", newline="\n")

def _stage_ref_direct(sdk_root: Path, dest: Path, *, repo: str = SNGN_REPO, version: str = "17.2.0.1", tpl0: bool = False) -> Path:
    import yaml
    shutil.copytree(sdk_root / "tests/ref_plugins/ref_direct", dest)
    shutil.copyfile(DEFAULT_LOCK_PATH, dest / "sdk_lock.json")
    pyaml = dest / "plugin.yaml"
    config = yaml.safe_load(pyaml.read_bytes())
    config.update(repository=repo, compute=dict(DIRECT, backends=["host_cpu_direct"], delay_samples=0))
    pyaml.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8", newline="\n")
    if tpl0:
        for rel in ("plugin.yaml", "Contents/Resources/AlgXML/1001.xml", "Contents/Resources/GUIXML/1000.xml", "Contents/Resources/Presets/1000.xml", "Contents/Resources/ProcessXML/1001.xml"):
            fp = dest / rel
            fp.write_text(fp.read_text(encoding="utf-8").replace("SNGN", "TPL0").replace("Nx1A", "TPLM").replace("B2xR", "TPLS"), encoding="utf-8", newline="\n")
    _set_project_version(dest, version)
    _git_commit(dest, f"init {version}", init=True)
    return dest

def run_suite(sdk_arg: Path | None) -> dict[str, Any]:
    _require(sys.platform.startswith("linux"), "Linux host required for marketplace admission")
    sdk_commit = verify_sdk(sdk_arg)["sdk_commit"]
    from wsg_sdk import SDK_ROOT as sdk_root
    from wsg_sdk.admit import validate_rt_evidence
    from wsg_sdk.build import build_plugin
    from wsg_sdk.hygiene import run_hygiene_checks
    from wsg_sdk.model import git_head, sha256_file
    _require(git_head(sdk_root) == sdk_commit, "Suite requires a checkout of the pinned SDK")

    cases = []
    @contextmanager
    def case(name):
        row = {"id": name, "status": "passed", "checks_executed": 0, "evidence": {}}
        cases.append(row)
        try:
            yield row["evidence"]
            _require(row["checks_executed"] > 0, "zero checks executed")
        except Exception as exc:
            row.update(status="failed", error=f"{type(exc).__name__}: {exc}")

    def check(ok, message):
        cases[-1]["checks_executed"] += 1
        _require(ok, message)

    def cli(tool, *args, reject=None, env=None):
        cmd = [sys.executable, "-O", "-B", TOOLS_DIR / tool, *map(str, args)]
        p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=180)
        out = json.loads(p.stdout or "{}")
        ok = p.returncode == 0 and out.get("status") == "passed"
        if reject:
            ok = p.returncode != 0 and out.get("status") == "failed" and reject in out.get("error", "")
        check(ok, f"{args} expected {reject or 'success'}: {p.stderr or p.stdout}")
        return out

    def mkt(*args, root=MARKETPLACE_ROOT, reject=None):
        return cli("marketplace.py", "--sdk", sdk_root, "--root", root, *args, reject=reject)

    registry = read_json(MARKETPLACE_ROOT / "registry/registry.json")
    sample, = registry["plugins"]
    prod_ledger = MARKETPLACE_ROOT / "ledger/releases.json"
    before = prod_ledger.read_bytes()
    clean_env = {k: v for k, v in os.environ.items() if k not in {"WPAPI_SDK", "PYTHONPATH"}}
    with case("pos_production_registry_zero_ledger_catalog_and_hygiene") as ev:
        counts = {p.relative_to(MARKETPLACE_ROOT).as_posix(): len(p.read_bytes().splitlines())
                  for p in MARKETPLACE_ROOT.rglob("*.py") if p.relative_to(MARKETPLACE_ROOT).parts[0] not in {".git", "build"}}
        check(sum(counts.values()) < PYTHON_LINE_BUDGET, f"Python line budget exceeded: {counts}")
        cli("static_gate.py", env=clean_env)
        doc = mkt("validate-registry")
        check(doc["mode"] == "sdk_verified" and doc["active_families"] == ["SFFL"] and doc["releases_count"] == 0, doc)
        static = cli("validate_registry.py", "--static-only", env=clean_env)
        check(doc["registry_sha256"] == static["registry_sha256"] == EXPECTED_REGISTRY_SHA256, "Registry digest drift")
        check(sample["capabilities"]["stateful"] is True and registry["retired"] == [], "Unexpected public registry shape")
        mkt("render-catalog", "--check")
        cli("marketplace.py", "render-catalog", "--check", "--static-only", env=clean_env)
        hygiene = run_hygiene_checks(MARKETPLACE_ROOT, tracked_only=True)
        check(hygiene["status"] == "passed", hygiene["checks"])
        ev.update(registry_sha256=doc["registry_sha256"], python_total_lines=sum(counts.values()), python_files=counts)

    with tempfile.TemporaryDirectory(prefix="mkt-suite-") as td:
        work = Path(td)
        with case("capabilities_and_retired_or_conflicting_identities") as ev:
            bad = [("topology", {}), ("topology", {"fault_policy": "bypass_dry"}), ("topology", dict(DIRECT, topology="host_cpu_direct")),
                   ("fault_policy", {"topology": "sample_block"}), ("fault_policy", dict(DIRECT, fault_policy="restart"))]
            for key in ("server_dsp_with_win_preview", "passive_compute", "unknown", "cue_link", "fixed_sample_rate", "async_compute"):
                bad.append((key, {**DIRECT, key: 1}))
            frozen = SYNTHETIC_RETIRED
            trials = [(key, {"capabilities": caps}) for key, caps in bad] + [
                ("OLDX", {"family": "OLDX"}), ("OLDM", {"family": "OLDM"}), ("OLDS", {"components": {"OLDS": "Run"}}),
                ("SFFL", {"components": {"SFFL": "Run"}}), ("GUID", {"guid": frozen["guid"]}),
                ("bundle", {"bundle": frozen["bundle"].upper()}), ("TPL0", {"family": "TPL0"}),
            ]
            topologies = ("sample_block", "causal_window", "cross_instance_coeff", "waveform_stream")
            for t, fault, flag in product(topologies, ("bypass_dry", "mute_smooth", "hold_safe_coeffs"), (None, False, True)):
                caps = {"topology": t, "fault_policy": fault}
                if flag is not None:
                    caps["async_compute"] = flag
                reason = None
                if (fault == "hold_safe_coeffs") != (t == "cross_instance_coeff") or (t == "waveform_stream" and fault != "bypass_dry"):
                    reason = "fault_policy"
                elif (t == "sample_block" and flag) or (t == "waveform_stream" and not flag):
                    reason = "async_compute"
                trials.append((reason, {"capabilities": caps}))
            for needle, updates in trials:
                path = write_json(work / "probe.json", {"schema": 1, "plugins": [{**sample, **updates}], "retired": [frozen]})
                for static_only in (True, False):
                    try:
                        validate_registry_file(path, sdk_path=sdk_root, lock_path=None, static_only=static_only)
                    except ValueError as exc:
                        check(needle is not None and needle in str(exc), f"{updates}: {exc}")
                    else:
                        check(needle is None, f"accepted {updates}")
            neg = sum(needle is not None for needle, _ in trials)
            ev.update(negative_cases_per_mode=neg, positive_cases_per_mode=len(trials)-neg, matrix_cases_per_mode=36)

        root = work / "market"
        gain = {"repository": SNGN_REPO, "family": "SNGN", "bundle": SNGN_BUNDLE, "guid": SNGN_GUID,
                "components": {"Nx1A": "ProcessLevel", "B2xR": "ProcessLevel"}, "capabilities": DIRECT}
        reg = write_json(root / "registry/registry.json", {**registry, "plugins": [sample, gain]})
        ledger = write_json(root / "ledger/releases.json", {"schema": 1, "releases": []})
        shutil.copyfile(DEFAULT_LOCK_PATH, root / "sdk_lock.json")
        digest = validate_registry_file(reg, sdk_path=sdk_root)["registry_sha256"]
        project = _stage_ref_direct(sdk_root, work / "ref_direct")
        options = dict(registry_path=reg, ledger_path=ledger, pack_zip=True, profile="release")
        v1 = build_plugin(project, work / "v1", **options)
        alt = build_plugin(project, work / "alt", waveslib="17.2.149", **options)
        _set_project_version(project, "17.2.0.2")
        _git_commit(project, "17.2.0.2")
        v2 = build_plugin(project, work / "v2", waveslib="17.2.149", **options)
        prov = read_json(Path(v2["provenance_path"]))

        def candidate(command, rec, reject=None, target=root):
            return mkt(command, "--zip", rec["zip_path"], "--provenance", rec["provenance_path"], root=target, reject=reject)

        def reject_both(rec, reason):
            for command in ("admit", "publish"):
                candidate(command, rec, reason)

        def publish(rec, profile):
            expected = dict(min_waves_version="17.1.42", waveslib_profile=profile, sgs_abi="sg17", tested_hosts=[])
            prior = ledger.read_bytes()
            admitted = candidate("admit", rec)
            check(admitted["admitted"] is True and ledger.read_bytes() == prior, "Admission must be read-only")
            published = candidate("publish", rec)
            check(published["plugin_state"]["latest_active_version"] == rec["version"], "Unexpected active version")
            doc, index = load_and_validate_ledger(ledger, sdk_path=sdk_root, lock_path=None)
            entry = doc["releases"][-1]
            check(index["SNGN", rec["version"]] == entry, "Ledger index mismatch")
            evidence = read_json(root / entry["evidence_path"])
            validate_rt_evidence(evidence["verification"])
            for output in (admitted, published, entry, evidence["verification"]):
                check(output["qualification_stage"] == "release_verified", "Incorrect qualification")
            for output in (rec, admitted, published, entry, evidence):
                check(output["compatibility"] == expected, f"Compatibility drift for {profile}")
            fields = {k: entry[k] for k in REQUIRED_EVIDENCE_FIELDS}
            check(fields == admitted["provenance"] == published["provenance"] == evidence["evidence"], "Evidence mismatch")
            check(fields["registry_sha256"] == digest and fields["sdk_commit"] == sdk_commit and fields["zip_sha256"] == rec["zip_sha256"], "Provenance mismatch")
            gates = {c["id"]: c["status"] for c in evidence["verification"]["checks"]}
            check(all(gates.get(k) == "passed" for k in PURE_SERVER_REQUIRED_CHECKS), gates)
            mkt("render-catalog", "--check", root=root)
            return dict(version=entry["version"], zip_sha256=entry["zip_sha256"], compatibility=entry["compatibility"], checks=gates)

        with case("pos_admit_and_publish_default") as ev:
            ev.update(publish(v1, "17.1.42"))
        stable = ledger.read_bytes()
        with case("neg_unverified_or_misdirected_ledger"):
            probe = shutil.copytree(root, work / "ledger-probe")
            first = json.loads(stable)["releases"][0]
            for change, reason in [({"qualification_stage": "offline_ok"}, "unverified release"), ({"evidence_path": "../other.json"}, "invalid evidence path")]:
                write_json(probe / "ledger/releases.json", {"schema": 1, "releases": [{**first, **change}]})
                mkt("validate-registry", root=probe, reject=reason)
        duplicate = b'{"nested":{"same":1,"same":2}}'
        with case("neg_duplicate_json_keys"):
            for path in (root / "sdk_lock.json", reg, ledger, Path(v2["provenance_path"])):
                original = path.read_bytes()
                try:
                    path.write_bytes(duplicate)
                    candidate("publish", v2, "Duplicate JSON key")
                finally:
                    path.write_bytes(original)
        with case("neg_atomic_replace_and_sync_failure"):
            for dest, reason in ((ledger, "overwrite marketplace state"), (v1["zip_path"], "overwrite input"), (v1["provenance_path"], "overwrite input")):
                mkt("admit", v1["zip_path"], "--provenance", v1["provenance_path"], "--out", dest, root=root, reject=reason)
            def snapshot():
                return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
            prior = snapshot()
            for target in (ledger, root / "CATALOG.md", ledger.parent):
                operation = os.fsync if target.is_dir() else os.replace
                def fail(*args):
                    dest = Path(f"/proc/self/fd/{args[0]}").resolve() if len(args) == 1 else args[1]
                    if dest == target:
                        raise OSError("injected failure")
                    operation(*args)
                with patch.object(os, operation.__name__, fail), unittest.TestCase().assertRaisesRegex(OSError, "injected failure"):
                    withdraw_release(root=root, sdk_path=sdk_root, plugin_id="SNGN", version=v1["version"], reason="fault")
                check(snapshot() == prior, f"Partial update: {target}")
        with case("neg_unsafe_or_truncated_zip"):
            link = zipfile.ZipInfo("link")
            link.external_attr = 0o120777 << 16
            bad_zip = work / "invalid.zip"
            for name, reason in [("file", "Duplicate ZIP"), (link, "ZIP symlink"), ("cut", "not a zip file"), ("crc", "corrupt ZIP"),
                                 ("build_record.json", "Duplicate JSON key"), ("FILE", "Duplicate ZIP"), ("avxprocessor.DLL", "AVXProcessor.dll"),
                                 *((n, "Unsafe ZIP path") for n in ("a/../x", "/x", "C:/x", "D:x", "..\\x", ".git/x", ".Git/x", "Project/x", "file. "))]:
                with warnings.catch_warnings(), zipfile.ZipFile(bad_zip, "w") as archive:
                    warnings.filterwarnings("ignore", "Duplicate name:")
                    archive.writestr("file", b"data")
                    archive.writestr(name, duplicate)
                if name == "cut":
                    bad_zip.write_bytes(bad_zip.read_bytes()[:-12])
                if name == "crc":
                    bad_zip.write_bytes(bad_zip.read_bytes().replace(b"data", b"oops", 1))
                reject_both(dict(v2, zip_path=bad_zip), reason)
            check(ledger.read_bytes() == stable, "Invalid archive mutated ledger")
        with case("neg_immutability_and_forged_provenance"):
            check(alt["zip_sha256"] != v1["zip_sha256"] and alt["version"] == v1["version"], "Invalid alternate ZIP")
            reject_both(alt, "version_reuse_different_zip")
            candidate("publish", v1, "duplicate_version_publish")
            for key, value, reason in (("source_commit", "", "source_commit"), ("sdk_commit", "0"*40, "commit mismatch"),
                                       ("zip_sha256", "f"*64, "zip_sha256"), ("repository", "openwsg/other", "Repository mismatch"),
                                       ("compatibility", v1["compatibility"], "compatibility")):
                forged = write_json(work / "forged.json", {**prov, key: value})
                candidate("publish", dict(v2, provenance_path=forged), reason)
            check(ledger.read_bytes() == stable, "Rejected publication mutated ledger")

        with case("neg_reject_win64_dsp_cpp_and_forged_waveslib_profile"):
            with zipfile.ZipFile(v2["zip_path"]) as zf:
                original = {name: zf.read(name) for name in zf.namelist()}
            record = read_json(original["build_record.json"])
            record["compatibility"] = v1["compatibility"]
            for name, data, reason in ((f"{SNGN_BUNDLE}/Contents/Win64/AVXProcessor.dll", b"MZ", "AVXProcessor.dll"),
                                       ("src/leaked.cpp", b"int leaked;", "no_plugin_source_in_release_zip"),
                                       ("build_record.json", json.dumps(record).encode(), "compatibility mismatch")):
                bad_zip = work / "tampered.zip"
                with zipfile.ZipFile(bad_zip, "w", zipfile.ZIP_DEFLATED) as archive:
                    for path, payload in {**original, name: data}.items():
                        archive.writestr(path, payload)
                bad_prov = write_json(work / "tampered.json", dict(prov, zip_sha256=sha256_file(bad_zip)))
                reject_both(dict(zip_path=bad_zip, provenance_path=bad_prov), reason)
            check(ledger.read_bytes() == stable, "Tampered ZIP mutated ledger")

        with case("neg_reject_tpl0_template_placeholder_identity"):
            tpl = _stage_ref_direct(sdk_root, work / "tpl", repo="openwsg/wpapi-plugin-template", tpl0=True)
            rec = build_plugin(tpl, work / "tpl_out", profile="release", pack_zip=True)
            reject_both(rec, "TPL0")

        with case("neg_abolished_capabilities_sdk_lock_and_bundle_mismatch"):
            for key in ("server_dsp_with_win_preview", "passive_compute"):
                row = {**sample, "capabilities": {**sample["capabilities"], key: True}}
                path = write_json(work / "bad.json", {**registry, "plugins": [row]})
                for flags in (("--static-only",), ("--sdk", sdk_root)):
                    cli("validate_registry.py", *flags, "--registry", path, reject=key)
            lock = write_json(work / "lock.json", {"repository": "openwsg/wpapi-sdk", "sdk_commit": "0"*40})
            cli("validate_registry.py", "--sdk", sdk_root, "--lock", lock, reject="commit mismatch")
            for key, value, reason in (("fixed_sample_rate", 44100, "fixed_sample_rate=44100"), ("sidechain", True, "Sidechain capability mismatch")):
                clone = shutil.copytree(root, work / key)
                row = {**gain, "capabilities": {**DIRECT, key: value}}
                write_json(clone / "registry/registry.json", {**registry, "plugins": [sample, row]})
                candidate("admit", v1, reason, target=clone)

        with case("pos_admit_and_publish_17.2.149") as ev:
            ev.update(publish(v2, "17.2.149"))
        with case("pos_withdraw_blocks_reuse_and_rollback_restoration") as ev:
            clone = shutil.copytree(root, work / "rollback")
            result = mkt("withdraw", "--plugin-id", "SNGN", "--version", v2["version"], "--reason", "gain regression", root=root)
            check(result["plugin_state"]["latest_active_version"] == v1["version"], "Withdrawal failed")
            reject_both(v2, "withdrawn")
            rb = mkt("rollback", "--plugin-id", "SNGN", "--to-version", v1["version"], "--reason", "regression", root=clone)
            check(rb["restored_version"] == v1["version"] and rb["restored_zip_sha256"] == v1["zip_sha256"] and rb["withdrawn_versions_now"] == [v2["version"]], rb)
            check(run_hygiene_checks(root, tracked_only=False)["status"] == "passed", "Temporary marketplace failed hygiene")
            check(prod_ledger.read_bytes() == before and json.loads(before)["releases"] == [], "Production ledger changed")
            check([p.name for p in (MARKETPLACE_ROOT / "evidence").iterdir()] == [".gitkeep"], "Production evidence changed")
            ev.update(restored_version=rb["restored_version"], withdrawn_versions=rb["withdrawn_versions_now"])

    failed = sum(c["status"] != "passed" for c in cases)
    return {"status": "failed" if failed else "passed", "architecture": "openwsg-pure-server", "locked_sdk_commit": sdk_commit,
            "total_cases": len(cases), "passed_cases": len(cases)-failed, "failed_cases": failed,
            "total_checks_executed": sum(c["checks_executed"] for c in cases), "cases": cases}

class TestMarketplace(unittest.TestCase):
    def test_pure_server_marketplace_suite(self) -> None:
        report = run_suite(None)
        _require(report["status"] == "passed", json.dumps(report, indent=2))

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sdk", type=Path, default=None)
    report = run_suite(ap.parse_args(argv).sdk)
    sys.stdout.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return 0 if report["status"] == "passed" else 1

if __name__ == "__main__":
    raise SystemExit(main())
