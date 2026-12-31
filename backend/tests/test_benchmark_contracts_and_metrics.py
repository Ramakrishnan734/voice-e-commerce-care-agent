"""Unit tests for M30 frozen Pydantic v2 contracts, invariants, and R-1 metric aggregators."""

from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from app.benchmark.contracts import (
    EXECUTION_MODE_BANNERS,
    BenchmarkRunConfig,
    CallResult,
    CallUsageRecord,
    ConcurrencyConfig,
    CostAssumptions,
    FxRateAssumption,
    PricingEntry,
    ProviderTargetSpec,
    ReliabilitySummary,
    ReproducibilityMetadata,
    StageLatencyMs,
    UserPriceOverride,
    WorkloadDefinition,
    WorkloadItem,
    compute_config_sha256,
    compute_workload_sha256,
    determine_completion_status,
    validate_config_and_workload,
)
from app.benchmark.metrics import (
    FAILURE_INCLUSIVE_KEY,
    aggregate_benchmark_metrics,
    compute_latency_distribution,
)


def _mock_target(layer: str = "stt") -> ProviderTargetSpec:
    return ProviderTargetSpec(
        layer=layer,  # type: ignore[arg-type]
        provider_name="mock",
        model_name=f"mock-{layer}",
        is_mock=True,
        api_protocol="in_memory_mock",
    )


def _live_target(layer: str = "stt", provider: str = "groq", model: str = "whisper-large-v3-turbo") -> ProviderTargetSpec:
    return ProviderTargetSpec(
        layer=layer,  # type: ignore[arg-type]
        provider_name=provider,
        model_name=model,
        is_mock=False,
        api_protocol="http_batch",
    )


def _base_usage(**overrides: object) -> CallUsageRecord:
    data: dict[str, object] = {
        "audio_duration_seconds": 3.0,
        "audio_duration_provenance": "measured_exact",
        "classifier_input_tokens": None,
        "classifier_cached_input_tokens": None,
        "classifier_output_tokens": None,
        "classifier_token_provenance": "unavailable",
        "response_input_tokens": 100,
        "response_output_tokens": 20,
        "response_token_provenance": "estimated_from_text",
        "tts_input_chars": 40,
        "tts_chars_provenance": "measured_exact",
        "request_count": 3,
        "attempt_records": [],
    }
    data.update(overrides)
    return CallUsageRecord.model_validate(data)


def _make_call(
    idx: int = 0,
    *,
    status: str = "success",
    attempts: int = 1,
    error_category: str | None = None,
    stt_ms: float | None = 10.0,
    stt_anchor: str = "eos_to_final",
    pipeline_ttfa_ms: float | None = 50.0,
    first_kind: str = "ttfa_audio",
    end_to_end_ms: float = 100.0,
    scheduled_delay_ms: float | None = None,
) -> CallResult:
    return CallResult(
        call_index=idx,
        workload_item_id=f"item-{idx}",
        status=status,  # type: ignore[arg-type]
        attempts=attempts,
        retries=attempts - 1,
        error_category=error_category,  # type: ignore[arg-type]
        error_code="err" if status not in ("success", "cancelled") else None,
        error_message="boom" if status not in ("success", "cancelled") else None,
        provider_used={"stt": "mock"},
        latencies=StageLatencyMs(
            stt_ms=stt_ms,
            stt_anchor=stt_anchor if stt_ms is not None else "unavailable",  # type: ignore[arg-type]
            pipeline_ttfa_ms=pipeline_ttfa_ms,
            first_response_metric_kind=first_kind if pipeline_ttfa_ms is not None else "unavailable",  # type: ignore[arg-type]
            end_to_end_ms=end_to_end_ms,
            scheduled_delay_ms=scheduled_delay_ms,
        ),
        usage=_base_usage(),
    )


def test_bool_rejection_and_frozen_extra_forbid() -> None:
    with pytest.raises((ValidationError, TypeError)):
        ConcurrencyConfig(concurrency=True)  # type: ignore[arg-type]
    with pytest.raises((ValidationError, TypeError)):
        StageLatencyMs(end_to_end_ms=False)  # type: ignore[arg-type]
    with pytest.raises((ValidationError, TypeError)):
        CostAssumptions(
            pricing_stack_name="s",
            fx_rate=FxRateAssumption(inr_per_usd=94.0, source_label="x", retrieved_date="2026-12-31"),
            turns_per_call=1,
            monthly_call_volumes=[True],  # type: ignore[list-item]
        )
    with pytest.raises((ValidationError, TypeError)):
        ReliabilitySummary(
            planned_calls=1,
            executed_calls=1,
            unstarted_calls=0,
            successful_calls=0,
            failed_calls=1,
            timeout_calls=0,
            rate_limited_calls=0,
            cancelled_calls=0,
            total_retries=0,
            calls_with_retries=0,
            success_rate=0.0,
            error_rate=1.0,
            timeout_rate=0.0,
            rate_limit_rate=0.0,
            cancellation_rate=0.0,
            retry_rate=0.0,
            mean_retries_per_call=0.0,
            error_category_counts={"protocol": True},  # type: ignore[dict-item]
            measured_wall_clock_seconds=1.0,
            throughput_calls_per_sec=1.0,
            successful_calls_per_sec=0.0,
        )
    with pytest.raises(ValidationError):
        StageLatencyMs(end_to_end_ms=math.nan)
    with pytest.raises(ValidationError):
        StageLatencyMs(end_to_end_ms=10.0, unexpected_field=1)  # type: ignore[call-arg]
    lat = StageLatencyMs(end_to_end_ms=10.0)
    with pytest.raises(ValidationError):
        lat.end_to_end_ms = 20.0  # type: ignore[misc]


def test_fullmatch_rejects_trailing_newline() -> None:
    sha = "a" * 64
    cfg_data = {
        "run_id": "bench-2026-12-31-r-01234567\n",
        "scenario_name": "s",
        "execution_mode": "offline_mock",
        "executor_kind": "stt_only",
        "total_calls": 1,
        "warmup_calls": 0,
        "seed": 1,
        "concurrency": {"concurrency": 1},
        "connect_timeout_seconds": 1.0,
        "first_event_timeout_seconds": 1.0,
        "overall_timeout_seconds": 2.0,
        "max_attempts": 1,
        "retry_base_delay_seconds": 0.0,
        "retry_max_delay_seconds": 0.0,
        "providers": [_mock_target("stt").model_dump(mode="json")],
    }
    cfg_data["config_sha256"] = compute_config_sha256(cfg_data)
    with pytest.raises(ValidationError):
        BenchmarkRunConfig.model_validate(cfg_data)

    with pytest.raises(ValidationError):
        FxRateAssumption(inr_per_usd=94.0, source_label="x", retrieved_date="2026-12-31\n")

    with pytest.raises(ValidationError):
        ReproducibilityMetadata(
            git_revision="0" * 40,
            git_dirty=False,
            python_version="3.12.0",
            platform="linux",
            timestamp_utc="2026-12-31T05:00:00Z\n",
            config_sha256=sha,
            workload_sha256=sha,
            pricing_catalog_version="v1",
            pricing_retrieved_date="2026-12-31",
            seed=1,
        )

    # Also verify old 10-digit colliding format without '-r-' is rejected.
    cfg_data["run_id"] = "bench-2026-12-31-01234567"
    with pytest.raises(ValidationError):
        BenchmarkRunConfig.model_validate(cfg_data)


def test_stage_latency_and_scheduled_delay_invariants() -> None:
    # Pre-start scheduled_delay_ms may exceed end_to_end_ms (M30-G2R3-L1).
    lat = StageLatencyMs(
        stt_ms=12.0,
        stt_anchor="eos_to_final",
        pipeline_ttfa_ms=20.0,
        first_response_metric_kind="ttfa_audio",
        end_to_end_ms=25.0,
        scheduled_delay_ms=250.0,
    )
    assert lat.scheduled_delay_ms == 250.0

    with pytest.raises(ValidationError):
        StageLatencyMs(stt_ms=30.0, stt_anchor="eos_to_final", end_to_end_ms=25.0)
    with pytest.raises(ValidationError):
        StageLatencyMs(stt_ms=-1.0, stt_anchor="eos_to_final", end_to_end_ms=25.0)
    with pytest.raises(ValidationError):
        StageLatencyMs(scheduled_delay_ms=-0.5, end_to_end_ms=25.0)


def test_call_usage_per_role_cached_defaults_and_provenance() -> None:
    usage = _base_usage()
    assert usage.classifier_input_tokens is None
    assert usage.classifier_cached_input_tokens is None
    assert usage.response_cached_input_tokens == 0  # defaulted when provenance != unavailable

    with pytest.raises(ValidationError):
        _base_usage(classifier_cached_input_tokens=5, classifier_token_provenance="unavailable")
    with pytest.raises(ValidationError):
        _base_usage(response_cached_input_tokens=101, response_input_tokens=100)


def test_pricing_entry_and_override_validation() -> None:
    with pytest.raises(ValidationError):
        PricingEntry(
            pricing_id="bad-dates",
            layer="llm",
            provider_name="x",
            model_name="m",
            tier="payg",
            pricing_status="doc_verified",
            currency="USD",
            unit="per_1m_tokens",
            input_rate=1.0,
            output_rate=2.0,
            effective_from="2027-01-02",
            effective_until="2027-01-01",
            retrieved_date="2026-12-31",
            pricing_version="v1",
            effective_note="n",
            tax_note="t",
        )
    with pytest.raises(ValidationError):
        UserPriceOverride(
            layer="stt",
            provider_name="groq",
            model_name="whisper-large-v3-turbo",
            currency="USD",
            unit="per_hour_audio",
            input_rate=0.04,
            output_rate=0.1,
            assumption_note="bad output rate on non-token unit",
        )
    with pytest.raises(ValidationError):
        UserPriceOverride(
            layer="llm",
            provider_name="groq",
            model_name="llama-3.1-8b-instant",
            currency="USD",
            unit="per_1m_tokens",
            input_rate=0.05,
            output_rate=None,
            assumption_note="missing output rate on token unit",
        )


def test_zero_byte_stt_audio_rejected_by_joint_validator() -> None:
    item = WorkloadItem(
        item_id="w0",
        scenario_tag="s",
        language_bucket="en-IN",
        language_tag="en-IN",
        synthetic_intent="order_status",
        audio_bytes_len=0,
        audio_sample_rate=16000,
        audio_duration_seconds=1.0,
        estimated_classifier_input_tokens=10,
        estimated_classifier_output_tokens=5,
        estimated_response_input_tokens=10,
        estimated_response_output_tokens=5,
        response_chars=10,
    )
    wl_data = {
        "workload_id": "wl",
        "version": "1.0.0",
        "source_kind": "synthetic_in_memory",
        "description": "d",
        "items": [item.model_dump(mode="json")],
    }
    wl_data["workload_sha256"] = compute_workload_sha256(wl_data)
    wl = WorkloadDefinition.model_validate(wl_data)

    cfg_data = {
        "run_id": "bench-2026-12-31-r-deadbeef",
        "scenario_name": "s",
        "execution_mode": "offline_mock",
        "executor_kind": "stt_only",
        "total_calls": 1,
        "warmup_calls": 0,
        "seed": 1,
        "concurrency": {"concurrency": 1},
        "connect_timeout_seconds": 1.0,
        "first_event_timeout_seconds": 1.0,
        "overall_timeout_seconds": 2.0,
        "max_attempts": 1,
        "retry_base_delay_seconds": 0.0,
        "retry_max_delay_seconds": 0.0,
        "providers": [_mock_target("stt").model_dump(mode="json")],
    }
    cfg_data["config_sha256"] = compute_config_sha256(cfg_data)
    cfg = BenchmarkRunConfig.model_validate(cfg_data)
    with pytest.raises(ValueError, match="audio_bytes_len=0"):
        validate_config_and_workload(cfg, wl)


def test_completion_status_exhaustive_mutually_exclusive_truth_table() -> None:
    assert determine_completion_status(
        planned_calls=10, executed_calls=0, unstarted_calls=10, cancelled_calls=0, external_stop_triggered=False
    ) == "aborted_empty"
    assert determine_completion_status(
        planned_calls=10, executed_calls=0, unstarted_calls=10, cancelled_calls=0, external_stop_triggered=True
    ) == "aborted_empty"
    # Partial error MUST be reachable when unstarted > 0 and no cancel/external stop.
    assert determine_completion_status(
        planned_calls=10, executed_calls=4, unstarted_calls=6, cancelled_calls=0, external_stop_triggered=False
    ) == "partial_error"
    assert determine_completion_status(
        planned_calls=10, executed_calls=4, unstarted_calls=6, cancelled_calls=0, external_stop_triggered=True
    ) == "partial_cancelled"
    # executed == planned with cancelled == 1 and external_stop == False -> partial_cancelled.
    assert determine_completion_status(
        planned_calls=10, executed_calls=10, unstarted_calls=0, cancelled_calls=1, external_stop_triggered=False
    ) == "partial_cancelled"
    assert determine_completion_status(
        planned_calls=10, executed_calls=10, unstarted_calls=0, cancelled_calls=0, external_stop_triggered=False
    ) == "completed"
    assert determine_completion_status(
        planned_calls=10, executed_calls=10, unstarted_calls=0, cancelled_calls=0, external_stop_triggered=True
    ) == "completed"


def test_metrics_aggregation_r1_homogeneity_and_retry_rates() -> None:
    # Reject bool / negative / NaN before compute_nearest_rank_percentile.
    for bad in ([True], [-1.0], [float("nan")], [float("inf")]):
        with pytest.raises(ValueError):
            compute_latency_distribution(bad)  # type: ignore[arg-type]

    dist = compute_latency_distribution([float(i) for i in range(1, 51)])
    assert dist is not None
    assert dist.p50 == 25.0
    assert dist.p95 == 48.0
    assert dist.p99 == 50.0
    assert dist.max == 50.0
    assert dist.stddev is not None and dist.stddev > 0.0

    # Mixed stt_anchor -> ValueError.
    with pytest.raises(ValueError, match="stt_anchor"):
        aggregate_benchmark_metrics(
            [
                _make_call(0, stt_anchor="eos_to_final"),
                _make_call(1, stt_anchor="audio_submit_to_final"),
            ],
            planned_calls=2,
            measured_wall_clock_seconds=1.0,
        )

    # Mixed ttfa_audio / ttft_text -> ValueError.
    with pytest.raises(ValueError, match="first_response_metric_kind"):
        aggregate_benchmark_metrics(
            [
                _make_call(0, first_kind="ttfa_audio"),
                _make_call(1, first_kind="ttft_text"),
            ],
            planned_calls=2,
            measured_wall_clock_seconds=1.0,
        )

    # Empty / zero-wall-clock -> None rates and throughput.
    lats_empty, rel_empty, status_empty = aggregate_benchmark_metrics(
        [], planned_calls=5, measured_wall_clock_seconds=0.5, external_stop_triggered=True
    )
    assert status_empty == "aborted_empty"
    assert rel_empty.success_rate is None
    assert rel_empty.throughput_calls_per_sec is None
    assert rel_empty.measured_wall_clock_seconds == 0.0
    assert lats_empty["end_to_end_ms"] is None

    # mean_retries_per_call > 1.0 allowed while retry_rate <= 1.0; failure-inclusive tail exposed.
    c0 = _make_call(0, status="success", attempts=3, end_to_end_ms=50.0)
    c1 = _make_call(1, status="timeout", attempts=2, error_category="timeout", end_to_end_ms=500.0)
    c2 = _make_call(
        2,
        status="cancelled",
        attempts=1,
        error_category="cancelled",
        pipeline_ttfa_ms=None,
        end_to_end_ms=10.0,
    )
    lats, rel, status = aggregate_benchmark_metrics(
        [c0, c1, c2], planned_calls=3, measured_wall_clock_seconds=0.0
    )
    assert status == "partial_cancelled"
    assert rel.retry_rate == pytest.approx(2 / 3)
    assert rel.mean_retries_per_call == pytest.approx(1.0)
    assert "cancelled" not in rel.error_category_counts
    assert rel.throughput_calls_per_sec is None
    assert lats["end_to_end_ms"] is not None and lats["end_to_end_ms"].max == 50.0
    assert lats[FAILURE_INCLUSIVE_KEY] is not None and lats[FAILURE_INCLUSIVE_KEY].max == 500.0
    assert EXECUTION_MODE_BANNERS["offline_mock"].startswith("OFFLINE MOCK")


def test_wave6_tuple_bool_cancelled_status_fx_mismatch_and_small_samples() -> None:
    # M30-P9-L1: bool inside tuple/set/frozenset rejected.
    with pytest.raises((TypeError, ValidationError)):
        CostAssumptions(
            pricing_stack_name="bad_tuple",
            fx_rate=FxRateAssumption(inr_per_usd=94.0, source_label="s", retrieved_date="2026-12-31"),
            turns_per_call=1,
            bill_failed_attempts=False,
            monthly_call_volumes=(True,),  # type: ignore[arg-type]
        )

    # M30-P9-L2: status='failed' with error_category='cancelled' rejected by CallResult.
    with pytest.raises(ValidationError, match="cancelled"):
        CallResult(
            call_index=0,
            workload_item_id="w0",
            status="failed",
            attempts=1,
            retries=0,
            error_category="cancelled",
            error_code="bad",
            error_message="bad",
            provider_used={},
            latencies=StageLatencyMs(end_to_end_ms=10.0),
            usage=_base_usage(),
        )

    # CostEstimateReport rejects mismatched INR -> USD conversion.
    from app.benchmark.contracts import ComponentCostBreakdown, CostEstimateReport

    with pytest.raises(ValidationError, match="FX"):
        CostEstimateReport(
            local_execution_api_cost_usd=0.0,
            estimate_completeness="complete",
            billed_call_count=1,
            assumptions=CostAssumptions(
                pricing_stack_name="s",
                fx_rate=FxRateAssumption(inr_per_usd=94.0, source_label="s", retrieved_date="2026-12-31"),
                turns_per_call=1,
                bill_failed_attempts=False,
                monthly_call_volumes=[1000],
            ),
            components=[
                ComponentCostBreakdown(
                    layer="stt",
                    provider_name="sarvam",
                    model_name="saaras:v4",
                    pricing_status="doc_verified",
                    pricing_unit="per_minute_audio",
                    native_currency="INR",
                    usage_quantity=60.0,
                    billed_quantity=60.0,
                    usage_provenance="measured_exact",
                    billed_attempt_count=1,
                    native_cost=94.0,
                    cost_usd=5.0,  # should be 1.0
                    min_billable_seconds_applied=False,
                    note="mismatch",
                )
            ],
            known_components_subtotal_usd=5.0,
            complete_total_cost_usd=5.0,
            cost_per_executed_call_usd=5.0,
            cost_per_successful_call_usd=5.0,
            per_call_cost_usd=5.0,
            per_50_calls_cost_usd=250.0,
            per_100_calls_cost_usd=500.0,
            per_1000_calls_cost_usd=5000.0,
            unpriced_components=[],
            monthly_projections=[],
            limitations=[],
        )

    # Singleton (n=1) and even (n=2) R-1 nearest-rank distributions.
    d1 = compute_latency_distribution([42.0])
    assert d1 is not None and d1.sample_count == 1
    assert d1.p50 == 42.0 and d1.p95 == 42.0 and d1.p99 == 42.0 and d1.stddev is None

    d2 = compute_latency_distribution([10.0, 30.0])
    assert d2 is not None and d2.sample_count == 2
    assert d2.p50 == 10.0 and d2.p95 == 30.0 and d2.p99 == 30.0
    assert d2.mean == 20.0 and d2.stddev == pytest.approx(math.sqrt(200.0))
