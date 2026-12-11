"""Build the reviewed source and demo snapshot as a deterministic local ZIP."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
TARGET = "BatchCheck-reconciliation-only-candidate.zip"
LOCK = "qa/release-lock.json"
DEMO = "BatchCheck-v0.3-demo.pyz"
SOURCE_FILES = (
    "LICENSE", "README.md", "docs/record-source-at-download.md",
    "examples/checked/batch.json", "examples/checked/download-manifest.json",
    "examples/checked/raw/errors.jsonl", "examples/checked/raw/outputs.jsonl", "examples/checked/raw/requests.jsonl",
    "examples/unbound/batch_snapshot.json", "examples/unbound/error.jsonl", "examples/unbound/output.jsonl",
    "examples/chat/error.jsonl", "examples/chat/output.jsonl",
    "examples/reconcile/requests.jsonl", "examples/reconcile/batch_output.jsonl", "examples/reconcile/batch_error.jsonl",
    "openai_batch_folder_to_csv.py", "preview_unbound_files.py",
    "qa/README.md", "qa/build_demo.py", "qa/build_release.py", "qa/fixtures/folder-preview.json", "qa/smoke.py",
)
ZIP_FILES = sorted((*SOURCE_FILES, LOCK, DEMO))


class BuildError(Exception):
    pass


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_from_source(name):
    p = ROOT / name
    if p.is_symlink() or not p.resolve().is_relative_to(ROOT) or not p.is_file():
        raise BuildError(f"missing or unsafe source file: {name}")
    return p.read_bytes()


def lock_entry(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def unique_pairs(pairs):
    result = {}
    for k,v in pairs:
        if k in result:
            raise BuildError("duplicate key in release lock")
        result[k] = v
    return result


def stage_locked_files(stage):
    lock_bytes = read_from_source(LOCK)
    lock = json.loads(lock_bytes, object_pairs_hook=unique_pairs)
    if (not isinstance(lock, dict) or set(lock) != {"schema", "files", "generated_demo_sha256"}
            or type(lock["schema"]) is not int or lock["schema"] != 1
            or not isinstance(lock["files"], dict) or set(lock["files"]) != set(SOURCE_FILES)
            or not all(lock_entry(value) for value in lock["files"].values())
            or not lock_entry(lock["generated_demo_sha256"])):
        raise BuildError("release lock schema or exact source file list does not match")
    for name in SOURCE_FILES:
        data = read_from_source(name)
        if sha(data) != lock["files"][name]:
            raise BuildError(f"source checksum changed: {name}")
        dest = stage / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    (stage / LOCK).write_bytes(lock_bytes)
    return lock


def run_checked(stage, scratch, script, *args):
    # App builders need no credentials, home directory, or environment-defined import paths.
    clean_env = {"TMPDIR": str(scratch), "LANG": "C.UTF-8"}
    run = subprocess.run([sys.executable, "-I", "-B", script, *map(str,args)], cwd=stage,
                         env=clean_env, capture_output=True, timeout=30, check=False)
    sys.stdout.buffer.write(run.stdout)
    sys.stderr.buffer.write(run.stderr)
    if run.returncode:
        raise BuildError(f"{script} failed (exit {run.returncode}); no release archive was written")


def write_verified_archive(path, stage, lock):
    expected = {**lock["files"], DEMO: lock["generated_demo_sha256"], LOCK:sha((stage / LOCK).read_bytes())}
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_STORED) as z:
        for name in ZIP_FILES:
            contents = (stage / name).read_bytes()
            if sha(contents) != expected[name]:
                raise BuildError(f"staged checksum changed: {name}")
            info = zipfile.ZipInfo(name, (2026, 12, 10, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            z.writestr(info, contents)
    with zipfile.ZipFile(path) as z:
        if z.namelist() != ZIP_FILES or any(sha(z.read(n)) != expected[n] for n in ZIP_FILES):
            raise BuildError("release archive did not verify")
    return sha(path.read_bytes())


def main():
    if sys.version_info < (3, 11):
        raise BuildError("Python 3.11+ is required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path(TARGET), help="new local ZIP path (default: %(default)s)")
    args = parser.parse_args()
    out = args.out.absolute()
    if out.suffix != ".zip" or not out.parent.is_dir():
        raise BuildError("choose a .zip name inside an existing local output directory")
    if out.exists() or out.is_symlink():
        raise BuildError("output path already exists; nothing was overwritten")
    # Keep the final temporary archive on the destination filesystem so publication into the *local*
    # path can use a no-overwrite atomic hard link. It remains private and disposable until checks pass.
    with tempfile.TemporaryDirectory(prefix=".batchcheck-build-", dir=out.parent) as work:
        work = Path(work)
        stage = work / "staged"; stage.mkdir()
        scratch = work / "tests"; scratch.mkdir()
        lock = stage_locked_files(stage)
        run_checked(stage, scratch, "qa/build_demo.py", stage / DEMO)
        if sha((stage / DEMO).read_bytes()) != lock["generated_demo_sha256"]:
            raise BuildError("rebuilt demo checksum differs from the reviewed lock")
        run_checked(stage, scratch, "qa/smoke.py")
        if any(scratch.iterdir()):
            raise BuildError("smoke left temporary outputs")
        archive = work / "verified.zip"
        result = write_verified_archive(archive, stage, lock)
        os.link(archive, out)  # Unchanged if another file appeared at the destination meanwhile.
    print(f"Built {out.name} | SHA-256 {result}")


if __name__ == "__main__":
    try:
        main()
    except (BuildError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"BUILD FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1)
