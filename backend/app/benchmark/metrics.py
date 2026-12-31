"""Deterministic latency, reliability, retry, and throughput aggregators for M30."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
import math
import statistics
from typing import Optional

from app.benchmark.contracts import (
    CallResult,
    CompletionStatus,
    LatencyDistribution,
    ReliabilitySummary,
    determine_completion_status,
)
from app.services.streaming.providers.benchmark import compute_nearest_rank_percentile
from app.services.streaming.providers.errors import ProviderErrorCategory

PRIMARY_LATENCY_FIELDS: tuple[str, ...] = (
    "stt_ms",
    "llm_classifier_ms",
    "llm_ttft_ms",
    "llm_total_ms",
    "tts_ttfa_ms",
    "tts_total_ms",
    "pipeline_ttfa_ms",
    "end_to_end_ms",
    "scheduled_delay_ms",
)
FAILURE_INCLUSIVE_KEY = "end_to_end_all_finished_ms"
_FINISHED_NON_CANCELLED_STATUSES = frozenset({"success", "failed", "timeout", "rate_limited"})


def _validate_non_negative_finite_float(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite non-negative number (bool not allowed).")
    num = float(value)
    if not math.isfinite(num) or num < 0.0:
        raise ValueError(f"{name} must be finite and >= 0.0, got {value!r}.")
    return num


def compute_latency_distribution(values: Sequence[float]) -> Optional[LatencyDistribution]:
    """Compute nearest-rank R-1 LatencyDistribution after strict element validation."""
    if not values:
        return None
    validated = [
        _validate_non_negative_finite_float(v, f"values[{idx}]")
        for idx, v in enumerate(values)
    ]
    ordered = sorted(validated)
    n = len(ordered)
    p50 = compute_nearest_rank_percentile(ordered, 50.0)
    p95 = compute_nearest_rank_percentile(ordered, 95.0)
    p99 = compute_nearest_rank_percentile(ordered, 99.0)
    mean_val = float(statistics.fmean(ordered))
    stddev_val = float(statistics.stdev(ordered)) if n >= 2 else None
    return LatencyDistribution(
        sample_count=n,
        min=ordered[0],
        p50=p50,
        p95=p95,
        p99=p99,
        max=ordered[-1],
        mean=mean_val,
        stddev=stddev_val,
        percentile_method="nearest_rank_R1",
    )


def aggregate_benchmark_metrics(
    call_results: Sequence[CallResult],
    *,
    planned_calls: int,
    measured_wall_clock_seconds: float,
    external_stop_triggered: bool = False,
) -> tuple[dict[str, Optional[LatencyDistribution]], ReliabilitySummary, CompletionStatus]:
    """Aggregate per-stage distributions, failure-inclusive tails, and reliability metrics."""
    if isinstance(planned_calls, bool) or not isinstance(planned_calls, int) or planned_calls < 1:
        raise ValueError("planned_calls must be a strict int >= 1.")
    if not isinstance(external_stop_triggered, bool):
        raise ValueError("external_stop_triggered must be a bool.")
    wall_s = _validate_non_negative_finite_float(
        measured_wall_clock_seconds, "measured_wall_clock_seconds"
    )

    executed = len(call_results)
    if executed > planned_calls:
        raise ValueError(
            f"executed_calls ({executed}) cannot exceed planned_calls ({planned_calls})."
        )

    # Homogeneity guards: never silently pool incompatible measurement anchors.
    stt_anchors = {
        c.latencies.stt_anchor for c in call_results if c.latencies.stt_anchor != "unavailable"
    }
    if len(stt_anchors) > 1:
        raise ValueError(
            f"Cannot aggregate mixed stt_anchor values: {sorted(stt_anchors)}"
        )
    first_kinds = {
        c.latencies.first_response_metric_kind
        for c in call_results
        if c.latencies.first_response_metric_kind != "unavailable"
    }
    if len(first_kinds) > 1:
        raise ValueError(
            f"Cannot pool mixed first_response_metric_kind values: {sorted(first_kinds)}"
        )

    successful_calls = 0
    failed_calls = 0
    timeout_calls = 0
    rate_limited_calls = 0
    cancelled_calls = 0
    total_retries = 0
    calls_with_retries = 0
    err_counter: Counter[ProviderErrorCategory] = Counter()

    success_samples: dict[str, list[float]] = {name: [] for name in PRIMARY_LATENCY_FIELDS}
    finished_e2e_samples: list[float] = []

    for call in call_results:
        total_retries += call.retries
        if call.retries > 0:
            calls_with_retries += 1

        if call.status in _FINISHED_NON_CANCELLED_STATUSES:
            finished_e2e_samples.append(call.latencies.end_to_end_ms)

        if call.status == "success":
            successful_calls += 1
            for field_name in PRIMARY_LATENCY_FIELDS:
                val = getattr(call.latencies, field_name)
                if val is not None:
                    success_samples[field_name].append(val)
        elif call.status == "cancelled":
            cancelled_calls += 1
        elif call.status == "timeout":
            timeout_calls += 1
            err_counter["timeout"] += 1
        elif call.status == "rate_limited":
            rate_limited_calls += 1
            err_counter["rate_limited"] += 1
        else:
            failed_calls += 1
            assert call.error_category is not None
            err_counter[call.error_category] += 1

    unstarted_calls = planned_calls - executed
    total_errors = failed_calls + timeout_calls + rate_limited_calls

    if executed == 0:
        effective_wall_s = 0.0
        success_rate = None
        error_rate = None
        timeout_rate = None
        rate_limit_rate = None
        cancellation_rate = None
        retry_rate = None
        mean_retries_per_call = None
        throughput = None
        goodput = None
    else:
        effective_wall_s = wall_s
        success_rate = successful_calls / executed
        error_rate = total_errors / executed
        timeout_rate = timeout_calls / executed
        rate_limit_rate = rate_limited_calls / executed
        cancellation_rate = cancelled_calls / executed
        retry_rate = calls_with_retries / executed
        mean_retries_per_call = total_retries / executed
        if effective_wall_s > 0.0:
            throughput = executed / effective_wall_s
            goodput = successful_calls / effective_wall_s
        else:
            throughput = None
            goodput = None

    reliability = ReliabilitySummary(
        planned_calls=planned_calls,
        executed_calls=executed,
        unstarted_calls=unstarted_calls,
        external_stop_triggered=external_stop_triggered,
        successful_calls=successful_calls,
        failed_calls=failed_calls,
        timeout_calls=timeout_calls,
        rate_limited_calls=rate_limited_calls,
        cancelled_calls=cancelled_calls,
        total_retries=total_retries,
        calls_with_retries=calls_with_retries,
        success_rate=success_rate,
        error_rate=error_rate,
        timeout_rate=timeout_rate,
        rate_limit_rate=rate_limit_rate,
        cancellation_rate=cancellation_rate,
        retry_rate=retry_rate,
        mean_retries_per_call=mean_retries_per_call,
        error_category_counts=dict(sorted(err_counter.items())),
        measured_wall_clock_seconds=effective_wall_s,
        throughput_calls_per_sec=throughput,
        successful_calls_per_sec=goodput,
    )

    latencies: dict[str, Optional[LatencyDistribution]] = {
        name: compute_latency_distribution(success_samples[name])
        for name in PRIMARY_LATENCY_FIELDS
    }
    latencies[FAILURE_INCLUSIVE_KEY] = compute_latency_distribution(finished_e2e_samples)

    completion_status = determine_completion_status(
        planned_calls=planned_calls,
        executed_calls=executed,
        unstarted_calls=unstarted_calls,
        cancelled_calls=cancelled_calls,
        external_stop_triggered=external_stop_triggered,
    )
    return latencies, reliability, completion_status


__all__ = [
    "FAILURE_INCLUSIVE_KEY",
    "PRIMARY_LATENCY_FIELDS",
    "aggregate_benchmark_metrics",
    "compute_latency_distribution",
    "determine_completion_status",
]
