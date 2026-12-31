"""Async bounded 50-call benchmark runner with strict quadruple-gated live opt-in for M30."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import platform
import random
import resource
import subprocess
import sys
import threading
import time
import tracemalloc
from typing import Any, Optional
import uuid

from app.benchmark.contracts import (
    EXECUTION_MODE_BANNERS,
    BenchmarkReport,
    BenchmarkRunConfig,
    CallResult,
    CallStatus,
    CallUsageRecord,
    CostAssumptions,
    FirstResponseMetricKind,
    PipelineLayer,
    ProviderTargetSpec,
    ReproducibilityMetadata,
    ResourceUsageSummary,
    STTAnchor,
    StageAttemptUsage,
    StageLatencyMs,
    UsageProvenance,
    UserPriceOverride,
    WarmupSummary,
    WorkloadDefinition,
    WorkloadItem,
    compute_config_sha256,
    validate_config_and_workload,
)
from app.benchmark.cost_model import (
    PRICING_CATALOG_VERSION,
    PRICING_RETRIEVED_DATE,
    compare_provider_stacks,
    estimate_costs,
)
from app.benchmark.metrics import aggregate_benchmark_metrics
from app.benchmark.reporting import assert_report_safe, sanitize_benchmark_text
from app.core.config import Settings
from app.core.live_provider_gate import evaluate_live_provider_gate, is_valid_api_key
from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.llm.grounding import (
    GroundingContext,
    GroundedStreamRequest,
    StreamOutputSanitizer,
)
from app.services.streaming.llm.mock_streamer import MockResponseStreamer
from app.services.streaming.llm.router import LLMProviderRouter
from app.services.streaming.protocol import CODEC_PCM_S16LE_16K, CODEC_PCM_S16LE_24K
from app.services.streaming.providers.errors import (
    NormalizedProviderError,
    ProviderCircuitOpenError,
    ProviderErrorCategory,
    ProviderLayer,
    normalize_provider_error,
    validate_openai_compat_base_url,
    validate_sarvam_tts_ws_url,
)
from app.services.streaming.providers.resilience import (
    ProviderCircuitRegistry,
    RetryPolicy,
    TimeoutBudget,
    execute_with_retry,
)
from app.services.streaming.stt.base import STTSessionConfig
from app.services.streaming.stt.events import STTErrorEvent, STTFinalTranscriptEvent
from app.services.streaming.stt.providers.mock import MockStreamingSTTProvider
from app.services.streaming.stt.router import STTProviderRouter
from app.services.streaming.tts.base import TTSSessionConfig
from app.services.streaming.tts.clause_buffer import SentenceClauseBuffer
from app.services.streaming.tts.events import TTSAudioChunkEvent, TTSErrorEvent
from app.services.streaming.tts.providers.mock import MockStreamingTTSProvider
from app.services.streaming.tts.router import TTSProviderRouter

_TRACEMALLOC_LOCK = threading.Lock()
_tracemalloc_users = 0
_tracemalloc_started_by_runner = False

_LIVE_ALLOWLIST: dict[tuple[PipelineLayer, str], tuple[str, str, str, str]] = {
    ("stt", "groq"): ("GROQ_API_KEY", "groq_api_key", "groq_api_base_url", "https"),
    ("stt", "sarvam"): ("SARVAM_API_KEY", "sarvam_api_key", "sarvam_stt_ws_url", "wss"),
    ("llm_classifier", "groq"): ("GROQ_API_KEY", "groq_api_key", "groq_api_base_url", "https"),
    ("llm_response", "groq"): ("GROQ_API_KEY", "groq_api_key", "groq_api_base_url", "https"),
    ("llm_response", "openai_compatible"): (
        "OPENAI_COMPAT_API_KEY",
        "openai_compat_api_key",
        "openai_compat_base_url",
        "https",
    ),
    ("tts", "elevenlabs"): (
        "ELEVENLABS_API_KEY",
        "elevenlabs_api_key",
        "elevenlabs_base_url",
        "https",
    ),
    ("tts", "sarvam"): ("SARVAM_API_KEY", "sarvam_api_key", "sarvam_tts_ws_url", "wss"),
}

_TTS_CODEC_NAME_BY_RATE: dict[int, tuple[int, str]] = {
    24000: (CODEC_PCM_S16LE_24K, "pcm_s16le_24k"),
    16000: (CODEC_PCM_S16LE_16K, "pcm_s16le_16k"),
}

ClassifierFn = Callable[
    [WorkloadItem, int, TurnCancellationToken],
    Awaitable[tuple[str, Optional[int], Optional[int], Optional[int], UsageProvenance]],
]


class LiveGateDeniedError(PermissionError):
    """Raised when live_provider execution fails any of the four mandatory safety gates."""


@dataclass
class BenchmarkProviderBundle:
    """Directly instantiated routers & optional classifier hook (never via None-returning factories)."""

    stt_router: Optional[STTProviderRouter] = None
    llm_router: Optional[LLMProviderRouter] = None
    tts_router: Optional[TTSProviderRouter] = None
    classifier_fn: Optional[ClassifierFn] = None
    extra_closers: list[Any] = field(default_factory=list)
    secrets: tuple[str, ...] = ()

    def iter_close_candidates(self) -> list[Any]:
        seen: set[int] = set()
        out: list[Any] = []
        for router in (self.stt_router, self.llm_router, self.tts_router):
            if router is None:
                continue
            provs = getattr(router, "_providers", {})
            for prov in provs.values():
                if id(prov) not in seen:
                    seen.add(id(prov))
                    out.append(prov)
        for obj in self.extra_closers:
            if id(obj) not in seen:
                seen.add(id(obj))
                out.append(obj)
        return out


def validate_live_provider_gate(
    config: BenchmarkRunConfig,
    settings: Settings,
) -> tuple[str, ...]:
    """Fail-closed quadruple gate + SSRF URL checks (is_production=True) for live runs."""
    if config.execution_mode != "live_provider":
        return ()
    if not config.explicit_live_opt_in:
        raise LiveGateDeniedError("Live gate denied: explicit_live_opt_in is False.")
    if settings.is_production:
        raise LiveGateDeniedError("Live gate denied: APP_ENV=production is strictly forbidden.")
    if settings.enable_live_provider_tests is not True:
        raise LiveGateDeniedError(
            "Live gate denied: settings.enable_live_provider_tests is not True."
        )

    raw_switch = os.getenv("ENABLE_LIVE_PROVIDER_TESTS")
    secrets: list[str] = []
    for target in config.providers:
        prov_norm = target.provider_name.strip().lower()
        if target.is_mock or prov_norm == "mock" or target.api_protocol == "in_memory_mock":
            raise LiveGateDeniedError(
                f"Live gate denied: mock target forbidden ({target.layer}:{target.provider_name})."
            )
        allow = _LIVE_ALLOWLIST.get((target.layer, prov_norm))
        if allow is None:
            raise LiveGateDeniedError(
                f"Live gate denied: unsupported (layer, provider) pair ({target.layer!r}, {prov_norm!r})."
            )
        env_var, key_attr, url_attr, expected_scheme = allow
        resolved_key = getattr(settings, key_attr, None)
        gate_res = evaluate_live_provider_gate(
            provider_name=prov_norm,
            api_key_env_var=env_var,
            api_key=(resolved_key or ""),
            raw_switch=raw_switch,
        )
        if not gate_res.allowed:
            raise LiveGateDeniedError(f"Live gate denied for {target.layer}:{prov_norm}: {gate_res.reason}")
        assert isinstance(resolved_key, str) and resolved_key.strip()
        secrets.append(resolved_key.strip())

        url_value = getattr(settings, url_attr, None)
        if not isinstance(url_value, str) or not url_value.strip():
            raise LiveGateDeniedError(
                f"Live gate denied: missing endpoint URL attribute {url_attr}."
            )
        try:
            if expected_scheme == "https":
                validate_openai_compat_base_url(url_value, is_production=True)
            else:
                validate_sarvam_tts_ws_url(url_value, is_production=True)
        except ValueError as exc:
            raise LiveGateDeniedError(
                f"Live gate SSRF validation failed for {url_attr}: {exc}"
            ) from exc

    for attr in (
        "groq_api_key",
        "sarvam_api_key",
        "openai_compat_api_key",
        "elevenlabs_api_key",
        "twilio_auth_token",
        "twilio_account_sid",
        "otp_secret_key",
        "postgres_password",
    ):
        val = getattr(settings, attr, None)
        if isinstance(val, str) and is_valid_api_key(val):
            cleaned_val = val.strip()
            if attr == "postgres_password" and cleaned_val == "voicecare_dev_password":
                continue
            secrets.append(cleaned_val)

    return tuple(dict.fromkeys(secrets))


def build_mock_provider_bundle(
    targets: Sequence[ProviderTargetSpec],
    *,
    circuit_registry: Optional[ProviderCircuitRegistry] = None,
    stt_start_delay_seconds: float = 0.0,
    stt_final_delay_seconds: float = 0.0,
    llm_chunk_delay_seconds: float = 0.0,
    tts_start_delay_seconds: float = 0.0,
    tts_chunk_delay_seconds: float = 0.0,
    classifier_delay_seconds: float = 0.0,
    llm_tokens: Optional[list[str]] = None,
    llm_inject_think_prefix: Optional[str] = None,
) -> BenchmarkProviderBundle:
    """Construct zero-network mock routers directly (bypassing create_* None factories)."""
    layer_map = {t.layer: t for t in targets}
    stt_router: Optional[STTProviderRouter] = None
    llm_router: Optional[LLMProviderRouter] = None
    tts_router: Optional[TTSProviderRouter] = None
    classifier_fn: Optional[ClassifierFn] = None

    if "stt" in layer_map:
        stt_prov = MockStreamingSTTProvider(
            tier="streaming",
            model_name=layer_map["stt"].model_name,
            configured=True,
            start_delay_seconds=stt_start_delay_seconds,
            final_delay_seconds=stt_final_delay_seconds,
        )
        stt_router = STTProviderRouter(
            providers={"mock": stt_prov},
            default_provider="mock",
            default_mode="streaming",
            allow_batch_fallback=False,
            circuit_registry=circuit_registry,
        )

    if "llm_response" in layer_map:
        llm_prov = MockResponseStreamer(
            tokens=llm_tokens
            or ["Your ", "order ", "status ", "is ", "shipped ", "and ", "arriving ", "soon."],
            chunk_delay_seconds=llm_chunk_delay_seconds,
            configured=True,
            model_name=layer_map["llm_response"].model_name,
            inject_think_prefix=llm_inject_think_prefix,
        )
        llm_router = LLMProviderRouter(
            providers={"mock": llm_prov},
            default_provider="mock",
            circuit_registry=circuit_registry,
        )

    if "tts" in layer_map:
        tts_prov = MockStreamingTTSProvider(
            provider_name="mock",
            model_name=layer_map["tts"].model_name,
            is_configured=True,
            start_delay_seconds=tts_start_delay_seconds,
            chunk_delay_seconds=tts_chunk_delay_seconds,
        )
        tts_router = TTSProviderRouter(
            providers={"mock": tts_prov},
            default_provider="mock",
            default_codec_name="pcm_s16le_24k",
            default_voice_id="mock-voice-default",
            circuit_registry=circuit_registry,
        )

    if "llm_classifier" in layer_map:
        async def _mock_classifier(
            item: WorkloadItem,
            call_index: int,
            cancel_token: TurnCancellationToken,
        ) -> tuple[str, Optional[int], Optional[int], Optional[int], UsageProvenance]:
            del call_index
            if classifier_delay_seconds > 0.0:
                try:
                    await asyncio.wait_for(
                        cancel_token.cancel_event.wait(), timeout=classifier_delay_seconds
                    )
                    raise asyncio.CancelledError()
                except asyncio.TimeoutError:
                    pass
            if cancel_token.is_cancelled:
                raise asyncio.CancelledError()
            return (
                item.synthetic_intent,
                item.estimated_classifier_input_tokens,
                0,
                item.estimated_classifier_output_tokens,
                "estimated_from_text",
            )

        classifier_fn = _mock_classifier

    return BenchmarkProviderBundle(
        stt_router=stt_router,
        llm_router=llm_router,
        tts_router=tts_router,
        classifier_fn=classifier_fn,
    )


def _layer_to_provider_layer(layer: PipelineLayer) -> ProviderLayer:
    if layer in ("llm_classifier", "llm_response"):
        return "llm"
    return layer


def _error_status_from_category(category: ProviderErrorCategory) -> CallStatus:
    if category == "timeout":
        return "timeout"
    if category == "rate_limited":
        return "rate_limited"
    if category == "cancelled":
        return "cancelled"
    return "failed"


def _ms_since(start_ns: int, end_ns: Optional[int] = None) -> float:
    now_ns = time.perf_counter_ns() if end_ns is None else end_ns
    return max(0.0, (now_ns - start_ns) / 1_000_000.0)


class VoicePipelineCallExecutor:
    """Executes one voice pipeline call with retries, circuit permits, cancellation, and timing."""

    def __init__(
        self,
        *,
        config: BenchmarkRunConfig,
        bundle: BenchmarkProviderBundle,
        circuit_registry: ProviderCircuitRegistry,
        secrets: tuple[str, ...] = (),
    ) -> None:
        self._config = config
        self._bundle = bundle
        self._circuit_registry = circuit_registry
        self._secrets = secrets
        self._targets: dict[PipelineLayer, ProviderTargetSpec] = {
            p.layer: p for p in config.providers
        }
        self._retry_policy = RetryPolicy(
            max_attempts=config.max_attempts,
            base_delay_seconds=config.retry_base_delay_seconds,
            max_delay_seconds=config.retry_max_delay_seconds,
            jitter_ratio=config.retry_jitter_ratio,
        )

    def _build_budget(self) -> TimeoutBudget:
        return TimeoutBudget(
            connect_seconds=self._config.connect_timeout_seconds,
            first_event_seconds=self._config.first_event_timeout_seconds,
            overall_seconds=self._config.overall_timeout_seconds,
        )

    async def _run_stage_with_retry(
        self,
        *,
        layer: PipelineLayer,
        provider_name: str,
        is_mock: bool,
        budget: TimeoutBudget,
        cancel_token: TurnCancellationToken,
        rng: random.Random,
        has_emitted_output: Callable[[], bool],
        operation: Callable[[int, TimeoutBudget, Callable[[], None]], Awaitable[tuple[Any, StageAttemptUsage]]],
        attempt_records: list[StageAttemptUsage],
        stage_attempts: dict[PipelineLayer, int],
        empty_usage_on_error: Callable[[int, bool, bool], StageAttemptUsage],
    ) -> tuple[Any, int, Optional[NormalizedProviderError]]:
        prov_layer = _layer_to_provider_layer(layer)
        attempts_made = 0
        last_norm_err: Optional[NormalizedProviderError] = None
        reached_upstream_default = not is_mock

        async def _wrapped(attempt_idx: int, stage_budget: TimeoutBudget) -> Any:
            nonlocal attempts_made, last_norm_err
            attempts_made = attempt_idx
            stage_attempts[layer] = max(stage_attempts.get(layer, 0), attempt_idx)
            remaining = stage_budget.remaining_overall()
            if remaining <= 0.0:
                norm_err = NormalizedProviderError(
                    layer=prov_layer,
                    provider=provider_name,
                    category="timeout",
                    code=f"{prov_layer}_timeout",
                    message="Stage timeout budget exhausted.",
                    retryable=False,
                    partial_output_emitted=has_emitted_output(),
                )
                last_norm_err = norm_err
                attempt_records.append(empty_usage_on_error(attempt_idx, False, False))
                raise norm_err

            permit = None
            dispatched = False

            def _mark_dispatched() -> None:
                nonlocal dispatched
                dispatched = True

            try:
                permit = self._circuit_registry.acquire_permit(prov_layer, provider_name)
                result, usage_rec = await asyncio.wait_for(
                    operation(attempt_idx, stage_budget, _mark_dispatched), timeout=remaining
                )
                permit.record_success()
                attempt_records.append(usage_rec)
                return result
            except asyncio.CancelledError:
                if permit is not None:
                    permit.release()
                attempt_records.append(
                    empty_usage_on_error(attempt_idx, reached_upstream_default and dispatched, dispatched)
                )
                raise
            except asyncio.TimeoutError as exc:
                norm_err = NormalizedProviderError(
                    layer=prov_layer,
                    provider=provider_name,
                    category="timeout",
                    code=f"{prov_layer}_timeout",
                    message=sanitize_benchmark_text(
                        f"{layer} timed out after waiting on provider.",
                        secrets=self._secrets,
                    ),
                    retryable=not has_emitted_output(),
                    partial_output_emitted=has_emitted_output(),
                )
                last_norm_err = norm_err
                if permit is not None:
                    if dispatched:
                        permit.record_failure(norm_err)
                    else:
                        permit.release()
                attempt_records.append(
                    empty_usage_on_error(attempt_idx, reached_upstream_default and dispatched, dispatched)
                )
                raise norm_err from exc
            except ProviderCircuitOpenError as exc:
                safe_msg = sanitize_benchmark_text(exc.message, secrets=self._secrets)
                norm_err = NormalizedProviderError(
                    layer=exc.layer,
                    provider=exc.provider,
                    category="circuit_open",
                    code=exc.code,
                    message=safe_msg,
                    retryable=False,
                    partial_output_emitted=has_emitted_output(),
                )
                last_norm_err = norm_err
                if permit is not None:
                    permit.release()
                attempt_records.append(empty_usage_on_error(attempt_idx, False, False))
                raise norm_err from exc
            except Exception as exc:
                emitted = bool(has_emitted_output())
                norm_err = normalize_provider_error(
                    exc,
                    layer=prov_layer,
                    provider=provider_name,
                    partial_output_emitted=emitted,
                    secrets=self._secrets,
                )
                safe_msg = sanitize_benchmark_text(norm_err.message, secrets=self._secrets)
                norm_err = NormalizedProviderError(
                    layer=norm_err.layer,
                    provider=norm_err.provider,
                    category=norm_err.category,
                    code=norm_err.code,
                    message=safe_msg,
                    retryable=norm_err.retryable,
                    status_code=norm_err.status_code,
                    retry_after_seconds=norm_err.retry_after_seconds,
                    partial_output_emitted=norm_err.partial_output_emitted,
                )
                last_norm_err = norm_err
                eff_dispatched = dispatched and norm_err.category not in (
                    "configuration",
                    "capability",
                    "circuit_open",
                )
                if permit is not None:
                    if eff_dispatched:
                        permit.record_failure(norm_err)
                    else:
                        permit.release()
                attempt_records.append(
                    empty_usage_on_error(
                        attempt_idx,
                        reached_upstream_default and eff_dispatched,
                        eff_dispatched,
                    )
                )
                raise norm_err from exc
            finally:
                if permit is not None:
                    permit.release()

        if budget.remaining_overall() <= 0.0:
            stage_attempts[layer] = max(stage_attempts.get(layer, 0), 1)
            norm_err = NormalizedProviderError(
                layer=prov_layer,
                provider=provider_name,
                category="timeout",
                code=f"{prov_layer}_timeout",
                message="Stage timeout budget exhausted before attempt.",
                retryable=False,
                partial_output_emitted=has_emitted_output(),
            )
            attempt_records.append(empty_usage_on_error(1, False, False))
            return None, 1, norm_err

        try:
            value = await execute_with_retry(
                _wrapped,
                policy=self._retry_policy,
                budget=budget,
                layer=prov_layer,
                provider=provider_name,
                cancel_token=cancel_token,
                has_emitted_output=has_emitted_output,
                rng_fn=rng.random,
            )
            return value, max(1, attempts_made), None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if last_norm_err is None:
                if isinstance(exc, NormalizedProviderError):
                    last_norm_err = NormalizedProviderError(
                        layer=exc.layer,
                        provider=exc.provider,
                        category=exc.category,
                        code=exc.code,
                        message=sanitize_benchmark_text(exc.message, secrets=self._secrets),
                        retryable=exc.retryable,
                        status_code=exc.status_code,
                        retry_after_seconds=exc.retry_after_seconds,
                        partial_output_emitted=exc.partial_output_emitted,
                    )
                else:
                    last_norm_err = normalize_provider_error(
                        exc,
                        layer=prov_layer,
                        provider=provider_name,
                        partial_output_emitted=bool(has_emitted_output()),
                        secrets=self._secrets,
                    )
            return None, max(1, attempts_made), last_norm_err

    async def execute_call(
        self,
        *,
        call_index: int,
        item: WorkloadItem,
        scheduled_delay_ms: Optional[float],
        cancel_token: TurnCancellationToken,
        attempt_records_out: Optional[list[StageAttemptUsage]] = None,
        stage_attempts_out: Optional[dict[PipelineLayer, int]] = None,
        provider_used_out: Optional[dict[str, str]] = None,
    ) -> CallResult:
        """Run one measured call through the configured executor_kind and return CallResult."""
        call_start_ns = time.perf_counter_ns()
        rng = random.Random(self._config.seed * 100_003 + call_index)
        budget = self._build_budget()
        kind = self._config.executor_kind
        attempt_records: list[StageAttemptUsage] = (
            attempt_records_out if attempt_records_out is not None else []
        )
        stage_attempts: dict[PipelineLayer, int] = (
            stage_attempts_out if stage_attempts_out is not None else {}
        )
        provider_used: dict[str, str] = (
            provider_used_out if provider_used_out is not None else {}
        )

        stt_ms: Optional[float] = None
        stt_anchor: STTAnchor = "unavailable"
        llm_classifier_ms: Optional[float] = None
        llm_ttft_ms: Optional[float] = None
        llm_total_ms: Optional[float] = None
        tts_ttfa_ms: Optional[float] = None
        tts_total_ms: Optional[float] = None
        pipeline_ttfa_ms: Optional[float] = None
        first_kind: FirstResponseMetricKind = "unavailable"

        audio_dur_s: Optional[float] = None
        audio_prov: UsageProvenance = "unavailable"
        cls_inp: Optional[int] = None
        cls_cached: Optional[int] = None
        cls_out: Optional[int] = None
        cls_prov: UsageProvenance = "unavailable"
        resp_inp: Optional[int] = None
        resp_cached: Optional[int] = None
        resp_out: Optional[int] = None
        resp_prov: UsageProvenance = "unavailable"
        tts_chars: Optional[int] = None
        tts_prov: UsageProvenance = "unavailable"

        final_status: CallStatus = "success"
        final_err: Optional[NormalizedProviderError] = None
        transcript_text = item.synthetic_intent
        resolved_intent = item.synthetic_intent
        clause_buffer = SentenceClauseBuffer()
        emitted_clauses: list[str] = []

        try:
            # --- Stage 1: STT ---
            if kind in ("full_pipeline", "stt_only"):
                stt_target = self._targets["stt"]
                provider_used["stt"] = stt_target.provider_name
                if self._bundle.stt_router is None:
                    raise RuntimeError("STT router missing for executor_kind requiring STT.")
                stt_has_output = False

                async def _stt_op(
                    attempt_idx: int,
                    _budget: TimeoutBudget,
                    mark_dispatched: Callable[[], None],
                ) -> tuple[tuple[str, float, STTAnchor], StageAttemptUsage]:
                    nonlocal stt_has_output
                    stt_has_output = False
                    assert self._bundle.stt_router is not None
                    stt_decision = self._bundle.stt_router.resolve(
                        requested_provider=stt_target.provider_name,
                        allow_batch_fallback=False,
                    )
                    if stt_decision.fallback_used:
                        raise RuntimeError(
                            f"Unexpected STT batch fallback used for {stt_target.provider_name}."
                        )
                    stt_cfg = STTSessionConfig(
                        session_id=f"{self._config.run_id}-c{call_index}",
                        turn_id=f"turn-{call_index}",
                        generation_id=call_index + 1,
                        sample_rate=item.audio_sample_rate,
                        channels=1,
                        encoding="pcm_s16le",
                        language=item.language_tag,
                    )
                    session = stt_decision.provider.create_session(stt_cfg, cancel_token=cancel_token)
                    final_event: Optional[STTFinalTranscriptEvent] = None
                    final_ns: Optional[int] = None
                    err_event: Optional[STTErrorEvent] = None

                    async def _consume() -> None:
                        nonlocal final_event, final_ns, err_event, stt_has_output
                        async for ev in session.events():
                            if isinstance(ev, STTFinalTranscriptEvent):
                                if final_ns is None:
                                    final_ns = time.perf_counter_ns()
                                final_event = ev
                                stt_has_output = True
                            elif isinstance(ev, STTErrorEvent):
                                err_event = ev

                    consumer_task = asyncio.create_task(_consume())
                    cancel_token.attach_task(consumer_task)
                    try:
                        await session.start()
                        pcm = b"\x00" * item.audio_bytes_len
                        anchor: STTAnchor = (
                            "eos_to_final"
                            if stt_decision.effective_mode == "streaming"
                            else "audio_submit_to_final"
                        )
                        anchor_ns = time.perf_counter_ns()
                        mark_dispatched()
                        await session.send_audio(pcm, is_eos=True)
                        await asyncio.wait_for(
                            consumer_task, timeout=max(0.01, _budget.remaining_overall())
                        )
                        elapsed = (
                            _ms_since(anchor_ns, final_ns)
                            if final_ns is not None
                            else _ms_since(anchor_ns)
                        )
                    finally:
                        if not consumer_task.done():
                            consumer_task.cancel()
                        await asyncio.gather(consumer_task, return_exceptions=True)
                        await session.close()

                    if err_event is not None:
                        raise NormalizedProviderError(
                            layer="stt",
                            provider=stt_target.provider_name,
                            category="transient_upstream" if err_event.retryable else "protocol",
                            code=err_event.code,
                            message=sanitize_benchmark_text(err_event.message, secrets=self._secrets),
                            retryable=err_event.retryable,
                            partial_output_emitted=stt_has_output,
                        )
                    if final_event is None:
                        raise NormalizedProviderError(
                            layer="stt",
                            provider=stt_target.provider_name,
                            category="protocol",
                            code="stt_missing_final",
                            message="STT session ended without final transcript event.",
                            retryable=False,
                        )
                    dur_s = item.audio_bytes_len / float(item.audio_sample_rate * 2)
                    usage_rec = StageAttemptUsage(
                        layer="stt",
                        attempt_index=attempt_idx,
                        reached_upstream=not stt_target.is_mock,
                        succeeded=True,
                        audio_duration_seconds=dur_s,
                        usage_provenance="measured_exact",
                    )
                    return (final_event.text, elapsed, anchor), usage_rec

                def _stt_err_usage(idx: int, reached: bool, dispatched: bool) -> StageAttemptUsage:
                    if dispatched:
                        return StageAttemptUsage(
                            layer="stt",
                            attempt_index=idx,
                            reached_upstream=reached,
                            succeeded=False,
                            audio_duration_seconds=item.audio_bytes_len / float(item.audio_sample_rate * 2),
                            usage_provenance="measured_exact",
                        )
                    return StageAttemptUsage(
                        layer="stt",
                        attempt_index=idx,
                        reached_upstream=False,
                        succeeded=False,
                        usage_provenance="unavailable",
                    )

                stt_res, _stt_attempts, stt_err = await self._run_stage_with_retry(
                    layer="stt",
                    provider_name=stt_target.provider_name,
                    is_mock=stt_target.is_mock,
                    budget=budget,
                    cancel_token=cancel_token,
                    rng=rng,
                    has_emitted_output=lambda: stt_has_output,
                    operation=_stt_op,
                    attempt_records=attempt_records,
                    stage_attempts=stage_attempts,
                    empty_usage_on_error=_stt_err_usage,
                )
                if stt_err is not None:
                    final_err = stt_err
                    final_status = _error_status_from_category(stt_err.category)
                else:
                    transcript_text, stt_ms, stt_anchor = stt_res
                    audio_dur_s = item.audio_bytes_len / float(item.audio_sample_rate * 2)
                    audio_prov = "measured_exact"

            # --- Stage 2: Optional LLM classifier ---
            if (
                final_err is None
                and kind == "full_pipeline"
                and "llm_classifier" in self._targets
                and self._bundle.classifier_fn is not None
            ):
                cls_target = self._targets["llm_classifier"]
                provider_used["llm_classifier"] = cls_target.provider_name
                cls_emitted = False

                async def _cls_op(
                    attempt_idx: int,
                    _budget: TimeoutBudget,
                    mark_dispatched: Callable[[], None],
                ) -> tuple[tuple[str, float, Optional[int], Optional[int], Optional[int], UsageProvenance], StageAttemptUsage]:
                    nonlocal cls_emitted
                    cls_emitted = False
                    assert self._bundle.classifier_fn is not None
                    t0 = time.perf_counter_ns()
                    mark_dispatched()
                    intent_out, c_in, c_cached, c_out, c_prov = await self._bundle.classifier_fn(
                        item, call_index, cancel_token
                    )
                    cls_emitted = True
                    usage_rec = StageAttemptUsage(
                        layer="llm_classifier",
                        attempt_index=attempt_idx,
                        reached_upstream=not cls_target.is_mock,
                        succeeded=True,
                        input_tokens=c_in,
                        cached_input_tokens=c_cached,
                        output_tokens=c_out,
                        usage_provenance=c_prov,
                    )
                    return (intent_out, _ms_since(t0), c_in, c_cached, c_out, c_prov), usage_rec

                def _cls_err_usage(idx: int, reached: bool, dispatched: bool) -> StageAttemptUsage:
                    if dispatched:
                        return StageAttemptUsage(
                            layer="llm_classifier",
                            attempt_index=idx,
                            reached_upstream=reached,
                            succeeded=False,
                            input_tokens=item.estimated_classifier_input_tokens,
                            cached_input_tokens=0,
                            output_tokens=0,
                            usage_provenance="estimated_from_text",
                        )
                    return StageAttemptUsage(
                        layer="llm_classifier",
                        attempt_index=idx,
                        reached_upstream=False,
                        succeeded=False,
                        usage_provenance="unavailable",
                    )

                cls_res, _cls_attempts, cls_err = await self._run_stage_with_retry(
                    layer="llm_classifier",
                    provider_name=cls_target.provider_name,
                    is_mock=cls_target.is_mock,
                    budget=budget,
                    cancel_token=cancel_token,
                    rng=rng,
                    has_emitted_output=lambda: cls_emitted,
                    operation=_cls_op,
                    attempt_records=attempt_records,
                    stage_attempts=stage_attempts,
                    empty_usage_on_error=_cls_err_usage,
                )
                if cls_err is not None:
                    final_err = cls_err
                    final_status = _error_status_from_category(cls_err.category)
                else:
                    resolved_intent, llm_classifier_ms, cls_inp, cls_cached, cls_out, cls_prov = cls_res

            # --- Stage 3: LLM response ---
            if final_err is None and kind in ("full_pipeline", "llm_only"):
                llm_target = self._targets["llm_response"]
                provider_used["llm_response"] = llm_target.provider_name
                if self._bundle.llm_router is None:
                    raise RuntimeError("LLM router missing for executor_kind requiring LLM.")
                llm_has_output = False
                llm_raw_output_chars = 0

                async def _llm_op(
                    attempt_idx: int,
                    _budget: TimeoutBudget,
                    mark_dispatched: Callable[[], None],
                ) -> tuple[tuple[Optional[float], float, Optional[float], list[str]], StageAttemptUsage]:
                    nonlocal llm_has_output, llm_raw_output_chars
                    llm_has_output = False
                    llm_raw_output_chars = 0
                    assert self._bundle.llm_router is not None
                    llm_decision = self._bundle.llm_router.resolve(
                        requested_provider=llm_target.provider_name
                    )
                    sanitizer = StreamOutputSanitizer(
                        intent=resolved_intent,
                        verified_facts=dict(item.synthetic_verified_facts),
                    )
                    local_buf = SentenceClauseBuffer()
                    clauses: list[str] = []
                    ctx = GroundingContext(
                        intent=resolved_intent,
                        action_performed=None,
                        status=item.synthetic_verified_facts.get("status", "in_transit"),
                        authoritative_summary="Order status lookup summary.",
                        verified_facts=dict(item.synthetic_verified_facts),
                        sanitized_transcript=transcript_text,
                        is_authenticated=False,
                        language=item.language_tag,
                    )
                    req = GroundedStreamRequest(
                        system_prompt="You are a concise voice care assistant.",
                        user_prompt=transcript_text,
                        context=ctx,
                    )
                    t0 = time.perf_counter_ns()
                    ttft_local: Optional[float] = None
                    pipe_ttft_local: Optional[float] = None
                    mark_dispatched()
                    async for delta in llm_decision.provider.stream_response(
                        req, cancel_token=cancel_token
                    ):
                        if cancel_token.is_cancelled:
                            raise asyncio.CancelledError()
                        llm_raw_output_chars += len(delta.text)
                        san = sanitizer.feed(delta.text)
                        if san.tripped_reason == "llm_guardrail_violation":
                            raise NormalizedProviderError(
                                layer="llm",
                                provider=llm_target.provider_name,
                                category="invalid_input",
                                code="llm_guardrail_violation",
                                message="Output sanitizer rejected response for guardrail violation.",
                                retryable=False,
                                partial_output_emitted=llm_has_output,
                            )
                        if san.emit_text:
                            if ttft_local is None:
                                ttft_local = _ms_since(t0)
                                pipe_ttft_local = _ms_since(call_start_ns)
                            llm_has_output = True
                            clauses.extend(local_buf.feed(san.emit_text))
                    flush_res = sanitizer.flush()
                    if flush_res.tripped_reason == "llm_guardrail_violation":
                        raise NormalizedProviderError(
                            layer="llm",
                            provider=llm_target.provider_name,
                            category="invalid_input",
                            code="llm_guardrail_violation",
                            message="Output sanitizer rejected response tail on flush.",
                            retryable=False,
                            partial_output_emitted=llm_has_output,
                        )
                    if flush_res.emit_text:
                        if ttft_local is None:
                            ttft_local = _ms_since(t0)
                            pipe_ttft_local = _ms_since(call_start_ns)
                        llm_has_output = True
                        clauses.extend(local_buf.feed(flush_res.emit_text))
                    clauses.extend(local_buf.flush_final())
                    if not clauses:
                        raise NormalizedProviderError(
                            layer="llm",
                            provider=llm_target.provider_name,
                            category="invalid_input",
                            code="llm_empty_output",
                            message="LLM produced empty visible output after sanitization.",
                            retryable=False,
                            partial_output_emitted=llm_has_output,
                        )
                    total_local = _ms_since(t0)
                    usage_rec = StageAttemptUsage(
                        layer="llm_response",
                        attempt_index=attempt_idx,
                        reached_upstream=not llm_target.is_mock,
                        succeeded=True,
                        input_tokens=item.estimated_response_input_tokens,
                        cached_input_tokens=0,
                        output_tokens=item.estimated_response_output_tokens,
                        usage_provenance="estimated_from_text",
                    )
                    return (ttft_local, total_local, pipe_ttft_local, clauses), usage_rec

                def _llm_err_usage(idx: int, reached: bool, dispatched: bool) -> StageAttemptUsage:
                    if dispatched:
                        est_out = (
                            max(1, math.ceil(llm_raw_output_chars / 4.0))
                            if llm_raw_output_chars > 0
                            else 0
                        )
                        return StageAttemptUsage(
                            layer="llm_response",
                            attempt_index=idx,
                            reached_upstream=reached,
                            succeeded=False,
                            input_tokens=item.estimated_response_input_tokens,
                            cached_input_tokens=0,
                            output_tokens=est_out,
                            usage_provenance="estimated_from_text",
                        )
                    return StageAttemptUsage(
                        layer="llm_response",
                        attempt_index=idx,
                        reached_upstream=False,
                        succeeded=False,
                        usage_provenance="unavailable",
                    )

                llm_res, _llm_attempts, llm_err = await self._run_stage_with_retry(
                    layer="llm_response",
                    provider_name=llm_target.provider_name,
                    is_mock=llm_target.is_mock,
                    budget=budget,
                    cancel_token=cancel_token,
                    rng=rng,
                    has_emitted_output=lambda: llm_has_output,
                    operation=_llm_op,
                    attempt_records=attempt_records,
                    stage_attempts=stage_attempts,
                    empty_usage_on_error=_llm_err_usage,
                )
                if llm_err is not None:
                    final_err = llm_err
                    final_status = _error_status_from_category(llm_err.category)
                else:
                    llm_ttft_ms, llm_total_ms, pipe_ttft_ms, emitted_clauses = llm_res
                    resp_inp = item.estimated_response_input_tokens
                    resp_cached = 0
                    resp_out = item.estimated_response_output_tokens
                    resp_prov = "estimated_from_text"
                    if kind == "llm_only" and pipe_ttft_ms is not None:
                        pipeline_ttfa_ms = pipe_ttft_ms
                        first_kind = "ttft_text"

            # --- Stage 4: TTS ---
            if final_err is None and kind in ("full_pipeline", "tts_only"):
                tts_target = self._targets["tts"]
                clauses_to_speak = emitted_clauses
                if kind == "tts_only":
                    target_len = max(1, item.response_chars)
                    clauses_to_speak = [("A" * target_len)]
                elif not clauses_to_speak:
                    final_err = NormalizedProviderError(
                        layer="llm",
                        provider=provider_used.get("llm_response", "llm"),
                        category="invalid_input",
                        code="llm_empty_output",
                        message="LLM produced empty visible output for TTS synthesis.",
                        retryable=False,
                    )
                    final_status = _error_status_from_category(final_err.category)

                if final_err is None:
                    provider_used["tts"] = tts_target.provider_name
                    if self._bundle.tts_router is None:
                        raise RuntimeError("TTS router missing for executor_kind requiring TTS.")

                    # Measure exact emitted Unicode code points through SentenceClauseBuffer.
                    count_buf = SentenceClauseBuffer()
                    normalized_clauses: list[str] = []
                    for c_text in clauses_to_speak:
                        normalized_clauses.extend(count_buf.feed(c_text))
                    normalized_clauses.extend(count_buf.flush_final())
                    spoken_clauses = normalized_clauses if normalized_clauses else clauses_to_speak
                    spoken_char_count = (
                        count_buf.total_emitted_chars
                        if normalized_clauses
                        else sum(len(c) for c in spoken_clauses)
                    )
                    clause_buffer = count_buf
                    tts_has_output = False

                    async def _tts_op(
                        attempt_idx: int,
                        _budget: TimeoutBudget,
                        mark_dispatched: Callable[[], None],
                    ) -> tuple[tuple[Optional[float], float, Optional[float]], StageAttemptUsage]:
                        nonlocal tts_has_output
                        tts_has_output = False
                        assert self._bundle.tts_router is not None
                        tts_decision = self._bundle.tts_router.resolve(
                            requested_provider=tts_target.provider_name
                        )
                        codec_id, _ = _TTS_CODEC_NAME_BY_RATE.get(
                            tts_decision.sample_rate, (tts_decision.codec, tts_decision.codec_name)
                        )
                        tts_cfg = TTSSessionConfig(
                            session_id=f"{self._config.run_id}-c{call_index}",
                            turn_id=f"turn-{call_index}",
                            response_id=f"resp-{call_index}",
                            generation_id=call_index + 1,
                            voice_id=tts_decision.voice_id,
                            language=item.language_tag.split("-")[0],
                            codec=codec_id,
                            sample_rate=tts_decision.sample_rate,
                            emit_alignment=False,
                        )
                        session = tts_decision.provider.create_session(
                            tts_cfg, cancel_token=cancel_token
                        )
                        first_clause_ns: Optional[int] = None
                        ttfa_local: Optional[float] = None
                        pipe_ttfa_local: Optional[float] = None
                        err_event: Optional[TTSErrorEvent] = None

                        async def _consume() -> None:
                            nonlocal ttfa_local, pipe_ttfa_local, err_event, tts_has_output
                            async for ev in session.events():
                                if isinstance(ev, TTSAudioChunkEvent):
                                    if ttfa_local is None and first_clause_ns is not None:
                                        now_ns = time.perf_counter_ns()
                                        ttfa_local = _ms_since(first_clause_ns, now_ns)
                                        pipe_ttfa_local = _ms_since(call_start_ns, now_ns)
                                    tts_has_output = True
                                elif isinstance(ev, TTSErrorEvent):
                                    err_event = ev

                        consumer_task = asyncio.create_task(_consume())
                        cancel_token.attach_task(consumer_task)
                        t0 = time.perf_counter_ns()
                        try:
                            await session.start()
                            for idx_c, clause in enumerate(spoken_clauses):
                                if first_clause_ns is None:
                                    first_clause_ns = time.perf_counter_ns()
                                    mark_dispatched()
                                await session.send_text(
                                    clause, flush=(idx_c == len(spoken_clauses) - 1)
                                )
                            await session.finish_input()
                            await asyncio.wait_for(
                                consumer_task, timeout=max(0.01, _budget.remaining_overall())
                            )
                            total_local = _ms_since(t0)
                        finally:
                            if not consumer_task.done():
                                consumer_task.cancel()
                            await asyncio.gather(consumer_task, return_exceptions=True)
                            await session.close()

                        if err_event is not None:
                            raise NormalizedProviderError(
                                layer="tts",
                                provider=tts_target.provider_name,
                                category="transient_upstream" if err_event.retryable else "protocol",
                                code=err_event.code,
                                message=sanitize_benchmark_text(err_event.message, secrets=self._secrets),
                                retryable=err_event.retryable,
                                partial_output_emitted=tts_has_output,
                            )
                        usage_rec = StageAttemptUsage(
                            layer="tts",
                            attempt_index=attempt_idx,
                            reached_upstream=not tts_target.is_mock,
                            succeeded=True,
                            tts_input_chars=spoken_char_count,
                            usage_provenance="measured_exact",
                        )
                        return (ttfa_local, total_local, pipe_ttfa_local), usage_rec

                    def _tts_err_usage(idx: int, reached: bool, dispatched: bool) -> StageAttemptUsage:
                        if dispatched:
                            return StageAttemptUsage(
                                layer="tts",
                                attempt_index=idx,
                                reached_upstream=reached,
                                succeeded=False,
                                tts_input_chars=spoken_char_count,
                                usage_provenance="measured_exact",
                            )
                        return StageAttemptUsage(
                            layer="tts",
                            attempt_index=idx,
                            reached_upstream=False,
                            succeeded=False,
                            usage_provenance="unavailable",
                        )

                    tts_res, _tts_attempts, tts_err = await self._run_stage_with_retry(
                        layer="tts",
                        provider_name=tts_target.provider_name,
                        is_mock=tts_target.is_mock,
                        budget=budget,
                        cancel_token=cancel_token,
                        rng=rng,
                        has_emitted_output=lambda: tts_has_output,
                        operation=_tts_op,
                        attempt_records=attempt_records,
                        stage_attempts=stage_attempts,
                        empty_usage_on_error=_tts_err_usage,
                    )
                    if tts_err is not None:
                        final_err = tts_err
                        final_status = _error_status_from_category(tts_err.category)
                    else:
                        tts_ttfa_ms, tts_total_ms, pipe_ttfa_local = tts_res
                        tts_chars = spoken_char_count
                        tts_prov = "measured_exact"
                        if pipe_ttfa_local is not None:
                            pipeline_ttfa_ms = pipe_ttfa_local
                            first_kind = "ttfa_audio"
        except asyncio.CancelledError:
            was_token_cancelled = cancel_token.is_cancelled
            cancel_token.cancel("benchmark_cancelled")
            if not was_token_cancelled:
                raise
            final_status = "cancelled"
            cancel_code = cancel_token.reason or "benchmark_cancelled"
            final_err = NormalizedProviderError(
                layer="llm",
                provider="benchmark",
                category="cancelled",
                code=cancel_code,
                message="Call cancelled.",
                retryable=False,
            )
        finally:
            if cancel_token.has_pending_cleanups:
                await cancel_token.run_cleanups(per_callback_timeout=1.0)
            _ = clause_buffer

        end_to_end_ms = _ms_since(call_start_ns)
        # Guard against floating-point edge rounding if any stage timestamp slightly exceeded e2e.
        for candidate in (
            stt_ms,
            llm_classifier_ms,
            llm_ttft_ms,
            llm_total_ms,
            tts_ttfa_ms,
            tts_total_ms,
            pipeline_ttfa_ms,
        ):
            if candidate is not None and candidate > end_to_end_ms:
                end_to_end_ms = candidate

        if final_status == "success":
            err_cat: Optional[ProviderErrorCategory] = None
            err_code: Optional[str] = None
            err_msg: Optional[str] = None
        elif final_status == "cancelled":
            err_cat = "cancelled"
            err_code = final_err.code if final_err is not None else "benchmark_cancelled"
            err_msg = (
                sanitize_benchmark_text(final_err.message, secrets=self._secrets)
                if final_err is not None
                else "Call cancelled."
            )
        else:
            assert final_err is not None
            err_cat = final_err.category
            err_code = final_err.code
            err_msg = sanitize_benchmark_text(final_err.message, secrets=self._secrets)

        total_stage_retries = sum(max(0, cnt - 1) for cnt in stage_attempts.values())
        attempts_total = 1 + total_stage_retries
        latencies = StageLatencyMs(
            stt_ms=stt_ms,
            stt_anchor=stt_anchor if stt_ms is not None else "unavailable",
            llm_classifier_ms=llm_classifier_ms,
            llm_ttft_ms=llm_ttft_ms,
            llm_total_ms=llm_total_ms,
            tts_ttfa_ms=tts_ttfa_ms,
            tts_total_ms=tts_total_ms,
            pipeline_ttfa_ms=pipeline_ttfa_ms,
            first_response_metric_kind=first_kind if pipeline_ttfa_ms is not None else "unavailable",
            end_to_end_ms=end_to_end_ms,
            scheduled_delay_ms=scheduled_delay_ms,
        )
        usage = CallUsageRecord(
            audio_duration_seconds=audio_dur_s,
            audio_duration_provenance=audio_prov,
            classifier_input_tokens=cls_inp,
            classifier_cached_input_tokens=cls_cached,
            classifier_output_tokens=cls_out,
            classifier_token_provenance=cls_prov,
            response_input_tokens=resp_inp,
            response_cached_input_tokens=resp_cached,
            response_output_tokens=resp_out,
            response_token_provenance=resp_prov,
            tts_input_chars=tts_chars,
            tts_chars_provenance=tts_prov,
            request_count=len(attempt_records),
            attempt_records=attempt_records,
        )
        return CallResult(
            call_index=call_index,
            workload_item_id=item.item_id,
            status=final_status,
            attempts=attempts_total,
            retries=attempts_total - 1,
            error_category=err_cat,
            error_code=err_code,
            error_message=err_msg,
            provider_used=provider_used,
            latencies=latencies,
            usage=usage,
        )


def _acquire_tracemalloc(measure_memory: bool) -> tuple[bool, Optional[int]]:
    global _tracemalloc_users, _tracemalloc_started_by_runner
    if not measure_memory:
        return False, None
    with _TRACEMALLOC_LOCK:
        was_tracing = tracemalloc.is_tracing()
        if not was_tracing:
            tracemalloc.start()
            _tracemalloc_started_by_runner = True
            tracemalloc.reset_peak()
        elif _tracemalloc_users == 0:
            # Caller already owns tracemalloc; never reset peak or stop it on exit.
            _tracemalloc_started_by_runner = False
        _tracemalloc_users += 1
        cur_before, _ = tracemalloc.get_traced_memory()
        return was_tracing, cur_before


def _release_tracemalloc(
    measure_memory: bool,
    was_tracing: bool,
    cur_before: Optional[int],
) -> tuple[Optional[int], Optional[int]]:
    global _tracemalloc_users, _tracemalloc_started_by_runner
    if not measure_memory or cur_before is None:
        return None, None
    with _TRACEMALLOC_LOCK:
        cur_after, peak_after = tracemalloc.get_traced_memory()
        _tracemalloc_users = max(0, _tracemalloc_users - 1)
        if _tracemalloc_users == 0 and _tracemalloc_started_by_runner:
            tracemalloc.stop()
            _tracemalloc_started_by_runner = False
        net_bytes = max(0, cur_after - cur_before)
        peak_bytes = None if was_tracing else max(0, peak_after)
        return net_bytes, peak_bytes


def _probe_git_metadata() -> tuple[str, bool]:
    repo_root = Path(__file__).resolve().parents[3]
    try:
        rev = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
        dirty_out = subprocess.check_output(
            ["git", "status", "--porcelain"],
            cwd=repo_root,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
        if len(rev) == 40 and all(c in "0123456789abcdef" for c in rev):
            return rev, bool(dirty_out)
    except Exception:
        pass
    return "unknown", False


def _utc_timestamp_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def make_run_id() -> str:
    """Return PII-safe run ID matching ^bench-YYYY-MM-DD-r-[0-9a-f]{8}\\Z."""
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return f"bench-{day}-r-{uuid.uuid4().hex[:8]}"


def build_run_config(**kwargs: Any) -> BenchmarkRunConfig:
    """Helper constructing BenchmarkRunConfig with canonical default-normalized config_sha256."""
    data = dict(kwargs)
    if "run_id" not in data:
        data["run_id"] = make_run_id()
    provisional_data = dict(data)
    provisional_data["config_sha256"] = "0" * 64
    provisional = BenchmarkRunConfig.model_validate(provisional_data)
    canonical = provisional.model_dump(mode="json", exclude={"run_id", "config_sha256"})
    digest = compute_config_sha256(canonical)
    return provisional.model_copy(update={"config_sha256": digest})


async def _wait_for_pacing_slot(
    slot_target_s: float,
    stop_event: asyncio.Event,
) -> bool:
    """Wait until monotonic slot_target_s; return False if stop_event fired first."""
    if stop_event.is_set():
        return False
    remaining = slot_target_s - time.perf_counter()
    if remaining <= 0.0:
        return not stop_event.is_set()
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=remaining)
        return False
    except asyncio.TimeoutError:
        return not stop_event.is_set()


async def run_benchmark(
    config: BenchmarkRunConfig,
    workload: WorkloadDefinition,
    *,
    bundle: Optional[BenchmarkProviderBundle] = None,
    settings: Optional[Settings] = None,
    stop_event: Optional[asyncio.Event] = None,
    cost_assumptions: Optional[CostAssumptions] = None,
    price_overrides: Sequence[UserPriceOverride] = (),
    include_cost_comparisons: bool = True,
    circuit_breaker_enabled: bool = True,
    circuit_failure_threshold: int = 5,
    circuit_recovery_timeout_seconds: float = 30.0,
    on_call_complete: Optional[Callable[[CallResult], None]] = None,
) -> BenchmarkReport:
    """Execute a bounded benchmark run with warm-up isolation, cleanup draining, and safety gate."""
    validate_config_and_workload(config, workload)

    secrets: tuple[str, ...] = ()
    if config.execution_mode == "live_provider":
        eff_settings = settings if settings is not None else Settings()
        secrets = validate_live_provider_gate(config, eff_settings)
        if bundle is None:
            raise LiveGateDeniedError(
                "Live provider execution requires an explicit live BenchmarkProviderBundle (zero silent mock fallback)."
            )
        for cand in bundle.iter_close_candidates():
            cand_caps = getattr(cand, "capabilities", None)
            if (
                isinstance(
                    cand,
                    (MockStreamingSTTProvider, MockResponseStreamer, MockStreamingTTSProvider),
                )
                or str(getattr(cand, "provider_name", "")).strip().lower() == "mock"
                or getattr(cand_caps, "api_protocol", None) == "in_memory_mock"
            ):
                raise LiveGateDeniedError(
                    f"Live gate denied: mock adapter instance forbidden inside live bundle ({type(cand).__name__})."
                )
    else:
        if bundle is not None and bundle.secrets:
            secrets = bundle.secrets

    ext_stop = stop_event if stop_event is not None else asyncio.Event()
    circuit_registry = ProviderCircuitRegistry(
        enabled=circuit_breaker_enabled,
        failure_threshold=circuit_failure_threshold,
        recovery_timeout_seconds=circuit_recovery_timeout_seconds,
    )
    eff_bundle = (
        bundle
        if bundle is not None
        else build_mock_provider_bundle(config.providers, circuit_registry=circuit_registry)
    )
    if bundle is not None and bundle.secrets:
        secrets = tuple(dict.fromkeys((*secrets, *bundle.secrets)))

    saved_registries: list[tuple[Any, Any]] = []
    for router in (eff_bundle.stt_router, eff_bundle.llm_router, eff_bundle.tts_router):
        if router is not None and hasattr(router, "_circuit_registry"):
            saved_registries.append((router, router._circuit_registry))  # type: ignore[attr-defined]

    def _restore_registries() -> None:
        for router, orig_reg in saved_registries:
            router._circuit_registry = orig_reg  # type: ignore[attr-defined]

    def _set_registries(reg: ProviderCircuitRegistry) -> None:
        for router, _ in saved_registries:
            router._circuit_registry = reg  # type: ignore[attr-defined]

    was_tracing = False
    cur_before: Optional[int] = None
    tracemalloc_acquired = False
    net_bytes: Optional[int] = None
    peak_bytes: Optional[int] = None
    close_errors: list[BaseException] = []
    workers: list[asyncio.Task[None]] = []
    worker_results: list[object] = []
    call_results: list[CallResult] = []
    measured_t0_ns = time.perf_counter_ns()
    max_finish_ns = measured_t0_ns
    rusage_before = resource.getrusage(resource.RUSAGE_SELF)
    current_task = asyncio.current_task()
    active_tasks_before = 0
    warmup_executed = 0
    warmup_ok = 0
    warmup_fail = 0
    warmup_cancel = 0
    warmup_live_attempts = 0
    warmup_wall_s = 0.0

    outer_cancelled = False
    try:
        # Align router registries with warm-up circuit breaker, restored cleanly on exit.
        _set_registries(circuit_registry)

        # --- Warm-up phase (strictly excluded from primary metrics & call_results) ---
        warmup_t0_ns = time.perf_counter_ns()
        warmup_exec = VoicePipelineCallExecutor(
            config=config,
            bundle=eff_bundle,
            circuit_registry=circuit_registry,
            secrets=secrets,
        )
        for w_idx in range(config.warmup_calls):
            if outer_cancelled or ext_stop.is_set():
                break
            w_item = workload.items[w_idx % len(workload.items)]
            w_token = TurnCancellationToken(generation_id=1_000_000 + w_idx + 1)
            warmup_executed += 1
            w_task = asyncio.create_task(
                warmup_exec.execute_call(
                    call_index=w_idx,
                    item=w_item,
                    scheduled_delay_ms=None,
                    cancel_token=w_token,
                )
            )

            w_watcher_triggered = False

            async def _watch_warmup_stop() -> bool:
                nonlocal w_watcher_triggered
                await ext_stop.wait()
                w_watcher_triggered = True
                w_token.cancel("external_stop_event")
                if not w_task.done():
                    w_task.cancel()
                return True

            w_watcher = asyncio.create_task(_watch_warmup_stop())
            try:
                w_res = await w_task
            except asyncio.CancelledError:
                is_outer_w = (
                    outer_cancelled
                    or (current_task is not None and current_task.cancelling() > 0)
                    or not w_watcher_triggered
                )
                if is_outer_w:
                    outer_cancelled = True
                w_token.cancel("benchmark_cancelled" if is_outer_w else "external_stop_event")
                if not w_task.done():
                    w_task.cancel()
                    await asyncio.gather(w_task, return_exceptions=True)
                if w_token.has_pending_cleanups:
                    await w_token.run_cleanups(per_callback_timeout=1.0)
                warmup_cancel += 1
                if not is_outer_w:
                    break
                raise
            finally:
                if not w_watcher.done():
                    w_watcher.cancel()
                await asyncio.gather(w_watcher, return_exceptions=True)

            if current_task is not None and current_task.cancelling() > 0:
                outer_cancelled = True
                raise asyncio.CancelledError()

            if config.execution_mode == "live_provider":
                warmup_live_attempts += sum(
                    1 for att in w_res.usage.attempt_records if att.reached_upstream
                )
            if w_res.status == "success":
                warmup_ok += 1
            elif w_res.status == "cancelled":
                warmup_cancel += 1
            else:
                warmup_fail += 1
        warmup_wall_s = max(0.0, (time.perf_counter_ns() - warmup_t0_ns) / 1_000_000_000.0)

        # Reset circuit registry after warm-up so warm-up faults cannot trip the measured run.
        measured_registry = ProviderCircuitRegistry(
            enabled=circuit_breaker_enabled,
            failure_threshold=circuit_failure_threshold,
            recovery_timeout_seconds=circuit_recovery_timeout_seconds,
        )
        _set_registries(measured_registry)

        executor = VoicePipelineCallExecutor(
            config=config,
            bundle=eff_bundle,
            circuit_registry=measured_registry,
            secrets=secrets,
        )

        # Snapshot baselines strictly AFTER warm-up.
        was_tracing, cur_before = _acquire_tracemalloc(config.measure_memory)
        tracemalloc_acquired = True
        rusage_before = resource.getrusage(resource.RUSAGE_SELF)
        active_tasks_before = sum(
            1 for t in asyncio.all_tasks() if not t.done() and t is not current_task
        )

        measured_t0_s = time.perf_counter()
        measured_t0_ns = time.perf_counter_ns()
        max_finish_ns = measured_t0_ns
        next_index = 0
        worker_count = min(config.concurrency.concurrency, config.total_calls)
        cps = config.concurrency.max_calls_per_second

        async def _worker() -> None:
            nonlocal next_index, max_finish_ns, outer_cancelled
            worker_task = asyncio.current_task()
            while True:
                if outer_cancelled or ext_stop.is_set() or next_index >= config.total_calls:
                    return
                idx = next_index
                next_index += 1
                scheduled_delay_ms: Optional[float] = None
                if cps is not None:
                    slot_t_i = measured_t0_s + (idx / cps)
                    proceed = await _wait_for_pacing_slot(slot_t_i, ext_stop)
                    if not proceed or outer_cancelled:
                        return
                    scheduled_delay_ms = max(0.0, (time.perf_counter() - slot_t_i) * 1000.0)
                elif outer_cancelled or ext_stop.is_set():
                    return

                item = workload.items[idx % len(workload.items)]
                cancel_token = TurnCancellationToken(generation_id=idx + 1)
                call_attempts_buf: list[StageAttemptUsage] = []
                call_stage_attempts_buf: dict[PipelineLayer, int] = {}
                call_provider_used_buf: dict[str, str] = {}
                worker_call_start_ns = time.perf_counter_ns()

                call_task = asyncio.create_task(
                    executor.execute_call(
                        call_index=idx,
                        item=item,
                        scheduled_delay_ms=scheduled_delay_ms,
                        cancel_token=cancel_token,
                        attempt_records_out=call_attempts_buf,
                        stage_attempts_out=call_stage_attempts_buf,
                        provider_used_out=call_provider_used_buf,
                    )
                )

                watcher_triggered = False

                async def _watch_stop() -> bool:
                    nonlocal watcher_triggered
                    await ext_stop.wait()
                    watcher_triggered = True
                    cancel_token.cancel("external_stop_event")
                    if not call_task.done():
                        call_task.cancel()
                    return True

                stop_watcher = asyncio.create_task(_watch_stop())
                try:
                    res = await call_task
                except asyncio.CancelledError:
                    is_outer = (
                        outer_cancelled
                        or (worker_task is not None and worker_task.cancelling() > 0)
                        or not watcher_triggered
                    )
                    if is_outer:
                        outer_cancelled = True
                    cancel_token.cancel("benchmark_cancelled" if is_outer else "external_stop_event")
                    if not call_task.done():
                        call_task.cancel()
                        await asyncio.gather(call_task, return_exceptions=True)
                    if cancel_token.has_pending_cleanups:
                        await cancel_token.run_cleanups(per_callback_timeout=1.0)
                    if is_outer:
                        raise
                    cancelled_retries = sum(
                        max(0, cnt - 1) for cnt in call_stage_attempts_buf.values()
                    )
                    res = CallResult(
                        call_index=idx,
                        workload_item_id=item.item_id,
                        status="cancelled",
                        attempts=1 + cancelled_retries,
                        retries=cancelled_retries,
                        error_category="cancelled",
                        error_code="external_stop_event",
                        error_message="Call cancelled by external stop_event.",
                        provider_used=dict(call_provider_used_buf),
                        latencies=StageLatencyMs(
                            end_to_end_ms=_ms_since(worker_call_start_ns),
                            scheduled_delay_ms=scheduled_delay_ms,
                        ),
                        usage=CallUsageRecord(
                            audio_duration_seconds=None,
                            audio_duration_provenance="unavailable",
                            classifier_input_tokens=None,
                            classifier_cached_input_tokens=None,
                            classifier_output_tokens=None,
                            classifier_token_provenance="unavailable",
                            response_input_tokens=None,
                            response_cached_input_tokens=None,
                            response_output_tokens=None,
                            response_token_provenance="unavailable",
                            tts_input_chars=None,
                            tts_chars_provenance="unavailable",
                            request_count=len(call_attempts_buf),
                            attempt_records=list(call_attempts_buf),
                        ),
                    )
                finally:
                    if not stop_watcher.done():
                        stop_watcher.cancel()
                    await asyncio.gather(stop_watcher, return_exceptions=True)

                if worker_task is not None and worker_task.cancelling() > 0:
                    outer_cancelled = True
                    raise asyncio.CancelledError()

                finish_ns = time.perf_counter_ns()
                if finish_ns > max_finish_ns:
                    max_finish_ns = finish_ns
                call_results.append(res)
                if on_call_complete is not None:
                    on_call_complete(res)

        workers = [asyncio.create_task(_worker()) for _ in range(worker_count)]
        try:
            worker_results = list(await asyncio.gather(*workers, return_exceptions=True))
        except BaseException:
            outer_cancelled = True
            for w in workers:
                if not w.done():
                    w.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            raise
    finally:
        try:
            for provider in eff_bundle.iter_close_candidates():
                close_fn = getattr(provider, "close", None)
                if callable(close_fn):
                    try:
                        res_close = close_fn()
                        if asyncio.iscoroutine(res_close):
                            await res_close
                    except Exception as close_exc:
                        close_errors.append(close_exc)
            await asyncio.sleep(0)
        finally:
            _restore_registries()
            if tracemalloc_acquired:
                net_bytes, peak_bytes = _release_tracemalloc(
                    config.measure_memory, was_tracing, cur_before
                )

    for w_res in worker_results:
        if isinstance(w_res, BaseException) and not isinstance(w_res, asyncio.CancelledError):
            raise w_res
    if close_errors:
        raise close_errors[0]

    rusage_after = resource.getrusage(resource.RUSAGE_SELF)
    active_tasks_after = sum(
        1 for t in asyncio.all_tasks() if not t.done() and t is not current_task
    )

    call_results.sort(key=lambda r: r.call_index)
    measured_wall_s = (
        0.0 if not call_results else max(0.0, (max_finish_ns - measured_t0_ns) / 1_000_000_000.0)
    )
    ext_stop_triggered = ext_stop.is_set()

    latencies, reliability, completion_status = aggregate_benchmark_metrics(
        call_results,
        planned_calls=config.total_calls,
        measured_wall_clock_seconds=measured_wall_s,
        external_stop_triggered=ext_stop_triggered,
    )

    resource_usage = ResourceUsageSummary(
        measurement_scope="benchmark_process_local",
        tracemalloc_net_bytes=net_bytes,
        tracemalloc_peak_bytes=peak_bytes,
        cpu_user_seconds=max(0.0, rusage_after.ru_utime - rusage_before.ru_utime),
        cpu_system_seconds=max(0.0, rusage_after.ru_stime - rusage_before.ru_stime),
        max_rss_kib=max(0, int(rusage_after.ru_maxrss)),
        active_tasks_before=active_tasks_before,
        active_tasks_after=active_tasks_after,
        task_leak_delta=active_tasks_after - active_tasks_before,
    )

    cost_estimate = estimate_costs(
        call_results,
        config.providers,
        execution_mode=config.execution_mode,
        assumptions=cost_assumptions,
        overrides=price_overrides,
    )
    cost_comparisons = (
        compare_provider_stacks(
            call_results,
            config.providers,
            execution_mode=config.execution_mode,
            pricing_as_of_date=(
                cost_assumptions.pricing_as_of_date
                if cost_assumptions is not None
                else PRICING_RETRIEVED_DATE
            ),
            fx_rate=cost_assumptions.fx_rate if cost_assumptions is not None else cost_estimate.assumptions.fx_rate,
            bill_failed_attempts=(
                cost_assumptions.bill_failed_attempts if cost_assumptions is not None else False
            ),
            overrides=price_overrides,
        )
        if include_cost_comparisons and config.executor_kind == "full_pipeline"
        else []
    )

    measured_live_attempts = (
        sum(
            1
            for call in call_results
            for att in call.usage.attempt_records
            if att.reached_upstream
        )
        if config.execution_mode == "live_provider"
        else 0
    )
    live_provider_calls = warmup_live_attempts + measured_live_attempts

    projected_warmup_cost: Optional[float] = None
    if config.execution_mode == "live_provider" and warmup_executed > 0 and cost_estimate.per_call_cost_usd is not None:
        projected_warmup_cost = cost_estimate.per_call_cost_usd * warmup_executed

    warmup_summary = WarmupSummary(
        planned_warmup_calls=config.warmup_calls,
        executed_warmup_calls=warmup_executed,
        successful_warmup_calls=warmup_ok,
        failed_warmup_calls=warmup_fail,
        cancelled_warmup_calls=warmup_cancel,
        warmup_wall_clock_seconds=warmup_wall_s,
        projected_warmup_cost_usd=projected_warmup_cost,
    )

    git_rev, git_dirty = _probe_git_metadata()
    repro = ReproducibilityMetadata(
        git_revision=git_rev,
        git_dirty=git_dirty,
        python_version=sys.version.split()[0],
        platform=platform.platform(),
        timestamp_utc=_utc_timestamp_now(),
        config_sha256=config.config_sha256,
        workload_sha256=workload.workload_sha256,
        pricing_catalog_version=PRICING_CATALOG_VERSION,
        pricing_retrieved_date=PRICING_RETRIEVED_DATE,
        seed=config.seed,
    )

    limitations = [
        "Closed-loop worker pool may mask queueing delay under slow responses (coordinated omission).",
        "N=50 yields ~60.5% chance of missing the true top-1% tail (R-1 p99 == max).",
        "Process-local resource telemetry excludes remote vendor GPU/RAM and socket utilization.",
    ]
    if config.execution_mode != "live_provider":
        limitations.append(
            "Offline execution measures harness, routing, sanitization, and lifecycle overhead — NOT live provider latency."
        )
    if any(p.layer == "tts" for p in config.providers) and any(
        p.layer == "llm_response" for p in config.providers
    ):
        limitations.append(
            "Overlapped stage percentiles are marginal distributions and must not be summed to estimate end_to_end_ms."
        )
    limitations.extend(cost_estimate.limitations)
    limitations = list(dict.fromkeys(limitations))

    report = BenchmarkReport(
        label=EXECUTION_MODE_BANNERS[config.execution_mode],
        execution_mode=config.execution_mode,
        is_live=(config.execution_mode == "live_provider"),
        completion_status=completion_status,
        config=config,
        workload_id=workload.workload_id,
        reproducibility=repro,
        warmup_summary=warmup_summary,
        reliability=reliability,
        latencies=latencies,
        resource_usage=resource_usage,
        cost_estimate=cost_estimate,
        cost_comparisons=cost_comparisons,
        call_results=call_results,
        live_provider_calls=live_provider_calls,
        limitations=limitations,
    )
    assert_report_safe(report.model_dump(mode="json"), secrets=secrets)
    return report


__all__ = [
    "BenchmarkProviderBundle",
    "LiveGateDeniedError",
    "VoicePipelineCallExecutor",
    "build_mock_provider_bundle",
    "build_run_config",
    "make_run_id",
    "run_benchmark",
    "validate_live_provider_gate",
]
