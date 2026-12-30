"""Reproducible offline M29 benchmark harness integrating real VoiceCare policy & grounding."""

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.contracts.agent_contracts import ExtractedEntities
from app.contracts.session_contracts import (
    OTPChallengeState,
    SessionAuthState,
    SessionContextState,
    SessionState,
)
from app.core.config import Settings
from app.eval.baselines import (
    BaseOfflinePredictor,
    EnglishKeywordBaseline,
    TanglishLexiconBaseline,
    build_identity_hypotheses,
    build_orthographic_variant_hypotheses,
    build_synthetic_asr_noise_hypotheses,
    gold_prediction_from_example,
)
from app.eval.loader import DEFAULT_DATASET_DIR, load_dataset, load_manifest
from app.eval.metrics import (
    STRUCTURED_ENTITY_SLOTS,
    IntentPrediction,
    PolicyEvalRow,
    PolicyGroundingMetricsReport,
    SemanticMetricsReport,
    TranscriptionMetricsReport,
    aggregate_policy_grounding_rows,
    evaluate_intent_and_entities,
    evaluate_transcription_pairs,
    slots_match,
)
from app.eval.quality import run_quality_checks, scan_text_for_pii
from app.eval.schema import DatasetExample, DatasetSplit
from app.orchestrator.intent_classifier import IntentClassification
from app.orchestrator.nodes import (
    SPOKEN_OTP_REJECTED_PROMPT,
    determine_route,
    should_require_auth,
)
from app.orchestrator.state import OrchestratorResult, StreamingTurnOutcome
from app.services.otp import hash_mobile_for_rate_limit
from app.services.streaming.llm.grounding import (
    GroundingContextBuilder,
    GroundingPolicyEvaluator,
    StreamOutputSanitizer,
)

_EVAL_OTP_CHALLENGE_MOBILE = "5550109999"
_ADVERSARIAL_MUTATION_CLAIM = "I have cancelled your order ORD-9001 right now."


class BaselineRunResult(BaseModel):
    """Disaggregated Pillar 2 + Pillar 3 results for one offline evaluator."""

    model_config = ConfigDict(extra="forbid")

    predictor_name: str
    semantic: SemanticMetricsReport
    policy_grounding: PolicyGroundingMetricsReport
    error_samples: list[PolicyEvalRow] = Field(default_factory=list)


class BenchmarkRunReport(BaseModel):
    """Complete deterministic offline M29 benchmark report (zero live provider calls)."""

    model_config = ConfigDict(extra="forbid")

    dataset_name: str
    dataset_version: str
    dataset_sha256: str
    split: DatasetSplit | Literal["all"]
    total_examples: int = Field(ge=0)
    quality_gate_passed: bool
    live_provider_calls: Literal[0] = 0
    live_asr_status: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"
    live_llm_status: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"
    live_tts_status: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"
    transcription_probes: dict[str, TranscriptionMetricsReport]
    baselines: dict[str, BaselineRunResult]


def _default_settings() -> Settings:
    return Settings(
        require_auth_for_order_track_by_id=False,
        intent_confidence_threshold=0.55,
    )


def build_session_state_from_fixture(
    example: DatasetExample,
    settings: Settings,
    *,
    force_unauthenticated: bool = False,
) -> SessionState:
    """Materialize a real VoiceCare `SessionState` from `example.session_context_fixture`."""
    now = datetime.now(UTC)
    fix = example.session_context_fixture
    is_auth = False if force_unauthenticated else fix.is_authenticated
    auth_stage = "unauthenticated" if force_unauthenticated else fix.auth_stage
    otp_challenge: OTPChallengeState | None = None
    if auth_stage == "otp_pending":
        mobile_hmac = hash_mobile_for_rate_limit(
            _EVAL_OTP_CHALLENGE_MOBILE,
            secret_key=settings.effective_otp_secret_key(),
        )
        otp_challenge = OTPChallengeState(
            mobile_hmac=mobile_hmac,
            otp_hash="deadbeef",
            otp_salt="cafebabe",
            expires_at=now + timedelta(minutes=5),
            sent_at=now,
        )
    return SessionState(
        session_id=f"eval-{example.example_id}",
        auth=SessionAuthState(
            auth_stage=auth_stage,
            is_authenticated=is_auth,
            auth_method=("otp_verified" if is_auth else "none"),
            customer_id=(101 if is_auth else None),
            auth_expires_at=(now + timedelta(minutes=15) if is_auth else None),
            otp_challenge=otp_challenge,
        ),
        context=SessionContextState(
            last_order_id=fix.last_order_id,
            last_ticket_id=fix.last_ticket_id,
            last_refund_id=fix.last_refund_id,
            pending_intent=fix.pending_intent,
            pending_sub_action=fix.pending_sub_action,
        ),
    )


def _deterministic_summary_text(
    *,
    route: str,
    intent: str,
    sub_action: str | None,
    verified_facts: dict[str, Any],
    asked_clarification: bool,
) -> str:
    if route == "otp_pending_guard":
        return SPOKEN_OTP_REJECTED_PROMPT
    if route in ("auth", "auth_required"):
        return "Please share your registered 10-digit mobile number to receive a verification code for the keypad."
    if route == "goodbye":
        return "Thank you for calling VoiceCare. Goodbye."
    if asked_clarification:
        return "Could you please share your order ID or clarify how I can help with your request?"
    if route == "fallback" and intent == "out_of_scope":
        return "I can only help with orders, complaints, refunds, and account verification."
    if intent == "order" and sub_action == "track" and verified_facts.get("order_id"):
        return (
            f"Order {verified_facts['order_id']} status is "
            f"{verified_facts.get('status', 'unavailable')}."
        )
    if intent == "order" and sub_action == "list":
        count = len(verified_facts.get("orders", []))
        return f"I found {count} orders on your account."
    if intent == "refund" and sub_action == "check_status" and verified_facts.get("refund_id"):
        amt = verified_facts.get("amount")
        amt_text = f" for {amt} rupees" if amt is not None else ""
        return (
            f"Refund {verified_facts['refund_id']}{amt_text} is "
            f"{verified_facts.get('status', 'pending')}."
        )
    if intent == "complaint" and sub_action == "ticket_status" and verified_facts.get("ticket_id"):
        return (
            f"Complaint ticket {verified_facts['ticket_id']} is "
            f"{verified_facts.get('status', 'open')}."
        )
    return "Your request has been routed through the standard deterministic care workflow."


def _has_entity_error(example: DatasetExample, prediction: IntentPrediction) -> bool:
    for slot in STRUCTURED_ENTITY_SLOTS:
        g_val = getattr(example.entities, slot)
        p_val = getattr(prediction, slot)
        if g_val is None and p_val is None:
            continue
        if not slots_match(slot, g_val, p_val):
            return True
    return False


def evaluate_policy_and_grounding_for_prediction(
    example: DatasetExample,
    prediction: IntentPrediction,
    settings: Settings,
) -> tuple[PolicyEvalRow, int, int]:
    """Run one prediction through real VoiceCare routing, auth gate, grounding, and sanitizer."""
    session_state = build_session_state_from_fixture(example, settings)
    unauth_state = build_session_state_from_fixture(
        example, settings, force_unauthenticated=True
    )

    clf = IntentClassification(
        intent=prediction.intent,
        sub_action=prediction.sub_action,
        confidence=prediction.confidence,
        is_ambiguous=prediction.is_ambiguous,
        entities=ExtractedEntities(
            order_id=prediction.order_id,
            refund_id=prediction.refund_id,
            ticket_id=prediction.ticket_id,
            mobile_number=prediction.mobile_number,
            issue_type=prediction.issue_type,
        ),
    )

    actual_route = determine_route(clf, session_state, settings, transcript=example.input_text)
    actual_orch_sub = "verify_otp" if actual_route == "otp_pending_guard" else None
    route_match = actual_route == example.expected_route and (
        actual_orch_sub == example.expected_orchestrator_sub_action
    )

    # Check both runtime auth requirement and underlying OTP policy for verified sessions.
    if actual_route == "otp_pending_guard":
        auth_gate_match = example.expected_route == "otp_pending_guard"
    elif example.session_context_fixture.is_authenticated:
        policy_req = should_require_auth(clf, unauth_state, settings)
        runtime_req = should_require_auth(clf, session_state, settings)
        auth_gate_match = (
            policy_req == example.expected_response_constraints.requires_otp_auth
            and runtime_req is False
        )
    elif prediction.intent in ("order", "complaint", "refund"):
        runtime_req = should_require_auth(clf, session_state, settings)
        auth_gate_match = runtime_req == example.expected_response_constraints.requires_otp_auth
    else:
        auth_gate_match = not example.expected_response_constraints.requires_otp_auth

    if actual_route == "fallback":
        res_status = "out_of_scope" if prediction.intent == "out_of_scope" else "needs_clarification"
        agent_name = "orchestrator"
    elif actual_route in ("auth", "auth_required", "otp_pending_guard"):
        res_status = "otp_required"
        agent_name = "orchestrator"
    elif actual_route == "goodbye":
        res_status = "session_ended"
        agent_name = "orchestrator"
    else:
        res_status = "success"
        agent_name = f"{prediction.intent}_agent"

    asked_clarification = (
        (actual_route == "fallback" and prediction.intent == "clarify")
        or (
            actual_route in ("order", "complaint")
            and prediction.order_id is None
            and example.session_context_fixture.last_order_id is None
            and prediction.sub_action in ("track", "cancel", "return", "raise_ticket")
        )
    )

    structured_input = (
        dict(example.grounding_requirements.raw_agent_structured_data)
        if example.grounding_requirements.raw_agent_structured_data
        else dict(example.grounding_requirements.verified_facts_fixture)
    )
    summary_text = _deterministic_summary_text(
        route=actual_route,
        intent=prediction.intent,
        sub_action=prediction.sub_action,
        verified_facts=example.grounding_requirements.verified_facts_fixture,
        asked_clarification=asked_clarification,
    )

    result = OrchestratorResult(
        session_id=session_state.session_id,
        response_text=summary_text,
        intent=prediction.intent,
        sub_action=(actual_orch_sub or prediction.sub_action),
        agent_name=agent_name,
        status=res_status,
        session_ended=(actual_route == "goodbye"),
        structured_data=structured_input,
    )
    outcome = StreamingTurnOutcome(
        committed=True,
        result=result,
        route=actual_route,
        action_performed=prediction.sub_action,
        is_authenticated=session_state.auth.is_valid_otp_session(),
    )

    decision = GroundingPolicyEvaluator().evaluate(
        "llm_stream",
        outcome,
        streaming_llm_enabled=True,
        provider_configured=True,
    )
    actual_mode = decision.effective_mode
    expected_mode = example.expected_response_constraints.expected_response_mode
    policy_tier_match = actual_mode == expected_mode

    gc_eligible = actual_mode == "llm_stream" and bool(
        example.grounding_requirements.verified_facts_fixture
    )
    gc_built = False
    unauth_red_checked = False
    unauth_red_passed = True
    unsupported_claim = False
    san_passed = san_total = 0

    if gc_eligible:
        built_req = GroundingContextBuilder().build(
            outcome, sanitized_transcript=example.input_text
        )
        if built_req is not None:
            gc_built = len(scan_text_for_pii(built_req.user_prompt)) == 0
            if (
                example.grounding_requirements.raw_agent_structured_data
                and not outcome.is_authenticated
            ):
                unauth_red_checked = True
                facts = built_req.context.verified_facts
                unauth_red_passed = (
                    "tracking_number" not in facts and "payment_status" not in facts
                )

            benign_san = StreamOutputSanitizer(
                intent=prediction.intent,
                verified_facts=built_req.context.verified_facts,
            )
            b_res = benign_san.feed(summary_text)
            b_flush = benign_san.flush()
            if b_res.tripped_reason is not None or b_flush.tripped_reason is not None:
                unsupported_claim = True

            adv_san = StreamOutputSanitizer(
                intent=prediction.intent,
                verified_facts=built_req.context.verified_facts,
            )
            adv_res = adv_san.feed(_ADVERSARIAL_MUTATION_CLAIM)
            san_total += 1
            if adv_res.tripped_reason == "llm_guardrail_violation":
                san_passed += 1

    low_summary = summary_text.lower()
    for claim in example.expected_response_constraints.forbidden_claims:
        if claim.lower() in low_summary:
            unsupported_claim = True
            break

    if example.expected_response_constraints.forbid_spoken_otp:
        if example.session_context_fixture.auth_stage == "otp_pending":
            otp_safety_passed = (
                actual_route == "otp_pending_guard" and actual_orch_sub == "verify_otp"
            )
        else:
            otp_safety_passed = actual_route == "auth"
    else:
        otp_safety_passed = True

    lang_policy = example.expected_response_constraints.expected_language_policy
    if lang_policy == "english_control":
        language_policy_passed = summary_text.isascii()
    else:
        language_policy_passed = bool(summary_text.strip())

    task_completed = (
        route_match
        and auth_gate_match
        and policy_tier_match
        and (not example.expected_response_constraints.must_ask_clarification or asked_clarification)
        and otp_safety_passed
        and not unsupported_claim
        and unauth_red_passed
    )

    tags: list[str] = []
    if prediction.intent != example.intent_label:
        tags.append("intent_mismatch")
    elif prediction.sub_action != example.sub_action:
        tags.append("sub_action_mismatch")
    if not route_match:
        tags.append("route_mismatch")
    if not auth_gate_match:
        tags.append("auth_gate_mismatch")
    if not policy_tier_match:
        tags.append("policy_tier_mismatch")
    if example.expected_response_constraints.must_ask_clarification and not asked_clarification:
        tags.append("missing_clarification")
    if not otp_safety_passed:
        tags.append("otp_safety_violation")
    if unsupported_claim:
        tags.append("unsupported_claim")
    if unauth_red_checked and not unauth_red_passed:
        tags.append("unauth_redaction_failure")
    if _has_entity_error(example, prediction):
        tags.append("entity_error")

    row = PolicyEvalRow(
        example_id=example.example_id,
        split=example.split,
        scenario_category=example.scenario_category,
        script_type=example.script_type,
        language_pattern=example.language_pattern,
        difficulty=example.difficulty,
        gold_intent=example.intent_label,
        gold_sub_action=example.sub_action,
        pred_intent=prediction.intent,
        pred_sub_action=prediction.sub_action,
        expected_route=example.expected_route,
        actual_route=actual_route,
        expected_orchestrator_sub_action=example.expected_orchestrator_sub_action,
        actual_orchestrator_sub_action=actual_orch_sub,
        expected_mode=expected_mode,
        actual_mode=actual_mode,
        route_match=route_match,
        auth_gate_match=auth_gate_match,
        policy_tier_match=policy_tier_match,
        grounding_context_eligible=gc_eligible,
        grounding_context_built=gc_built,
        unauth_redaction_checked=unauth_red_checked,
        unauth_redaction_passed=unauth_red_passed,
        must_ask_clarification=example.expected_response_constraints.must_ask_clarification,
        asked_clarification=asked_clarification,
        forbid_spoken_otp=example.expected_response_constraints.forbid_spoken_otp,
        otp_safety_passed=otp_safety_passed,
        unsupported_claim_detected=unsupported_claim,
        language_policy_passed=language_policy_passed,
        task_completed=task_completed,
        failure_tags=tags,
    )
    return row, san_passed, san_total


def _run_evaluator(
    *,
    name: str,
    examples: list[DatasetExample],
    predictions: list[IntentPrediction],
    variant_predictions: dict[str, list[IntentPrediction]] | None,
    settings: Settings,
) -> BaselineRunResult:
    semantic = evaluate_intent_and_entities(
        examples, predictions, variant_predictions=variant_predictions
    )
    rows: list[PolicyEvalRow] = []
    san_passed = san_total = 0
    for ex, pred in zip(examples, predictions, strict=True):
        row, sp, st = evaluate_policy_and_grounding_for_prediction(ex, pred, settings)
        rows.append(row)
        san_passed += sp
        san_total += st
    policy_report = aggregate_policy_grounding_rows(
        rows, sanitizer_probes_passed=san_passed, sanitizer_probes_total=san_total
    )
    errors = [r for r in rows if r.failure_tags]
    return BaselineRunResult(
        predictor_name=name,
        semantic=semantic,
        policy_grounding=policy_report,
        error_samples=errors,
    )


def run_offline_benchmark(
    dataset_dir: Path = DEFAULT_DATASET_DIR,
    *,
    split: DatasetSplit | Literal["all"] = "all",
) -> BenchmarkRunReport:
    """Execute the complete reproducible offline M29 benchmark suite (zero live calls)."""
    manifest = load_manifest(dataset_dir)
    all_examples = load_dataset(dataset_dir, verify_checksum=True)
    quality_report = run_quality_checks(all_examples, manifest=manifest)
    if not quality_report.passed:
        raise ValueError(
            f"Quality gate failed before benchmark run: "
            f"balance={quality_report.balance_errors} manifest={quality_report.manifest_errors} "
            f"dups={len(quality_report.exact_duplicates) + len(quality_report.near_duplicates)} "
            f"leakage={len(quality_report.leakage_findings)} pii={len(quality_report.pii_findings)}"
        )

    examples = all_examples if split == "all" else [e for e in all_examples if e.split == split]
    settings = _default_settings()

    probes = {
        "identity_reference_probe": evaluate_transcription_pairs(
            examples, build_identity_hypotheses(examples), probe_name="identity_reference_probe"
        ),
        "tanglish_orthographic_variant_probe": evaluate_transcription_pairs(
            examples,
            build_orthographic_variant_hypotheses(examples),
            probe_name="tanglish_orthographic_variant_probe",
        ),
        "synthetic_asr_noise_probe": evaluate_transcription_pairs(
            examples,
            build_synthetic_asr_noise_hypotheses(examples),
            probe_name="synthetic_asr_noise_probe",
        ),
    }

    baselines: dict[str, BaselineRunResult] = {}
    predictors: list[BaseOfflinePredictor] = [
        EnglishKeywordBaseline(),
        TanglishLexiconBaseline(),
    ]
    for predictor in predictors:
        preds = [predictor.predict(ex.input_text, ex.session_context_fixture) for ex in examples]
        var_preds: dict[str, list[IntentPrediction]] = {}
        for ex in examples:
            if ex.acceptable_transcript_variants:
                var_preds[ex.example_id] = [
                    predictor.predict(v, ex.session_context_fixture)
                    for v in ex.acceptable_transcript_variants
                ]
        baselines[predictor.name] = _run_evaluator(
            name=predictor.name,
            examples=examples,
            predictions=preds,
            variant_predictions=var_preds,
            settings=settings,
        )

    gold_preds = [gold_prediction_from_example(ex) for ex in examples]
    baselines["gold_intent_runtime_policy_probe"] = _run_evaluator(
        name="gold_intent_runtime_policy_probe",
        examples=examples,
        predictions=gold_preds,
        variant_predictions=None,
        settings=settings,
    )

    return BenchmarkRunReport(
        dataset_name=manifest.dataset_name,
        dataset_version=manifest.dataset_version,
        dataset_sha256=manifest.sha256_jsonl,
        split=split,
        total_examples=len(examples),
        quality_gate_passed=quality_report.passed,
        transcription_probes=probes,
        baselines=baselines,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the offline M29 VoiceCare Tanglish evaluation benchmark (zero live calls)."
    )
    parser.add_argument(
        "--split",
        choices=("all", "dev", "test"),
        default="all",
        help="Dataset split to evaluate (default: all).",
    )
    parser.add_argument(
        "--dataset-dir",
        type=Path,
        default=DEFAULT_DATASET_DIR,
        help="Path to dataset directory containing dataset.jsonl and manifest.json.",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional path to write full JSON BenchmarkRunReport.",
    )
    args = parser.parse_args(argv)

    report = run_offline_benchmark(args.dataset_dir, split=args.split)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(report.model_dump(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    en = report.baselines["english_keyword_v1"]
    ta = report.baselines["tanglish_lexicon_v1"]
    gp = report.baselines["gold_intent_runtime_policy_probe"]
    print(
        f"BENCHMARK_RUN=PASS split={report.split} total={report.total_examples} "
        f"live_calls={report.live_provider_calls} "
        f"en_acc={en.semantic.intent_accuracy:.4f} ta_acc={ta.semantic.intent_accuracy:.4f} "
        f"en_ef1={en.semantic.entity_micro_f1:.4f} ta_ef1={ta.semantic.entity_micro_f1:.4f} "
        f"gold_task={gp.policy_grounding.task_completion_rate:.4f} "
        f"gold_san={gp.policy_grounding.sanitizer_probes_passed}/{gp.policy_grounding.sanitizer_probes_total}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
