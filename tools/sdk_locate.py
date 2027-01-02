"""Explicit SDK bootstrap; offline lock validation lives in `marketplace_io`."""
import os, sys
from pathlib import Path
from marketplace_io import DEFAULT_LOCK_PATH, load_sdk_lock, require

def verify_sdk(explicit=None, lock_path=DEFAULT_LOCK_PATH, *, static_only=False):
    if static_only:
        return load_sdk_lock(lock_path) if lock_path is not None else {"repository": "openwsg/wpapi-sdk", "sdk_commit": None}
    if lock_path is not None:
        require(Path(lock_path).is_file(), f"Expected SDK lock file: {lock_path}")
    raw = (str(explicit) if explicit is not None else os.environ.get("WPAPI_SDK", "")).strip()
    if not raw:
        raise FileNotFoundError("Missing SDK location: pass --sdk <wpapi-sdk-path> or set WPAPI_SDK")
    root = Path(raw).expanduser().resolve()
    if not (root / "wsg_sdk/__init__.py").is_file():
        raise FileNotFoundError(f"Invalid WPAPI SDK at {root}")
    sys.path.insert(0, str(root))
    try:
        from wsg_sdk import SDK_ROOT, model
        require(SDK_ROOT == root, f"Loaded SDK does not match requested SDK at {root}")
        return model.verify_sdk_lock(root, lock_path) if lock_path is not None else {"repository": model.EXPECTED_SDK_REPO, "sdk_commit": model.git_head(root)}
    finally:
        sys.path.pop(0)
