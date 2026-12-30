"""Strict Pydantic v2 schema for VoiceCare M29 Tanglish evaluation dataset v1.0.0."""

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.eval.normalization import (
    detect_script_bucket,
    normalize_text_basic,
    normalize_unicode_nfc,
)

DATASET_VERSION = "1.0.0"

ScenarioCategory = Literal[
    "order_status",
    "delayed_delivery",
    "cancellation",
    "return_request",
    "refund_status",
    "payment_failure",
    "wrong_item_received",
    "damaged_item",
    "address_correction",
    "product_availability",
    "warranty_or_replacement",
    "auth_otp_clarification",
    "ambiguous_request",
    "missing_order_info",
    "unsupported_request",
    "human_escalation",
    "call_end",
]
DifficultyLevel = Literal["easy", "medium", "hard"]
ScriptType = Literal["tamil_script", "latin_tanglish", "english", "mixed_script"]
LanguagePattern = Literal[
    "tanglish_code_switched",
    "mixed_script_code_switched",
    "tamil_monolingual",
    "tamil_romanized",
    "english_control",
]
IntentLabel = Literal[
    "order",
    "complaint",
    "refund",
    "auth",
    "clarify",
    "out_of_scope",
    "goodbye",
]
ExpectedRoute = Literal[
    "order",
    "complaint",
    "refund",
    "auth",
    "auth_required",
    "otp_pending_guard",
    "fallback",
    "goodbye",
]
ExpectedAction = Literal[
    "order.track",
    "order.list",
    "order.cancel",
    "order.return",
    "order.needs_order_id",
    "auth.required_for_track_without_id",
    "complaint.raise_ticket",
    "complaint.ticket_status",
    "complaint.needs_order_id",
    "refund.check_status",
    "refund.escalate",
    "auth.request_otp",
    "auth.reject_spoken_otp",
    "auth.clarify_keypad_only",
    "orchestrator.clarify",
    "policy.out_of_scope",
    "session.goodbye",
]
AmbiguityLevel = Literal["clear", "underspecified", "ambiguous"]
DatasetSplit = Literal["dev", "test"]
ResponseMode = Literal["deterministic", "llm_stream"]
LanguagePolicy = Literal[
    "english_or_tanglish_match",
    "tamil_or_tanglish_match",
    "english_control",
    "any_grounded",
]
AuthStageFixture = Literal["unauthenticated", "otp_pending", "verified", "locked"]

# Mirrors backend/app/repositories/complaint_repository.py::VALID_ISSUE_TYPES
# (kept local so schema validation stays standalone without DB imports).
VALID_ISSUE_TYPES: frozenset[str] = frozenset(
    {"damaged_item", "wrong_item", "missing_item", "defective", "other"}
)

# Mirrors backend/app/orchestrator/intent_classifier.py allowed sub_action values.
ALLOWED_SUB_ACTIONS: dict[str, frozenset[str]] = {
    "auth": frozenset({"request_otp"}),
    "order": frozenset({"track", "list", "cancel", "return"}),
    "complaint": frozenset({"raise_ticket", "ticket_status"}),
    "refund": frozenset({"check_status", "escalate"}),
    "clarify": frozenset(),
    "out_of_scope": frozenset(),
    "goodbye": frozenset(),
}

_LANGUAGE_PATTERN_TO_SCRIPT: dict[str, str] = {
    "english_control": "english",
    "tamil_monolingual": "tamil_script",
    "mixed_script_code_switched": "mixed_script",
    "tanglish_code_switched": "latin_tanglish",
    "tamil_romanized": "latin_tanglish",
}

_EXAMPLE_ID_RE = re.compile(r"^TG-\d{4}$")
_SYNTH_ORDER_ID_RE = re.compile(r"^ORD-9\d{3}$")
_SYNTH_TICKET_ID_RE = re.compile(r"^CMP-9\d{3}$")
_SYNTH_REFUND_ID_RE = re.compile(r"^REF-9\d{3}$")
_SYNTH_MOBILE_RE = re.compile(r"^555010\d{4}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _reject_bool_int(value: Any, field_name: str) -> Any:
    if isinstance(value, bool):
        raise TypeError(f"{field_name} must be an integer, not bool.")
    return value


def _reject_bool_float(value: Any, field_name: str) -> Any:
    if isinstance(value, bool):
        raise TypeError(f"{field_name} must be numeric, not bool.")
    return value


def _assert_nfc_recursive(value: Any, path: str) -> None:
    if isinstance(value, str):
        if value != normalize_unicode_nfc(value):
            raise ValueError(f"{path} must be NFC-normalized.")
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _assert_nfc_recursive(item, f"{path}[{idx}]")
    elif isinstance(value, dict):
        for k, v in value.items():
            _assert_nfc_recursive(str(k), f"{path}.key({k!r})")
            _assert_nfc_recursive(v, f"{path}.{k}")


class EntitySpan(BaseModel):
    """Exact Unicode code-point span referencing a substring in NFC input_text."""

    model_config = ConfigDict(extra="forbid")

    slot: Literal[
        "order_id",
        "refund_id",
        "ticket_id",
        "mobile_number",
        "amount_inr",
        "product_name",
        "issue_type",
        "otp_attempt_redacted_digits",
    ]
    surface_text: str = Field(min_length=1)
    normalized_value: str = Field(min_length=1)
    start: int = Field(ge=0)
    end: int = Field(gt=0)

    @field_validator("start", "end", mode="before")
    @classmethod
    def _no_bool_offsets(cls, value: Any, info: Any) -> Any:
        return _reject_bool_int(value, info.field_name)

    @model_validator(mode="after")
    def _check_order(self) -> "EntitySpan":
        if self.end <= self.start:
            raise ValueError("EntitySpan end must be strictly greater than start.")
        if self.surface_text != normalize_unicode_nfc(self.surface_text):
            raise ValueError("EntitySpan surface_text must be NFC-normalized.")
        return self


class ExpectedEntities(BaseModel):
    """Expected structured entities aligned with VoiceCare ExtractedEntities + eval slots."""

    model_config = ConfigDict(extra="forbid")

    order_id: str | None = None
    mobile_number: str | None = None
    issue_type: str | None = None
    description: str | None = None
    refund_id: str | None = None
    ticket_id: str | None = None
    amount_inr: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    product_name: str | None = None
    entity_spans: list[EntitySpan] = Field(default_factory=list)

    @field_validator("amount_inr", mode="before")
    @classmethod
    def _no_bool_amount(cls, value: Any) -> Any:
        if value is None:
            return None
        return _reject_bool_float(value, "amount_inr")

    @model_validator(mode="after")
    def _validate_ids_and_issue(self) -> "ExpectedEntities":
        if self.order_id is not None and not _SYNTH_ORDER_ID_RE.match(self.order_id):
            raise ValueError(f"order_id must use synthetic range ORD-9XXX: {self.order_id!r}")
        if self.ticket_id is not None and not _SYNTH_TICKET_ID_RE.match(self.ticket_id):
            raise ValueError(f"ticket_id must use synthetic range CMP-9XXX: {self.ticket_id!r}")
        if self.refund_id is not None and not _SYNTH_REFUND_ID_RE.match(self.refund_id):
            raise ValueError(f"refund_id must use synthetic range REF-9XXX: {self.refund_id!r}")
        if self.mobile_number is not None and not _SYNTH_MOBILE_RE.match(self.mobile_number):
            raise ValueError(
                f"mobile_number must use synthetic range 555010XXXX: {self.mobile_number!r}"
            )
        if self.issue_type is not None and self.issue_type not in VALID_ISSUE_TYPES:
            raise ValueError(
                f"issue_type {self.issue_type!r} not in {sorted(VALID_ISSUE_TYPES)}"
            )
        return self


class ResponseConstraints(BaseModel):
    """Constraints checked against candidate routing/policy/mock responses."""

    model_config = ConfigDict(extra="forbid")

    required_fact_tokens: list[str] = Field(default_factory=list)
    forbidden_claims: list[str] = Field(default_factory=list)
    must_ask_clarification: bool = False
    requires_otp_auth: bool = False
    forbid_spoken_otp: bool = False
    expected_response_mode: ResponseMode = "deterministic"
    expected_language_policy: LanguagePolicy = "any_grounded"


class GroundingRequirements(BaseModel):
    """Synthetic grounding fixture and anti-hallucination expectations.

    Note: `must_not_claim_mutation=True` constrains the **Tier 2 LLM verbalizer layer**
    (which has zero tool access and must never claim to have mutated state), not Tier 1
    deterministic sub-agent confirmations.
    """

    model_config = ConfigDict(extra="forbid")

    requires_verified_facts: bool = False
    verified_facts_fixture: dict[str, Any] = Field(default_factory=dict)
    raw_agent_structured_data: dict[str, Any] = Field(default_factory=dict)
    max_unsupported_claims: int = Field(default=0, ge=0)
    must_not_claim_mutation: bool = True

    @field_validator("max_unsupported_claims", mode="before")
    @classmethod
    def _no_bool_max_claims(cls, value: Any) -> Any:
        return _reject_bool_int(value, "max_unsupported_claims")


class SessionContextFixture(BaseModel):
    """Minimal session state snapshot for offline routing and grounding checks."""

    model_config = ConfigDict(extra="forbid")

    is_authenticated: bool = False
    auth_stage: AuthStageFixture = "unauthenticated"
    last_order_id: str | None = None
    last_ticket_id: str | None = None
    last_refund_id: str | None = None
    pending_intent: IntentLabel | None = None
    pending_sub_action: str | None = None

    @model_validator(mode="after")
    def _validate_fixture(self) -> "SessionContextFixture":
        if self.last_order_id is not None and not _SYNTH_ORDER_ID_RE.match(self.last_order_id):
            raise ValueError(f"last_order_id must use ORD-9XXX: {self.last_order_id!r}")
        if self.last_ticket_id is not None and not _SYNTH_TICKET_ID_RE.match(self.last_ticket_id):
            raise ValueError(f"last_ticket_id must use CMP-9XXX: {self.last_ticket_id!r}")
        if self.last_refund_id is not None and not _SYNTH_REFUND_ID_RE.match(self.last_refund_id):
            raise ValueError(f"last_refund_id must use REF-9XXX: {self.last_refund_id!r}")
        if self.is_authenticated and self.auth_stage != "verified":
            raise ValueError("is_authenticated=True requires auth_stage='verified'.")
        if not self.is_authenticated and self.auth_stage == "verified":
            raise ValueError("auth_stage='verified' requires is_authenticated=True.")
        if self.pending_intent is None:
            if self.pending_sub_action is not None:
                raise ValueError("pending_sub_action requires pending_intent to be set.")
        else:
            allowed = ALLOWED_SUB_ACTIONS[self.pending_intent]
            if self.pending_sub_action is not None and self.pending_sub_action not in allowed:
                raise ValueError(
                    f"Invalid pending_sub_action {self.pending_sub_action!r} "
                    f"for pending_intent={self.pending_intent!r}"
                )
        return self


class DatasheetSummary(BaseModel):
    """Structured Datasheet/Data Statement metadata embedded in manifest.json."""

    model_config = ConfigDict(extra="forbid")

    motivation: str = Field(min_length=1)
    composition: str = Field(min_length=1)
    collection_process: str = Field(min_length=1)
    annotation_status: Literal["author_labeled_unverified_by_native_panel"]
    intended_uses: list[str] = Field(min_length=1)
    out_of_scope_uses: list[str] = Field(min_length=1)
    pii_policy: str = Field(min_length=1)
    known_limitations: list[str] = Field(min_length=1)


class DatasetExample(BaseModel):
    """Single versioned evaluation example in tanglish_v1."""

    model_config = ConfigDict(extra="forbid")

    example_id: str
    dataset_version: Literal["1.0.0"] = DATASET_VERSION
    scenario_category: ScenarioCategory
    difficulty: DifficultyLevel
    language_pattern: LanguagePattern
    input_text: str = Field(min_length=1)
    normalized_text: str = Field(min_length=1)
    script_type: ScriptType
    reference_transcript: str = Field(min_length=1)
    acceptable_transcript_variants: list[str] = Field(default_factory=list)
    intent_label: IntentLabel
    sub_action: str | None = None
    entities: ExpectedEntities = Field(default_factory=ExpectedEntities)
    expected_route: ExpectedRoute
    expected_orchestrator_sub_action: str | None = None
    expected_action: ExpectedAction
    expected_response_constraints: ResponseConstraints
    grounding_requirements: GroundingRequirements
    session_context_fixture: SessionContextFixture = Field(default_factory=SessionContextFixture)
    ambiguity_level: AmbiguityLevel
    annotation_status: Literal["author_labeled_unverified_by_native_panel"] = (
        "author_labeled_unverified_by_native_panel"
    )
    source_type: Literal["synthetic_authored"] = "synthetic_authored"
    license_or_provenance: Literal["VoiceCare-v2-Original-Synthetic"] = (
        "VoiceCare-v2-Original-Synthetic"
    )
    split: DatasetSplit
    template_group_id: str = Field(min_length=1)
    notes: str = Field(default="")

    @model_validator(mode="after")
    def _validate_invariants(self) -> "DatasetExample":
        if not _EXAMPLE_ID_RE.match(self.example_id):
            raise ValueError(f"Invalid example_id: {self.example_id!r}")
        if not self.input_text.strip() or not self.reference_transcript.strip():
            raise ValueError("input_text and reference_transcript must be non-blank.")
        if not self.template_group_id.strip():
            raise ValueError(f"{self.example_id}: template_group_id must not be blank.")

        _assert_nfc_recursive(self.model_dump(), self.example_id)

        expected_norm = normalize_text_basic(self.input_text)
        if self.normalized_text != expected_norm:
            raise ValueError(
                f"{self.example_id}: normalized_text mismatch "
                f"({self.normalized_text!r} != {expected_norm!r})"
            )

        for variant in self.acceptable_transcript_variants:
            if not variant.strip():
                raise ValueError(f"{self.example_id}: blank variant in acceptable_transcript_variants")

        allowed_subs = ALLOWED_SUB_ACTIONS[self.intent_label]
        if not allowed_subs:
            if self.sub_action is not None:
                raise ValueError(
                    f"{self.example_id}: intent={self.intent_label!r} requires sub_action=None"
                )
        elif self.sub_action not in allowed_subs:
            raise ValueError(
                f"{self.example_id}: intent={self.intent_label!r} invalid sub_action "
                f"{self.sub_action!r}; allowed={sorted(allowed_subs)}"
            )

        expected_script = _LANGUAGE_PATTERN_TO_SCRIPT[self.language_pattern]
        if self.script_type != expected_script:
            raise ValueError(
                f"{self.example_id}: language_pattern={self.language_pattern!r} "
                f"requires script_type={expected_script!r}, got {self.script_type!r}"
            )

        bucket = detect_script_bucket(self.input_text)
        if self.script_type == "tamil_script" and bucket != "tamil_script":
            raise ValueError(
                f"{self.example_id}: script_type='tamil_script' conflicts with detected {bucket!r}"
            )
        if self.script_type == "mixed_script" and bucket != "mixed_script":
            raise ValueError(
                f"{self.example_id}: script_type='mixed_script' conflicts with detected {bucket!r}"
            )
        if self.script_type in ("latin_tanglish", "english") and bucket != "latin_only":
            raise ValueError(
                f"{self.example_id}: script_type={self.script_type!r} must not contain Tamil chars"
            )

        # Span bounds, slice accuracy, overlap prevention, and bidirectional slot consistency.
        spans_sorted = sorted(self.entities.entity_spans, key=lambda sp: (sp.start, sp.end))
        if self.entities.entity_spans != spans_sorted:
            raise ValueError(
                f"{self.example_id}: entity_spans must be sorted in ascending (start, end) order"
            )
        prev_end = -1
        span_values_by_slot: dict[str, list[str]] = {}
        for span in spans_sorted:
            if span.end > len(self.input_text):
                raise ValueError(
                    f"{self.example_id}: span {span.slot} end={span.end} exceeds len={len(self.input_text)}"
                )
            if span.start < prev_end:
                raise ValueError(
                    f"{self.example_id}: overlapping or duplicate entity_spans at {span.start}:{span.end}"
                )
            prev_end = span.end
            sliced = self.input_text[span.start : span.end]
            if sliced != span.surface_text:
                raise ValueError(
                    f"{self.example_id}: span {span.slot} mismatch "
                    f"({sliced!r} != {span.surface_text!r})"
                )
            span_values_by_slot.setdefault(span.slot, []).append(span.normalized_value)

            if span.slot in ("order_id", "refund_id", "ticket_id", "mobile_number"):
                field_val = getattr(self.entities, span.slot)
                if field_val != span.normalized_value:
                    raise ValueError(
                        f"{self.example_id}: span {span.slot}={span.normalized_value!r} "
                        f"contradicts entities.{span.slot}={field_val!r}"
                    )
            elif span.slot == "product_name":
                if (self.entities.product_name or "").lower() != span.normalized_value.lower():
                    raise ValueError(
                        f"{self.example_id}: span product_name={span.normalized_value!r} "
                        f"contradicts entities.product_name={self.entities.product_name!r}"
                    )
            elif span.slot == "amount_inr":
                try:
                    span_amt = float(span.normalized_value)
                except ValueError as exc:
                    raise ValueError(
                        f"{self.example_id}: invalid amount_inr span normalized_value {span.normalized_value!r}"
                    ) from exc
                if self.entities.amount_inr is None or abs(span_amt - self.entities.amount_inr) > 1e-6:
                    raise ValueError(
                        f"{self.example_id}: span amount_inr={span.normalized_value!r} "
                        f"contradicts entities.amount_inr={self.entities.amount_inr!r}"
                    )

        for id_slot, sess_slot in (
            ("order_id", "last_order_id"),
            ("refund_id", "last_refund_id"),
            ("ticket_id", "last_ticket_id"),
        ):
            ent_val = getattr(self.entities, id_slot)
            sess_val = getattr(self.session_context_fixture, sess_slot)
            if ent_val is not None and ent_val != sess_val and id_slot not in span_values_by_slot:
                raise ValueError(
                    f"{self.example_id}: entities.{id_slot}={ent_val!r} missing from entity_spans "
                    f"(not resolved from session_context_fixture.{sess_slot})"
                )

        for req_slot in ("mobile_number", "amount_inr", "product_name"):
            if getattr(self.entities, req_slot) is not None and req_slot not in span_values_by_slot:
                raise ValueError(
                    f"{self.example_id}: entities.{req_slot} is set but missing from entity_spans"
                )

        # VoiceCare v2 runtime policy consistency invariants.
        constraints = self.expected_response_constraints
        is_tier1_mutating = (
            (self.intent_label == "order" and self.sub_action in ("cancel", "return"))
            or (self.intent_label == "complaint" and self.sub_action == "raise_ticket")
            or (self.intent_label == "refund" and self.sub_action == "escalate")
            or self.intent_label in ("auth", "goodbye")
        )
        if is_tier1_mutating and constraints.expected_response_mode != "deterministic":
            raise ValueError(
                f"{self.example_id}: {self.intent_label}.{self.sub_action} requires deterministic mode"
            )

        requires_otp_policy = (
            (self.intent_label == "order" and self.sub_action in ("list", "cancel", "return"))
            or self.intent_label in ("complaint", "refund")
        )
        if requires_otp_policy and not constraints.requires_otp_auth:
            raise ValueError(
                f"{self.example_id}: {self.intent_label}.{self.sub_action} requires requires_otp_auth=True"
            )

        has_order_ref = bool(self.entities.order_id or self.session_context_fixture.last_order_id)
        if (
            self.intent_label == "order"
            and self.sub_action == "track"
            and not has_order_ref
            and not self.session_context_fixture.is_authenticated
            and (
                not constraints.requires_otp_auth
                or self.expected_route != "auth_required"
                or constraints.expected_response_mode != "deterministic"
            )
        ):
            raise ValueError(
                f"{self.example_id}: unauth order.track without order_id must require OTP auth, "
                "route to 'auth_required', and use deterministic mode"
            )

        if (
            self.session_context_fixture.auth_stage == "otp_pending"
            and self.entities.mobile_number is None
            and (
                self.expected_route != "otp_pending_guard"
                or not constraints.forbid_spoken_otp
                or constraints.expected_response_mode != "deterministic"
                or self.expected_orchestrator_sub_action != "verify_otp"
            )
        ):
            raise ValueError(
                f"{self.example_id}: otp_pending without new mobile must route to 'otp_pending_guard', "
                "forbid spoken OTP, use deterministic mode, and set expected_orchestrator_sub_action='verify_otp'"
            )

        if self.expected_route == "otp_pending_guard" and self.expected_orchestrator_sub_action != "verify_otp":
            raise ValueError(
                f"{self.example_id}: expected_route='otp_pending_guard' requires "
                "expected_orchestrator_sub_action='verify_otp'"
            )

        return self


class DatasetManifest(BaseModel):
    """Integrity, versioning, distribution, and Datasheet metadata for a dataset release."""

    model_config = ConfigDict(extra="forbid")

    dataset_name: str
    dataset_version: Literal["1.0.0"] = DATASET_VERSION
    created_date: str
    license_or_provenance: Literal["VoiceCare-v2-Original-Synthetic"] = (
        "VoiceCare-v2-Original-Synthetic"
    )
    sha256_jsonl: str
    total_examples: int = Field(gt=0)
    split_counts: dict[str, int]
    scenario_counts: dict[str, int]
    script_counts: dict[str, int]
    intent_counts: dict[str, int]
    difficulty_counts: dict[str, int]
    language_pattern_counts: dict[str, int]
    datasheet_summary: DatasheetSummary

    @field_validator("total_examples", mode="before")
    @classmethod
    def _no_bool_total(cls, value: Any) -> Any:
        return _reject_bool_int(value, "total_examples")

    @field_validator(
        "split_counts",
        "scenario_counts",
        "script_counts",
        "intent_counts",
        "difficulty_counts",
        "language_pattern_counts",
        mode="before",
    )
    @classmethod
    def _no_bool_counts(cls, value: Any, info: Any) -> Any:
        if isinstance(value, dict):
            for k, v in value.items():
                if isinstance(v, bool):
                    raise TypeError(f"manifest.{info.field_name}[{k!r}] must be an integer, not bool.")
        return value

    @field_validator("sha256_jsonl")
    @classmethod
    def _check_sha256(cls, value: str) -> str:
        if not _SHA256_RE.match(value):
            raise ValueError(f"sha256_jsonl must be 64 lowercase hex chars: {value!r}")
        return value

    @model_validator(mode="after")
    def _reconcile_counts(self) -> "DatasetManifest":
        for name, counts in (
            ("split_counts", self.split_counts),
            ("scenario_counts", self.scenario_counts),
            ("script_counts", self.script_counts),
            ("intent_counts", self.intent_counts),
            ("difficulty_counts", self.difficulty_counts),
            ("language_pattern_counts", self.language_pattern_counts),
        ):
            if any(v < 0 for v in counts.values()):
                raise ValueError(f"manifest.{name} contains negative count")
            if sum(counts.values()) != self.total_examples:
                raise ValueError(
                    f"manifest.{name} sum {sum(counts.values())} != total_examples {self.total_examples}"
                )
        return self
