"""Comprehensive 9-scenario E2E suite exercising all 4 real agents over REST + OTP + Postgres + Redis."""

import base64
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from app.agents import AuthAgent, ComplaintAgent, OrderAgent, RefundAgent
from app.agents.auth_agent import ANTI_ENUMERATION_OTP_PROMPT
from app.contracts.agent_contracts import AgentInput, AgentOutput, BaseSubAgent, ExtractedEntities
from app.contracts.session_contracts import SessionState
from app.contracts.stt_contracts import STTProviderError, STTResult
from app.contracts.voice_contracts import TTSResult
from app.core.config import Settings
from app.db.models import Complaint, Customer, Order, Refund
from app.db.seed import seed_database
from app.main import create_app
from app.orchestrator import IntentClassification, IntentClassifier, OrchestratorGraph
from app.repositories import (
    ComplaintRepository,
    CustomerRepository,
    OrderRepository,
    RefundRepository,
    format_ticket_for_voice,
)
from app.services.stt import STTService
from app.services.tts import TTSService

_AUDIO = b"RIFF" + (b"\x00" * 2048)
_MP3 = b"ID3\x04\x00e2e-mp3-audio-payload"


class _QueueSTT(STTService):
    provider_name = "stub"

    def __init__(self, outcomes: list[STTResult | Exception]) -> None:
        self._outcomes = list(outcomes)

    async def transcribe(
        self,
        audio_bytes: bytes,
        filename: str = "audio.webm",
        content_type: Optional[str] = None,
    ) -> STTResult:
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class _QueueClassifier(IntentClassifier):
    def __init__(self, responses: list[IntentClassification]) -> None:
        self._responses = list(responses)

    async def classify(self, transcript: str, session_state: SessionState) -> IntentClassification:
        assert isinstance(session_state, SessionState)
        return self._responses.pop(0)


class _ToggleTTS(TTSService):
    provider_name = "stub"

    def __init__(self, *, fallback: bool = False) -> None:
        self.fallback = fallback

    async def synthesize(self, text: str) -> TTSResult:
        if self.fallback:
            return TTSResult(
                audio_bytes=None,
                audio_mime_type="audio/mpeg",
                tts_fallback=True,
                latency_ms=11.0,
                error_code="tts_upstream_error",
            )
        return TTSResult(
            audio_bytes=_MP3,
            audio_mime_type="audio/mpeg",
            tts_fallback=False,
            latency_ms=15.0,
        )


class _BrokenAgent(BaseSubAgent):
    agent_name = "order_agent"

    async def execute(self, request: AgentInput) -> AgentOutput:
        raise RuntimeError("Simulated database connection drop")


def _wire_orchestrator(app, classifier: IntentClassifier, agents_override: Optional[dict] = None) -> None:
    sf = app.state.db_session_factory
    cfg = app.state.settings
    otp_delivery = app.state.otp_delivery_service
    agents = {
        "auth": AuthAgent(
            CustomerRepository(sf),
            otp_delivery=otp_delivery,
            otp_secret_key=cfg.effective_otp_secret_key(),
            otp_length=cfg.otp_length,
            otp_ttl_seconds=cfg.otp_ttl_seconds,
            max_failed_attempts=cfg.otp_max_verify_attempts,
            otp_resend_cooldown_seconds=cfg.otp_resend_cooldown_seconds,
            otp_max_resends=cfg.otp_max_resends,
            session_auth_ttl_seconds=cfg.session_auth_ttl_seconds,
        ),
        "order": OrderAgent(OrderRepository(sf)),
        "complaint": ComplaintAgent(ComplaintRepository(sf)),
        "refund": RefundAgent(RefundRepository(sf)),
    }
    if agents_override:
        agents.update(agents_override)
    app.state.orchestrator = OrchestratorGraph(
        session_store=app.state.session_store,
        classifier=classifier,
        settings=cfg,
        agents=agents,
        otp_delivery=otp_delivery,
    )


async def _voice_post(client: httpx.AsyncClient, session_id: str) -> httpx.Response:
    return await client.post(
        f"/api/v1/sessions/{session_id}/voice",
        files={"audio": ("turn.webm", _AUDIO, "audio/webm")},
    )


async def _complete_typed_otp(client: httpx.AsyncClient, session_id: str) -> dict:
    dev_resp = await client.get(f"/api/v1/dev/otp/{session_id}")
    assert dev_resp.status_code == 200
    code = dev_resp.json()["otp"]
    assert len(code) == 6 and code.isdigit()

    verify_resp = await client.post(
        f"/api/v1/sessions/{session_id}/auth/otp/verify",
        json={"otp": code},
    )
    assert verify_resp.status_code == 200
    return verify_resp.json()


@pytest_asyncio.fixture
async def e2e_env() -> AsyncIterator[tuple[object, httpx.AsyncClient, dict[str, int]]]:
    await seed_database()
    settings = Settings(
        app_env="test",
        otp_delivery_provider="mock",
        otp_secret_key=f"e2e-test-otp-secret-{uuid4().hex}",
    )
    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        async with app.state.db_session_factory() as session:
            rows = (await session.execute(select(Customer))).scalars().all()
            customer_ids = {c.customer_code: c.id for c in rows}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield app, client, customer_ids


async def _insert_temp_order(
    sf,
    *,
    order_id: str,
    customer_id: int,
    status: str,
    payment_status: str,
    delivered_days_ago: Optional[int] = None,
) -> None:
    now = datetime.now(timezone.utc)
    async with sf() as session:
        async with session.begin():
            await session.execute(delete(Refund).where(Refund.order_id == order_id))
            await session.execute(delete(Order).where(Order.order_id == order_id))
            session.add(
                Order(
                    order_id=order_id,
                    customer_id=customer_id,
                    item_name="E2E Mechanical Keyboard",
                    item_category="Electronics",
                    amount=Decimal("4999.00"),
                    status=status,
                    payment_status=payment_status,
                    order_date=now - timedelta(days=3),
                    estimated_delivery=(now + timedelta(days=2)).date(),
                    delivered_at=(
                        now - timedelta(days=delivered_days_ago)
                        if delivered_days_ago is not None
                        else None
                    ),
                    return_window_days=7,
                    tracking_number="TRK-E2E",
                )
            )


async def _cleanup_orders(sf, order_ids: list[str]) -> None:
    async with sf() as session:
        async with session.begin():
            await session.execute(delete(Refund).where(Refund.order_id.in_(order_ids)))
            await session.execute(delete(Order).where(Order.order_id.in_(order_ids)))


@pytest.mark.asyncio
async def test_e2e_scenario_1_order_track_unauthenticated_no_pii_and_latency(e2e_env) -> None:
    app, client, _ = e2e_env
    app.state.stt_service = _QueueSTT(
        [STTResult(text="Where is my order ORD-1002?", is_valid=True, latency_ms=40.0)]
    )
    app.state.tts_service = _ToggleTTS(fallback=False)
    _wire_orchestrator(
        app,
        _QueueClassifier(
            [
                IntentClassification(
                    intent="order",
                    sub_action="track",
                    confidence=0.96,
                    entities=ExtractedEntities(order_id="ORD-1002"),
                )
            ]
        ),
    )

    sid = (await client.post("/api/v1/sessions")).json()["session_id"]
    try:
        resp = await _voice_post(client, sid)
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "success"
        assert body["agent"] == "order_agent"
        assert body["tts_fallback"] is False
        assert base64.b64decode(body["audio_base64"]) == _MP3
        assert "Apple Watch Series 10" in body["response_text"]
        assert "Aarav" not in body["response_text"]
        assert "9876543210" not in body["response_text"]
        assert "tracking_number" not in body["structured_data"]
        assert "payment_status" not in body["structured_data"]
        assert body["latency_ms"]["total_ms"] < 5000.0
    finally:
        await client.delete(f"/api/v1/sessions/{sid}")


@pytest.mark.asyncio
async def test_e2e_scenario_2_auth_resume_and_cancel_paid_order_with_auto_refund(e2e_env) -> None:
    app, client, customer_ids = e2e_env
    sf = app.state.db_session_factory
    await _insert_temp_order(
        sf,
        order_id="ORD-E2E1",
        customer_id=customer_ids["CUST-101"],
        status="confirmed",
        payment_status="paid",
    )

    app.state.stt_service = _QueueSTT(
        [
            STTResult(text="Cancel my order ORD-E2E1", is_valid=True, latency_ms=35.0),
            STTResult(text="My mobile number is 9876543210", is_valid=True, latency_ms=30.0),
        ]
    )
    app.state.tts_service = _ToggleTTS(fallback=False)
    _wire_orchestrator(
        app,
        _QueueClassifier(
            [
                IntentClassification(
                    intent="order",
                    sub_action="cancel",
                    confidence=0.95,
                    entities=ExtractedEntities(order_id="ORD-E2E1"),
                ),
                IntentClassification(
                    intent="auth",
                    sub_action="request_otp",
                    confidence=0.98,
                    entities=ExtractedEntities(mobile_number="9876543210"),
                ),
            ]
        ),
    )

    sid = (await client.post("/api/v1/sessions")).json()["session_id"]
    try:
        t1 = (await _voice_post(client, sid)).json()
        assert t1["status"] == "requires_auth"

        t2 = (await _voice_post(client, sid)).json()
        assert t2["status"] == "otp_required"
        assert t2["response_text"] == ANTI_ENUMERATION_OTP_PROMPT
        assert "9876543210" not in t2["transcript"]

        t2_verified = await _complete_typed_otp(client, sid)
        assert t2_verified["status"] == "success"
        assert t2_verified["agent"] == "order_agent"
        assert t2_verified["transcript"] == ""
        assert "verified" in t2_verified["response_text"].lower()
        assert "cancelled" in t2_verified["response_text"].lower()
        refund_id = t2_verified["structured_data"]["refund_id"]
        assert refund_id is not None and refund_id.startswith("REF-")

        saved = await app.state.session_store.get_session(sid)
        assert saved is not None
        assert saved.auth.is_valid_otp_session() is True
        assert saved.auth.auth_method == "otp_verified"
        assert saved.context.last_refund_id == refund_id
    finally:
        await client.delete(f"/api/v1/sessions/{sid}")
        await _cleanup_orders(sf, ["ORD-E2E1"])


@pytest.mark.asyncio
async def test_e2e_scenario_3_damaged_complaint_followup_status_and_duplicate_block(e2e_env) -> None:
    app, client, _ = e2e_env
    sf = app.state.db_session_factory
    created_tickets: list[str] = []

    app.state.stt_service = _QueueSTT(
        [
            STTResult(text="Order ORD-1003 arrived damaged", is_valid=True, latency_ms=30.0),
            STTResult(text="9876543210", is_valid=True, latency_ms=25.0),
            STTResult(text="What is the status of my complaint?", is_valid=True, latency_ms=25.0),
            STTResult(text="Raise another damaged complaint on ORD-1003", is_valid=True, latency_ms=25.0),
        ]
    )
    app.state.tts_service = _ToggleTTS(fallback=False)
    _wire_orchestrator(
        app,
        _QueueClassifier(
            [
                IntentClassification(
                    intent="complaint",
                    sub_action="raise_ticket",
                    confidence=0.95,
                    entities=ExtractedEntities(order_id="ORD-1003", issue_type="damaged_item"),
                ),
                IntentClassification(
                    intent="auth",
                    sub_action="request_otp",
                    confidence=0.99,
                    entities=ExtractedEntities(mobile_number="9876543210"),
                ),
                IntentClassification(
                    intent="complaint",
                    sub_action="ticket_status",
                    confidence=0.94,
                    entities=ExtractedEntities(),
                ),
                IntentClassification(
                    intent="complaint",
                    sub_action="raise_ticket",
                    confidence=0.93,
                    entities=ExtractedEntities(order_id="ORD-1003", issue_type="damaged_item"),
                ),
            ]
        ),
    )

    sid = (await client.post("/api/v1/sessions")).json()["session_id"]
    try:
        assert (await _voice_post(client, sid)).json()["status"] == "requires_auth"

        t2 = (await _voice_post(client, sid)).json()
        assert t2["status"] == "otp_required"

        t2_verified = await _complete_typed_otp(client, sid)
        assert t2_verified["status"] == "success"
        ticket_id = t2_verified["structured_data"]["ticket_id"]
        created_tickets.append(ticket_id)
        assert format_ticket_for_voice(ticket_id) in t2_verified["response_text"]

        t3 = (await _voice_post(client, sid)).json()
        assert t3["status"] == "success"
        assert t3["structured_data"]["ticket_id"] == ticket_id

        t4 = (await _voice_post(client, sid)).json()
        assert t4["status"] == "business_rule_violation"
        assert t4["error"]["code"] == "duplicate_open_complaint"
    finally:
        await client.delete(f"/api/v1/sessions/{sid}")
        if created_tickets:
            async with sf() as session:
                async with session.begin():
                    await session.execute(
                        delete(Complaint).where(Complaint.ticket_id.in_(created_tickets))
                    )


@pytest.mark.asyncio
async def test_e2e_scenario_4_refund_status_check_via_auth_resume(e2e_env) -> None:
    app, client, _ = e2e_env
    app.state.stt_service = _QueueSTT(
        [
            STTResult(text="Check status of refund REF-5001", is_valid=True, latency_ms=25.0),
            STTResult(text="9123456789", is_valid=True, latency_ms=25.0),
        ]
    )
    app.state.tts_service = _ToggleTTS(fallback=False)
    _wire_orchestrator(
        app,
        _QueueClassifier(
            [
                IntentClassification(
                    intent="refund",
                    sub_action="check_status",
                    confidence=0.96,
                    entities=ExtractedEntities(refund_id="REF-5001"),
                ),
                IntentClassification(
                    intent="auth",
                    sub_action="request_otp",
                    confidence=0.98,
                    entities=ExtractedEntities(mobile_number="9123456789"),
                ),
            ]
        ),
    )

    sid = (await client.post("/api/v1/sessions")).json()["session_id"]
    try:
        assert (await _voice_post(client, sid)).json()["status"] == "requires_auth"
        assert (await _voice_post(client, sid)).json()["status"] == "otp_required"

        t2_verified = await _complete_typed_otp(client, sid)
        assert t2_verified["status"] == "success"
        assert t2_verified["agent"] == "refund_agent"
        assert "1499" in t2_verified["response_text"]
        assert "pending" in t2_verified["response_text"].lower()
    finally:
        await client.delete(f"/api/v1/sessions/{sid}")


@pytest.mark.asyncio
async def test_e2e_scenario_5_refund_escalation_multiturn_and_re_escalation_block(e2e_env) -> None:
    app, client, customer_ids = e2e_env
    sf = app.state.db_session_factory
    now = datetime.now(timezone.utc)
    async with sf() as session:
        async with session.begin():
            await session.execute(delete(Refund).where(Refund.refund_id == "REF-E2E1"))
            session.add(
                Refund(
                    refund_id="REF-E2E1",
                    order_id="ORD-1005",
                    customer_id=customer_ids["CUST-102"],
                    amount=Decimal("1499.00"),
                    status="pending",
                    initiated_at=now - timedelta(days=5),
                    expected_by=now.date() - timedelta(days=1),
                    is_escalated=False,
                )
            )

    app.state.stt_service = _QueueSTT(
        [
            STTResult(text="My number is 9123456789", is_valid=True, latency_ms=20.0),
            STTResult(text="Check REF-E2E1", is_valid=True, latency_ms=20.0),
            STTResult(text="Escalate it", is_valid=True, latency_ms=20.0),
            STTResult(text="Escalate it again", is_valid=True, latency_ms=20.0),
        ]
    )
    app.state.tts_service = _ToggleTTS(fallback=False)
    _wire_orchestrator(
        app,
        _QueueClassifier(
            [
                IntentClassification(
                    intent="auth",
                    sub_action="request_otp",
                    confidence=0.99,
                    entities=ExtractedEntities(mobile_number="9123456789"),
                ),
                IntentClassification(
                    intent="refund",
                    sub_action="check_status",
                    confidence=0.96,
                    entities=ExtractedEntities(refund_id="REF-E2E1"),
                ),
                IntentClassification(
                    intent="refund",
                    sub_action="escalate",
                    confidence=0.95,
                    entities=ExtractedEntities(),
                ),
                IntentClassification(
                    intent="refund",
                    sub_action="escalate",
                    confidence=0.95,
                    entities=ExtractedEntities(),
                ),
            ]
        ),
    )

    sid = (await client.post("/api/v1/sessions")).json()["session_id"]
    try:
        assert (await _voice_post(client, sid)).json()["status"] == "otp_required"
        assert (await _complete_typed_otp(client, sid))["status"] == "success"

        assert (await _voice_post(client, sid)).json()["status"] == "success"
        t3 = (await _voice_post(client, sid)).json()
        assert t3["status"] == "success"
        assert t3["structured_data"]["status"] == "escalated"

        t4 = (await _voice_post(client, sid)).json()
        assert t4["status"] == "business_rule_violation"
        assert t4["error"]["code"] == "refund_already_escalated"
    finally:
        await client.delete(f"/api/v1/sessions/{sid}")
        async with sf() as session:
            async with session.begin():
                await session.execute(delete(Refund).where(Refund.refund_id == "REF-E2E1"))


@pytest.mark.asyncio
async def test_e2e_scenario_6_ambiguous_clarification_cap_and_out_of_scope(e2e_env) -> None:
    app, client, _ = e2e_env
    app.state.stt_service = _QueueSTT(
        [
            STTResult(text="I need help", is_valid=True, latency_ms=20.0),
            STTResult(text="Hmm not sure", is_valid=True, latency_ms=20.0),
            STTResult(text="What is the weather today?", is_valid=True, latency_ms=20.0),
        ]
    )
    app.state.tts_service = _ToggleTTS(fallback=False)
    _wire_orchestrator(
        app,
        _QueueClassifier(
            [
                IntentClassification(
                    intent="clarify",
                    confidence=0.4,
                    is_ambiguous=True,
                    clarification_question="Do you need help with an order, complaint, or refund?",
                ),
                IntentClassification(intent="clarify", confidence=0.35, is_ambiguous=True),
                IntentClassification(intent="out_of_scope", confidence=0.94),
            ]
        ),
    )

    sid = (await client.post("/api/v1/sessions")).json()["session_id"]
    try:
        t1 = (await _voice_post(client, sid)).json()
        assert t1["status"] == "needs_clarification"

        t2 = (await _voice_post(client, sid)).json()
        assert t2["status"] == "clarification_limit"
        assert "human agent" in t2["response_text"].lower()

        t3 = (await _voice_post(client, sid)).json()
        assert t3["status"] == "out_of_scope"
    finally:
        await client.delete(f"/api/v1/sessions/{sid}")


@pytest.mark.asyncio
async def test_e2e_scenario_7_unclear_audio_stt_error_and_tts_fallback(e2e_env) -> None:
    app, client, _ = e2e_env
    tts = _ToggleTTS(fallback=False)
    app.state.tts_service = tts
    app.state.stt_service = _QueueSTT(
        [
            STTResult(
                text="",
                is_valid=False,
                failure_reason="silence_detected",
                retry_prompt="I didn't catch that clearly. Could you please speak again?",
                latency_ms=20.0,
            ),
            STTProviderError(code="stt_timeout", message="Timed out", retryable=True),
            STTResult(text="Track ORD-1002", is_valid=True, latency_ms=20.0),
        ]
    )
    _wire_orchestrator(
        app,
        _QueueClassifier(
            [
                IntentClassification(
                    intent="order",
                    sub_action="track",
                    confidence=0.95,
                    entities=ExtractedEntities(order_id="ORD-1002"),
                )
            ]
        ),
    )

    sid = (await client.post("/api/v1/sessions")).json()["session_id"]
    try:
        assert (await _voice_post(client, sid)).json()["status"] == "unclear_audio"
        assert (await _voice_post(client, sid)).json()["status"] == "stt_error"
        mid = await app.state.session_store.get_session(sid)
        assert mid is not None and mid.turn_count == 0

        tts.fallback = True
        t3 = (await _voice_post(client, sid)).json()
        assert t3["status"] == "success"
        assert t3["tts_fallback"] is True
        assert t3["audio_base64"] is None
        assert "Apple Watch Series 10" in t3["response_text"]
    finally:
        await client.delete(f"/api/v1/sessions/{sid}")


@pytest.mark.asyncio
async def test_e2e_scenario_8_multiturn_cancel_it_return_window_and_goodbye_cleanup(e2e_env) -> None:
    app, client, customer_ids = e2e_env
    sf = app.state.db_session_factory
    await _insert_temp_order(
        sf,
        order_id="ORD-E2E2",
        customer_id=customer_ids["CUST-101"],
        status="confirmed",
        payment_status="paid",
    )
    await _insert_temp_order(
        sf,
        order_id="ORD-E2E3",
        customer_id=customer_ids["CUST-101"],
        status="delivered",
        payment_status="paid",
        delivered_days_ago=2,
    )

    app.state.stt_service = _QueueSTT(
        [
            STTResult(text="Verify 9876543210", is_valid=True, latency_ms=20.0),
            STTResult(text="Track ORD-E2E2", is_valid=True, latency_ms=20.0),
            STTResult(text="Cancel it", is_valid=True, latency_ms=20.0),
            STTResult(text="Return ORD-E2E3", is_valid=True, latency_ms=20.0),
            STTResult(text="Thank you, goodbye!", is_valid=True, latency_ms=20.0),
        ]
    )
    app.state.tts_service = _ToggleTTS(fallback=False)
    _wire_orchestrator(
        app,
        _QueueClassifier(
            [
                IntentClassification(
                    intent="auth",
                    sub_action="request_otp",
                    confidence=0.98,
                    entities=ExtractedEntities(mobile_number="9876543210"),
                ),
                IntentClassification(
                    intent="order",
                    sub_action="track",
                    confidence=0.96,
                    entities=ExtractedEntities(order_id="ORD-E2E2"),
                ),
                IntentClassification(
                    intent="order",
                    sub_action="cancel",
                    confidence=0.95,
                    entities=ExtractedEntities(),
                ),
                IntentClassification(
                    intent="order",
                    sub_action="return",
                    confidence=0.95,
                    entities=ExtractedEntities(order_id="ORD-E2E3"),
                ),
                IntentClassification(intent="goodbye", confidence=0.99),
            ]
        ),
    )

    sid = (await client.post("/api/v1/sessions")).json()["session_id"]
    try:
        assert (await _voice_post(client, sid)).json()["status"] == "otp_required"
        assert (await _complete_typed_otp(client, sid))["status"] == "success"

        track_body = (await _voice_post(client, sid)).json()
        assert track_body["status"] == "success"
        # After OTP verification, sensitive order fields are included
        assert track_body["structured_data"]["tracking_number"] == "TRK-E2E"
        assert track_body["structured_data"]["payment_status"] == "paid"

        cancel_body = (await _voice_post(client, sid)).json()
        assert cancel_body["status"] == "success"
        assert "cancelled" in cancel_body["response_text"].lower()

        return_body = (await _voice_post(client, sid)).json()
        assert return_body["status"] == "success"
        assert "return request" in return_body["response_text"].lower()

        bye_body = (await _voice_post(client, sid)).json()
        assert bye_body["session_ended"] is True

        after_bye = await _voice_post(client, sid)
        assert after_bye.status_code == 404
    finally:
        await client.delete(f"/api/v1/sessions/{sid}")
        await _cleanup_orders(sf, ["ORD-E2E2", "ORD-E2E3"])


@pytest.mark.asyncio
async def test_e2e_scenario_9_hardening_agent_exception_and_default_complaint_sub_action(
    e2e_env,
) -> None:
    app, client, _ = e2e_env
    sf = app.state.db_session_factory
    created_tickets: list[str] = []

    app.state.stt_service = _QueueSTT(
        [
            STTResult(text="Track ORD-1002", is_valid=True, latency_ms=20.0),
            STTResult(text="My order ORD-1003 is broken", is_valid=True, latency_ms=20.0),
            STTResult(text="9876543210", is_valid=True, latency_ms=20.0),
        ]
    )
    app.state.tts_service = _ToggleTTS(fallback=False)
    _wire_orchestrator(
        app,
        _QueueClassifier(
            [
                IntentClassification(
                    intent="order",
                    sub_action="track",
                    confidence=0.95,
                    entities=ExtractedEntities(order_id="ORD-1002"),
                ),
                IntentClassification(
                    intent="complaint",
                    sub_action=None,
                    confidence=0.95,
                    entities=ExtractedEntities(order_id="ORD-1003", issue_type="damaged_item"),
                ),
                IntentClassification(
                    intent="auth",
                    sub_action="request_otp",
                    confidence=0.98,
                    entities=ExtractedEntities(mobile_number="9876543210"),
                ),
            ]
        ),
        agents_override={"order": _BrokenAgent()},
    )

    sid = (await client.post("/api/v1/sessions")).json()["session_id"]
    try:
        err_resp = await _voice_post(client, sid)
        assert err_resp.status_code == 200
        err_body = err_resp.json()
        assert err_body["status"] == "error"
        assert err_body["error"]["code"] == "agent_internal_error"

        assert (await _voice_post(client, sid)).json()["status"] == "requires_auth"
        assert (await _voice_post(client, sid)).json()["status"] == "otp_required"

        resumed = await _complete_typed_otp(client, sid)
        assert resumed["status"] == "success"
        assert resumed["agent"] == "complaint_agent"
        created_tickets.append(resumed["structured_data"]["ticket_id"])
    finally:
        await client.delete(f"/api/v1/sessions/{sid}")
        if created_tickets:
            async with sf() as session:
                async with session.begin():
                    await session.execute(
                        delete(Complaint).where(Complaint.ticket_id.in_(created_tickets))
                    )
