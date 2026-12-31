"""Strict offline marketplace inputs, SDK lock validation, and durable file replacement."""
import hashlib, json, os, re, stat, tempfile, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LOCK_PATH = ROOT / "sdk_lock.json"
COMMIT = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")

def require(condition, message):
    if not condition:
        raise ValueError(message)

def read_json(source):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "Duplicate JSON key")
        return obj
    if not isinstance(source, bytes) and not source.is_file():
        raise FileNotFoundError(f"Expected JSON file: {source}")
    raw = source if isinstance(source, bytes) else source.read_bytes()
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique)

def load_sdk_lock(lock_path=DEFAULT_LOCK_PATH):
    doc = read_json(Path(lock_path))
    require(
        isinstance(doc, dict) and ({"repository", "sdk_commit"} <= doc.keys() <= {"repository", "sdk_commit", "sdk_archive_sha256"}),
        f"Invalid SDK lock structure in {lock_path}",
    )
    require(doc["repository"] == "openwsg/wpapi-sdk", "Invalid SDK repository")
    for field, pattern in (("sdk_commit", COMMIT), ("sdk_archive_sha256", SHA256)):
        require(
            field not in doc or (isinstance(doc[field], str) and bool(pattern.fullmatch(doc[field]))),
            f"Invalid {field} in {lock_path}",
        )
    return doc

def registry_digest(doc):
    """Independent offline cross-check for the SDK's full registry digest."""
    canonical = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()

def inspect_zip(path: Path) -> None:
    if not path.is_file() or path.suffix.lower() != ".zip":
        raise FileNotFoundError(f"Candidate .zip archive not found: {path}")
    seen = set()
    with zipfile.ZipFile(path) as archive:
        for member in archive.infolist():
            name = member.orig_filename
            key = name.removesuffix("/").casefold()
            parts = key.split("/")
            require(not re.search(r'[<>:"\\|?*\x00-\x1f]', key) and not any(
                not p or p.endswith((".", " ")) or p in {".git", "project"} for p in parts), f"Unsafe ZIP path: {name!r}")
            require(parts[-1] != "avxprocessor.dll", f"Abolished AVXProcessor.dll: {name!r}")
            require(not stat.S_ISLNK(member.external_attr >> 16), f"ZIP symlink: {name!r}")
            require(key not in seen, f"Duplicate ZIP member: {name!r}")
            seen.add(key)
            if key in {"build_record.json", "manifest.json", "contract/contract.json", "fixtures/fixtures_manifest.json"}:
                read_json(archive.read(member))
        if not seen or archive.testzip() is not None:
            raise zipfile.BadZipFile("Empty or corrupt ZIP")

def replace_file(path: Path, data: bytes, *, validate=None, undo=None) -> None:
    # Sync the containing directory and any newly created directory entries.
    parents = []
    for directory in path.parents:
        parents.append(directory)
        if directory.exists():
            break
    path.parent.mkdir(parents=True, exist_ok=True)
    prior = path.read_bytes() if undo and path.exists() else None
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            if os.name == "posix" and path.exists():
                os.fchmod(stream.fileno(), stat.S_IMODE(path.stat().st_mode))
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if validate:
            validate(tmp)
        os.replace(tmp, path)
        if undo:
            if prior is None:
                undo.callback(path.unlink)
            else:
                undo.callback(replace_file, path, prior)
    finally:
        tmp.unlink(missing_ok=True)
    if os.name == "posix":
        for directory in parents:
            fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

def write_json(path, obj, **options):
    replace_file(path, (json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode(), **options)
    return path
