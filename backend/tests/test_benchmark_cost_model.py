"""Unit tests for M30 verified 2026-12-31 pricing catalog and Decimal cost model."""

from __future__ import annotations

import pytest

from app.benchmark.contracts import (
    CallResult,
    CallUsageRecord,
    CostAssumptions,
    FxRateAssumption,
    ProviderTargetSpec,
    StageAttemptUsage,
    StageLatencyMs,
    UserPriceOverride,
    VolumeCostProjection,
)
from app.benchmark.cost_model import (
    DEFAULT_FX_RATE,
    compare_provider_stacks,
    estimate_costs,
    resolve_pricing_entry,
)


def _targets_full(
    *,
    stt: tuple[str, str] = ("groq", "whisper-large-v3-turbo"),
    cls: tuple[str, str] = ("groq", "qwen/qwen3.8-27b"),
    resp: tuple[str, str] = ("groq", "openai/gpt-oss-20b"),
    tts: tuple[str, str] = ("elevenlabs", "eleven_flash_v2_5"),
) -> list[ProviderTargetSpec]:
    return [
        ProviderTargetSpec(
            layer="stt",
            provider_name=stt[0],
            model_name=stt[1],
            is_mock=False,
            api_protocol="http_batch",
        ),
        ProviderTargetSpec(
            layer="llm_classifier",
            provider_name=cls[0],
            model_name=cls[1],
            is_mock=False,
            api_protocol="http_sse",
        ),
        ProviderTargetSpec(
            layer="llm_response",
            provider_name=resp[0],
            model_name=resp[1],
            is_mock=False,
            api_protocol="http_sse",
        ),
        ProviderTargetSpec(
            layer="tts",
            provider_name=tts[0],
            model_name=tts[1],
            is_mock=False,
            api_protocol="websocket",
        ),
    ]


def _make_call_with_attempts(
    idx: int,
    *,
    status: str = "success",
    audio_s: float | None = 3.0,
    cls_in: int = 200,
    cls_out: int = 25,
    resp_in: int = 500,
    resp_cached: int = 0,
    resp_out: int = 60,
    tts_chars: int = 100,
    extra_failed_stt_attempt: bool = False,
    reached_upstream: bool = True,
) -> CallResult:
    attempts = []
    if extra_failed_stt_attempt:
        attempts.append(
            StageAttemptUsage(
                layer="stt",
                attempt_index=1,
                reached_upstream=True,
                succeeded=False,
                audio_duration_seconds=audio_s,
                usage_provenance="measured_exact" if audio_s is not None else "unavailable",
            )
        )
    stt_idx = 2 if extra_failed_stt_attempt else 1
    attempts.extend(
        [
            StageAttemptUsage(
                layer="stt",
                attempt_index=stt_idx,
                reached_upstream=reached_upstream,
                succeeded=(status == "success"),
                audio_duration_seconds=audio_s,
                usage_provenance="measured_exact" if audio_s is not None else "unavailable",
            ),
            StageAttemptUsage(
                layer="llm_classifier",
                attempt_index=1,
                reached_upstream=reached_upstream,
                succeeded=(status == "success"),
                input_tokens=cls_in,
                cached_input_tokens=0,
                output_tokens=cls_out,
                usage_provenance="measured_exact",
            ),
            StageAttemptUsage(
                layer="llm_response",
                attempt_index=1,
                reached_upstream=reached_upstream,
                succeeded=(status == "success"),
                input_tokens=resp_in,
                cached_input_tokens=resp_cached,
                output_tokens=resp_out,
                usage_provenance="measured_exact",
            ),
            StageAttemptUsage(
                layer="tts",
                attempt_index=1,
                reached_upstream=reached_upstream,
                succeeded=(status == "success"),
                tts_input_chars=tts_chars,
                usage_provenance="measured_exact",
            ),
        ]
    )
    total_attempts = 2 if extra_failed_stt_attempt else 1
    return CallResult(
        call_index=idx,
        workload_item_id=f"w-{idx}",
        status=status,  # type: ignore[arg-type]
        attempts=total_attempts,
        retries=total_attempts - 1,
        error_category="transient_upstream" if status == "failed" else None,
        error_code="err" if status == "failed" else None,
        error_message="boom" if status == "failed" else None,
        provider_used={"stt": "groq"},
        latencies=StageLatencyMs(end_to_end_ms=100.0),
        usage=CallUsageRecord(
            audio_duration_seconds=audio_s,
            audio_duration_provenance="measured_exact" if audio_s is not None else "unavailable",
            classifier_input_tokens=cls_in,
            classifier_cached_input_tokens=0,
            classifier_output_tokens=cls_out,
            classifier_token_provenance="measured_exact",
            response_input_tokens=resp_in,
            response_cached_input_tokens=resp_cached,
            response_output_tokens=resp_out,
            response_token_provenance="measured_exact",
            tts_input_chars=tts_chars,
            tts_chars_provenance="measured_exact",
            request_count=len(attempts),
            attempt_records=attempts,
        ),
    )


def test_stt_per_attempt_min_billable_seconds_and_zero_audio() -> None:
    calls = [_make_call_with_attempts(i, audio_s=3.0) for i in range(50)]
    rep = estimate_costs(
        calls,
        [ProviderTargetSpec(layer="stt", provider_name="groq", model_name="whisper-large-v3-turbo", is_mock=False, api_protocol="http_batch")],
        execution_mode="offline_mock",
    )
    stt = rep.components[0]
    assert rep.estimate_completeness == "complete"
    assert stt.usage_quantity == pytest.approx(150.0)
    assert stt.billed_quantity == pytest.approx(500.0)  # 50 * max(3.0, 10.0)
    assert stt.min_billable_seconds_applied is True
    assert stt.cost_usd == pytest.approx((500.0 / 3600.0) * 0.04, rel=1e-9)
    assert rep.local_execution_api_cost_usd == 0.0

    # Zero-audio attempt contributes $0.00 (never billed min_billable_seconds!).
    zero_calls = [_make_call_with_attempts(0, audio_s=0.0)]
    zero_rep = estimate_costs(
        zero_calls,
        [ProviderTargetSpec(layer="stt", provider_name="groq", model_name="whisper-large-v3-turbo", is_mock=False, api_protocol="http_batch")],
        execution_mode="offline_mock",
    )
    assert zero_rep.components[0].billed_quantity == 0.0
    assert zero_rep.components[0].cost_usd == 0.0
    assert zero_rep.components[0].min_billable_seconds_applied is False


def test_stt_missing_duration_and_round_seconds_up() -> None:
    calls = [_make_call_with_attempts(0, audio_s=None, reached_upstream=True)]
    rep = estimate_costs(
        calls,
        [ProviderTargetSpec(layer="stt", provider_name="groq", model_name="whisper-large-v3-turbo", is_mock=False, api_protocol="http_batch")],
        execution_mode="live_provider",
    )
    assert rep.local_execution_api_cost_usd is None
    assert rep.estimate_completeness == "unpriced"
    assert rep.complete_total_cost_usd is None
    assert rep.per_call_cost_usd is None
    assert any("missing audio_duration_seconds" in msg for msg in rep.limitations)

    override = UserPriceOverride(
        layer="stt",
        provider_name="sarvam",
        model_name="saaras:v4",
        currency="INR",
        unit="per_minute_audio",
        input_rate=0.60,
        min_billable_seconds=0.0,
        round_seconds_up=True,
        assumption_note="test rounding up",
    )
    rup = estimate_costs(
        [_make_call_with_attempts(0, audio_s=2.1)],
        [ProviderTargetSpec(layer="stt", provider_name="sarvam", model_name="saaras:v4", is_mock=False, api_protocol="websocket")],
        execution_mode="offline_mock",
        overrides=[override],
    )
    assert rup.assumptions.user_override_applied is True
    assert rup.components[0].billed_quantity == pytest.approx(3.0)
    assert rup.components[0].native_cost == pytest.approx((3.0 / 60.0) * 0.60)
    assert rup.components[0].cost_usd == pytest.approx(((3.0 / 60.0) * 0.60) / 94.0, rel=1e-9)


def test_gemini_and_sarvam_effective_date_transitions() -> None:
    e_2026, w_2026 = resolve_pricing_entry(
        "llm_response", "gemini", "gemini-3.8-flash", pricing_as_of_date="2026-12-31"
    )
    assert e_2026.input_rate == 0.75 and e_2026.output_rate == 3.75
    assert any("2027-01-01" in w for w in w_2026)

    e_2027, w_2027 = resolve_pricing_entry(
        "llm_response", "gemini", "gemini-3.8-flash", pricing_as_of_date="2027-01-01"
    )
    assert e_2027.input_rate == 1.50 and e_2027.output_rate == 7.50
    assert any("2027-01-01" in w for w in w_2027)

    s_2026, _ = resolve_pricing_entry(
        "llm_response", "sarvam", "sarvam-105b", pricing_as_of_date="2026-12-31"
    )
    assert s_2026.pricing_status == "doc_verified" and s_2026.cached_input_rate == 0.25

    s_2027, sw_2027 = resolve_pricing_entry(
        "llm_response", "sarvam", "sarvam-105b", pricing_as_of_date="2027-01-01"
    )
    assert s_2027.pricing_status == "unpriced"
    assert s_2027.input_rate is None
    assert any("expired" in w.lower() for w in sw_2027)


def test_cached_tokens_dual_llm_and_unpriced_partial_nulling() -> None:
    calls = [_make_call_with_attempts(0, resp_in=1000, resp_cached=400, resp_out=100)]
    rep = estimate_costs(
        calls,
        _targets_full(resp=("openai_compatible", "gpt-4o-mini")),
        execution_mode="offline_mock",
    )
    assert rep.estimate_completeness == "complete"
    resp_comp = [c for c in rep.components if c.layer == "llm_response"][0]
    assert resp_comp.input_billed_quantity == 1000.0
    assert resp_comp.cached_input_usage_quantity == 400.0
    expected_resp_usd = (600 / 1_000_000) * 0.15 + (400 / 1_000_000) * 0.075 + (100 / 1_000_000) * 0.60
    assert resp_comp.cost_usd == pytest.approx(expected_resp_usd, rel=1e-9)

    # Deprecated llama-3.1-8b-instant -> partial completeness & all scaled/monthly projections None.
    partial_rep = estimate_costs(
        calls,
        _targets_full(resp=("groq", "llama-3.1-8b-instant")),
        execution_mode="offline_mock",
    )
    assert partial_rep.estimate_completeness == "partial"
    assert partial_rep.complete_total_cost_usd is None
    assert partial_rep.per_call_cost_usd is None
    assert partial_rep.per_50_calls_cost_usd is None
    assert partial_rep.per_1000_calls_cost_usd is None
    assert "llm_response:groq/llama-3.1-8b-instant" in partial_rep.unpriced_components
    assert all(p.total_cost_usd is None and p.variable_cost_usd is None for p in partial_rep.monthly_projections)

    # UserPriceOverride promotes unpriced -> complete.
    override = UserPriceOverride(
        layer="llm",
        provider_name="groq",
        model_name="llama-3.1-8b-instant",
        currency="USD",
        unit="per_1m_tokens",
        input_rate=0.05,
        output_rate=0.08,
        assumption_note="historical enterprise quote",
    )
    promoted = estimate_costs(
        calls,
        _targets_full(resp=("groq", "llama-3.1-8b-instant")),
        execution_mode="offline_mock",
        overrides=[override],
    )
    assert promoted.estimate_completeness == "complete"
    assert promoted.assumptions.user_override_applied is True
    assert promoted.per_50_calls_cost_usd is not None


def test_bill_failed_attempts_billed_call_count_zero_and_credits() -> None:
    calls = [
        _make_call_with_attempts(0, status="success", extra_failed_stt_attempt=True),
        _make_call_with_attempts(1, status="failed"),
    ]
    opt = estimate_costs(
        calls,
        _targets_full(),
        execution_mode="offline_mock",
        assumptions=CostAssumptions(
            pricing_stack_name="opt",
            fx_rate=DEFAULT_FX_RATE,
            turns_per_call=1,
            bill_failed_attempts=False,
            monthly_call_volumes=[1000],
            fixed_monthly_fee_usd=10.0,
            included_monthly_credits_usd=0.5,
        ),
    )
    cons = estimate_costs(
        calls,
        _targets_full(),
        execution_mode="offline_mock",
        assumptions=CostAssumptions(
            pricing_stack_name="cons",
            fx_rate=DEFAULT_FX_RATE,
            turns_per_call=1,
            bill_failed_attempts=True,
            monthly_call_volumes=[1000],
            fixed_monthly_fee_usd=10.0,
            included_monthly_credits_usd=0.5,
        ),
    )
    assert opt.billed_call_count == 1
    assert cons.billed_call_count == 2
    assert cons.complete_total_cost_usd is not None and opt.complete_total_cost_usd is not None
    assert cons.complete_total_cost_usd > opt.complete_total_cost_usd
    assert any("bill_failed_attempts" in msg for msg in opt.limitations)
    proj = opt.monthly_projections[0]
    assert proj.variable_cost_usd is not None
    assert proj.total_cost_usd == pytest.approx(10.0 + max(0.0, proj.variable_cost_usd - 0.5))

    # billed_call_count == 0 nulls all scaled & comparison fields.
    comps = compare_provider_stacks(
        [_make_call_with_attempts(0, status="failed")],
        _targets_full(),
        execution_mode="offline_mock",
        bill_failed_attempts=False,
    )
    assert all(c.billed_call_count == 0 and c.per_call_cost_usd is None for c in comps)

    # Projection rejects non-null total when incomplete.
    with pytest.raises(Exception):
        VolumeCostProjection(
            volume_label="1k",
            call_count=1000,
            turns_per_call=1,
            variable_cost_usd=1.0,
            fixed_monthly_fee_usd=5.0,
            included_monthly_credits_usd=0.0,
            total_cost_usd=6.0,
            estimate_completeness="partial",
        )
    assert FxRateAssumption(inr_per_usd=94.0, source_label="s", retrieved_date="2026-12-31").is_assumption is True


def test_wave6_cost_model_rounding_missing_offline_stt_per_request_decimal_and_live_mixed() -> None:
    from decimal import Decimal

    # M30-P9-L3: min_billable_seconds=0.0 with round_seconds_up=True MUST NOT set min_billable_seconds_applied.
    rup_override = UserPriceOverride(
        layer="stt",
        provider_name="sarvam",
        model_name="saaras:v4",
        currency="INR",
        unit="per_minute_audio",
        input_rate=0.60,
        min_billable_seconds=0.0,
        round_seconds_up=True,
        assumption_note="rounding only",
    )
    rup_rep = estimate_costs(
        [_make_call_with_attempts(0, audio_s=2.1)],
        [ProviderTargetSpec(layer="stt", provider_name="sarvam", model_name="saaras:v4", is_mock=False, api_protocol="websocket")],
        execution_mode="offline_mock",
        overrides=[rup_override],
    )
    assert rup_rep.components[0].billed_quantity == pytest.approx(3.0)
    assert rup_rep.components[0].min_billable_seconds_applied is False

    # M30-P9-L4a: offline STT billable attempt with audio_duration_seconds=None -> unavailable (not $0.00).
    offline_missing = _make_call_with_attempts(0, audio_s=None, reached_upstream=False)
    # Build an explicit attempt whose provenance != 'unavailable' and audio_duration_seconds is None.
    offline_missing_call = offline_missing.model_copy(
        update={
            "status": "failed",
            "error_category": "transient_upstream",
            "error_code": "err",
            "error_message": "boom",
            "usage": offline_missing.usage.model_copy(
                update={
                    "request_count": 1,
                    "attempt_records": [
                        StageAttemptUsage(
                            layer="stt",
                            attempt_index=1,
                            reached_upstream=False,
                            succeeded=False,
                            audio_duration_seconds=None,
                            usage_provenance="measured_exact",
                        )
                    ],
                }
            ),
        }
    )
    off_miss_rep = estimate_costs(
        [offline_missing_call],
        [ProviderTargetSpec(layer="stt", provider_name="groq", model_name="whisper-large-v3-turbo", is_mock=False, api_protocol="http_batch")],
        execution_mode="offline_simulated",
        assumptions=CostAssumptions(
            pricing_stack_name="cons",
            fx_rate=DEFAULT_FX_RATE,
            turns_per_call=1,
            bill_failed_attempts=True,
            monthly_call_volumes=[1000],
        ),
    )
    assert off_miss_rep.estimate_completeness == "unpriced"
    assert off_miss_rep.components[0].cost_usd is None
    assert off_miss_rep.components[0].usage_provenance == "unavailable"

    # M30-P9-L4b: per_request STT ignores skipped zero-audio attempts.
    per_req_override = UserPriceOverride(
        layer="stt",
        provider_name="groq",
        model_name="whisper-large-v3-turbo",
        currency="USD",
        unit="per_request",
        input_rate=0.05,
        assumption_note="per request test",
    )
    per_req_rep = estimate_costs(
        [_make_call_with_attempts(0, audio_s=0.0), _make_call_with_attempts(1, audio_s=2.0)],
        [ProviderTargetSpec(layer="stt", provider_name="groq", model_name="whisper-large-v3-turbo", is_mock=False, api_protocol="http_batch")],
        execution_mode="offline_mock",
        overrides=[per_req_override],
    )
    assert per_req_rep.components[0].cost_usd == pytest.approx(0.05)
    assert per_req_rep.components[0].billed_attempt_count == 1

    # M30-P9-L5: pure Decimal sum reconciliation across INR + USD components.
    dec_rep = estimate_costs(
        [_make_call_with_attempts(0, audio_s=3.0, cls_in=200, cls_out=50, resp_in=500, resp_out=100, tts_chars=120)],
        _targets_full(stt=("sarvam", "saaras:v4"), tts=("sarvam", "bulbul:v4-flash")),
        execution_mode="offline_mock",
    )
    exact_sum = (
        (Decimal("3.0") / Decimal("60") * Decimal("0.49")) / Decimal("94.0")
        + (Decimal("200") / Decimal("1000000") * Decimal("0.80") + Decimal("50") / Decimal("1000000") * Decimal("4.00"))
        + (Decimal("500") / Decimal("1000000") * Decimal("0.17") + Decimal("100") / Decimal("1000000") * Decimal("0.36"))
        + (Decimal("120") / Decimal("1000") * Decimal("2.00")) / Decimal("94.0")
    )
    assert dec_rep.complete_total_cost_usd == float(exact_sum)

    # live_provider bill_failed_attempts=True bills ONLY reached_upstream=True attempts.
    c_live = _make_call_with_attempts(0, status="failed", audio_s=3.0, reached_upstream=False)
    c_live = c_live.model_copy(
        update={
            "usage": c_live.usage.model_copy(
                update={
                    "request_count": 2,
                    "attempt_records": [
                        StageAttemptUsage(
                            layer="stt",
                            attempt_index=1,
                            reached_upstream=True,
                            succeeded=False,
                            audio_duration_seconds=3.0,
                            usage_provenance="measured_exact",
                        ),
                        StageAttemptUsage(
                            layer="stt",
                            attempt_index=2,
                            reached_upstream=False,
                            succeeded=False,
                            audio_duration_seconds=3.0,
                            usage_provenance="measured_exact",
                        ),
                    ],
                }
            )
        }
    )
    live_rep = estimate_costs(
        [c_live],
        [ProviderTargetSpec(layer="stt", provider_name="groq", model_name="whisper-large-v3-turbo", is_mock=False, api_protocol="http_batch")],
        execution_mode="live_provider",
        assumptions=CostAssumptions(
            pricing_stack_name="live_cons",
            fx_rate=DEFAULT_FX_RATE,
            turns_per_call=1,
            bill_failed_attempts=True,
            monthly_call_volumes=[1000],
        ),
    )
    assert live_rep.components[0].billed_attempt_count == 1
    assert live_rep.components[0].billed_quantity == pytest.approx(10.0)
    assert live_rep.local_execution_api_cost_usd is None
