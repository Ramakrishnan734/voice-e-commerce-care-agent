"""Milestone 30 benchmark runner & cost model package (all-lazy PEP 562 exports)."""

from __future__ import annotations

from typing import Any

_LAZY_EXPORTS: dict[str, str] = {
    # contracts
    "SCHEMA_VERSION": "app.benchmark.contracts",
    "EXECUTION_MODE_BANNERS": "app.benchmark.contracts",
    "BenchmarkReport": "app.benchmark.contracts",
    "BenchmarkRunConfig": "app.benchmark.contracts",
    "BillingUnit": "app.benchmark.contracts",
    "CallResult": "app.benchmark.contracts",
    "CallStatus": "app.benchmark.contracts",
    "CallUsageRecord": "app.benchmark.contracts",
    "CompletionStatus": "app.benchmark.contracts",
    "ComponentCostBreakdown": "app.benchmark.contracts",
    "ConcurrencyConfig": "app.benchmark.contracts",
    "CostAssumptions": "app.benchmark.contracts",
    "CostEstimateReport": "app.benchmark.contracts",
    "CurrencyCode": "app.benchmark.contracts",
    "EstimateCompleteness": "app.benchmark.contracts",
    "ExecutionMode": "app.benchmark.contracts",
    "ExecutorKind": "app.benchmark.contracts",
    "FirstResponseMetricKind": "app.benchmark.contracts",
    "FxRateAssumption": "app.benchmark.contracts",
    "LatencyDistribution": "app.benchmark.contracts",
    "PipelineLayer": "app.benchmark.contracts",
    "PricingEntry": "app.benchmark.contracts",
    "PricingLayer": "app.benchmark.contracts",
    "PricingStatus": "app.benchmark.contracts",
    "ProviderTargetSpec": "app.benchmark.contracts",
    "ReliabilitySummary": "app.benchmark.contracts",
    "ReproducibilityMetadata": "app.benchmark.contracts",
    "ResourceUsageSummary": "app.benchmark.contracts",
    "STTAnchor": "app.benchmark.contracts",
    "ScenarioCostComparison": "app.benchmark.contracts",
    "StageAttemptUsage": "app.benchmark.contracts",
    "StageLatencyMs": "app.benchmark.contracts",
    "UsageProvenance": "app.benchmark.contracts",
    "UserPriceOverride": "app.benchmark.contracts",
    "VolumeCostProjection": "app.benchmark.contracts",
    "WarmupSummary": "app.benchmark.contracts",
    "WorkloadDefinition": "app.benchmark.contracts",
    "WorkloadItem": "app.benchmark.contracts",
    "WorkloadSourceKind": "app.benchmark.contracts",
    "canonical_sha256": "app.benchmark.contracts",
    "compute_config_sha256": "app.benchmark.contracts",
    "compute_workload_sha256": "app.benchmark.contracts",
    "determine_completion_status": "app.benchmark.contracts",
    "validate_config_and_workload": "app.benchmark.contracts",
    # metrics
    "FAILURE_INCLUSIVE_KEY": "app.benchmark.metrics",
    "PRIMARY_LATENCY_FIELDS": "app.benchmark.metrics",
    "aggregate_benchmark_metrics": "app.benchmark.metrics",
    "compute_latency_distribution": "app.benchmark.metrics",
    # cost_model
    "DEFAULT_COMPARISON_STACKS": "app.benchmark.cost_model",
    "DEFAULT_FX_RATE": "app.benchmark.cost_model",
    "DEFAULT_MONTHLY_CALL_VOLUMES": "app.benchmark.cost_model",
    "PRICING_CATALOG": "app.benchmark.cost_model",
    "PRICING_CATALOG_VERSION": "app.benchmark.cost_model",
    "PRICING_RETRIEVED_DATE": "app.benchmark.cost_model",
    "compare_provider_stacks": "app.benchmark.cost_model",
    "estimate_costs": "app.benchmark.cost_model",
    "resolve_pricing_entry": "app.benchmark.cost_model",
    # reporting
    "MAX_ARTIFACT_BYTES": "app.benchmark.reporting",
    "ReportSafetyError": "app.benchmark.reporting",
    "assert_report_safe": "app.benchmark.reporting",
    "format_console_summary": "app.benchmark.reporting",
    "neutralize_csv_cell": "app.benchmark.reporting",
    "sanitize_benchmark_text": "app.benchmark.reporting",
    "serialize_calls_csv": "app.benchmark.reporting",
    "serialize_cost_comparisons_csv": "app.benchmark.reporting",
    "serialize_report_json": "app.benchmark.reporting",
    "write_text_atomic": "app.benchmark.reporting",
    # runner
    "BenchmarkProviderBundle": "app.benchmark.runner",
    "LiveGateDeniedError": "app.benchmark.runner",
    "VoicePipelineCallExecutor": "app.benchmark.runner",
    "build_mock_provider_bundle": "app.benchmark.runner",
    "run_benchmark": "app.benchmark.runner",
    "validate_live_provider_gate": "app.benchmark.runner",
    # scenarios
    "SCENARIO_REGISTRY": "app.benchmark.scenarios",
    "build_synthetic_workload": "app.benchmark.scenarios",
    "build_tanglish_metadata_workload": "app.benchmark.scenarios",
    "run_named_scenario": "app.benchmark.scenarios",
}

__all__ = sorted(_LAZY_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    """Lazy-load benchmark submodules to avoid runpy RuntimeWarning under `python -m`."""
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is not None:
        import importlib

        mod = importlib.import_module(module_name)
        return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
