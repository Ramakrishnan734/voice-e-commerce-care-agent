"""FastAPI application factory, lifespan management, CORS, and request correlation."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
from typing import Optional
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.agents import AuthAgent, ComplaintAgent, OrderAgent, RefundAgent
from app.api.routes.auth import router as auth_router
from app.api.routes.dev_otp import router as dev_otp_router
from app.api.routes.health import router as health_router
from app.api.routes.sessions import router as sessions_router
from app.api.routes.voice import router as voice_router
from app.api.routes.ws_voice import router as ws_voice_router
from app.core.config import Settings, get_settings
from app.core.logging import (
    clear_request_context,
    configure_logging,
    set_request_id,
    set_session_id,
)
from app.db.session import create_engine_and_session_factory
from app.orchestrator import GroqIntentClassifier, OrchestratorGraph
from app.repositories import (
    ComplaintRepository,
    CustomerRepository,
    OrderRepository,
    RefundRepository,
)
from app.services.otp import create_otp_delivery_service
from app.services.redis_client import close_redis_client, create_redis_client
from app.services.session_store import RedisSessionStore
from app.services.streaming.lifecycle import ActiveStreamRegistry
from app.services.streaming.llm import (
    GroqResponseStreamer,
    StreamingResponseCoordinator,
)
from app.services.streaming.llm.mock_streamer import MockResponseStreamer
from app.services.streaming.llm.openai_compatible_streamer import (
    OpenAICompatibleResponseStreamer,
)
from app.services.streaming.llm.router import LLMProviderRouter, create_llm_provider_router
from app.services.streaming.providers.capabilities import (
    ProviderCapabilityRegistry,
    ProviderMetadata,
)
from app.services.streaming.providers.resilience import ProviderCircuitRegistry
from app.services.streaming.session_manager import StreamingSessionManager
from app.services.streaming.stt.providers.mock import MockStreamingSTTProvider
from app.services.streaming.stt.router import create_stt_provider_router
from app.services.streaming.tts import (
    ElevenLabsStreamingTTSProvider,
    MockStreamingTTSProvider,
    StreamingTTSProvider,
    TTSProviderRouter,
    create_tts_provider_router,
)
from app.services.streaming.tts.providers.sarvam import SarvamBulbulStreamingTTSProvider
from app.services.streaming.vad import (
    BargeInConfig,
    EndpointingConfig,
    SileroONNXVADEngine,
    VADEngine,
)
from app.services.stt import GroqWhisperSTTService, create_stt_service
from app.services.tts import create_tts_service

logger = logging.getLogger(__name__)


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    app_settings = settings or get_settings()
    app_settings.validate_security_config()

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        configure_logging(app_settings.log_level)
        app_settings.validate_security_config()
        vad_engine: Optional[VADEngine] = None
        vad_config: Optional[EndpointingConfig] = None
        if app_settings.vad_enabled:
            vad_config = EndpointingConfig.from_settings(app_settings)
            vad_engine = SileroONNXVADEngine(
                model_path=app_settings.vad_model_path,
                expected_sha256=app_settings.vad_model_sha256,
            )
        otp_delivery_service = create_otp_delivery_service(app_settings)
        engine, session_factory = create_engine_and_session_factory(app_settings.database_url)
        redis_client = create_redis_client(app_settings.redis_url)
        session_store = RedisSessionStore(
            redis_client=redis_client,
            ttl_seconds=app_settings.session_ttl_seconds,
        )
        intent_classifier = GroqIntentClassifier(
            api_key=app_settings.groq_api_key,
            model=app_settings.groq_llm_model,
            base_url=app_settings.groq_api_base_url,
            timeout_seconds=app_settings.llm_timeout_seconds,
        )
        customer_repository = CustomerRepository(session_factory=session_factory)
        auth_agent = AuthAgent(
            repository=customer_repository,
            otp_delivery=otp_delivery_service,
            otp_secret_key=app_settings.effective_otp_secret_key(),
            otp_length=app_settings.otp_length,
            otp_ttl_seconds=app_settings.otp_ttl_seconds,
            max_failed_attempts=app_settings.otp_max_verify_attempts,
            otp_resend_cooldown_seconds=app_settings.otp_resend_cooldown_seconds,
            otp_max_resends=app_settings.otp_max_resends,
            session_auth_ttl_seconds=app_settings.session_auth_ttl_seconds,
        )
        order_repository = OrderRepository(session_factory=session_factory)
        order_agent = OrderAgent(repository=order_repository)
        complaint_repository = ComplaintRepository(session_factory=session_factory)
        complaint_agent = ComplaintAgent(repository=complaint_repository)
        refund_repository = RefundRepository(session_factory=session_factory)
        refund_agent = RefundAgent(repository=refund_repository)
        orchestrator = OrchestratorGraph(
            session_store=session_store,
            classifier=intent_classifier,
            settings=app_settings,
            agents={
                "auth": auth_agent,
                "order": order_agent,
                "complaint": complaint_agent,
                "refund": refund_agent,
            },
            otp_delivery=otp_delivery_service,
        )
        stt_provider_norm = app_settings.stt_provider.strip().lower()
        if stt_provider_norm in ("sarvam", "auto", "mock"):
            stt_service = create_stt_service(
                app_settings.model_copy(update={"stt_provider": "groq"})
            )
        else:
            stt_service = create_stt_service(app_settings)
        tts_service = create_tts_service(app_settings)
        circuit_registry = ProviderCircuitRegistry(
            enabled=app_settings.provider_circuit_breaker_enabled,
            failure_threshold=app_settings.provider_circuit_failure_threshold,
            recovery_timeout_seconds=app_settings.provider_circuit_recovery_seconds,
        )
        mock_stt = (
            MockStreamingSTTProvider()
            if (not app_settings.is_production and stt_provider_norm == "mock")
            else None
        )
        stt_router = create_stt_provider_router(
            app_settings,
            groq_stt_service=stt_service if isinstance(stt_service, GroqWhisperSTTService) else None,
            mock_provider=mock_stt,
            circuit_registry=circuit_registry,
        )

        owned_llm_providers: list[object] = []
        llm_router: Optional[LLMProviderRouter] = None
        llm_streamer: Optional[object] = None
        if app_settings.streaming_llm_enabled:
            groq_llm = GroqResponseStreamer(
                api_key=app_settings.groq_api_key,
                model=app_settings.groq_response_model,
                base_url=app_settings.groq_api_base_url,
                connect_timeout_seconds=app_settings.llm_stream_connect_timeout_seconds,
                first_token_timeout_seconds=app_settings.llm_stream_first_token_timeout_seconds,
                overall_timeout_seconds=app_settings.llm_stream_timeout_seconds,
                temperature=app_settings.llm_stream_temperature,
                max_tokens=app_settings.llm_stream_max_tokens,
            )
            owned_llm_providers.append(groq_llm)
            openai_compat_llm = OpenAICompatibleResponseStreamer(
                api_key=app_settings.openai_compat_api_key,
                base_url=app_settings.openai_compat_base_url,
                model=app_settings.openai_compat_model,
                provider_name="openai_compatible",
                is_production=app_settings.is_production,
                connect_timeout_seconds=app_settings.llm_stream_connect_timeout_seconds,
                first_token_timeout_seconds=app_settings.llm_stream_first_token_timeout_seconds,
                overall_timeout_seconds=app_settings.llm_stream_timeout_seconds,
                temperature=app_settings.llm_stream_temperature,
                max_tokens=app_settings.llm_stream_max_tokens,
            )
            owned_llm_providers.append(openai_compat_llm)
            mock_llm = (
                MockResponseStreamer()
                if (
                    not app_settings.is_production
                    and app_settings.llm_provider.strip().lower() == "mock"
                )
                else None
            )
            if mock_llm is not None:
                owned_llm_providers.append(mock_llm)
            llm_router = create_llm_provider_router(
                app_settings,
                groq_provider=groq_llm,
                openai_compat_provider=openai_compat_llm,
                mock_provider=mock_llm,
                circuit_registry=circuit_registry,
            )
            llm_streamer = (
                llm_router.get_default_provider_obj() or groq_llm
                if llm_router is not None
                else groq_llm
            )

        owned_tts_providers: list[StreamingTTSProvider] = []
        tts_streaming_provider: Optional[StreamingTTSProvider] = None
        tts_router: Optional[TTSProviderRouter] = None
        if app_settings.streaming_tts_enabled:
            el_tts = ElevenLabsStreamingTTSProvider(
                api_key=app_settings.elevenlabs_api_key,
                base_url=app_settings.elevenlabs_base_url,
                model_id=app_settings.elevenlabs_model_id,
                connect_timeout_seconds=app_settings.tts_connect_timeout_seconds,
                first_audio_timeout_seconds=app_settings.tts_first_audio_timeout_seconds,
                stream_timeout_seconds=app_settings.tts_stream_timeout_seconds,
            )
            owned_tts_providers.append(el_tts)
            sarvam_tts = SarvamBulbulStreamingTTSProvider(
                api_key=app_settings.sarvam_api_key,
                ws_url=app_settings.sarvam_tts_ws_url,
                model=app_settings.sarvam_tts_model,
                default_language=app_settings.sarvam_tts_language,
                default_speaker=app_settings.sarvam_tts_speaker,
                connect_timeout_seconds=app_settings.tts_connect_timeout_seconds,
                first_audio_timeout_seconds=app_settings.tts_first_audio_timeout_seconds,
                stream_timeout_seconds=app_settings.tts_stream_timeout_seconds,
                is_production=app_settings.is_production,
            )
            owned_tts_providers.append(sarvam_tts)
            mock_tts: Optional[MockStreamingTTSProvider] = None
            if (
                not app_settings.is_production
                and app_settings.tts_provider.strip().lower() == "mock"
            ):
                mock_tts = MockStreamingTTSProvider()
                owned_tts_providers.append(mock_tts)
            tts_router = create_tts_provider_router(
                app_settings,
                elevenlabs_provider=el_tts,
                sarvam_provider=sarvam_tts,
                mock_provider=mock_tts,
                circuit_registry=circuit_registry,
            )
            tts_norm = app_settings.tts_provider.strip().lower()
            if tts_norm == "mock" and mock_tts is not None:
                tts_streaming_provider = mock_tts
            elif tts_norm == "sarvam":
                tts_streaming_provider = sarvam_tts
            else:
                tts_streaming_provider = el_tts

        provider_registry = ProviderCapabilityRegistry()
        for prov_name, stt_prov in stt_router._providers.items():
            stt_caps = stt_prov.capabilities
            provider_registry.register(
                "stt",
                prov_name,
                metadata=ProviderMetadata(
                    layer="stt",
                    provider_name=prov_name,
                    model_name=stt_caps.model_name,
                    is_mock=(prov_name == "mock"),
                    supports_streaming_io=stt_caps.supports_streaming_input,
                    verification_tiers=(
                        ("mock_tested",)
                        if prov_name == "mock"
                        else ("doc_verified", "code_inspected", "mock_tested")
                    ),
                    supports_cancellation=stt_caps.supports_cancellation,
                    api_protocol=(
                        "in_memory_mock"
                        if prov_name == "mock"
                        else ("websocket" if stt_caps.supports_streaming_input else "http_batch")
                    ),
                ),
                layer_capabilities=stt_caps,
                is_configured_fn=stt_prov.is_configured,
                circuit_state_fn=lambda p=prov_name: circuit_registry.peek_state("stt", p),
            )
        if llm_router is not None:
            for prov_name, llm_prov in llm_router._providers.items():
                llm_caps = llm_prov.capabilities
                provider_registry.register(
                    "llm",
                    prov_name,
                    metadata=ProviderMetadata(
                        layer="llm",
                        provider_name=prov_name,
                        model_name=llm_caps.model_name,
                        is_mock=(prov_name == "mock"),
                        supports_streaming_io=llm_caps.supports_token_streaming,
                        verification_tiers=(
                            ("mock_tested",)
                            if prov_name == "mock"
                            else ("doc_verified", "code_inspected", "mock_tested")
                        ),
                        supports_cancellation=llm_caps.supports_cancellation,
                        api_protocol=("in_memory_mock" if prov_name == "mock" else "http_sse"),
                    ),
                    layer_capabilities=llm_caps,
                    is_configured_fn=lambda obj=llm_prov: obj.is_configured,
                    circuit_state_fn=lambda p=prov_name: circuit_registry.peek_state("llm", p),
                )
        if tts_router is not None:
            for prov_name, tts_prov in tts_router._providers.items():
                tts_caps = tts_prov.capabilities
                provider_registry.register(
                    "tts",
                    prov_name,
                    metadata=ProviderMetadata(
                        layer="tts",
                        provider_name=prov_name,
                        model_name=tts_caps.model_name,
                        is_mock=(prov_name == "mock"),
                        supports_streaming_io=tts_caps.supports_streaming_output,
                        verification_tiers=(
                            ("mock_tested",)
                            if prov_name == "mock"
                            else ("doc_verified", "code_inspected", "mock_tested")
                        ),
                        supports_cancellation=True,
                        api_protocol=("in_memory_mock" if prov_name == "mock" else "websocket"),
                    ),
                    layer_capabilities=tts_caps,
                    is_configured_fn=lambda obj=tts_prov: obj.is_configured,
                    circuit_state_fn=lambda p=prov_name: circuit_registry.peek_state("tts", p),
                )

        response_coordinator: Optional[StreamingResponseCoordinator] = None
        if app_settings.streaming_llm_enabled or app_settings.streaming_tts_enabled:
            response_coordinator = StreamingResponseCoordinator(
                orchestrator=orchestrator,
                llm_provider=llm_streamer,  # type: ignore[arg-type]
                llm_router=llm_router,
                circuit_registry=circuit_registry,
                settings=app_settings,
            )
        active_stream_registry = ActiveStreamRegistry(
            max_concurrent_sessions=app_settings.ws_max_concurrent_sessions
        )
        streaming_session_manager = StreamingSessionManager(
            session_store=session_store,
            registry=active_stream_registry,
            stt_router=stt_router,
            llm_router=llm_router,
            tts_router=tts_router,
            circuit_registry=circuit_registry,
            response_coordinator=response_coordinator,
            vad_engine=vad_engine,
            vad_config=vad_config,
            barge_in_config=BargeInConfig.from_settings(app_settings),
            max_binary_payload_bytes=app_settings.ws_max_binary_payload_bytes,
            max_json_message_bytes=app_settings.ws_max_json_message_bytes,
            uplink_queue_size=app_settings.ws_uplink_queue_size,
            downlink_queue_size=app_settings.ws_downlink_queue_size,
            heartbeat_interval_seconds=app_settings.ws_heartbeat_interval_seconds,
            idle_timeout_seconds=app_settings.ws_idle_timeout_seconds,
            cancel_rate_limit_max=app_settings.ws_cancel_rate_limit_max,
            cancel_rate_limit_window_seconds=app_settings.ws_cancel_rate_limit_window_seconds,
            default_response_mode=app_settings.ws_default_response_mode.strip().lower(),
            tts_backpressure_timeout_seconds=app_settings.tts_backpressure_timeout_seconds,
        )

        fastapi_app.state.settings = app_settings
        fastapi_app.state.db_engine = engine
        fastapi_app.state.db_session_factory = session_factory
        fastapi_app.state.redis_client = redis_client
        fastapi_app.state.session_store = session_store
        fastapi_app.state.intent_classifier = intent_classifier
        fastapi_app.state.customer_repository = customer_repository
        fastapi_app.state.order_repository = order_repository
        fastapi_app.state.complaint_repository = complaint_repository
        fastapi_app.state.refund_repository = refund_repository
        fastapi_app.state.orchestrator = orchestrator
        fastapi_app.state.stt_service = stt_service
        fastapi_app.state.stt_router = stt_router
        fastapi_app.state.llm_streamer = llm_streamer
        fastapi_app.state.llm_router = llm_router
        fastapi_app.state.tts_provider = tts_streaming_provider
        fastapi_app.state.tts_router = tts_router
        fastapi_app.state.provider_registry = provider_registry
        fastapi_app.state.circuit_registry = circuit_registry
        fastapi_app.state.response_coordinator = response_coordinator
        fastapi_app.state.vad_engine = vad_engine
        fastapi_app.state.tts_service = tts_service
        fastapi_app.state.otp_delivery_service = otp_delivery_service
        fastapi_app.state.active_stream_registry = active_stream_registry
        fastapi_app.state.streaming_session_manager = streaming_session_manager

        logger.info(
            "FastAPI application started",
            extra={
                "event": "app.startup",
                "data": {"env": app_settings.app_env, "version": app_settings.app_version},
            },
        )
        try:
            yield
        finally:
            await active_stream_registry.close_all("server_shutdown")
            await orchestrator.wait_for_inflight_commits(timeout=5.0)
            for tts_prov in owned_tts_providers:
                try:
                    await tts_prov.close()
                except Exception as exc:
                    logger.warning(
                        "Error closing streaming TTS provider during shutdown",
                        extra={"event": "app.shutdown_error", "data": {"error_type": type(exc).__name__}},
                    )
            for llm_prov in owned_llm_providers:
                try:
                    await llm_prov.close()  # type: ignore[attr-defined]
                except Exception as exc:
                    logger.warning(
                        "Error closing streaming LLM client during shutdown",
                        extra={"event": "app.shutdown_error", "data": {"error_type": type(exc).__name__}},
                    )
            if vad_engine is not None:
                try:
                    vad_engine.close()
                except Exception as exc:
                    logger.warning(
                        "Error closing VAD engine during shutdown",
                        extra={"event": "app.shutdown_error", "data": {"error_type": type(exc).__name__}},
                    )
            await close_redis_client(redis_client)
            await engine.dispose()
            logger.info("FastAPI application stopped", extra={"event": "app.shutdown"})

    fastapi_app = FastAPI(
        title=app_settings.app_name,
        version=app_settings.app_version,
        lifespan=lifespan,
    )

    fastapi_app.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @fastapi_app.middleware("http")
    async def request_context_middleware(request: Request, call_next):
        from app.core.security import sanitize_header_id

        request_id = sanitize_header_id(request.headers.get("X-Request-ID")) or uuid4().hex
        session_id = sanitize_header_id(request.headers.get("X-Session-ID"))
        set_request_id(request_id)
        if session_id:
            set_session_id(str(session_id))
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            clear_request_context()

    fastapi_app.include_router(health_router)
    fastapi_app.include_router(sessions_router, prefix=app_settings.api_v1_prefix)
    fastapi_app.include_router(voice_router, prefix=app_settings.api_v1_prefix)
    fastapi_app.include_router(ws_voice_router, prefix=app_settings.api_v1_prefix)
    fastapi_app.include_router(auth_router, prefix=app_settings.api_v1_prefix)
    if app_settings.is_dev_mock_otp_allowed:
        fastapi_app.include_router(dev_otp_router, prefix=app_settings.api_v1_prefix)
    return fastapi_app


app = create_app()
