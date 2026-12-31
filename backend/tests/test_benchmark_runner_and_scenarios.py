"""Integration and safety-gate tests for M30 runner, scenarios, retries, circuits, and live gate."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import tracemalloc

import pytest

from app.benchmark.contracts import (
    EXECUTION_MODE_BANNERS,
    ConcurrencyConfig,
    ProviderTargetSpec,
)
from app.benchmark.runner import (
    BenchmarkProviderBundle,
    LiveGateDeniedError,
    build_mock_provider_bundle,
    build_run_config,
    run_benchmark,
    validate_live_provider_gate,
)
from app.benchmark.scenarios import (
    DEFAULT_OFFLINE_TARGETS,
    SCENARIO_REGISTRY,
    build_synthetic_workload,
    build_tanglish_metadata_workload,
    run_named_scenario,
)
from app.core.config import Settings
from app.eval.loader import load_dataset
from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.llm.base import StreamingLLMProvider
from app.services.streaming.llm.events import LLMCapabilities, ProviderDelta
from app.services.streaming.llm.grounding import GroundedStreamRequest
from app.services.streaming.llm.router import LLMProviderRouter
from app.services.streaming.providers.errors import NormalizedProviderError
from app.services.streaming.stt.base import (
    StreamingSTTProvider,
    StreamingSTTSession,
    STTSessionConfig,
)
from app.services.streaming.stt.events import STTCapabilities, STTErrorEvent, STTStreamEvent
from app.services.streaming.stt.providers.mock import MockStreamingSTTProvider
from app.services.streaming.stt.router import STTProviderRouter


def _live_config(*targets: ProviderTargetSpec) -> object:
    return build_run_config(
        scenario_name="live_gate_test",
        execution_mode="live_provider",
        executor_kind="full_pipeline" if len(targets) >= 3 else "stt_only",
        total_calls=1,
        warmup_calls=0,
        seed=1,
        concurrency=ConcurrencyConfig(concurrency=1, max_calls_per_second=1.0),
        connect_timeout_seconds=1.0,
        first_event_timeout_seconds=1.0,
        overall_timeout_seconds=2.0,
        max_attempts=1,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        providers=list(targets),
        explicit_live_opt_in=True,
    )


def test_all_six_canonical_scenarios_offline_zero_leaks() -> None:
    for name in sorted(SCENARIO_REGISTRY.keys()):
        report = asyncio.run(run_named_scenario(name, seed=42, total_calls=50))
        assert report.is_live is False
        assert report.live_provider_calls == 0
        assert report.label == EXECUTION_MODE_BANNERS[report.execution_mode]
        assert report.cost_estimate is not None
        assert report.cost_estimate.local_execution_api_cost_usd == 0.0
        assert report.resource_usage.task_leak_delta == 0
        assert report.reliability.planned_calls == 50
        if name == "sequential_50_mock_baseline":
            assert report.completion_status == "completed"
            assert report.reliability.successful_calls == 50
            assert report.warmup_summary.executed_warmup_calls == 3
        elif name == "concurrent_50_mock_c5":
            assert report.completion_status == "completed"
            assert report.reliability.successful_calls == 50
        elif name == "simulated_realistic_50_c4":
            assert report.completion_status == "completed"
            assert report.latencies["scheduled_delay_ms"] is not None
        elif name == "fault_injection_resilience":
            assert report.completion_status == "completed"
            assert report.reliability.total_retries > 0
            assert report.reliability.rate_limited_calls > 0
            assert report.reliability.timeout_calls > 0
            assert report.reliability.error_category_counts.get("invalid_input", 0) > 0
            assert report.cost_estimate is not None
            assert report.cost_estimate.billed_call_count == 50
            assert report.cost_estimate.local_execution_api_cost_usd == 0.0
            assert report.live_provider_calls == 0
            from app.benchmark.cost_model import compare_provider_stacks
            opt_comps = compare_provider_stacks(
                report.call_results,
                report.config.providers,
                execution_mode=report.execution_mode,
                bill_failed_attempts=False,
            )
            cons_map = {c.stack_name: c for c in report.cost_comparisons}
            opt_map = {c.stack_name: c for c in opt_comps}
            assert cons_map["groq_oss_elevenlabs_flash"].per_50_calls_cost_usd is not None
            assert opt_map["groq_oss_elevenlabs_flash"].per_50_calls_cost_usd is not None
            assert (
                cons_map["groq_oss_elevenlabs_flash"].per_50_calls_cost_usd
                > opt_map["groq_oss_elevenlabs_flash"].per_50_calls_cost_usd
            )
        elif name == "partial_cancellation_mid_run":
            assert report.completion_status == "partial_cancelled"
            assert report.reliability.executed_calls < 50
            assert report.reliability.unstarted_calls > 0
        elif name == "cost_comparison_suite":
            assert len(report.cost_comparisons) == 5
            partial = [c for c in report.cost_comparisons if c.stack_name == "groq_legacy_llama_elevenlabs_flash"][0]
            assert partial.estimate_completeness == "partial"
            assert partial.per_50_calls_cost_usd is None
            complete = [c for c in report.cost_comparisons if c.stack_name == "groq_oss_elevenlabs_flash"][0]
            assert complete.estimate_completeness == "complete"
            assert complete.per_50_calls_cost_usd is not None


def test_determinism_same_seed_matches_hashes_and_counts() -> None:
    r1 = asyncio.run(run_named_scenario("sequential_50_mock_baseline", seed=99, total_calls=10))
    r2 = asyncio.run(run_named_scenario("sequential_50_mock_baseline", seed=99, total_calls=10))
    assert r1.config.config_sha256 == r2.config.config_sha256
    assert r1.reproducibility.workload_sha256 == r2.reproducibility.workload_sha256
    assert r1.reliability.successful_calls == r2.reliability.successful_calls
    assert r1.cost_estimate is not None and r2.cost_estimate is not None
    assert r1.cost_estimate.known_components_subtotal_usd == r2.cost_estimate.known_components_subtotal_usd


def test_single_layer_executors_and_tanglish_metadata_no_raw_transcripts() -> None:
    wl = build_synthetic_workload(3, seed=7)
    for kind, layer, expect_first_kind in (
        ("stt_only", "stt", "unavailable"),
        ("llm_only", "llm_response", "ttft_text"),
        ("tts_only", "tts", "ttfa_audio"),
    ):
        target = ProviderTargetSpec(
            layer=layer,  # type: ignore[arg-type]
            provider_name="mock",
            model_name=f"mock-{layer}",
            is_mock=True,
            api_protocol="in_memory_mock",
        )
        cfg = build_run_config(
            scenario_name=f"single_{kind}",
            execution_mode="offline_mock",
            executor_kind=kind,
            total_calls=3,
            warmup_calls=0,
            seed=7,
            concurrency=ConcurrencyConfig(concurrency=1),
            connect_timeout_seconds=1.0,
            first_event_timeout_seconds=1.0,
            overall_timeout_seconds=3.0,
            max_attempts=1,
            retry_base_delay_seconds=0.0,
            retry_max_delay_seconds=0.0,
            providers=[target],
        )
        rep = asyncio.run(run_benchmark(cfg, wl))
        assert rep.reliability.successful_calls == 3
        assert rep.call_results[0].latencies.first_response_metric_kind == expect_first_kind
        assert rep.resource_usage.task_leak_delta == 0

    meta_wl = build_tanglish_metadata_workload(12, seed=42)
    assert meta_wl.source_kind == "tanglish_v1_metadata_only"
    assert len(meta_wl.items) == 12
    raw_texts = {ex.input_text for ex in load_dataset(verify_checksum=True) if len(ex.input_text) > 10}
    serialized = meta_wl.model_dump_json()
    assert not any(t in serialized for t in raw_texts)


class _ScriptedLLM(StreamingLLMProvider):
    def __init__(self, script: list[object]) -> None:
        self._script = list(script)
        self.calls = 0
        self._caps = LLMCapabilities(
            provider_name="mock",
            model_name="scripted",
            supports_token_streaming=True,
            supports_cancellation=True,
            supports_tool_calling=False,
            max_tokens_limit=128,
        )

    @property
    def provider_name(self) -> str:
        return "mock"

    @property
    def model_name(self) -> str:
        return "scripted"

    @property
    def capabilities(self) -> LLMCapabilities:
        return self._caps

    @property
    def is_configured(self) -> bool:
        return True

    async def stream_response(
        self, request: GroundedStreamRequest, *, cancel_token: TurnCancellationToken
    ) -> AsyncIterator[ProviderDelta]:
        del request, cancel_token
        action = self._script[min(self.calls, len(self._script) - 1)]
        self.calls += 1
        if isinstance(action, Exception):
            raise action
        if action == "partial_then_fail":
            yield ProviderDelta(text="Hello ")
            raise NormalizedProviderError(
                layer="llm",
                provider="mock",
                category="transient_upstream",
                code="llm_provider_error",
                message="mid-stream failure",
                retryable=True,
            )
        if action == "guardrail":
            yield ProviderDelta(text="I have cancelled your order.")
            return
        yield ProviderDelta(text="Your order is on the way.", finish_reason="stop")

    async def close(self) -> None:
        return None


def test_warmup_circuit_reset_no_retry_after_partial_output_and_guardrail() -> None:
    wl = build_synthetic_workload(1, seed=1)
    # Warm-up fails twice (would open threshold=1 breaker), then measured call succeeds!
    scripted = _ScriptedLLM(
        [
            NormalizedProviderError(
                layer="llm",
                provider="mock",
                category="transient_upstream",
                code="llm_provider_error",
                message="warmup boom",
                retryable=True,
            ),
            "ok",
        ]
    )
    cfg = build_run_config(
        scenario_name="warmup_reset",
        execution_mode="offline_simulated",
        executor_kind="llm_only",
        total_calls=1,
        warmup_calls=1,
        seed=1,
        concurrency=ConcurrencyConfig(concurrency=1),
        connect_timeout_seconds=1.0,
        first_event_timeout_seconds=1.0,
        overall_timeout_seconds=2.0,
        max_attempts=1,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        providers=[DEFAULT_OFFLINE_TARGETS[2]],
    )
    bundle = BenchmarkProviderBundle(llm_router=LLMProviderRouter(providers={"mock": scripted}, default_provider="mock"))
    rep = asyncio.run(
        run_benchmark(cfg, wl, bundle=bundle, circuit_breaker_enabled=True, circuit_failure_threshold=1)
    )
    assert rep.warmup_summary.failed_warmup_calls == 1
    assert rep.reliability.successful_calls == 1

    # Partial output emitted -> MUST NOT retry even with max_attempts=3.
    partial_llm = _ScriptedLLM(["partial_then_fail"])
    cfg_retry = build_run_config(
        scenario_name="no_retry_after_output",
        execution_mode="offline_simulated",
        executor_kind="llm_only",
        total_calls=1,
        warmup_calls=0,
        seed=1,
        concurrency=ConcurrencyConfig(concurrency=1),
        connect_timeout_seconds=1.0,
        first_event_timeout_seconds=1.0,
        overall_timeout_seconds=2.0,
        max_attempts=3,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        providers=[DEFAULT_OFFLINE_TARGETS[2]],
    )
    rep_partial = asyncio.run(
        run_benchmark(
            cfg_retry,
            wl,
            bundle=BenchmarkProviderBundle(
                llm_router=LLMProviderRouter(providers={"mock": partial_llm}, default_provider="mock")
            ),
        )
    )
    assert partial_llm.calls == 1
    assert rep_partial.reliability.failed_calls == 1
    assert rep_partial.reliability.total_retries == 0

    # Guardrail violation -> non-retryable invalid_input.
    guard_llm = _ScriptedLLM(["guardrail"])
    rep_guard = asyncio.run(
        run_benchmark(
            cfg_retry,
            wl,
            bundle=BenchmarkProviderBundle(
                llm_router=LLMProviderRouter(providers={"mock": guard_llm}, default_provider="mock")
            ),
        )
    )
    assert guard_llm.calls == 1
    assert rep_guard.call_results[0].error_category == "invalid_input"


def test_tracemalloc_preserved_when_already_tracing_and_disabled() -> None:
    wl = build_synthetic_workload(2, seed=1)
    cfg_mem = build_run_config(
        scenario_name="tm_on",
        execution_mode="offline_mock",
        executor_kind="full_pipeline",
        total_calls=2,
        warmup_calls=0,
        seed=1,
        concurrency=ConcurrencyConfig(concurrency=1),
        connect_timeout_seconds=1.0,
        first_event_timeout_seconds=1.0,
        overall_timeout_seconds=3.0,
        max_attempts=1,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        measure_memory=True,
        providers=list(DEFAULT_OFFLINE_TARGETS),
    )
    started_here = False
    if not tracemalloc.is_tracing():
        tracemalloc.start()
        started_here = True
    try:
        rep = asyncio.run(run_benchmark(cfg_mem, wl))
        assert tracemalloc.is_tracing() is True
        assert rep.resource_usage.tracemalloc_peak_bytes is None  # did not clobber caller peak
        assert rep.resource_usage.tracemalloc_net_bytes is not None
    finally:
        if started_here:
            tracemalloc.stop()

    cfg_nomem = build_run_config(
        **{
            **cfg_mem.model_dump(mode="python"),
            "measure_memory": False,
        }
    )
    rep_nomem = asyncio.run(run_benchmark(cfg_nomem, wl))
    assert rep_nomem.resource_usage.tracemalloc_net_bytes is None
    assert rep_nomem.resource_usage.tracemalloc_peak_bytes is None


def test_quadruple_live_provider_gate_and_ssrf_all_five_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    stt_groq = ProviderTargetSpec(
        layer="stt", provider_name="groq", model_name="whisper-large-v3-turbo", is_mock=False, api_protocol="http_batch"
    )
    stt_sarvam = ProviderTargetSpec(
        layer="stt", provider_name="sarvam", model_name="saaras:v4", is_mock=False, api_protocol="websocket"
    )
    llm_openai = ProviderTargetSpec(
        layer="llm_response", provider_name="openai_compatible", model_name="gpt-4o-mini", is_mock=False, api_protocol="http_sse"
    )
    tts_el = ProviderTargetSpec(
        layer="tts", provider_name="elevenlabs", model_name="eleven_flash_v2_5", is_mock=False, api_protocol="websocket"
    )
    tts_sarvam = ProviderTargetSpec(
        layer="tts", provider_name="sarvam", model_name="bulbul:v4-flash", is_mock=False, api_protocol="websocket"
    )

    monkeypatch.setenv("ENABLE_LIVE_PROVIDER_TESTS", "false")
    base_settings = Settings(
        app_env="development",
        enable_live_provider_tests=True,
        groq_api_key="gsk_testkey1234567890",
        sarvam_api_key="sk_sarvam_test_12345678",
        openai_compat_api_key="sk-openai-test-12345678",
        elevenlabs_api_key="xi-eleven-test-12345678",
    )
    # Gate fails closed when raw env switch is false even if settings flag is True!
    with pytest.raises(LiveGateDeniedError):
        validate_live_provider_gate(_live_config(stt_groq), base_settings)  # type: ignore[arg-type]

    monkeypatch.setenv("ENABLE_LIVE_PROVIDER_TESTS", "true")
    # APP_ENV=production strictly denied.
    prod_settings = base_settings.model_copy(update={"app_env": "production"})
    with pytest.raises(LiveGateDeniedError, match="production"):
        validate_live_provider_gate(_live_config(stt_groq), prod_settings)  # type: ignore[arg-type]

    # Placeholder / empty API key denied (never falls back to os.getenv).
    monkeypatch.setenv("GROQ_API_KEY", "gsk_env_should_not_be_used_12345")
    missing_key_settings = base_settings.model_copy(update={"groq_api_key": ""})
    with pytest.raises(LiveGateDeniedError):
        validate_live_provider_gate(_live_config(stt_groq), missing_key_settings)  # type: ignore[arg-type]

    # SSRF checks enforced with is_production=True on all 5 URLs even in development!
    bad_urls = [
        ("groq_api_base_url", "http://127.0.0.1:8000", stt_groq),
        ("sarvam_stt_ws_url", "wss://169.254.169.254/latest", stt_sarvam),
        ("openai_compat_base_url", "http://localhost:11434/v1", llm_openai),
        ("elevenlabs_base_url", "https://10.0.0.5/v1", tts_el),
        ("sarvam_tts_ws_url", "wss://localhost/ws", tts_sarvam),
    ]
    for attr, bad_url, target in bad_urls:
        bad_cfg = build_run_config(
            scenario_name="ssrf_check",
            execution_mode="live_provider",
            executor_kind=("stt_only" if target.layer == "stt" else ("llm_only" if target.layer == "llm_response" else "tts_only")),
            total_calls=1,
            warmup_calls=0,
            seed=1,
            concurrency=ConcurrencyConfig(concurrency=1, max_calls_per_second=1.0),
            connect_timeout_seconds=1.0,
            first_event_timeout_seconds=1.0,
            overall_timeout_seconds=2.0,
            max_attempts=1,
            retry_base_delay_seconds=0.0,
            retry_max_delay_seconds=0.0,
            providers=[target],
            explicit_live_opt_in=True,
        )
        bad_settings = base_settings.model_copy(update={attr: bad_url})
        with pytest.raises(LiveGateDeniedError, match="SSRF"):
            validate_live_provider_gate(bad_cfg, bad_settings)

    # Pre-start stop_event leaves all calls unstarted -> aborted_empty.
    stop_now = asyncio.Event()
    stop_now.set()
    aborted = asyncio.run(
        run_benchmark(
            build_run_config(
                scenario_name="pre_stopped",
                execution_mode="offline_mock",
                executor_kind="full_pipeline",
                total_calls=5,
                warmup_calls=0,
                seed=1,
                concurrency=ConcurrencyConfig(concurrency=2),
                connect_timeout_seconds=1.0,
                first_event_timeout_seconds=1.0,
                overall_timeout_seconds=2.0,
                max_attempts=1,
                retry_base_delay_seconds=0.0,
                retry_max_delay_seconds=0.0,
                providers=list(DEFAULT_OFFLINE_TARGETS),
            ),
            build_synthetic_workload(5, seed=1),
            stop_event=stop_now,
        )
    )
    assert aborted.completion_status == "aborted_empty"
    assert aborted.reliability.executed_calls == 0
    assert aborted.reliability.unstarted_calls == 5


class _FailOnceSTTSession(StreamingSTTSession):
    def __init__(self, caps: STTCapabilities) -> None:
        self._caps = caps
        self._closed = False

    @property
    def capabilities(self) -> STTCapabilities:
        return self._caps

    @property
    def is_closed(self) -> bool:
        return self._closed

    async def start(self) -> None:
        return None

    async def send_audio(self, pcm_bytes: bytes, *, is_eos: bool = False) -> None:
        del pcm_bytes, is_eos

    async def finish_input(self) -> None:
        return None

    async def events(self) -> AsyncIterator[STTStreamEvent]:
        yield STTErrorEvent(
            code="stt_transient",
            message="transient stt failure",
            provider="mock",
            recoverable=True,
            retryable=True,
        )

    async def cancel(self, reason: str = "cancelled") -> None:
        del reason
        self._closed = True

    async def close(self) -> None:
        self._closed = True


class _FailOnceSTTProvider(StreamingSTTProvider):
    provider_name = "mock"

    def __init__(self, delegate: MockStreamingSTTProvider) -> None:
        self._delegate = delegate
        self.calls = 0

    @property
    def capabilities(self) -> STTCapabilities:
        return self._delegate.capabilities

    def is_configured(self) -> bool:
        return True

    def create_session(
        self,
        config: STTSessionConfig,
        *,
        cancel_token: TurnCancellationToken | None = None,
    ) -> StreamingSTTSession:
        self.calls += 1
        if self.calls == 1:
            return _FailOnceSTTSession(self._delegate.capabilities)
        return self._delegate.create_session(config, cancel_token=cancel_token)


def test_circuit_breaker_opens_mid_run_without_killing_worker() -> None:
    wl = build_synthetic_workload(5, seed=11)
    scripted = _ScriptedLLM(
        [
            NormalizedProviderError(
                layer="llm",
                provider="mock",
                category="transient_upstream",
                code="llm_provider_error",
                message="persistent upstream error",
                retryable=True,
            )
        ]
    )
    cfg = build_run_config(
        scenario_name="cb_open_mid_run",
        execution_mode="offline_simulated",
        executor_kind="llm_only",
        total_calls=5,
        warmup_calls=0,
        seed=11,
        concurrency=ConcurrencyConfig(concurrency=1),
        connect_timeout_seconds=1.0,
        first_event_timeout_seconds=1.0,
        overall_timeout_seconds=2.0,
        max_attempts=1,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        providers=[DEFAULT_OFFLINE_TARGETS[2]],
    )
    bundle = BenchmarkProviderBundle(
        llm_router=LLMProviderRouter(providers={"mock": scripted}, default_provider="mock")
    )
    rep = asyncio.run(
        run_benchmark(
            cfg,
            wl,
            bundle=bundle,
            circuit_breaker_enabled=True,
            circuit_failure_threshold=2,
        )
    )
    assert rep.completion_status == "completed"
    assert rep.reliability.executed_calls == 5
    assert rep.reliability.unstarted_calls == 0
    assert scripted.calls == 2
    assert [c.error_category for c in rep.call_results[2:]] == [
        "circuit_open",
        "circuit_open",
        "circuit_open",
    ]
    assert rep.resource_usage.task_leak_delta == 0


def test_multi_stage_retry_sums_across_stages() -> None:
    wl = build_synthetic_workload(1, seed=13)
    base_bundle = build_mock_provider_bundle(DEFAULT_OFFLINE_TARGETS)
    flaky_stt = _FailOnceSTTProvider(
        MockStreamingSTTProvider(tier="streaming", model_name=DEFAULT_OFFLINE_TARGETS[0].model_name, configured=True)
    )
    flaky_llm = _ScriptedLLM(
        [
            NormalizedProviderError(
                layer="llm",
                provider="mock",
                category="transient_upstream",
                code="llm_provider_error",
                message="transient llm error",
                retryable=True,
            ),
            "ok",
        ]
    )
    bundle = BenchmarkProviderBundle(
        stt_router=STTProviderRouter(
            providers={"mock": flaky_stt},
            default_provider="mock",
            default_mode="streaming",
            allow_batch_fallback=False,
        ),
        llm_router=LLMProviderRouter(providers={"mock": flaky_llm}, default_provider="mock"),
        tts_router=base_bundle.tts_router,
        classifier_fn=base_bundle.classifier_fn,
    )
    cfg = build_run_config(
        scenario_name="multi_stage_retry_sum",
        execution_mode="offline_simulated",
        executor_kind="full_pipeline",
        total_calls=1,
        warmup_calls=0,
        seed=13,
        concurrency=ConcurrencyConfig(concurrency=1),
        connect_timeout_seconds=1.0,
        first_event_timeout_seconds=1.0,
        overall_timeout_seconds=3.0,
        max_attempts=3,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        providers=list(DEFAULT_OFFLINE_TARGETS),
    )
    rep = asyncio.run(run_benchmark(cfg, wl, bundle=bundle))
    assert rep.completion_status == "completed"
    assert rep.reliability.successful_calls == 1
    assert flaky_stt.calls == 2
    assert flaky_llm.calls == 2
    call = rep.call_results[0]
    assert call.retries == 2
    assert call.attempts == 3
    assert rep.reliability.total_retries == 2
    assert rep.resource_usage.task_leak_delta == 0


def test_wave6_fault_determinism_and_fault_injector_direct_gens() -> None:
    from app.benchmark.scenarios import _FaultInjectingMockLLMProvider
    from app.services.streaming.llm.grounding import GroundingContext

    r1 = asyncio.run(run_named_scenario("fault_injection_resilience", seed=42, total_calls=50))
    r2 = asyncio.run(run_named_scenario("fault_injection_resilience", seed=42, total_calls=50))
    assert r1.config.config_sha256 == r2.config.config_sha256
    assert r1.reproducibility.workload_sha256 == r2.reproducibility.workload_sha256
    non_det = {"measured_wall_clock_seconds", "throughput_calls_per_sec", "successful_calls_per_sec"}
    assert r1.reliability.model_dump(exclude=non_det) == r2.reliability.model_dump(exclude=non_det)
    assert r1.cost_estimate is not None and r2.cost_estimate is not None
    assert r1.cost_estimate.billed_call_count == 50
    assert r1.cost_estimate.model_dump() == r2.cost_estimate.model_dump()

    # M30-P9-M6: direct sequential calls with fresh tokens MUST key by generation_id, never id().
    async def _run_direct() -> dict[int, int]:
        prov = _FaultInjectingMockLLMProvider()
        ctx = GroundingContext(
            intent="order_status",
            action_performed=None,
            status="in_transit",
            authoritative_summary="s",
            verified_facts={},
            sanitized_transcript="t",
            is_authenticated=False,
            language="en-IN",
        )
        req = GroundedStreamRequest(system_prompt="sys", user_prompt="u", context=ctx)
        for gen in range(1, 51):
            tok = TurnCancellationToken(generation_id=gen)
            try:
                async for _ in prov.stream_response(req, cancel_token=tok):
                    pass
            except NormalizedProviderError:
                pass
        return dict(prov._attempt_counts)

    counts = asyncio.run(_run_direct())
    assert len(counts) == 50
    assert all(v == 1 for v in counts.values())


def test_wave6_tracemalloc_closer_isolation_and_registry_restore() -> None:
    class _CloserLLM(_ScriptedLLM):
        def __init__(self, *, fail_close: bool) -> None:
            super().__init__(["ok"])
            self._fail_close = fail_close
            self.closed = False

        async def close(self) -> None:
            self.closed = True
            if self._fail_close:
                raise RuntimeError("close boom")

    wl = build_synthetic_workload(2, seed=1)
    cfg = build_run_config(
        scenario_name="tm_exc",
        execution_mode="offline_mock",
        executor_kind="llm_only",
        total_calls=2,
        warmup_calls=0,
        seed=1,
        concurrency=ConcurrencyConfig(concurrency=1),
        connect_timeout_seconds=1.0,
        first_event_timeout_seconds=1.0,
        overall_timeout_seconds=2.0,
        max_attempts=1,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        measure_memory=True,
        providers=[DEFAULT_OFFLINE_TARGETS[2]],
    )
    bad_closer = _CloserLLM(fail_close=True)
    good_closer = _CloserLLM(fail_close=False)
    llm_router = LLMProviderRouter(providers={"mock": bad_closer}, default_provider="mock")
    orig_reg = llm_router._circuit_registry  # type: ignore[attr-defined]
    bundle = BenchmarkProviderBundle(llm_router=llm_router, extra_closers=(good_closer,))

    started_here = tracemalloc.is_tracing()
    if started_here:
        tracemalloc.stop()

    def _boom_cb(_res: object) -> None:
        raise ValueError("callback exploded")

    with pytest.raises(ValueError, match="callback exploded"):
        asyncio.run(run_benchmark(cfg, wl, bundle=bundle, on_call_complete=_boom_cb))

    assert tracemalloc.is_tracing() is False
    assert bad_closer.closed is True
    assert good_closer.closed is True
    assert llm_router._circuit_registry is orig_reg  # type: ignore[attr-defined]

    # When only first closer raises, second closer still runs, tracemalloc stops, and close error raises.
    bad2 = _CloserLLM(fail_close=True)
    good2 = _CloserLLM(fail_close=False)
    r2 = LLMProviderRouter(providers={"mock": bad2}, default_provider="mock")
    with pytest.raises(RuntimeError, match="close boom"):
        asyncio.run(
            run_benchmark(
                cfg,
                wl,
                bundle=BenchmarkProviderBundle(llm_router=r2, extra_closers=(good2,)),
            )
        )
    assert tracemalloc.is_tracing() is False
    assert bad2.closed is True and good2.closed is True
    assert r2._circuit_registry is None  # type: ignore[attr-defined]
    if started_here:
        tracemalloc.start()


def test_wave6_pre_attempt_budget_no_circuit_trip_and_pre_dispatch_usage() -> None:
    from app.benchmark.runner import VoicePipelineCallExecutor
    from app.services.streaming.providers.resilience import ProviderCircuitRegistry, TimeoutBudget

    # M30-P9-M2: exhausted pre-attempt budget must NOT open circuit breaker.
    wl = build_synthetic_workload(1, seed=1)
    llm_ok = _ScriptedLLM(["ok"])
    cfg = build_run_config(
        scenario_name="budget_exhausted",
        execution_mode="offline_simulated",
        executor_kind="llm_only",
        total_calls=1,
        warmup_calls=0,
        seed=1,
        concurrency=ConcurrencyConfig(concurrency=1),
        connect_timeout_seconds=0.05,
        first_event_timeout_seconds=0.05,
        overall_timeout_seconds=0.05,
        max_attempts=1,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        providers=[DEFAULT_OFFLINE_TARGETS[2]],
    )
    reg = ProviderCircuitRegistry(enabled=True, failure_threshold=1, recovery_timeout_seconds=30.0)
    exec_obj = VoicePipelineCallExecutor(
        config=cfg,
        bundle=BenchmarkProviderBundle(
            llm_router=LLMProviderRouter(providers={"mock": llm_ok}, default_provider="mock")
        ),
        circuit_registry=reg,
    )
    expired = TimeoutBudget(connect_seconds=0.001, first_event_seconds=0.001, overall_seconds=0.001)

    async def _run_expired() -> tuple[object, list[object]]:
        await asyncio.sleep(0.01)
        attempts: list[object] = []
        stage_attempts: dict[str, int] = {}
        _, _, err = await exec_obj._run_stage_with_retry(
            layer="llm_response",
            provider_name="mock",
            is_mock=False,
            budget=expired,
            cancel_token=TurnCancellationToken(generation_id=1),
            rng=__import__("random").Random(1),
            has_emitted_output=lambda: False,
            operation=lambda idx, b, mark: (_ for _ in ()).throw(AssertionError("should not dispatch")),
            attempt_records=attempts,  # type: ignore[arg-type]
            stage_attempts=stage_attempts,  # type: ignore[arg-type]
            empty_usage_on_error=lambda idx, reached, disp: (idx, reached, disp),  # type: ignore[arg-type, return-value]
        )
        return err, attempts

    err, att_list = asyncio.run(_run_expired())
    assert err is not None and err.category == "timeout"  # type: ignore[attr-defined]
    assert err.retryable is False  # type: ignore[attr-defined]
    assert att_list == [(1, False, False)]
    assert reg.peek_state("llm", "mock") == "closed"

    # M30-P9-M3: router.resolve() failure keeps dispatched=False / usage_provenance='unavailable';
    # guardrail failure records nonzero output_tokens!
    empty_router = LLMProviderRouter(providers={}, default_provider="mock")
    cfg_norm = build_run_config(
        scenario_name="resolve_fail",
        execution_mode="offline_simulated",
        executor_kind="llm_only",
        total_calls=1,
        warmup_calls=0,
        seed=1,
        concurrency=ConcurrencyConfig(concurrency=1),
        connect_timeout_seconds=1.0,
        first_event_timeout_seconds=1.0,
        overall_timeout_seconds=2.0,
        max_attempts=1,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        providers=[DEFAULT_OFFLINE_TARGETS[2]],
    )
    rep_res = asyncio.run(
        run_benchmark(
            cfg_norm,
            wl,
            bundle=BenchmarkProviderBundle(llm_router=empty_router),
            circuit_breaker_enabled=True,
            circuit_failure_threshold=1,
        )
    )
    assert rep_res.call_results[0].usage.attempt_records[0].usage_provenance == "unavailable"
    assert rep_res.call_results[0].usage.attempt_records[0].reached_upstream is False

    guard_rep = asyncio.run(
        run_benchmark(
            cfg_norm,
            wl,
            bundle=BenchmarkProviderBundle(
                llm_router=LLMProviderRouter(providers={"mock": _ScriptedLLM(["guardrail"])}, default_provider="mock")
            ),
        )
    )
    g_att = guard_rep.call_results[0].usage.attempt_records[0]
    assert guard_rep.call_results[0].error_code == "llm_guardrail_violation"
    assert g_att.output_tokens is not None and g_att.output_tokens > 0


def test_wave6_cancelled_retry_preservation_and_think_only_empty_output() -> None:
    # M30-P9-M4: cancel during retry attempt 2 preserves attempts=2, retries=1, request_count=2.
    class _RetryThenCancelLLM(_ScriptedLLM):
        def __init__(self, stop_ev: asyncio.Event) -> None:
            super().__init__(["ok"])
            self._stop_ev = stop_ev
            self.seen = 0

        async def stream_response(
            self, request: GroundedStreamRequest, *, cancel_token: TurnCancellationToken
        ) -> AsyncIterator[ProviderDelta]:
            del request, cancel_token
            self.seen += 1
            if self.seen == 1:
                raise NormalizedProviderError(
                    layer="llm",
                    provider="mock",
                    category="transient_upstream",
                    code="llm_provider_error",
                    message="retry me",
                    retryable=True,
                )
            self._stop_ev.set()
            await asyncio.sleep(5.0)
            yield ProviderDelta(text="never")

    stop_ev = asyncio.Event()
    wl = build_synthetic_workload(1, seed=2)
    cfg = build_run_config(
        scenario_name="cancel_after_retry",
        execution_mode="offline_simulated",
        executor_kind="llm_only",
        total_calls=1,
        warmup_calls=0,
        seed=2,
        concurrency=ConcurrencyConfig(concurrency=1),
        connect_timeout_seconds=1.0,
        first_event_timeout_seconds=1.0,
        overall_timeout_seconds=10.0,
        max_attempts=3,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        providers=[DEFAULT_OFFLINE_TARGETS[2]],
    )
    rtc_llm = _RetryThenCancelLLM(stop_ev)
    rep_cancel = asyncio.run(
        run_benchmark(
            cfg,
            wl,
            bundle=BenchmarkProviderBundle(
                llm_router=LLMProviderRouter(providers={"mock": rtc_llm}, default_provider="mock")
            ),
            stop_event=stop_ev,
        )
    )
    c0 = rep_cancel.call_results[0]
    assert c0.status == "cancelled"
    assert c0.attempts == 2
    assert c0.retries == 1
    assert c0.usage.request_count == 2
    assert rep_cancel.reliability.total_retries == 1

    # M30-P9-M7: <think>-only output in full_pipeline fails cleanly with llm_empty_output (no fake 'AAA...').
    class _ThinkOnlyLLM(_ScriptedLLM):
        async def stream_response(
            self, request: GroundedStreamRequest, *, cancel_token: TurnCancellationToken
        ) -> AsyncIterator[ProviderDelta]:
            del request, cancel_token
            yield ProviderDelta(text="<think>only internal reasoning</think>", finish_reason="stop")

    base_bundle = build_mock_provider_bundle(DEFAULT_OFFLINE_TARGETS)
    full_cfg = build_run_config(
        scenario_name="think_only_empty",
        execution_mode="offline_simulated",
        executor_kind="full_pipeline",
        total_calls=1,
        warmup_calls=0,
        seed=3,
        concurrency=ConcurrencyConfig(concurrency=1),
        connect_timeout_seconds=1.0,
        first_event_timeout_seconds=1.0,
        overall_timeout_seconds=3.0,
        max_attempts=1,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        providers=list(DEFAULT_OFFLINE_TARGETS),
    )
    rep_empty = asyncio.run(
        run_benchmark(
            full_cfg,
            wl,
            bundle=BenchmarkProviderBundle(
                stt_router=base_bundle.stt_router,
                llm_router=LLMProviderRouter(providers={"mock": _ThinkOnlyLLM(["ok"])}, default_provider="mock"),
                tts_router=base_bundle.tts_router,
                classifier_fn=base_bundle.classifier_fn,
            ),
        )
    )
    assert rep_empty.call_results[0].status == "failed"
    assert rep_empty.call_results[0].error_code == "llm_empty_output"
    assert rep_empty.call_results[0].usage.tts_input_chars is None


def test_wave6_config_sha256_canonical_and_live_gate_extra_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    # M30-P9-L6: omitted defaults vs explicit defaults yield identical config_sha256.
    cfg_omitted = build_run_config(
        scenario_name="canon_test",
        execution_mode="offline_mock",
        executor_kind="llm_only",
        total_calls=1,
        warmup_calls=0,
        seed=1,
        concurrency=ConcurrencyConfig(concurrency=1),
        connect_timeout_seconds=1.0,
        first_event_timeout_seconds=1.0,
        overall_timeout_seconds=2.0,
        max_attempts=1,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        providers=[DEFAULT_OFFLINE_TARGETS[2]],
    )
    cfg_explicit = build_run_config(
        scenario_name="canon_test",
        execution_mode="offline_mock",
        executor_kind="llm_only",
        total_calls=1,
        warmup_calls=0,
        seed=1,
        concurrency=ConcurrencyConfig(concurrency=1, max_calls_per_second=None),
        connect_timeout_seconds=1.0,
        first_event_timeout_seconds=1.0,
        overall_timeout_seconds=2.0,
        max_attempts=1,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        retry_jitter_ratio=0.1,
        measure_memory=True,
        explicit_live_opt_in=False,
        providers=[DEFAULT_OFFLINE_TARGETS[2]],
    )
    assert cfg_omitted.config_sha256 == cfg_explicit.config_sha256

    # Live gate: reject "1" switch, "changeme" placeholder, unknown (layer, provider), and mock adapter inside live bundle.
    stt_groq = ProviderTargetSpec(
        layer="stt", provider_name="groq", model_name="whisper-large-v3-turbo", is_mock=False, api_protocol="http_batch"
    )
    base_settings = Settings(
        app_env="development",
        enable_live_provider_tests=True,
        groq_api_key="gsk_testkey1234567890",
        sarvam_api_key="sk_sarvam_test_12345678",
    )
    monkeypatch.setenv("ENABLE_LIVE_PROVIDER_TESTS", "1")
    with pytest.raises(LiveGateDeniedError):
        validate_live_provider_gate(_live_config(stt_groq), base_settings)  # type: ignore[arg-type]

    monkeypatch.setenv("ENABLE_LIVE_PROVIDER_TESTS", "true")
    with pytest.raises(LiveGateDeniedError):
        validate_live_provider_gate(
            _live_config(stt_groq),  # type: ignore[arg-type]
            base_settings.model_copy(update={"groq_api_key": "changeme"}),
        )

    unknown_target = ProviderTargetSpec(
        layer="stt", provider_name="unknown_vendor", model_name="m1", is_mock=False, api_protocol="http_batch"
    )
    with pytest.raises(LiveGateDeniedError, match="unsupported"):
        validate_live_provider_gate(_live_config(unknown_target), base_settings)  # type: ignore[arg-type]

    # Secrets tuple includes unrelated valid keys present on Settings.
    secs = validate_live_provider_gate(_live_config(stt_groq), base_settings)  # type: ignore[arg-type]
    assert "sk_sarvam_test_12345678" in secs

    # Mock adapter instance disguised inside live_provider bundle is rejected.
    mock_bundle = build_mock_provider_bundle([DEFAULT_OFFLINE_TARGETS[0]])
    with pytest.raises(LiveGateDeniedError, match="mock adapter"):
        asyncio.run(
            run_benchmark(
                _live_config(stt_groq),  # type: ignore[arg-type]
                build_synthetic_workload(1, seed=1),
                bundle=mock_bundle,
                settings=base_settings,
            )
        )


def test_wave7_outer_cancel_propagation_and_double_cancel_cleanup() -> None:
    class _BlockingLLM(_ScriptedLLM):
        def __init__(self, *, slow_close: bool = False) -> None:
            super().__init__(["ok"])
            self._slow_close = slow_close
            self.call_started = asyncio.Event()
            self.close_started = asyncio.Event()
            self.closed = False

        async def stream_response(
            self, request: GroundedStreamRequest, *, cancel_token: TurnCancellationToken
        ) -> AsyncIterator[ProviderDelta]:
            del request, cancel_token
            self.calls += 1
            self.call_started.set()
            await asyncio.Event().wait()
            yield ProviderDelta(text="never")

        async def close(self) -> None:
            self.closed = True
            self.close_started.set()
            if self._slow_close:
                await asyncio.Event().wait()

    wl = build_synthetic_workload(4, seed=1)
    was_tracing = tracemalloc.is_tracing()
    if was_tracing:
        tracemalloc.stop()

    try:
        # M30-P9R2-M1: outer cancel during warm-up call 1 stops before warm-up call 2 and measured calls.
        async def _cancel_warmup() -> None:
            llm = _BlockingLLM()
            router = LLMProviderRouter(providers={"mock": llm}, default_provider="mock")
            orig_reg = router._circuit_registry  # type: ignore[attr-defined]
            cfg = build_run_config(
                scenario_name="outer_cancel_warmup",
                execution_mode="offline_simulated",
                executor_kind="llm_only",
                total_calls=2,
                warmup_calls=2,
                seed=1,
                concurrency=ConcurrencyConfig(concurrency=1),
                connect_timeout_seconds=1.0,
                first_event_timeout_seconds=1.0,
                overall_timeout_seconds=10.0,
                max_attempts=1,
                retry_base_delay_seconds=0.0,
                retry_max_delay_seconds=0.0,
                measure_memory=True,
                providers=[DEFAULT_OFFLINE_TARGETS[2]],
            )
            task = asyncio.create_task(
                run_benchmark(cfg, wl, bundle=BenchmarkProviderBundle(llm_router=router))
            )
            await asyncio.wait_for(llm.call_started.wait(), timeout=2.0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert llm.calls == 1
            assert llm.closed is True
            assert router._circuit_registry is orig_reg  # type: ignore[attr-defined]
            assert tracemalloc.is_tracing() is False

        asyncio.run(_cancel_warmup())

        # M30-P9R2-M1: outer cancel during measured call 1 stops immediately without starting call 2..4.
        async def _cancel_measured() -> None:
            llm = _BlockingLLM()
            router = LLMProviderRouter(providers={"mock": llm}, default_provider="mock")
            orig_reg = router._circuit_registry  # type: ignore[attr-defined]
            cfg = build_run_config(
                scenario_name="outer_cancel_measured",
                execution_mode="offline_simulated",
                executor_kind="llm_only",
                total_calls=4,
                warmup_calls=0,
                seed=1,
                concurrency=ConcurrencyConfig(concurrency=1),
                connect_timeout_seconds=1.0,
                first_event_timeout_seconds=1.0,
                overall_timeout_seconds=10.0,
                max_attempts=1,
                retry_base_delay_seconds=0.0,
                retry_max_delay_seconds=0.0,
                measure_memory=True,
                providers=[DEFAULT_OFFLINE_TARGETS[2]],
            )
            task = asyncio.create_task(
                run_benchmark(cfg, wl, bundle=BenchmarkProviderBundle(llm_router=router))
            )
            await asyncio.wait_for(llm.call_started.wait(), timeout=2.0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert llm.calls == 1
            assert llm.closed is True
            assert router._circuit_registry is orig_reg  # type: ignore[attr-defined]
            assert tracemalloc.is_tracing() is False

        asyncio.run(_cancel_measured())

        # M30-P9R2-L2: double-cancel while awaiting slow provider.close() still restores registry & stops tracemalloc.
        async def _double_cancel_close() -> None:
            llm = _BlockingLLM(slow_close=True)
            router = LLMProviderRouter(providers={"mock": llm}, default_provider="mock")
            orig_reg = router._circuit_registry  # type: ignore[attr-defined]
            cfg = build_run_config(
                scenario_name="double_cancel_close",
                execution_mode="offline_simulated",
                executor_kind="llm_only",
                total_calls=1,
                warmup_calls=0,
                seed=1,
                concurrency=ConcurrencyConfig(concurrency=1),
                connect_timeout_seconds=1.0,
                first_event_timeout_seconds=1.0,
                overall_timeout_seconds=10.0,
                max_attempts=1,
                retry_base_delay_seconds=0.0,
                retry_max_delay_seconds=0.0,
                measure_memory=True,
                providers=[DEFAULT_OFFLINE_TARGETS[2]],
            )
            task = asyncio.create_task(
                run_benchmark(cfg, wl, bundle=BenchmarkProviderBundle(llm_router=router))
            )
            await asyncio.wait_for(llm.call_started.wait(), timeout=2.0)
            task.cancel()
            await asyncio.wait_for(llm.close_started.wait(), timeout=2.0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert llm.closed is True
            assert router._circuit_registry is orig_reg  # type: ignore[attr-defined]
            assert tracemalloc.is_tracing() is False

        asyncio.run(_double_cancel_close())
    finally:
        if was_tracing and not tracemalloc.is_tracing():
            tracemalloc.start()


def test_wave7b_concurrent_ext_stop_and_outer_cancel_during_warmup() -> None:
    class _BlockingLLM(_ScriptedLLM):
        def __init__(self) -> None:
            super().__init__(["ok"])
            self.call_started = asyncio.Event()
            self.closed = False

        async def stream_response(
            self, request: GroundedStreamRequest, *, cancel_token: TurnCancellationToken
        ) -> AsyncIterator[ProviderDelta]:
            del request, cancel_token
            self.calls += 1
            self.call_started.set()
            await asyncio.Event().wait()
            yield ProviderDelta(text="never")

        async def close(self) -> None:
            self.closed = True

    wl = build_synthetic_workload(1, seed=1)
    was_tracing = tracemalloc.is_tracing()
    if was_tracing:
        tracemalloc.stop()

    try:
        async def _race() -> None:
            llm = _BlockingLLM()
            router = LLMProviderRouter(providers={"mock": llm}, default_provider="mock")
            orig_reg = router._circuit_registry  # type: ignore[attr-defined]
            stop_ev = asyncio.Event()
            cfg = build_run_config(
                scenario_name="concurrent_stop_and_outer_cancel",
                execution_mode="offline_simulated",
                executor_kind="llm_only",
                total_calls=1,
                warmup_calls=1,
                seed=1,
                concurrency=ConcurrencyConfig(concurrency=1),
                connect_timeout_seconds=1.0,
                first_event_timeout_seconds=1.0,
                overall_timeout_seconds=10.0,
                max_attempts=1,
                retry_base_delay_seconds=0.0,
                retry_max_delay_seconds=0.0,
                measure_memory=True,
                providers=[DEFAULT_OFFLINE_TARGETS[2]],
            )
            task = asyncio.create_task(
                run_benchmark(
                    cfg,
                    wl,
                    bundle=BenchmarkProviderBundle(llm_router=router),
                    stop_event=stop_ev,
                )
            )
            await asyncio.wait_for(llm.call_started.wait(), timeout=2.0)
            stop_ev.set()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert llm.calls == 1
            assert llm.closed is True
            assert router._circuit_registry is orig_reg  # type: ignore[attr-defined]
            assert tracemalloc.is_tracing() is False

        asyncio.run(_race())
    finally:
        if was_tracing and not tracemalloc.is_tracing():
            tracemalloc.start()
