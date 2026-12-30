"""Deterministic offline adapter benchmark harness with triple-gated optional live mode."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import math
import statistics
import time
import tracemalloc
from typing import Any, Optional

from app.core.config import Settings
from app.core.live_provider_gate import evaluate_live_provider_gate
from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.providers.capabilities import (
    ProviderCapabilityRegistry,
    ProviderMetadata,
)
from app.services.streaming.providers.errors import normalize_provider_error
from app.services.streaming.providers.resilience import TimeoutBudget

OFFLINE_BENCHMARK_LABEL = "LOCAL ADAPTER BENCHMARK — NOT LIVE PROVIDER LATENCY"
LIVE_BENCHMARK_LABEL = "LIVE PROVIDER BENCHMARK"
MAX_LIVE_BENCHMARK_SAMPLES = 5


def _validate_bounded_int(value: Any, name: str, *, min_value: int, max_value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer (bool not allowed).")
    if value < min_value or value > max_value:
        raise ValueError(f"{name} must be in [{min_value}, {max_value}].")
    return value


def compute_nearest_rank_percentile(values: list[float], percentile: float) -> float:
    """Deterministic nearest-rank percentile for non-empty sample list."""
    if not values:
        raise ValueError("values must be non-empty.")
    if not math.isfinite(percentile) or percentile < 0.0 or percentile > 100.0:
        raise ValueError("percentile must be in [0.0, 100.0].")
    sorted_vals = sorted(values)
    n = len(sorted_vals)
    idx = max(0, math.ceil((percentile / 100.0) * n) - 1)
    return float(sorted_vals[idx])


@dataclass(frozen=True)
class BenchmarkConfig:
    """Validated bounds for offline synthetic adapter benchmarks."""

    warmup_iterations: int = 5
    iterations: int = 50

    def __post_init__(self) -> None:
        warmup = _validate_bounded_int(
            self.warmup_iterations, "warmup_iterations", min_value=0, max_value=50
        )
        iters = _validate_bounded_int(
            self.iterations, "iterations", min_value=1, max_value=500
        )
        object.__setattr__(self, "warmup_iterations", warmup)
        object.__setattr__(self, "iterations", iters)


@dataclass(frozen=True)
class MetricStats:
    """Summary statistics computed deterministically in milliseconds."""

    sample_count: int
    min: float
    p50: float
    p95: float
    p99: float
    max: float
    mean: float

    @classmethod
    def from_samples(cls, samples: list[float]) -> "MetricStats":
        if not samples:
            raise ValueError("samples must be non-empty.")
        return cls(
            sample_count=len(samples),
            min=round(min(samples), 6),
            p50=round(compute_nearest_rank_percentile(samples, 50.0), 6),
            p95=round(compute_nearest_rank_percentile(samples, 95.0), 6),
            p99=round(compute_nearest_rank_percentile(samples, 99.0), 6),
            max=round(max(samples), 6),
            mean=round(float(statistics.fmean(samples)), 6),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "sample_count": self.sample_count,
            "min": self.min,
            "p50": self.p50,
            "p95": self.p95,
            "p99": self.p99,
            "max": self.max,
            "mean": self.mean,
        }


def _measure_sync_ms(fn: Callable[[], Any], config: BenchmarkConfig) -> MetricStats:
    for _ in range(config.warmup_iterations):
        fn()
    samples: list[float] = []
    for _ in range(config.iterations):
        start_ns = time.perf_counter_ns()
        fn()
        elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
        samples.append(elapsed_ms)
    return MetricStats.from_samples(samples)


async def _measure_async_ms(fn: Callable[[], Awaitable[Any]], config: BenchmarkConfig) -> MetricStats:
    for _ in range(config.warmup_iterations):
        await fn()
    samples: list[float] = []
    for _ in range(config.iterations):
        start_ns = time.perf_counter_ns()
        await fn()
        elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
        samples.append(elapsed_ms)
    return MetricStats.from_samples(samples)


async def run_offline_adapter_benchmark(
    config: Optional[BenchmarkConfig] = None,
) -> dict[str, Any]:
    """Run reproducible zero-network local adapter overhead benchmark."""
    cfg = config or BenchmarkConfig()

    def _adapter_init() -> Any:
        from app.services.streaming.llm.mock_streamer import MockResponseStreamer
        from app.services.streaming.stt.providers.mock import MockStreamingSTTProvider
        from app.services.streaming.tts.providers.mock import MockStreamingTTSProvider

        return (
            MockStreamingSTTProvider(),
            MockResponseStreamer(),
            MockStreamingTTSProvider(),
        )

    from app.services.streaming.llm.events import LLMCapabilities, LLMTokenEvent

    registry = ProviderCapabilityRegistry()
    llm_caps = LLMCapabilities(
        provider_name="mock",
        model_name="mock-v1",
        supports_token_streaming=True,
        supports_cancellation=True,
        supports_tool_calling=False,
    )
    registry.register(
        "llm",
        "mock",
        metadata=ProviderMetadata(
            layer="llm",
            provider_name="mock",
            model_name="mock-v1",
            is_mock=True,
            supports_streaming_io=True,
            verification_tiers=("mock_tested",),
            supports_cancellation=True,
            api_protocol="in_memory_mock",
        ),
        layer_capabilities=llm_caps,
        is_configured_fn=lambda: True,
    )

    from app.services.streaming.llm.mock_streamer import MockResponseStreamer as _MockLLM
    from app.services.streaming.llm.router import LLMProviderRouter

    llm_router = LLMProviderRouter(
        providers={"mock": _MockLLM(tokens=["Hello."], chunk_delay_seconds=0.0)},
        default_provider="mock",
    )

    def _lookup() -> Any:
        return (llm_router.resolve(requested_provider="mock"), registry.get("llm", "mock"))

    def _event_creation() -> Any:
        return LLMTokenEvent(delta="ok", index=0)

    def _error_norm() -> Any:
        return normalize_provider_error(
            RuntimeError("Bearer synthetic-secret-value gsk-synthetic123456"),
            layer="llm",
            provider="openai_compatible",
        )

    async def _dispatch_first_event() -> Any:
        from app.services.streaming.llm.grounding import GroundedStreamRequest, GroundingContext
        from app.services.streaming.llm.mock_streamer import MockResponseStreamer

        streamer = MockResponseStreamer(tokens=["Hello."], chunk_delay_seconds=0.0)
        token = TurnCancellationToken(generation_id=1)
        req = GroundedStreamRequest(
            system_prompt="You are VoiceCare.",
            user_prompt="order status",
            context=GroundingContext(
                intent="order_status",
                action_performed=None,
                status="success",
                authoritative_summary="Your order is shipped.",
                verified_facts={"order_id": "ORD-1001"},
                sanitized_transcript="order status",
                is_authenticated=True,
                language="en",
            ),
        )
        async for delta in streamer.stream_response(req, cancel_token=token):
            return delta
        return None

    async def _cancel_prop() -> None:
        token = TurnCancellationToken(generation_id=1)

        async def _waiter() -> None:
            await token.cancel_event.wait()

        task = asyncio.create_task(_waiter())
        await asyncio.sleep(0)
        token.cancel("benchmark_cancel")
        await task

    def _timeout_detect() -> bool:
        now = [10.0]

        def _clock() -> float:
            return now[0]

        budget = TimeoutBudget(
            connect_seconds=0.01,
            first_event_seconds=0.01,
            overall_seconds=0.02,
            clock=_clock,
        )
        now[0] = 10.03
        return budget.remaining_overall() == 0.0

    # Measure CPU/overhead metrics
    init_stats = _measure_sync_ms(_adapter_init, cfg)
    lookup_stats = _measure_sync_ms(_lookup, cfg)
    dispatch_stats = await _measure_async_ms(_dispatch_first_event, cfg)
    event_stats = _measure_sync_ms(_event_creation, cfg)
    err_stats = _measure_sync_ms(_error_norm, cfg)
    cancel_stats = await _measure_async_ms(_cancel_prop, cfg)
    timeout_stats = _measure_sync_ms(_timeout_detect, cfg)

    # Measure multi-turn tracemalloc delta
    was_tracing = tracemalloc.is_tracing()
    if not was_tracing:
        tracemalloc.start()
    try:
        cur_before, _ = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        for _ in range(cfg.iterations):
            await _dispatch_first_event()
            _error_norm()
        cur_after, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        if not was_tracing:
            tracemalloc.stop()

    return {
        "label": OFFLINE_BENCHMARK_LABEL,
        "is_live": False,
        "warmup_iterations": cfg.warmup_iterations,
        "iterations": cfg.iterations,
        "metrics_ms": {
            "adapter_init_ms": init_stats.to_dict(),
            "route_and_registry_lookup_ms": lookup_stats.to_dict(),
            "dispatch_first_event_ms": dispatch_stats.to_dict(),
            "event_creation_ms": event_stats.to_dict(),
            "error_normalization_ms": err_stats.to_dict(),
            "cancel_propagation_ms": cancel_stats.to_dict(),
            "timeout_detection_ms": timeout_stats.to_dict(),
        },
        "memory_delta_bytes": {
            "net_current_bytes": max(0, cur_after - cur_before),
            "peak_bytes": peak_bytes,
        },
    }


async def run_opt_in_live_benchmark(
    operation: Callable[[TimeoutBudget], Awaitable[Any]],
    *,
    settings: Settings,
    provider_name: str,
    api_key_env_var: str,
    api_key: Optional[str],
    samples: int = 1,
    explicit_opt_in: bool = False,
    timeout_budget_factory: Optional[Callable[[], TimeoutBudget]] = None,
) -> dict[str, Any]:
    """Triple-gated optional live benchmark runner (strictly disabled by default)."""
    if not explicit_opt_in:
        raise PermissionError("Live benchmark requires explicit_opt_in=True.")
    if settings.is_production:
        raise PermissionError("Live benchmark is strictly forbidden in production.")
    if not settings.enable_live_provider_tests:
        raise PermissionError(
            "Live benchmark requires settings.enable_live_provider_tests=True."
        )
    bounded_samples = _validate_bounded_int(
        samples, "samples", min_value=1, max_value=MAX_LIVE_BENCHMARK_SAMPLES
    )
    gate = evaluate_live_provider_gate(
        provider_name=provider_name,
        api_key_env_var=api_key_env_var,
        api_key=api_key,
    )
    if not gate.allowed:
        raise PermissionError(gate.reason)

    make_budget = timeout_budget_factory or (
        lambda: TimeoutBudget(
            connect_seconds=5.0,
            first_event_seconds=10.0,
            overall_seconds=15.0,
        )
    )
    measured: list[float] = []
    for _ in range(bounded_samples):
        budget = make_budget()
        start_ns = time.perf_counter_ns()
        await asyncio.wait_for(operation(budget), timeout=budget.overall_seconds)
        measured.append((time.perf_counter_ns() - start_ns) / 1_000_000.0)

    return {
        "label": LIVE_BENCHMARK_LABEL,
        "is_live": True,
        "provider": provider_name,
        "samples": bounded_samples,
        "metrics_ms": {
            "total_ms": MetricStats.from_samples(measured).to_dict(),
        },
    }
