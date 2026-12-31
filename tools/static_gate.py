#!/usr/bin/env python3
"""Zero-secret fork-PR static gate for openwsg/wpapi-marketplace."""

import argparse, ast, json, subprocess
from pathlib import Path

from marketplace_io import ROOT, load_sdk_lock

FORBIDDEN_EXTS = frozenset({".c", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".dll", ".so", ".dylib", ".exe", ".zip", ".bin", ".npz", ".wav"})
TEXT_EXTS = frozenset({".py", ".md", ".json", ".yaml", ".yml", ".txt"})

def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    tracked = subprocess.check_output(["git", "-C", str(ROOT), "ls-files", "-z"]).decode().split("\0")[:-1]
    if not tracked:
        raise RuntimeError("No tracked files found in git index")
    bad = [r for r in tracked if Path(r).suffix.lower() in FORBIDDEN_EXTS or ".bundle/" in r.lower().replace("\\", "/")]
    if bad:
        raise ValueError(f"Forbidden plugin source/binary artifacts tracked: {bad}")
    errs = [f"CRLF:{r}" for r in tracked if Path(r).suffix in TEXT_EXTS and b"\r\n" in (ROOT / r).read_bytes()]
    for rel in (r for r in tracked if r.endswith(".py")):
        errs.extend(f"assert:{rel}:{n.lineno}" for n in ast.walk(ast.parse((ROOT / rel).read_bytes(), filename=rel)) if isinstance(n, ast.Assert))
    if errs:
        raise ValueError(f"Static hygiene violations: {errs}")
    print(json.dumps({"status": "passed", "tracked_files": len(tracked), **load_sdk_lock()}, indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
