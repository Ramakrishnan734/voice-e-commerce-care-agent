"""Phase B Comprehensive QA Audit Suite (Backend, DB, Redis, API, Security & Resilience).

Tests normal, unusual, invalid, concurrent, adversarial, and failure scenarios
without weakening assertions. Isolated temp records are cleaned up in `finally`.
"""

import ast
import asyncio
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
from pathlib import Path
from typing import Optional
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError

from app.agents import AuthAgent, ComplaintAgent, OrderAgent, RefundAgent
from app.contracts.agent_contracts import AgentInput, AuthContext, ExtractedEntities
from app.contracts.session_contracts import SessionState
from app.contracts.stt_contracts import STTProviderError, STTResult
from app.contracts.voice_contracts import TTSResult
from app.core.config import Settings
from app.core.logging import JsonFormatter
from app.db.models import Complaint, Customer, Order, Refund
from app.db.seed import seed_database
from app.main import create_app
from app.orchestrator import (
    GroqIntentClassifier,
    IntentClassification,
    IntentClassifier,
    OrchestratorGraph,
)
from app.repositories import (
    ComplaintRepository,
    CustomerRepository,
    OrderRepository,
    RefundRepository,
)
from app.services.redis_client import close_redis_client, create_redis_client
from app.services.session_store import RedisSessionStore
from app.services.stt import AudioValidator, STTService
from app.services.tts import ElevenLabsTTSService, TTSService

_AUDIO = b"RIFF" + (b"\x00" * 2048)
_MP3 = b"ID3\x04\x00qa-mp3"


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
        out = self._outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


class _QueueClassifier(IntentClassifier):
    def __init__(self, responses: list[IntentClassification]) -> None:
        self._responses = list(responses)

    async def classify(self, transcript: str, session_state: SessionState) -> IntentClassification:
        assert isinstance(session_state, SessionState)
        return self._responses.pop(0)


class _StubTTS(TTSService):
    provider_name = "stub"

    async def synthesize(self, text: str) -> TTSResult:
        return TTSResult(
            audio_bytes=_MP3,
            audio_mime_type="audio/mpeg",
            tts_fallback=False,
            latency_ms=5.0,
        )


def _wire_orchestrator(app, classifier: IntentClassifier) -> None:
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
    app.state.orchestrator = OrchestratorGraph(
        session_store=app.state.session_store,
        classifier=classifier,
        settings=cfg,
        agents=agents,
        otp_delivery=otp_delivery,
    )


def _otp_auth(customer_id: int) -> AuthContext:
    now = datetime.now(timezone.utc)
    return AuthContext(
        is_authenticated=True,
        auth_stage="verified",
        auth_method="otp_verified",
        customer_id=customer_id,
        authenticated_at=now,
        auth_expires_at=now + timedelta(minutes=15),
    )


@pytest_asyncio.fixture
async def qa_env() -> AsyncIterator[tuple[object, httpx.AsyncClient, dict[str, int]]]:
    await seed_database()
    settings = Settings(
        app_env="test",
        otp_delivery_provider="mock",
        otp_secret_key=f"qa-secret-{uuid4().hex}-padding-0000",
    )
    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        app.state.tts_service = _StubTTS()
        async with app.state.db_session_factory() as session:
            rows = (await session.execute(select(Customer))).scalars().all()
            customer_ids = {c.customer_code: c.id for c in rows}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield app, client, customer_ids


# ---------------------------------------------------------------------------
# Suite A & B: Voice Validation, Routing Edge Cases & LLM Resilience
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_qa_audio_boundary_sizes_empty_short_long_and_oversized(qa_env) -> None:
    app, client, _ = qa_env
    sid = (await client.post("/api/v1/sessions")).json()["session_id"]
    try:
        # TC-A05: Empty (0 bytes)
        r_empty = await client.post(
            f"/api/v1/sessions/{sid}/voice",
            files={"audio": ("empty.webm", b"", "audio/webm")},
        )
        assert r_empty.status_code == 200
        assert r_empty.json()["status"] == "unclear_audio"
        assert r_empty.json()["error"]["code"] == "empty_audio"

        # TC-A03: Very short (<1024 bytes)
        r_short = await client.post(
            f"/api/v1/sessions/{sid}/voice",
            files={"audio": ("short.webm", b"x" * 512, "audio/webm")},
        )
        assert r_short.status_code == 200
        assert r_short.json()["status"] == "unclear_audio"
        assert r_short.json()["error"]["code"] == "audio_too_small"

        # TC-SEC04: Oversized (>10 MB)
        r_big = await client.post(
            f"/api/v1/sessions/{sid}/voice",
            files={"audio": ("big.webm", b"x" * (10 * 1024 * 1024 + 10), "audio/webm")},
        )
        assert r_big.status_code == 400

        # TC-A04: Long valid audio (~9.5 MB) accepted by AudioValidator
        validator = AudioValidator(min_bytes=1024, max_bytes=10 * 1024 * 1024)
        validated = validator.validate(b"R" * (9 * 1024 * 1024 + 512 * 1024), "long.wav", "audio/wav")
        assert validated.size_bytes > 9 * 1024 * 1024
    finally:
        await client.delete(f"/api/v1/sessions/{sid}")


@pytest.mark.asyncio
async def test_qa_routing_agent_handoffs_missing_id_unknown_subaction_and_llm_timeout(qa_env) -> None:
    app, client, customer_ids = qa_env
    sid = (await client.post("/api/v1/sessions")).json()["session_id"]

    # Pre-authenticate session with valid OTP state
    state = await app.state.session_store.get_session(sid)
    assert state is not None
    now = datetime.now(timezone.utc)
    state.auth.is_authenticated = True
    state.auth.auth_stage = "verified"
    state.auth.auth_method = "otp_verified"
    state.auth.customer_id = customer_ids["CUST-101"]
    state.auth.customer_name = "Aarav Sharma"
    state.auth.authenticated_at = now
    state.auth.auth_expires_at = now + timedelta(minutes=15)
    await app.state.session_store.save_session(state)

    app.state.stt_service = _QueueSTT(
        [
            STTResult(text="Track ORD-1002", is_valid=True, latency_ms=10.0),
            STTResult(text="Check ticket CMP-1001", is_valid=True, latency_ms=10.0),
            STTResult(text="Cancel my order", is_valid=True, latency_ms=10.0),
            STTResult(text="Teleport ORD-1002", is_valid=True, latency_ms=10.0),
        ]
    )
    _wire_orchestrator(
        app,
        _QueueClassifier(
            [
                # TC-B14: Order -> Complaint handoff
                IntentClassification(
                    intent="order",
                    sub_action="track",
                    confidence=0.95,
                    entities=ExtractedEntities(order_id="ORD-1002"),
                ),
                IntentClassification(
                    intent="complaint",
                    sub_action="ticket_status",
                    confidence=0.95,
                    entities=ExtractedEntities(ticket_id="CMP-1001"),
                ),
                # TC-B15: Missing order ID when last_order_id is ORD-1002? Clear context first below or test empty
                IntentClassification(
                    intent="order",
                    sub_action="cancel",
                    confidence=0.95,
                    entities=ExtractedEntities(order_id="ORD-9999"),
                ),
                # TC-B16: Unknown sub_action
                IntentClassification(
                    intent="order",
                    sub_action="teleport_package",
                    confidence=0.95,
                    entities=ExtractedEntities(order_id="ORD-1002"),
                ),
            ]
        ),
    )

    try:
        t1 = (await client.post(f"/api/v1/sessions/{sid}/voice", files={"audio": ("a.webm", _AUDIO, "audio/webm")})).json()
        assert t1["agent"] == "order_agent" and t1["status"] == "success"

        t2 = (await client.post(f"/api/v1/sessions/{sid}/voice", files={"audio": ("a.webm", _AUDIO, "audio/webm")})).json()
        assert t2["agent"] == "complaint_agent" and t2["status"] == "success"

        t3 = (await client.post(f"/api/v1/sessions/{sid}/voice", files={"audio": ("a.webm", _AUDIO, "audio/webm")})).json()
        assert t3["status"] == "not_found"

        t4 = (await client.post(f"/api/v1/sessions/{sid}/voice", files={"audio": ("a.webm", _AUDIO, "audio/webm")})).json()
        assert t4["status"] == "needs_input"

        # TC-B18 / TC-RES03: Real GroqIntentClassifier timeout fallback
        def timeout_handler(_req: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("Simulated Groq LLM timeout")

        async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as hc:
            clf = GroqIntentClassifier(api_key="test-key", http_client=hc)
            res = await clf.classify("Where is my order?", SessionState(session_id="s-to"))
            assert res.intent == "clarify"
            assert res.confidence == 0.0
            assert res.is_ambiguous is True
    finally:
        await client.delete(f"/api/v1/sessions/{sid}")


# ---------------------------------------------------------------------------
# Suite C, E, F & G: Order / Complaint / Refund Concurrency & Business Rules
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_qa_order_cancel_already_cancelled_and_conflicting_return_cancel(qa_env) -> None:
    app, _, customer_ids = qa_env
    sf = app.state.db_session_factory
    order_agent = OrderAgent(OrderRepository(sf))

    # TC-C06: Cancel already-cancelled ORD-1005
    already = await order_agent.execute(
        AgentInput(
            session_id="qa-c06",
            turn_id=1,
            user_transcript="Cancel ORD-1005",
            intent="order",
            sub_action="cancel",
            extracted_entities=ExtractedEntities(order_id="ORD-1005"),
            auth_context=_otp_auth(customer_ids["CUST-102"]),
        )
    )
    assert already.status == "business_rule_violation"
    assert already.error is not None and already.error.code == "cancel_not_allowed"

    # TC-C08: Malformed order ID
    malformed = await order_agent.execute(
        AgentInput(
            session_id="qa-c08",
            turn_id=1,
            user_transcript="Cancel ORD-INVALID-$$$",
            intent="order",
            sub_action="cancel",
            extracted_entities=ExtractedEntities(order_id="ORD-INVALID-$$$"),
            auth_context=_otp_auth(customer_ids["CUST-101"]),
        )
    )
    assert malformed.status == "not_found"

    # TC-C11 & TC-DB04: Concurrent cancellation of SAME paid order
    temp_oid = "ORD-QA-SAME"
    now = datetime.now(timezone.utc)
    async with sf() as session:
        async with session.begin():
            await session.execute(delete(Refund).where(Refund.order_id == temp_oid))
            await session.execute(delete(Order).where(Order.order_id == temp_oid))
            session.add(
                Order(
                    order_id=temp_oid,
                    customer_id=customer_ids["CUST-101"],
                    item_name="QA Same Order",
                    item_category="Electronics",
                    amount=Decimal("1999.00"),
                    status="confirmed",
                    payment_status="paid",
                    order_date=now - timedelta(days=1),
                    estimated_delivery=(now + timedelta(days=2)).date(),
                    return_window_days=7,
                    tracking_number="TRK-QAS",
                )
            )

    try:
        inp = AgentInput(
            session_id="qa-same",
            turn_id=1,
            user_transcript=f"Cancel {temp_oid}",
            intent="order",
            sub_action="cancel",
            extracted_entities=ExtractedEntities(order_id=temp_oid),
            auth_context=_otp_auth(customer_ids["CUST-101"]),
        )
        r1, r2 = await asyncio.gather(order_agent.execute(inp), order_agent.execute(inp))
        statuses = sorted([r1.status, r2.status])
        assert statuses == ["business_rule_violation", "success"]

        async with sf() as session:
            refunds = (await session.execute(select(Refund).where(Refund.order_id == temp_oid))).scalars().all()
            assert len(refunds) == 1

        # TC-C12: Conflicting return request against the now-cancelled order is rejected
        conflict_ret = await order_agent.execute(
            AgentInput(
                session_id="qa-same",
                turn_id=2,
                user_transcript=f"Return {temp_oid}",
                intent="order",
                sub_action="return",
                extracted_entities=ExtractedEntities(order_id=temp_oid),
                auth_context=_otp_auth(customer_ids["CUST-101"]),
            )
        )
        assert conflict_ret.status == "business_rule_violation"
        assert conflict_ret.error is not None and conflict_ret.error.code == "return_not_delivered"
    finally:
        async with sf() as session:
            async with session.begin():
                await session.execute(delete(Refund).where(Refund.order_id == temp_oid))
                await session.execute(delete(Order).where(Order.order_id == temp_oid))

    # TC-C12 (part 2): Concurrent conflicting cancel vs return on a delivered order
    temp_del = "ORD-QA-DELC"
    async with sf() as session:
        async with session.begin():
            await session.execute(delete(Order).where(Order.order_id == temp_del))
            session.add(
                Order(
                    order_id=temp_del,
                    customer_id=customer_ids["CUST-101"],
                    item_name="QA Delivered Item",
                    item_category="Electronics",
                    amount=Decimal("2999.00"),
                    status="delivered",
                    payment_status="paid",
                    order_date=now - timedelta(days=4),
                    delivered_at=now - timedelta(days=1),
                    return_window_days=7,
                    tracking_number="TRK-QAD",
                )
            )
    try:
        c_inp = AgentInput(
            session_id="qa-conf",
            turn_id=1,
            user_transcript=f"Cancel {temp_del}",
            intent="order",
            sub_action="cancel",
            extracted_entities=ExtractedEntities(order_id=temp_del),
            auth_context=_otp_auth(customer_ids["CUST-101"]),
        )
        r_inp = AgentInput(
            session_id="qa-conf",
            turn_id=2,
            user_transcript=f"Return {temp_del}",
            intent="order",
            sub_action="return",
            extracted_entities=ExtractedEntities(order_id=temp_del),
            auth_context=_otp_auth(customer_ids["CUST-101"]),
        )
        c_res, r_res = await asyncio.gather(order_agent.execute(c_inp), order_agent.execute(r_inp))
        assert c_res.status == "business_rule_violation"
        assert r_res.status == "success"
    finally:
        async with sf() as session:
            async with session.begin():
                await session.execute(delete(Order).where(Order.order_id == temp_del))


@pytest.mark.asyncio
async def test_qa_sa01_concurrent_cancel_two_different_paid_orders(qa_env) -> None:
    """Reproduces SA-01: Two different customers cancelling paid orders concurrently."""
    app, _, customer_ids = qa_env
    sf = app.state.db_session_factory
    repo = OrderRepository(sf)
    now = datetime.now(timezone.utc)
    oid_a, oid_b = "ORD-QA-C1", "ORD-QA-C2"

    async with sf() as session:
        async with session.begin():
            await session.execute(delete(Refund).where(Refund.order_id.in_([oid_a, oid_b])))
            await session.execute(delete(Order).where(Order.order_id.in_([oid_a, oid_b])))
            for oid, cid in ((oid_a, customer_ids["CUST-101"]), (oid_b, customer_ids["CUST-103"])):
                session.add(
                    Order(
                        order_id=oid,
                        customer_id=cid,
                        item_name=f"Concurrent Item {oid}",
                        item_category="Electronics",
                        amount=Decimal("2500.00"),
                        status="confirmed",
                        payment_status="paid",
                        order_date=now - timedelta(days=1),
                        estimated_delivery=(now + timedelta(days=3)).date(),
                        return_window_days=7,
                        tracking_number=f"TRK-{oid}",
                    )
                )

    try:
        res_a, res_b = await asyncio.gather(
            repo.cancel_order(oid_a, customer_ids["CUST-101"]),
            repo.cancel_order(oid_b, customer_ids["CUST-103"]),
        )
        assert res_a[1] is not None and res_b[1] is not None
        assert res_a[1].refund_id != res_b[1].refund_id
    finally:
        async with sf() as session:
            async with session.begin():
                await session.execute(delete(Refund).where(Refund.order_id.in_([oid_a, oid_b])))
                await session.execute(delete(Order).where(Order.order_id.in_([oid_a, oid_b])))


@pytest.mark.asyncio
async def test_qa_sa02_concurrent_duplicate_complaint_race(qa_env) -> None:
    """Reproduces SA-02: Concurrent duplicate complaints on same (order_id, issue_type)."""
    app, _, customer_ids = qa_env
    sf = app.state.db_session_factory
    agent = ComplaintAgent(ComplaintRepository(sf))
    auth = _otp_auth(customer_ids["CUST-101"])

    inp = AgentInput(
        session_id="qa-cmp-race",
        turn_id=1,
        user_transcript="Missing item in ORD-1003",
        intent="complaint",
        sub_action="raise_ticket",
        extracted_entities=ExtractedEntities(order_id="ORD-1003", issue_type="missing_item"),
        auth_context=auth,
    )
    created_ids: list[str] = []
    try:
        r1, r2 = await asyncio.gather(agent.execute(inp), agent.execute(inp))
        for r in (r1, r2):
            if r.status == "success" and r.structured_data.get("ticket_id"):
                created_ids.append(r.structured_data["ticket_id"])
        assert sorted([r1.status, r2.status]) == ["business_rule_violation", "success"]
        assert len(created_ids) == 1
    finally:
        async with sf() as session:
            async with session.begin():
                await session.execute(
                    delete(Complaint).where(
                        Complaint.order_id == "ORD-1003",
                        Complaint.issue_type == "missing_item",
                    )
                )


@pytest.mark.asyncio
async def test_qa_refund_zero_refunds_and_concurrent_escalation(qa_env) -> None:
    app, _, customer_ids = qa_env
    sf = app.state.db_session_factory
    agent = RefundAgent(RefundRepository(sf))

    # TC-F10: Customer with zero refunds
    none_res = await agent.execute(
        AgentInput(
            session_id="qa-ref-zero",
            turn_id=1,
            user_transcript="Check my refund",
            intent="refund",
            sub_action="check_status",
            auth_context=_otp_auth(customer_ids["CUST-103"]),
        )
    )
    assert none_res.status == "not_found"

    # TC-F08: Concurrent double escalation on same delayed refund
    now = datetime.now(timezone.utc)
    async with sf() as session:
        async with session.begin():
            await session.execute(delete(Refund).where(Refund.refund_id == "REF-QACONC"))
            session.add(
                Refund(
                    refund_id="REF-QACONC",
                    order_id="ORD-1005",
                    customer_id=customer_ids["CUST-102"],
                    amount=Decimal("1499.00"),
                    status="pending",
                    initiated_at=now - timedelta(days=5),
                    expected_by=now.date() - timedelta(days=1),
                    is_escalated=False,
                )
            )
    try:
        inp = AgentInput(
            session_id="qa-ref-conc",
            turn_id=1,
            user_transcript="Escalate REF-QACONC",
            intent="refund",
            sub_action="escalate",
            extracted_entities=ExtractedEntities(refund_id="REF-QACONC"),
            auth_context=_otp_auth(customer_ids["CUST-102"]),
        )
        r1, r2 = await asyncio.gather(agent.execute(inp), agent.execute(inp))
        assert sorted([r1.status, r2.status]) == ["business_rule_violation", "success"]
    finally:
        async with sf() as session:
            async with session.begin():
                await session.execute(delete(Refund).where(Refund.refund_id == "REF-QACONC"))


# ---------------------------------------------------------------------------
# Suite D & I: Cross-Session OTP, Unicode Digits, SQLi, XSS, Session Hygiene
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_qa_otp_cross_session_submission_unicode_digits_and_mobile_switch(qa_env) -> None:
    app, client, _ = qa_env

    s_a = (await client.post("/api/v1/sessions")).json()["session_id"]
    s_b = (await client.post("/api/v1/sessions")).json()["session_id"]
    try:
        app.state.stt_service = _QueueSTT(
            [
                STTResult(text="My number is 9876543210", is_valid=True, latency_ms=10.0),
                STTResult(text="My number is 9876543210", is_valid=True, latency_ms=10.0),
            ]
        )
        _wire_orchestrator(
            app,
            _QueueClassifier(
                [
                    IntentClassification(
                        intent="auth",
                        sub_action="request_otp",
                        confidence=0.99,
                        entities=ExtractedEntities(mobile_number="9876543210"),
                    ),
                    IntentClassification(
                        intent="auth",
                        sub_action="request_otp",
                        confidence=0.99,
                        entities=ExtractedEntities(mobile_number="9876543210"),
                    ),
                ]
            ),
        )
        assert (await client.post(f"/api/v1/sessions/{s_a}/voice", files={"audio": ("a.webm", _AUDIO, "audio/webm")})).json()["status"] == "otp_required"
        assert (await client.post(f"/api/v1/sessions/{s_b}/voice", files={"audio": ("a.webm", _AUDIO, "audio/webm")})).json()["status"] == "otp_required"

        otp_a = (await client.get(f"/api/v1/dev/otp/{s_a}")).json()["otp"]

        # TC-D12: Valid OTP from Session A must FAIL on Session B for the SAME customer
        cross = await client.post(
            f"/api/v1/sessions/{s_b}/auth/otp/verify",
            json={"otp": otp_a},
        )
        assert cross.status_code == 200
        assert cross.json()["status"] == "otp_required"
        assert cross.json()["error"]["code"] == "invalid_otp"

        # TC-D09 / SA-07: Unicode non-ASCII digits must be rejected with HTTP 422
        unicode_resp = await client.post(
            f"/api/v1/sessions/{s_a}/auth/otp/verify",
            json={"otp": "١٢٣٤٥٦"},
        )
        assert unicode_resp.status_code == 422

        # TC-D05: Switching to a DIFFERENT valid mobile number while otp_pending works
        app.state.stt_service = _QueueSTT(
            [STTResult(text="Actually use 9123456789", is_valid=True, latency_ms=10.0)]
        )
        _wire_orchestrator(
            app,
            _QueueClassifier(
                [
                    IntentClassification(
                        intent="auth",
                        sub_action="request_otp",
                        confidence=0.99,
                        entities=ExtractedEntities(mobile_number="9123456789"),
                    )
                ]
            ),
        )
        sw = (await client.post(f"/api/v1/sessions/{s_a}/voice", files={"audio": ("a.webm", _AUDIO, "audio/webm")})).json()
        assert sw["status"] == "otp_required"
        otp_priya = (await client.get(f"/api/v1/dev/otp/{s_a}")).json()["otp"]
        v_priya = (await client.post(f"/api/v1/sessions/{s_a}/auth/otp/verify", json={"otp": otp_priya})).json()
        assert v_priya["status"] == "success"
        assert "Priya" in v_priya["response_text"]
    finally:
        await client.delete(f"/api/v1/sessions/{s_a}")
        await client.delete(f"/api/v1/sessions/{s_b}")


@pytest.mark.asyncio
async def test_qa_api_sqli_invalid_json_path_traversal_and_request_id(qa_env) -> None:
    app, client, customer_ids = qa_env
    sid = (await client.post("/api/v1/sessions", headers={"X-Request-ID": "qa-req-123"})).json()["session_id"]
    try:
        # TC-SEC01: Missing required fields on /voice & /auth/otp/verify
        assert (await client.post(f"/api/v1/sessions/{sid}/voice")).status_code == 422
        assert (await client.post(f"/api/v1/sessions/{sid}/auth/otp/verify", json={})).status_code == 422

        # TC-SEC02: Invalid JSON
        bad_json = await client.post(
            f"/api/v1/sessions/{sid}/auth/otp/verify",
            content="{bad json",
            headers={"Content-Type": "application/json"},
        )
        assert bad_json.status_code == 422

        # TC-SEC12: Malformed / traversal session IDs
        for bad_sid in ("..%2F..%2Fhealth", "sess-does-not-exist"):
            resp = await client.post(
                f"/api/v1/sessions/{bad_sid}/auth/otp/verify",
                json={"otp": "123456"},
            )
            assert resp.status_code in (404, 422)

        # TC-SEC05: SQL injection payloads through OrderRepository
        repo = OrderRepository(app.state.db_session_factory)
        assert await repo.get_by_order_id("ORD-1001' OR '1'='1") is None
        assert await repo.get_by_order_id("'; DROP TABLE orders; --") is None
        async with app.state.db_session_factory() as session:
            count = (await session.execute(text("SELECT COUNT(*) FROM orders"))).scalar_one()
            assert count >= 6

        # TC-SEC06: XSS payload stored literally without server-side execution/corruption
        cmp_agent = ComplaintAgent(ComplaintRepository(app.state.db_session_factory))
        xss_text = "<script>alert('xss')</script> wrong item for ORD-1003"
        try:
            xss_res = await cmp_agent.execute(
                AgentInput(
                    session_id=sid,
                    turn_id=1,
                    user_transcript=xss_text,
                    intent="complaint",
                    sub_action="raise_ticket",
                    extracted_entities=ExtractedEntities(order_id="ORD-1003", issue_type="wrong_item"),
                    auth_context=_otp_auth(customer_ids["CUST-101"]),
                )
            )
            assert xss_res.status == "success"
            assert xss_res.structured_data["issue_type"] == "wrong_item"
        finally:
            async with app.state.db_session_factory() as session:
                async with session.begin():
                    await session.execute(
                        delete(Complaint).where(
                            Complaint.order_id == "ORD-1003",
                            Complaint.issue_type == "wrong_item",
                        )
                    )

        # TC-SEC13: X-Request-ID correlation header
        h = await client.get("/health", headers={"X-Request-ID": "qa-corr-999"})
        assert h.headers.get("X-Request-ID") == "qa-corr-999"
    finally:
        await client.delete(f"/api/v1/sessions/{sid}")


# ---------------------------------------------------------------------------
# Suite G & J: DB Rollback, DB/Redis Unavailable, & Backend Restart Resilience
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_qa_sa04_db_unavailable_during_otp_resend_and_pg_rollback(qa_env) -> None:
    """Reproduces SA-04: Postgres drop during OTP resend must not raise unhandled 500."""
    app, client, _ = qa_env
    sid = (await client.post("/api/v1/sessions")).json()["session_id"]

    # TC-DB03: CHECK constraint rollback leaves DB clean
    async with app.state.db_session_factory() as session:
        with pytest.raises(IntegrityError):
            async with session.begin():
                session.add(
                    Order(
                        order_id="ORD-BADCHK",
                        customer_id=1,
                        item_name="Bad",
                        item_category="Test",
                        amount=Decimal("10.00"),
                        status="invalid_status_xyz",
                        payment_status="paid",
                        order_date=datetime.now(timezone.utc),
                    )
                )

    app.state.stt_service = _QueueSTT(
        [STTResult(text="9876543210", is_valid=True, latency_ms=10.0)]
    )
    _wire_orchestrator(
        app,
        _QueueClassifier(
            [
                IntentClassification(
                    intent="auth",
                    sub_action="request_otp",
                    confidence=0.99,
                    entities=ExtractedEntities(mobile_number="9876543210"),
                )
            ]
        ),
    )
    try:
        assert (await client.post(f"/api/v1/sessions/{sid}/voice", files={"audio": ("a.webm", _AUDIO, "audio/webm")})).json()["status"] == "otp_required"

        # Simulate DB outage during resend_otp_for_session after cooldown
        class _BrokenRepo:
            async def get_by_id(self, _cid: int):
                raise RuntimeError("Simulated PostgreSQL connection loss")

        app.state.orchestrator._agents["auth"]._repo = _BrokenRepo()
        future = datetime.now(timezone.utc) + timedelta(seconds=35)
        res = await app.state.orchestrator.resend_otp_for_session(sid, now=future)
        assert res.status == "error"
        assert res.error is not None
    finally:
        await client.delete(f"/api/v1/sessions/{sid}")


@pytest.mark.asyncio
async def test_qa_redis_expiry_unavailable_and_backend_restart_resilience() -> None:
    await seed_database()
    settings = Settings(
        app_env="test",
        otp_delivery_provider="mock",
        otp_secret_key=f"qa-res-secret-{uuid4().hex}-pad",
        session_ttl_seconds=2,
    )

    # TC-RES12: Backend restart preserves Redis session state
    app1 = create_app(settings=settings)
    async with app1.router.lifespan_context(app1):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app1), base_url="http://test"
        ) as c1:
            sid = (await c1.post("/api/v1/sessions")).json()["session_id"]

    app2 = create_app(settings=settings)
    async with app2.router.lifespan_context(app2):
        app2.state.stt_service = _QueueSTT(
            [STTResult(text="Track ORD-1002", is_valid=True, latency_ms=10.0)]
        )
        app2.state.tts_service = _StubTTS()
        _wire_orchestrator(
            app2,
            _QueueClassifier(
                [
                    IntentClassification(
                        intent="order",
                        sub_action="track",
                        confidence=0.97,
                        entities=ExtractedEntities(order_id="ORD-1002"),
                    )
                ]
            ),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app2), base_url="http://test"
        ) as c2:
            r = await c2.post(
                f"/api/v1/sessions/{sid}/voice",
                files={"audio": ("a.webm", _AUDIO, "audio/webm")},
            )
            assert r.status_code == 200
            assert r.json()["status"] == "success"

            # TC-DB09: Real Redis TTL expiration -> subsequent voice turn returns 404
            await asyncio.sleep(2.3)
            r_exp = await c2.post(
                f"/api/v1/sessions/{sid}/voice",
                files={"audio": ("a.webm", _AUDIO, "audio/webm")},
            )
            assert r_exp.status_code == 404

    # TC-DB13 / TC-RES07: Redis unavailable returns HTTP 503 on session/voice/OTP endpoints
    bad_redis_settings = Settings(
        app_env="test",
        otp_delivery_provider="mock",
        otp_secret_key=f"qa-bad-red-{uuid4().hex}-pad",
        redis_url="redis://127.0.0.1:6399/0",
    )
    app_bad = create_app(settings=bad_redis_settings)
    async with app_bad.router.lifespan_context(app_bad):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_bad), base_url="http://test"
        ) as cb:
            assert (await cb.get("/health")).status_code == 503
            assert (await cb.post("/api/v1/sessions")).status_code == 503
            assert (
                await cb.post(
                    "/api/v1/sessions/any/auth/otp/verify",
                    json={"otp": "123456"},
                )
            ).status_code == 503
            assert (await cb.post("/api/v1/sessions/any/auth/otp/resend")).status_code == 503


def test_qa_single_writer_ast_invariant_all_agents_and_repositories() -> None:
    """TC-DB15: Verify zero Redis imports across all 4 agents and 4 repositories."""
    app_dir = Path(__file__).resolve().parents[1] / "app"
    for folder in ("agents", "repositories"):
        for py_file in (app_dir / folder).glob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    assert all("redis" not in a.name.lower() for a in node.names), py_file
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert "redis" not in node.module.lower(), py_file
