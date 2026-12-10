"""Pure-LLM intent classifier and entity extractor powered by Groq."""

from abc import ABC, abstractmethod
import json
import logging
from typing import Literal, Optional

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.contracts.agent_contracts import ExtractedEntities
from app.contracts.session_contracts import SessionState

logger = logging.getLogger(__name__)

IntentType = Literal[
    "auth",
    "order",
    "complaint",
    "refund",
    "clarify",
    "out_of_scope",
    "goodbye",
]

_CLASSIFIER_SYSTEM_PROMPT = """You are the intent router for an e-commerce voice customer care system.
Classify the customer's latest utterance using ONLY the utterance and session context.
Respond with a single valid JSON object matching this exact schema:
{
  "intent": "auth | order | complaint | refund | clarify | out_of_scope | goodbye",
  "sub_action": "string or null",
  "confidence": 0.0 to 1.0,
  "entities": {
    "order_id": "string or null (e.g. ORD-1001)",
    "mobile_number": "string or null (spoken digits)",
    "issue_type": "damaged_item | wrong_item | missing_item | defective | other | null",
    "description": "string or null",
    "refund_id": "string or null (e.g. REF-5001)",
    "ticket_id": "string or null (e.g. CMP-1001)"
  },
  "is_ambiguous": true or false,
  "candidate_intents": ["list of possible intents if ambiguous"],
  "clarification_question": "short polite question if clarify/ambiguous, else null",
  "reasoning": "brief 1-sentence justification"
}

Allowed sub_action values by intent:
- auth: "request_otp"
- order: "track", "list", "cancel", "return"
- complaint: "raise_ticket", "ticket_status"
- refund: "check_status", "escalate"
- clarify / out_of_scope / goodbye: null

Context resolution rules:
- If pending_intent is set and the user provides a 10-digit mobile number, classify as intent="auth", sub_action="request_otp".
- Never ask the customer to speak a verification code or OTP; OTP verification happens strictly via the on-screen keypad.
- If the user says "it", "that order", or "the same order", resolve order_id from last_order_id if present.
- If the request is unrelated to e-commerce orders, complaints, refunds, or account verification (e.g. weather, jokes), use intent="out_of_scope".
- If the user is ending the call (e.g. "bye", "that's all, thank you"), use intent="goodbye".
- If the request is vague (e.g. "I need help"), use intent="clarify", is_ambiguous=true, and provide a concise clarification_question.
"""

_JSON_REPAIR_SYSTEM_PROMPT = """You repair malformed JSON into a valid IntentClassification JSON object.
Return ONLY a valid JSON object with keys:
intent, sub_action, confidence, entities (order_id, mobile_number, issue_type, description, refund_id, ticket_id),
is_ambiguous, candidate_intents, clarification_question, reasoning."""


class IntentClassification(BaseModel):
    """Structured routing output produced by the pure-LLM intent classifier."""

    intent: IntentType
    sub_action: Optional[str] = None
    confidence: float = Field(ge=0.0, le=1.0)
    entities: ExtractedEntities = Field(default_factory=ExtractedEntities)
    is_ambiguous: bool = False
    candidate_intents: list[str] = Field(default_factory=list)
    clarification_question: Optional[str] = None
    reasoning: str = ""


class IntentClassifier(ABC):
    """Abstract interface for LLM-based intent classification."""

    @abstractmethod
    async def classify(self, transcript: str, session_state: SessionState) -> IntentClassification:
        """Classify a user transcript given the current `SessionState`."""


def _fallback_classification(reason: str) -> IntentClassification:
    return IntentClassification(
        intent="clarify",
        sub_action=None,
        confidence=0.0,
        is_ambiguous=True,
        candidate_intents=[],
        clarification_question=(
            "I had a quick hiccup understanding that. Could you please repeat how I can help "
            "with your order, complaint, or refund?"
        ),
        reasoning=reason,
    )


class GroqIntentClassifier(IntentClassifier):
    """Pure-LLM intent classifier using Groq Chat Completions with 1-retry JSON repair."""

    def __init__(
        self,
        *,
        api_key: Optional[str],
        model: str = "qwen/qwen3.8-27b",
        base_url: str = "https://api.groq.com/openai/v1",
        timeout_seconds: float = 3.0,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._http_client = http_client

    @staticmethod
    def _build_user_prompt(transcript: str, session_state: SessionState) -> str:
        history_lines = [
            f"{turn.role}: {turn.content}" for turn in session_state.conversation_history[-6:]
        ]
        context_summary = {
            "is_authenticated": session_state.auth.is_valid_otp_session(),
            "auth_stage": session_state.auth.auth_stage,
            "last_order_id": session_state.context.last_order_id,
            "last_ticket_id": session_state.context.last_ticket_id,
            "last_refund_id": session_state.context.last_refund_id,
            "pending_intent": session_state.context.pending_intent,
            "pending_sub_action": session_state.context.pending_sub_action,
            "recent_history": history_lines,
        }
        return (
            f"Session context:\n{json.dumps(context_summary, ensure_ascii=False)}\n\n"
            f"Latest customer utterance:\n{transcript}"
        )

    async def _call_groq_json(self, system_prompt: str, user_prompt: str) -> str:
        url = f"{self._base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self._api_key}"}
        body = {
            "model": self._model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if self._http_client is not None:
            response = await self._http_client.post(
                url,
                headers=headers,
                json=body,
                timeout=self._timeout_seconds,
            )
        else:
            async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
                response = await client.post(url, headers=headers, json=body)

        response.raise_for_status()
        payload = response.json()
        return str(payload["choices"][0]["message"]["content"])

    async def classify(self, transcript: str, session_state: SessionState) -> IntentClassification:
        """Classify transcript via Groq LLM, retrying once on malformed JSON."""
        if not self._api_key or self._api_key == "your_groq_api_key_here":
            logger.warning(
                "GROQ_API_KEY not configured for intent classifier",
                extra={"event": "orchestrator.classification_failed", "data": {"code": "missing_key"}},
            )
            return _fallback_classification("groq_api_key_missing")

        user_prompt = self._build_user_prompt(transcript, session_state)
        try:
            raw_content = await self._call_groq_json(_CLASSIFIER_SYSTEM_PROMPT, user_prompt)
        except Exception as exc:
            logger.warning(
                "Groq intent classification request failed",
                extra={
                    "event": "orchestrator.classification_failed",
                    "data": {"code": "llm_request_error", "error": str(exc)},
                },
            )
            return _fallback_classification("llm_request_error")

        try:
            return IntentClassification.model_validate_json(raw_content)
        except (ValidationError, ValueError) as first_err:
            logger.info(
                "Groq returned malformed intent JSON; attempting single repair retry",
                extra={"event": "orchestrator.json_repair_retry"},
            )
            repair_prompt = (
                f"Invalid JSON response:\n{raw_content}\n\n"
                f"Validation error:\n{first_err}\n\n"
                f"Original customer utterance:\n{transcript}\n\n"
                "Return corrected JSON only."
            )
            try:
                repaired_content = await self._call_groq_json(
                    _JSON_REPAIR_SYSTEM_PROMPT, repair_prompt
                )
                return IntentClassification.model_validate_json(repaired_content)
            except Exception as second_err:
                logger.warning(
                    "Groq intent JSON repair failed; routing to clarify fallback",
                    extra={
                        "event": "orchestrator.classification_failed",
                        "data": {"code": "json_repair_failed", "error": str(second_err)},
                    },
                )
                return _fallback_classification("json_repair_failed")
