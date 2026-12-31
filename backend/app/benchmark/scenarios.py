"""Deterministic offline workloads, fault-injection adapters, and 6 canonical M30 scenarios."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
import random
from typing import Optional

from app.benchmark.contracts import (
    BenchmarkReport,
    BenchmarkRunConfig,
    ConcurrencyConfig,
    CostAssumptions,
    ProviderTargetSpec,
    WorkloadDefinition,
    WorkloadItem,
    compute_workload_sha256,
)
from app.benchmark.cost_model import (
    DEFAULT_FX_RATE,
    DEFAULT_MONTHLY_CALL_VOLUMES,
    PRICING_RETRIEVED_DATE,
)
from app.benchmark.runner import (
    BenchmarkProviderBundle,
    build_mock_provider_bundle,
    build_run_config,
    run_benchmark,
)
from app.eval.loader import DEFAULT_DATASET_DIR, load_dataset
from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.llm.base import StreamingLLMProvider
from app.services.streaming.llm.events import LLMCapabilities, ProviderDelta
from app.services.streaming.llm.grounding import GroundedStreamRequest
from app.services.streaming.llm.router import LLMProviderRouter
from app.services.streaming.providers.errors import NormalizedProviderError

DEFAULT_OFFLINE_TARGETS: tuple[ProviderTargetSpec, ...] = (
    ProviderTargetSpec(
        layer="stt",
        provider_name="mock",
        model_name="mock-stt-v1",
        is_mock=True,
        api_protocol="in_memory_mock",
    ),
    ProviderTargetSpec(
        layer="llm_classifier",
        provider_name="mock",
        model_name="mock-classifier-v1",
        is_mock=True,
        api_protocol="in_memory_mock",
    ),
    ProviderTargetSpec(
        layer="llm_response",
        provider_name="mock",
        model_name="mock-llm-v1",
        is_mock=True,
        api_protocol="in_memory_mock",
    ),
    ProviderTargetSpec(
        layer="tts",
        provider_name="mock",
        model_name="mock-tts-v1",
        is_mock=True,
        api_protocol="in_memory_mock",
    ),
)

_SYNTHETIC_TEMPLATES: tuple[tuple[str, str, str, str, str], ...] = (
    ("order_status", "en-IN", "en-IN", "order_status", "in_transit"),
    ("refund_inquiry", "tanglish-mixed", "ta-IN", "refund_status", "processing"),
    ("delivery_eta", "ta-IN", "ta-IN", "order_status", "out_for_delivery"),
    ("complaint_check", "tanglish-mixed", "en-IN", "complaint_status", "open"),
    ("order_history", "en-IN", "en-IN", "order_status", "delivered"),
)


def _finalize_workload(
    *,
    workload_id: str,
    version: str,
    source_kind: str,
    description: str,
    items: list[WorkloadItem],
) -> WorkloadDefinition:
    payload = {
        "workload_id": workload_id,
        "version": version,
        "source_kind": source_kind,
        "description": description,
        "items": [item.model_dump(mode="json") for item in items],
    }
    return WorkloadDefinition(
        workload_id=workload_id,
        version=version,
        source_kind=source_kind,  # type: ignore[arg-type]
        description=description,
        items=items,
        workload_sha256=compute_workload_sha256(payload),
    )


def build_synthetic_workload(
    count: int = 50,
    *,
    seed: int = 42,
    sample_rate: int = 16000,
    duration_seconds: float = 3.0,
    response_chars: int = 120,
) -> WorkloadDefinition:
    """Build a deterministic non-PII synthetic workload with exact PCM16 byte geometry."""
    if count < 1 or count > 50:
        raise ValueError("count must be in [1, 50].")
    if sample_rate not in (8000, 16000, 24000):
        raise ValueError("sample_rate must be 8000, 16000, or 24000.")
    rng = random.Random(seed)
    items: list[WorkloadItem] = []
    for idx in range(count):
        tag, bucket, lang_tag, intent, status_val = _SYNTHETIC_TEMPLATES[
            idx % len(_SYNTHETIC_TEMPLATES)
        ]
        # Deterministic slight duration variation (2.0s - 4.0s) around requested duration.
        jitter_s = rng.uniform(-0.5, 0.5) if duration_seconds >= 1.0 else 0.0
        target_dur = max(0.2, duration_seconds + jitter_s)
        samples = max(1, int(round(target_dur * sample_rate)))
        byte_len = samples * 2
        exact_dur = byte_len / float(sample_rate * 2)
        items.append(
            WorkloadItem(
                item_id=f"synth-{idx:03d}",
                scenario_tag=tag,
                language_bucket=bucket,
                language_tag=lang_tag,
                synthetic_intent=intent,
                synthetic_verified_facts={"status": status_val},
                audio_bytes_len=byte_len,
                audio_sample_rate=sample_rate,
                audio_duration_seconds=exact_dur,
                estimated_classifier_input_tokens=180 + (idx % 5) * 10,
                estimated_classifier_output_tokens=24 + (idx % 3) * 4,
                estimated_response_input_tokens=420 + (idx % 7) * 15,
                estimated_response_output_tokens=48 + (idx % 4) * 6,
                response_chars=response_chars,
            )
        )
    return _finalize_workload(
        workload_id=f"synthetic-offline-{count}-s{seed}",
        version="1.0.0",
        source_kind="synthetic_in_memory",
        description=f"Synthetic {count}-item offline workload (seed={seed}, zero real customer data).",
        items=items,
    )


def build_tanglish_metadata_workload(
    count: int = 50,
    *,
    seed: int = 42,
    dataset_dir: Path = DEFAULT_DATASET_DIR,
    sample_rate: int = 16000,
) -> WorkloadDefinition:
    """Build metadata-only workload from M29 tanglish_v1 (test split first, ZERO raw transcripts)."""
    if count < 1 or count > 50:
        raise ValueError("count must be in [1, 50].")
    all_examples = load_dataset(dataset_dir, verify_checksum=True)
    test_pool = sorted([ex for ex in all_examples if ex.split == "test"], key=lambda e: e.example_id)
    other_pool = sorted(
        [ex for ex in all_examples if ex.split != "test"], key=lambda e: e.example_id
    )
    rng = random.Random(seed)
    chosen = []
    if len(test_pool) >= count:
        chosen = sorted(rng.sample(test_pool, count), key=lambda e: e.example_id)
    else:
        chosen.extend(test_pool)
        needed = count - len(chosen)
        extra = sorted(rng.sample(other_pool, min(needed, len(other_pool))), key=lambda e: e.example_id)
        chosen.extend(extra)

    items: list[WorkloadItem] = []
    for ex in chosen:
        # Strict metadata allowlist ONLY — zero raw input_text / reference_transcript / normalized_text!
        char_len = len(ex.input_text)
        est_dur = max(1.0, min(8.0, char_len / 14.0))
        samples = max(1, int(round(est_dur * sample_rate)))
        byte_len = samples * 2
        exact_dur = byte_len / float(sample_rate * 2)
        lang_tag = "ta-IN" if ex.script_type == "tamil_script" else "en-IN"
        items.append(
            WorkloadItem(
                item_id=ex.example_id,
                scenario_tag=ex.scenario_category,
                language_bucket=ex.language_pattern,
                language_tag=lang_tag,
                synthetic_intent=ex.intent_label,
                synthetic_verified_facts={"status": "in_transit"},
                audio_bytes_len=byte_len,
                audio_sample_rate=sample_rate,
                audio_duration_seconds=exact_dur,
                estimated_classifier_input_tokens=160 + max(1, char_len // 4),
                estimated_classifier_output_tokens=28,
                estimated_response_input_tokens=380 + max(1, char_len // 4),
                estimated_response_output_tokens=52,
                response_chars=max(40, min(240, char_len * 2)),
            )
        )
    return _finalize_workload(
        workload_id=f"tanglish-v1-meta-{len(items)}-s{seed}",
        version="1.0.0",
        source_kind="tanglish_v1_metadata_only",
        description=(
            f"Metadata-only subsample ({len(items)} items, test split first, seed={seed}) "
            "from M29 tanglish_v1. Zero raw transcript text retained."
        ),
        items=items,
    )


class _FaultInjectingMockLLMProvider(StreamingLLMProvider):
    """Deterministic zero-network mock LLM injecting retries, 429s, timeouts, and guardrail faults."""

    def __init__(self, *, model_name: str = "mock-llm-v1") -> None:
        self._model_name = model_name
        self._attempt_counts: dict[int, int] = {}
        self.closed = False
        self._capabilities = LLMCapabilities(
            provider_name="mock",
            model_name=model_name,
            supports_token_streaming=True,
            supports_cancellation=True,
            supports_tool_calling=False,
            max_tokens_limit=512,
        )

    @property
    def provider_name(self) -> str:
        return "mock"

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def capabilities(self) -> LLMCapabilities:
        return self._capabilities

    @property
    def is_configured(self) -> bool:
        return True

    async def stream_response(
        self,
        request: GroundedStreamRequest,
        *,
        cancel_token: TurnCancellationToken,
    ) -> AsyncIterator[ProviderDelta]:
        gen = cancel_token.generation_id
        attempt = self._attempt_counts.get(gen, 0) + 1
        self._attempt_counts[gen] = attempt

        # Deterministic fault schedule across 50 calls:
        # - mod 10 == 1: transient upstream on attempt 1, succeeds on attempt 2 (tests retry recovery)
        # - mod 10 == 3: persistent rate_limited (tests retry exhaustion + rate_limited accounting)
        # - mod 10 == 7: persistent timeout (tests timeout accounting)
        # - mod 25 == 0: guardrail violation text (tests non-retryable invalid_input mapping)
        if gen % 10 == 1 and attempt == 1:
            raise NormalizedProviderError(
                layer="llm",
                provider="mock",
                category="transient_upstream",
                code="llm_provider_error",
                message="Simulated transient upstream 503 on attempt 1.",
                retryable=True,
            )
        if gen % 10 == 3:
            raise NormalizedProviderError(
                layer="llm",
                provider="mock",
                category="rate_limited",
                code="llm_rate_limited",
                message="Simulated HTTP 429 rate limit.",
                retryable=True,
                status_code=429,
                retry_after_seconds=0.002,
            )
        if gen % 10 == 7:
            raise NormalizedProviderError(
                layer="llm",
                provider="mock",
                category="timeout",
                code="llm_timeout",
                message="Simulated upstream timeout.",
                retryable=True,
            )
        if gen % 25 == 0:
            yield ProviderDelta(text="<think>internal note</think>I have cancelled your order.")
            return

        for tok in ("Your ", "order ", "status ", "is ", "in ", "transit."):
            if cancel_token.is_cancelled:
                return
            yield ProviderDelta(text=tok, finish_reason="stop" if tok == "transit." else None)

    async def close(self) -> None:
        self.closed = True


async def _run_sequential_50_mock_baseline(
    *, seed: int = 42, total_calls: int = 50, pricing_as_of_date: str = PRICING_RETRIEVED_DATE
) -> BenchmarkReport:
    workload = build_synthetic_workload(total_calls, seed=seed)
    config = build_run_config(
        scenario_name="sequential_50_mock_baseline",
        execution_mode="offline_mock",
        executor_kind="full_pipeline",
        total_calls=total_calls,
        warmup_calls=3,
        seed=seed,
        concurrency=ConcurrencyConfig(concurrency=1),
        connect_timeout_seconds=2.0,
        first_event_timeout_seconds=2.0,
        overall_timeout_seconds=5.0,
        max_attempts=1,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        providers=list(DEFAULT_OFFLINE_TARGETS),
    )
    assumptions = CostAssumptions(
        pricing_stack_name="offline_mock_active",
        pricing_as_of_date=pricing_as_of_date,
        fx_rate=DEFAULT_FX_RATE,
        turns_per_call=1,
        bill_failed_attempts=False,
        monthly_call_volumes=list(DEFAULT_MONTHLY_CALL_VOLUMES),
    )
    return await run_benchmark(config, workload, cost_assumptions=assumptions)


async def _run_concurrent_50_mock_c5(
    *, seed: int = 42, total_calls: int = 50, pricing_as_of_date: str = PRICING_RETRIEVED_DATE
) -> BenchmarkReport:
    workload = build_synthetic_workload(total_calls, seed=seed)
    config = build_run_config(
        scenario_name="concurrent_50_mock_c5",
        execution_mode="offline_mock",
        executor_kind="full_pipeline",
        total_calls=total_calls,
        warmup_calls=3,
        seed=seed,
        concurrency=ConcurrencyConfig(concurrency=5),
        connect_timeout_seconds=2.0,
        first_event_timeout_seconds=2.0,
        overall_timeout_seconds=5.0,
        max_attempts=1,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        providers=list(DEFAULT_OFFLINE_TARGETS),
    )
    assumptions = CostAssumptions(
        pricing_stack_name="offline_mock_active",
        pricing_as_of_date=pricing_as_of_date,
        fx_rate=DEFAULT_FX_RATE,
        turns_per_call=1,
        bill_failed_attempts=False,
        monthly_call_volumes=list(DEFAULT_MONTHLY_CALL_VOLUMES),
    )
    return await run_benchmark(config, workload, cost_assumptions=assumptions)


async def _run_simulated_realistic_50_c4(
    *, seed: int = 42, total_calls: int = 50, pricing_as_of_date: str = PRICING_RETRIEVED_DATE
) -> BenchmarkReport:
    workload = build_synthetic_workload(total_calls, seed=seed)
    config = build_run_config(
        scenario_name="simulated_realistic_50_c4",
        execution_mode="offline_simulated",
        executor_kind="full_pipeline",
        total_calls=total_calls,
        warmup_calls=2,
        seed=seed,
        concurrency=ConcurrencyConfig(concurrency=4, max_calls_per_second=100.0),
        connect_timeout_seconds=2.0,
        first_event_timeout_seconds=2.0,
        overall_timeout_seconds=5.0,
        max_attempts=2,
        retry_base_delay_seconds=0.005,
        retry_max_delay_seconds=0.02,
        providers=list(DEFAULT_OFFLINE_TARGETS),
    )
    bundle = build_mock_provider_bundle(
        config.providers,
        stt_start_delay_seconds=0.002,
        stt_final_delay_seconds=0.003,
        classifier_delay_seconds=0.001,
        llm_chunk_delay_seconds=0.001,
        tts_start_delay_seconds=0.002,
        tts_chunk_delay_seconds=0.001,
    )
    assumptions = CostAssumptions(
        pricing_stack_name="offline_simulated_active",
        pricing_as_of_date=pricing_as_of_date,
        fx_rate=DEFAULT_FX_RATE,
        turns_per_call=1,
        bill_failed_attempts=False,
        monthly_call_volumes=list(DEFAULT_MONTHLY_CALL_VOLUMES),
    )
    return await run_benchmark(config, workload, bundle=bundle, cost_assumptions=assumptions)


async def _run_fault_injection_resilience(
    *, seed: int = 42, total_calls: int = 50, pricing_as_of_date: str = PRICING_RETRIEVED_DATE
) -> BenchmarkReport:
    workload = build_synthetic_workload(total_calls, seed=seed)
    config = build_run_config(
        scenario_name="fault_injection_resilience",
        execution_mode="offline_simulated",
        executor_kind="full_pipeline",
        total_calls=total_calls,
        warmup_calls=0,
        seed=seed,
        concurrency=ConcurrencyConfig(concurrency=4),
        connect_timeout_seconds=2.0,
        first_event_timeout_seconds=2.0,
        overall_timeout_seconds=5.0,
        max_attempts=2,
        retry_base_delay_seconds=0.002,
        retry_max_delay_seconds=0.01,
        providers=list(DEFAULT_OFFLINE_TARGETS),
    )
    base_bundle = build_mock_provider_bundle(config.providers)
    fault_llm = _FaultInjectingMockLLMProvider()
    bundle = BenchmarkProviderBundle(
        stt_router=base_bundle.stt_router,
        llm_router=LLMProviderRouter(providers={"mock": fault_llm}, default_provider="mock"),
        tts_router=base_bundle.tts_router,
        classifier_fn=base_bundle.classifier_fn,
    )
    assumptions = CostAssumptions(
        pricing_stack_name="offline_fault_injection",
        pricing_as_of_date=pricing_as_of_date,
        fx_rate=DEFAULT_FX_RATE,
        turns_per_call=1,
        bill_failed_attempts=True,
        monthly_call_volumes=list(DEFAULT_MONTHLY_CALL_VOLUMES),
    )
    return await run_benchmark(
        config,
        workload,
        bundle=bundle,
        cost_assumptions=assumptions,
        circuit_breaker_enabled=True,
        circuit_failure_threshold=20,
    )


async def _run_partial_cancellation_mid_run(
    *, seed: int = 42, total_calls: int = 50, pricing_as_of_date: str = PRICING_RETRIEVED_DATE
) -> BenchmarkReport:
    workload = build_synthetic_workload(total_calls, seed=seed)
    config = build_run_config(
        scenario_name="partial_cancellation_mid_run",
        execution_mode="offline_simulated",
        executor_kind="full_pipeline",
        total_calls=total_calls,
        warmup_calls=0,
        seed=seed,
        concurrency=ConcurrencyConfig(concurrency=2, max_calls_per_second=100.0),
        connect_timeout_seconds=2.0,
        first_event_timeout_seconds=2.0,
        overall_timeout_seconds=5.0,
        max_attempts=1,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        providers=list(DEFAULT_OFFLINE_TARGETS),
    )
    stop_event = asyncio.Event()
    completed = 0
    stop_after = max(1, min(10, total_calls // 2))

    def _on_done(_res: object) -> None:
        nonlocal completed
        completed += 1
        if completed >= stop_after:
            stop_event.set()

    bundle = build_mock_provider_bundle(
        config.providers,
        stt_final_delay_seconds=0.002,
        llm_chunk_delay_seconds=0.001,
    )
    assumptions = CostAssumptions(
        pricing_stack_name="offline_partial_cancel",
        pricing_as_of_date=pricing_as_of_date,
        fx_rate=DEFAULT_FX_RATE,
        turns_per_call=1,
        bill_failed_attempts=False,
        monthly_call_volumes=list(DEFAULT_MONTHLY_CALL_VOLUMES),
    )
    return await run_benchmark(
        config,
        workload,
        bundle=bundle,
        stop_event=stop_event,
        cost_assumptions=assumptions,
        on_call_complete=_on_done,
    )


async def _run_cost_comparison_suite(
    *, seed: int = 42, total_calls: int = 50, pricing_as_of_date: str = PRICING_RETRIEVED_DATE
) -> BenchmarkReport:
    workload = build_synthetic_workload(total_calls, seed=seed)
    config = build_run_config(
        scenario_name="cost_comparison_suite",
        execution_mode="offline_mock",
        executor_kind="full_pipeline",
        total_calls=total_calls,
        warmup_calls=0,
        seed=seed,
        concurrency=ConcurrencyConfig(concurrency=5),
        connect_timeout_seconds=2.0,
        first_event_timeout_seconds=2.0,
        overall_timeout_seconds=5.0,
        max_attempts=1,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        providers=list(DEFAULT_OFFLINE_TARGETS),
    )
    assumptions = CostAssumptions(
        pricing_stack_name="cost_comparison_suite",
        pricing_as_of_date=pricing_as_of_date,
        fx_rate=DEFAULT_FX_RATE,
        turns_per_call=1,
        bill_failed_attempts=False,
        monthly_call_volumes=list(DEFAULT_MONTHLY_CALL_VOLUMES),
    )
    return await run_benchmark(
        config,
        workload,
        cost_assumptions=assumptions,
        include_cost_comparisons=True,
    )


SCENARIO_REGISTRY: dict[str, Callable[..., Awaitable[BenchmarkReport]]] = {
    "sequential_50_mock_baseline": _run_sequential_50_mock_baseline,
    "concurrent_50_mock_c5": _run_concurrent_50_mock_c5,
    "simulated_realistic_50_c4": _run_simulated_realistic_50_c4,
    "fault_injection_resilience": _run_fault_injection_resilience,
    "partial_cancellation_mid_run": _run_partial_cancellation_mid_run,
    "cost_comparison_suite": _run_cost_comparison_suite,
}


async def run_named_scenario(
    name: str,
    *,
    seed: int = 42,
    total_calls: int = 50,
    pricing_as_of_date: str = PRICING_RETRIEVED_DATE,
) -> BenchmarkReport:
    """Execute one canonical offline scenario from SCENARIO_REGISTRY."""
    fn = SCENARIO_REGISTRY.get(name)
    if fn is None:
        raise ValueError(
            f"Unknown scenario {name!r}. Valid: {sorted(SCENARIO_REGISTRY.keys())}"
        )
    return await fn(  # type: ignore[misc]
        seed=seed,
        total_calls=total_calls,
        pricing_as_of_date=pricing_as_of_date,
    )


__all__ = [
    "DEFAULT_OFFLINE_TARGETS",
    "SCENARIO_REGISTRY",
    "build_synthetic_workload",
    "build_tanglish_metadata_workload",
    "run_named_scenario",
]
