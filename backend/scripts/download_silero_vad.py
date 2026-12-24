"""Reproducible offline acquisition and integrity verification for Silero VAD v6.3 ONNX.

Upstream: https://github.com/snakers4/silero-vad (tag v6.3, MIT License)
Artifact: src/silero_vad/data/silero_vad.onnx (2,204,103 bytes)

Usage:
    python backend/scripts/download_silero_vad.py
    python backend/scripts/download_silero_vad.py --output /path/to/silero_vad.onnx
    python backend/scripts/download_silero_vad.py --verify-only

This script is intentionally NOT invoked during application startup.
"""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request

SILERO_VAD_TAG = "v6.3"
SILERO_VAD_LICENSE = "MIT"
SILERO_VAD_URL = (
    "https://raw.githubusercontent.com/snakers4/silero-vad/v6.3/src/silero_vad/data/silero_vad.onnx"
)
SILERO_VAD_EXPECTED_SIZE = 2_204_103
SILERO_VAD_EXPECTED_GIT_BLOB_SHA1 = "f3aa68d990e039c19832edc9c04f79e473bf71b3"
SILERO_VAD_V6_3_SHA256: str = "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _default_output_path() -> Path:
    env_path = os.getenv("VAD_MODEL_PATH", "").strip()
    if env_path:
        return Path(env_path)
    return _repo_root() / "backend" / "models" / "silero_vad.onnx"


def compute_hashes(data: bytes) -> tuple[str, str]:
    """Return `(sha256_hex, git_blob_sha1_hex)` for raw model bytes."""
    sha256 = hashlib.sha256(data).hexdigest()
    git_header = f"blob {len(data)}\0".encode("ascii")
    git_sha1 = hashlib.sha1(git_header + data).hexdigest()
    return sha256, git_sha1


def verify_bytes(data: bytes) -> tuple[str, str]:
    """Validate byte size, Git blob SHA-1, and optional pinned SHA-256."""
    size = len(data)
    if size != SILERO_VAD_EXPECTED_SIZE:
        raise ValueError(
            f"Unexpected model size: got {size} bytes, expected {SILERO_VAD_EXPECTED_SIZE} bytes."
        )
    sha256, git_sha1 = compute_hashes(data)
    if git_sha1 != SILERO_VAD_EXPECTED_GIT_BLOB_SHA1:
        raise ValueError(
            f"Git blob SHA-1 mismatch: got {git_sha1}, "
            f"expected {SILERO_VAD_EXPECTED_GIT_BLOB_SHA1}."
        )
    if SILERO_VAD_V6_3_SHA256 and sha256 != SILERO_VAD_V6_3_SHA256:
        raise ValueError(
            f"SHA-256 mismatch: got {sha256}, expected {SILERO_VAD_V6_3_SHA256}."
        )
    return sha256, git_sha1


def download_and_verify(output_path: Path, *, timeout_seconds: float = 30.0) -> tuple[str, str]:
    """Download Silero VAD v6.3 ONNX into a temp file, verify integrity, and atomically rename."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_name(f".{output_path.name}.tmp.{os.getpid()}")
    try:
        req = urllib.request.Request(
            SILERO_VAD_URL,
            headers={"User-Agent": "voicecare-v2-model-fetcher/1.0"},
        )
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Unexpected HTTP status {resp.status} from {SILERO_VAD_URL}")
            data = resp.read(SILERO_VAD_EXPECTED_SIZE + 1)

        sha256, git_sha1 = verify_bytes(data)

        with open(tmp_path, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())

        os.replace(tmp_path, output_path)
        return sha256, git_sha1
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download and verify Silero VAD v6.3 ONNX.")
    parser.add_argument(
        "--output",
        type=Path,
        default=_default_output_path(),
        help="Destination path (defaults to $VAD_MODEL_PATH or backend/models/silero_vad.onnx).",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify existing local model file without making network requests.",
    )
    args = parser.parse_args(argv)
    target = args.output.expanduser()

    try:
        if args.verify_only:
            if not target.is_file():
                print(f"ERROR: model file not found: {target}", file=sys.stderr)
                return 1
            sha256, git_sha1 = verify_bytes(target.read_bytes())
            print(
                f"VERIFIED {target} (tag={SILERO_VAD_TAG}, license={SILERO_VAD_LICENSE}, "
                f"size={target.stat().st_size}, git_sha1={git_sha1}, sha256={sha256})"
            )
            return 0

        sha256, git_sha1 = download_and_verify(target)
        print(
            f"DOWNLOADED_AND_VERIFIED {target} (tag={SILERO_VAD_TAG}, license={SILERO_VAD_LICENSE}, "
            f"size={target.stat().st_size}, git_sha1={git_sha1}, sha256={sha256})"
        )
        return 0
    except (ValueError, RuntimeError, urllib.error.URLError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
