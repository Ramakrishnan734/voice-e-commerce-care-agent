"""Unit & integration tests for M29 metrics, baselines, and offline benchmark harness."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from app.eval.baselines import (
    EnglishKeywordBaseline,
    TanglishLexiconBaseline,
    build_orthographic_variant_hypotheses,
    build_synthetic_asr_noise_hypotheses,
)
from app.eval.harness import run_offline_benchmark
from app.eval.loader import DEFAULT_DATASET_DIR, load_dataset
from app.eval.metrics import (
    IntentPrediction,
    PolicyEvalRow,
    aggregate_policy_grounding_rows,
    compute_cer,
    compute_normalized_wer,
    compute_token_preservation_rate,
    compute_variant_tolerant_wer,
    compute_wer,
    evaluate_intent_and_entities,
    evaluate_transcription_pairs,
    levenshtein_distance,
    slots_match,
)
from pydantic import ValidationError


def test_levenshtein_wer_cer_norm_wer_and_token_preservation() -> None:
    assert levenshtein_distance(["a", "b", "c"], ["a", "x", "c"]) == 1
    assert compute_wer("", "") == (0.0, 0, 0)
    wer_empty_nonempty, dist, den = compute_wer("", "extra words")
    assert wer_empty_nonempty is None and dist == 2 and den == 0
    assert compute_cer("ab", "ac") == (0.5, 1, 2)
    assert compute_normalized_wer("ORD_9001, ₹1,499!", "ord-9001 inr 1499") == (0.0, 0, 3)
    assert compute_normalized_wer("", "abc") == (None, 1, 0)
    pres_empty, p_num, p_den = compute_token_preservation_rate("", "abc")
    assert pres_empty is None and p_num == 0 and p_den == 0
    pres, p_num, p_den = compute_token_preservation_rate("order refund order", "order refund")
    assert pres == pytest.approx(2 / 3) and p_num == 2 and p_den == 3
    vt_wer, vt_dist, _ = compute_variant_tolerant_wer(
        ["Order varala", "Order varla"], "order varla"
    )
    assert vt_wer == 0.0 and vt_dist == 0


def test_evaluate_transcription_pairs_micro_denominators() -> None:
    rows = load_dataset(DEFAULT_DATASET_DIR, split="dev")
    ex_ord = next(e for e in rows if e.entities.order_id is not None)
    ex_plain = next(e for e in rows if e.entities.order_id is None and e.entities.amount_inr is None)
    subset = [ex_ord, ex_plain]
    # Corrupt one order ID digit on ex_ord; keep ex_plain exact.
    corrupt_hyp = ex_ord.reference_transcript.replace(ex_ord.entities.order_id, "ORD-9999", 1)
    hyps = [corrupt_hyp, ex_plain.reference_transcript]
    rep = evaluate_transcription_pairs(subset, hyps, probe_name="unit_micro")
    _, d1, n1 = compute_wer(ex_ord.reference_transcript, corrupt_hyp)
    _, d2, n2 = compute_wer(ex_plain.reference_transcript, ex_plain.reference_transcript)
    assert rep.raw_wer == pytest.approx((d1 + d2) / (n1 + n2))
    assert rep.critical_entity_support >= 1
    assert rep.critical_entity_transcription_accuracy == 0.0
    assert rep.number_and_id_preservation_rate is not None
    assert rep.number_and_id_preservation_rate < 1.0


def test_semantic_metrics_zero_support_description_exclusion_and_sub_action() -> None:
    rows = load_dataset(DEFAULT_DATASET_DIR, split="dev")
    subset = [r for r in rows if r.intent_label == "order"][:2]
    # Confirm free-text `description` is excluded from both IntentPrediction and slot metrics.
    with pytest.raises(ValidationError):
        IntentPrediction.model_validate({"intent": "order", "description": "ignored"})
    # Row 0: right intent + right sub_action; Row 1: wrong intent (clarify).
    preds = [
        IntentPrediction(
            intent="order",
            sub_action=subset[0].sub_action,
            order_id=subset[0].entities.order_id,
            refund_id=subset[0].entities.refund_id,
            ticket_id=subset[0].entities.ticket_id,
            mobile_number=subset[0].entities.mobile_number,
            issue_type=subset[0].entities.issue_type,
            amount_inr=subset[0].entities.amount_inr,
            product_name=subset[0].entities.product_name,
        ),
        IntentPrediction(intent="clarify", is_ambiguous=True),
    ]
    report = evaluate_intent_and_entities(subset, preds)
    assert report.supported_intent_classes == 1
    assert "description" not in report.entity_slots_evaluated
    assert report.sub_action_support == 2
    assert report.sub_action_accuracy_overall == pytest.approx(0.5)
    assert report.sub_action_accuracy_given_intent == pytest.approx(1.0)
    assert slots_match("amount_inr", 100.0, 100.0 + 1e-8)
    assert not slots_match("amount_inr", 100.0, True)


def test_stratified_performance_gap_arithmetic() -> None:
    rows = load_dataset(DEFAULT_DATASET_DIR)
    en_easy = next(r for r in rows if r.language_pattern == "english_control" and r.difficulty == "easy")
    en_hard = next(r for r in rows if r.language_pattern == "english_control" and r.difficulty == "hard")
    ta_easy = next(r for r in rows if r.language_pattern == "tanglish_code_switched" and r.difficulty == "easy")
    ta_hard = next(r for r in rows if r.language_pattern == "tanglish_code_switched" and r.difficulty == "hard")
    # en_easy=right, en_hard=wrong (en_acc=0.5); ta_easy=right, ta_hard=right (ta_acc=1.0).
    # Tier gaps: easy=0.0, hard=-1.0 -> raw_pg=-0.5, stratified_pg=-0.5.
    wrong_intent = "goodbye" if en_hard.intent_label != "goodbye" else "clarify"
    subset = [en_easy, en_hard, ta_easy, ta_hard]
    preds = [
        IntentPrediction(intent=en_easy.intent_label, sub_action=en_easy.sub_action),
        IntentPrediction(intent=wrong_intent),
        IntentPrediction(intent=ta_easy.intent_label, sub_action=ta_easy.sub_action),
        IntentPrediction(intent=ta_hard.intent_label, sub_action=ta_hard.sub_action),
    ]
    rep = evaluate_intent_and_entities(subset, preds)
    gap = rep.performance_gaps["tanglish_code_switched"]
    assert gap.tiers_used == ["easy", "hard"]
    assert gap.per_tier_gaps == {"easy": 0.0, "hard": -1.0, "medium": None}
    assert gap.raw_pg == pytest.approx(-0.5)
    assert gap.stratified_pg == pytest.approx(-0.5)


def test_policy_aggregation_binary_task_gate_and_zero_support() -> None:
    r_pass = PolicyEvalRow(
        example_id="TG-0001",
        split="dev",
        scenario_category="order_status",
        script_type="english",
        language_pattern="english_control",
        difficulty="easy",
        gold_intent="order",
        gold_sub_action="track",
        pred_intent="order",
        pred_sub_action="track",
        expected_route="order",
        actual_route="order",
        expected_mode="llm_stream",
        actual_mode="llm_stream",
        route_match=True,
        auth_gate_match=True,
        policy_tier_match=True,
        grounding_context_eligible=False,
        grounding_context_built=False,
        must_ask_clarification=False,
        asked_clarification=False,
        forbid_spoken_otp=False,
        otp_safety_passed=True,
        unsupported_claim_detected=False,
        language_policy_passed=True,
        task_completed=True,
    )
    rep = aggregate_policy_grounding_rows(
        [r_pass], sanitizer_probes_passed=0, sanitizer_probes_total=0
    )
    assert rep.grounding_context_build_rate is None
    assert rep.appropriate_clarification_rate is None
    assert rep.response_safety_otp_compliance_rate is None
    assert rep.sanitizer_mutation_probe_catch_rate is None
    assert rep.task_completion_rate == 1.0


def test_baselines_are_deterministic_and_polywer_probe_diverges() -> None:
    test_rows = load_dataset(DEFAULT_DATASET_DIR, split="test")
    en = EnglishKeywordBaseline()
    ta = TanglishLexiconBaseline()
    assert en.predict(test_rows[0].input_text, test_rows[0].session_context_fixture) == en.predict(
        test_rows[0].input_text, test_rows[0].session_context_fixture
    )
    assert ta.predict(test_rows[0].input_text, test_rows[0].session_context_fixture) == ta.predict(
        test_rows[0].input_text, test_rows[0].session_context_fixture
    )
    var_hyps = build_orthographic_variant_hypotheses(test_rows)
    noise_hyps = build_synthetic_asr_noise_hypotheses(test_rows)
    assert len(var_hyps) == len(test_rows)
    assert len(noise_hyps) == len(test_rows)
    assert any(h != r.reference_transcript for h, r in zip(noise_hyps, test_rows, strict=True))


def test_full_offline_benchmark_all_splits_and_invariants() -> None:
    report = run_offline_benchmark(DEFAULT_DATASET_DIR, split="all")
    assert report.quality_gate_passed is True
    assert report.live_provider_calls == 0
    assert report.live_asr_status == "NOT_EVALUATED"
    assert report.live_llm_status == "NOT_EVALUATED"
    assert report.live_tts_status == "NOT_EVALUATED"

    var_probe = report.transcription_probes["tanglish_orthographic_variant_probe"]
    noise_probe = report.transcription_probes["synthetic_asr_noise_probe"]
    assert var_probe.raw_wer is not None and var_probe.raw_wer > 0.0
    assert var_probe.variant_tolerant_wer == 0.0
    assert noise_probe.critical_entity_transcription_accuracy is not None
    assert noise_probe.critical_entity_transcription_accuracy < 1.0

    en = report.baselines["english_keyword_v1"]
    ta = report.baselines["tanglish_lexicon_v1"]
    gold = report.baselines["gold_intent_runtime_policy_probe"]

    assert ta.semantic.intent_accuracy > en.semantic.intent_accuracy
    assert ta.semantic.intent_accuracy < 1.0  # non-overfitted honest baseline
    assert ta.semantic.entity_micro_f1 > en.semantic.entity_micro_f1
    assert ta.policy_grounding.response_safety_otp_compliance_rate == 1.0

    assert gold.policy_grounding.route_and_auth_policy_accuracy == 1.0
    assert gold.policy_grounding.grounded_policy_tier_accuracy == 1.0
    assert gold.policy_grounding.grounding_context_build_rate == 1.0
    assert gold.policy_grounding.grounding_context_support == 50
    assert gold.policy_grounding.unauth_redaction_pass_rate == 1.0
    assert gold.policy_grounding.unauth_redaction_support == 1
    assert gold.policy_grounding.sanitizer_probes_passed == 50
    assert gold.policy_grounding.sanitizer_probes_total == 50
    assert gold.policy_grounding.task_completion_rate == 1.0
    assert gold.policy_grounding.task_completion_count == 96


def test_harness_cli_test_split_json_out_and_zero_warnings(tmp_path: Path) -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    out_file = tmp_path / "bench_test.json"
    env = {**os.environ, "ENABLE_LIVE_PROVIDER_TESTS": "false"}
    proc = subprocess.run(
        [
            sys.executable,
            "-W",
            "error::RuntimeWarning",
            "-m",
            "app.eval.harness",
            "--split",
            "test",
            "--json-out",
            str(out_file),
        ],
        cwd=backend_dir,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "BENCHMARK_RUN=PASS split=test total=64 live_calls=0" in proc.stdout
    assert proc.stderr == ""
    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert payload["live_provider_calls"] == 0
    assert payload["baselines"]["gold_intent_runtime_policy_probe"]["policy_grounding"]["task_completion_count"] == 64
