"""Dataset loader with SHA-256 checksum, ordering, newline, and full manifest count verification."""

import hashlib
import json
from collections import Counter
from pathlib import Path

from app.eval.schema import DatasetExample, DatasetManifest, DatasetSplit

DEFAULT_DATASET_DIR = Path(__file__).resolve().parents[2] / "eval_data" / "tanglish_v1"


class DatasetLoadError(ValueError):
    """Raised when a dataset JSONL or manifest fails integrity or schema verification."""


def compute_file_sha256(path: Path) -> str:
    """Return lowercase hex SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(dataset_dir: Path = DEFAULT_DATASET_DIR) -> DatasetManifest:
    """Load and validate manifest.json from dataset_dir."""
    manifest_path = dataset_dir / "manifest.json"
    if not manifest_path.is_file():
        raise DatasetLoadError(f"Manifest not found: {manifest_path}")
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        return DatasetManifest.model_validate(payload)
    except Exception as exc:
        raise DatasetLoadError(f"Invalid manifest at {manifest_path}: {exc}") from exc


def load_dataset(
    dataset_dir: Path = DEFAULT_DATASET_DIR,
    *,
    split: DatasetSplit | None = None,
    verify_checksum: bool = True,
) -> list[DatasetExample]:
    """Load, verify, and validate dataset.jsonl with optional split filtering."""
    jsonl_path = dataset_dir / "dataset.jsonl"
    if not jsonl_path.is_file():
        raise DatasetLoadError(f"Dataset file not found: {jsonl_path}")

    raw_bytes = jsonl_path.read_bytes()
    if b"\r" in raw_bytes:
        raise DatasetLoadError(
            f"{jsonl_path}: JSONL file must use LF-only line endings (found CR)."
        )
    raw_text = raw_bytes.decode("utf-8")
    if not raw_text.endswith("\n") or raw_text.endswith("\n\n"):
        raise DatasetLoadError(
            f"{jsonl_path}: JSONL file must end with exactly one trailing newline."
        )

    manifest: DatasetManifest | None = None
    if verify_checksum:
        manifest = load_manifest(dataset_dir)
        actual_sha = compute_file_sha256(jsonl_path)
        if actual_sha != manifest.sha256_jsonl:
            raise DatasetLoadError(
                f"SHA-256 mismatch for {jsonl_path}: "
                f"actual={actual_sha} expected={manifest.sha256_jsonl}"
            )

    examples: list[DatasetExample] = []
    seen_ids: set[str] = set()
    raw_lines = raw_text.splitlines()
    for line_no, raw in enumerate(raw_lines, start=1):
        if not raw.strip():
            raise DatasetLoadError(f"{jsonl_path}:{line_no}: empty blank line in JSONL")
        try:
            obj = json.loads(raw)
            example = DatasetExample.model_validate(obj)
        except Exception as exc:
            raise DatasetLoadError(f"{jsonl_path}:{line_no}: invalid example: {exc}") from exc
        if example.example_id in seen_ids:
            raise DatasetLoadError(
                f"{jsonl_path}:{line_no}: duplicate example_id {example.example_id!r}"
            )
        expected_id = f"TG-{line_no:04d}"
        if example.example_id != expected_id:
            raise DatasetLoadError(
                f"{jsonl_path}:{line_no}: expected sequential example_id {expected_id!r}, "
                f"got {example.example_id!r}"
            )
        seen_ids.add(example.example_id)
        examples.append(example)

    if manifest is not None:
        if len(examples) != manifest.total_examples:
            raise DatasetLoadError(
                f"Example count mismatch: actual={len(examples)} expected={manifest.total_examples}"
            )
        versions = {ex.dataset_version for ex in examples}
        if versions != {manifest.dataset_version}:
            raise DatasetLoadError(
                f"Dataset version mismatch: actual={sorted(versions)} expected={manifest.dataset_version}"
            )
        reconcile = (
            ("split_counts", manifest.split_counts, dict(sorted(Counter(e.split for e in examples).items()))),
            ("scenario_counts", manifest.scenario_counts, dict(sorted(Counter(e.scenario_category for e in examples).items()))),
            ("script_counts", manifest.script_counts, dict(sorted(Counter(e.script_type for e in examples).items()))),
            ("intent_counts", manifest.intent_counts, dict(sorted(Counter(e.intent_label for e in examples).items()))),
            ("difficulty_counts", manifest.difficulty_counts, dict(sorted(Counter(e.difficulty for e in examples).items()))),
            ("language_pattern_counts", manifest.language_pattern_counts, dict(sorted(Counter(e.language_pattern for e in examples).items()))),
        )
        for name, expected_map, actual_map in reconcile:
            if expected_map != actual_map:
                raise DatasetLoadError(
                    f"manifest.{name} mismatch: actual={actual_map} expected={expected_map}"
                )

    if split is not None:
        return [ex for ex in examples if ex.split == split]
    return examples
