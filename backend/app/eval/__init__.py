"""Offline Tanglish evaluation package with lazy PEP 562 exports for CLI warning safety."""

from typing import Any

from app.eval.loader import (
    DEFAULT_DATASET_DIR,
    DatasetLoadError,
    load_dataset,
    load_manifest,
)
from app.eval.normalization import (
    TANGLISH_VARIANT_MAP,
    detect_script_bucket,
    extract_critical_tokens,
    normalize_text_basic,
    normalize_text_tanglish,
    normalize_unicode_nfc,
    skeletonize_for_leakage,
    tokenize_multilingual,
)
from app.eval.schema import DATASET_VERSION, DatasetExample, DatasetManifest

__all__ = [
    "DATASET_VERSION",
    "DEFAULT_DATASET_DIR",
    "TANGLISH_VARIANT_MAP",
    "BenchmarkRunReport",
    "DatasetExample",
    "DatasetLoadError",
    "DatasetManifest",
    "EnglishKeywordBaseline",
    "IntentPrediction",
    "PolicyGroundingMetricsReport",
    "QualityReport",
    "SemanticMetricsReport",
    "TanglishLexiconBaseline",
    "TranscriptionMetricsReport",
    "detect_script_bucket",
    "extract_critical_tokens",
    "load_dataset",
    "load_manifest",
    "normalize_text_basic",
    "normalize_text_tanglish",
    "normalize_unicode_nfc",
    "run_offline_benchmark",
    "run_quality_checks",
    "scan_text_for_pii",
    "skeletonize_for_leakage",
    "tokenize_multilingual",
]

_LAZY_EXPORTS: dict[str, str] = {
    "QualityReport": "app.eval.quality",
    "run_quality_checks": "app.eval.quality",
    "scan_text_for_pii": "app.eval.quality",
    "IntentPrediction": "app.eval.metrics",
    "PolicyGroundingMetricsReport": "app.eval.metrics",
    "SemanticMetricsReport": "app.eval.metrics",
    "TranscriptionMetricsReport": "app.eval.metrics",
    "EnglishKeywordBaseline": "app.eval.baselines",
    "TanglishLexiconBaseline": "app.eval.baselines",
    "BenchmarkRunReport": "app.eval.harness",
    "run_offline_benchmark": "app.eval.harness",
}


def __getattr__(name: str) -> Any:
    """Lazy-load CLI/eval submodules to avoid runpy RuntimeWarning on `python -m`."""
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is not None:
        import importlib

        mod = importlib.import_module(module_name)
        return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
