"""Verified 2026-12-31 pricing catalog and Decimal-precision cost modeling engine for M30."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, localcontext
import math
from typing import Optional

from app.benchmark.contracts import (
    CallResult,
    ComponentCostBreakdown,
    CostAssumptions,
    CostEstimateReport,
    EstimateCompleteness,
    ExecutionMode,
    FxRateAssumption,
    PipelineLayer,
    PricingEntry,
    PricingLayer,
    ProviderTargetSpec,
    ScenarioCostComparison,
    UsageProvenance,
    UserPriceOverride,
    VolumeCostProjection,
    validate_iso_date_str,
)

PRICING_CATALOG_VERSION = "2026-12-31.v1"
PRICING_RETRIEVED_DATE = "2026-12-31"
DEFAULT_MONTHLY_CALL_VOLUMES: tuple[int, ...] = (1_000, 10_000, 50_000, 100_000)

DEFAULT_FX_RATE = FxRateAssumption(
    inr_per_usd=94.0,
    source_label="Sarvam pricing page approx note (INR 94 = USD 1)",
    retrieved_date=PRICING_RETRIEVED_DATE,
    is_assumption=True,
)

_TAX_EXCL_NOTE = "Excludes applicable taxes/GST unless stated otherwise."

_GROQ_STT_URL = "https://console.groq.com/docs/speech-to-text"
_GROQ_MODELS_URL = "https://console.groq.com/docs/models"
_GROQ_DEPRECATIONS_URL = "https://console.groq.com/docs/deprecations"
_SARVAM_PRICING_URL = "https://docs.sarvam.ai/api/getting-started/pricing"
_OPENAI_4O_MINI_URL = "https://developers.openai.com/api/docs/models/gpt-4o-mini"
_OPENAI_PRICING_URL = "https://developers.openai.com/api/docs/pricing"
_GEMINI_PRICING_URL = "https://aistudio.google.com/docs/pricing"
_ELEVENLABS_PRICING_URL = "https://elevenlabs.io/pricing/api"

PRICING_CATALOG: tuple[PricingEntry, ...] = (
    # --- STT ---
    PricingEntry(
        pricing_id="groq-whisper-large-v3-turbo-dev",
        layer="stt",
        provider_name="groq",
        model_name="whisper-large-v3-turbo",
        tier="payg",
        pricing_status="doc_verified",
        currency="USD",
        unit="per_hour_audio",
        input_rate=0.04,
        min_billable_seconds=10.0,
        round_seconds_up=False,
        source_url=_GROQ_STT_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Min 10s billed per request; dev limits 400K ASH / 400 RPM.",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="groq-whisper-large-v3-dev",
        layer="stt",
        provider_name="groq",
        model_name="whisper-large-v3",
        tier="payg",
        pricing_status="doc_verified",
        currency="USD",
        unit="per_hour_audio",
        input_rate=0.111,
        min_billable_seconds=10.0,
        round_seconds_up=False,
        source_url=_GROQ_STT_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Min 10s billed per request; dev limits 200K ASH / 300 RPM.",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="sarvam-saaras-v4-payg",
        layer="stt",
        provider_name="sarvam",
        model_name="saaras:v4",
        tier="payg",
        pricing_status="doc_verified",
        currency="INR",
        unit="per_minute_audio",
        input_rate=0.49,
        min_billable_seconds=0.0,
        round_seconds_up=False,
        source_url=_SARVAM_PRICING_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="PAYG rate (Pro 0.45, Growth 0.41, Business 0.38 INR/min); per-second default.",
        tax_note=_TAX_EXCL_NOTE,
    ),
    # --- LLM ---
    PricingEntry(
        pricing_id="groq-qwen3-8-27b",
        layer="llm",
        provider_name="groq",
        model_name="qwen/qwen3.8-27b",
        tier="payg",
        pricing_status="doc_verified",
        currency="USD",
        unit="per_1m_tokens",
        input_rate=0.80,
        output_rate=4.00,
        source_url=_GROQ_MODELS_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Preview model; <think> tokens billed as output; 250K TPM / 1K RPM.",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="groq-gpt-oss-20b",
        layer="llm",
        provider_name="groq",
        model_name="openai/gpt-oss-20b",
        tier="payg",
        pricing_status="doc_verified",
        currency="USD",
        unit="per_1m_tokens",
        input_rate=0.17,
        output_rate=0.36,
        source_url=_GROQ_MODELS_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Official replacement for deprecated llama-3.1-8b-instant.",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="groq-gpt-oss-120b",
        layer="llm",
        provider_name="groq",
        model_name="openai/gpt-oss-120b",
        tier="payg",
        pricing_status="doc_verified",
        currency="USD",
        unit="per_1m_tokens",
        input_rate=0.33,
        output_rate=0.71,
        source_url=_GROQ_MODELS_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Production model; 250K TPM / 1K RPM.",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="groq-llama-3-1-8b-instant-unpriced",
        layer="llm",
        provider_name="groq",
        model_name="llama-3.1-8b-instant",
        tier="enterprise",
        pricing_status="unpriced",
        currency="USD",
        unit="per_1m_tokens",
        input_rate=None,
        output_rate=None,
        source_url=_GROQ_DEPRECATIONS_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Deprecated 2026-08-16 for free/dev tiers; Enterprise ContactSales (UNPRICED).",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="sarvam-105b-intro",
        layer="llm",
        provider_name="sarvam",
        model_name="sarvam-105b",
        tier="payg",
        pricing_status="doc_verified",
        currency="INR",
        unit="per_1m_tokens",
        input_rate=10.0,
        cached_input_rate=0.25,
        output_rate=25.0,
        effective_until="2026-12-31",
        source_url=_SARVAM_PRICING_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Introductory rate expiring 2026-12-31; transitions to unpriced after expiry.",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="sarvam-105b-conversations-intro",
        layer="llm",
        provider_name="sarvam",
        model_name="sarvam-105b-conversations",
        tier="payg",
        pricing_status="doc_verified",
        currency="INR",
        unit="per_1m_tokens",
        input_rate=10.0,
        cached_input_rate=0.25,
        output_rate=25.0,
        effective_until="2026-12-31",
        source_url=_SARVAM_PRICING_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Introductory rate expiring 2026-12-31; transitions to unpriced after expiry.",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="openai-compat-gpt-4o-mini",
        layer="llm",
        provider_name="openai_compatible",
        model_name="gpt-4o-mini",
        tier="payg",
        pricing_status="doc_verified",
        currency="USD",
        unit="per_1m_tokens",
        input_rate=0.15,
        cached_input_rate=0.075,
        output_rate=0.60,
        source_url=_OPENAI_4O_MINI_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Build tier snippet 5K RPM / 2M TPM; cached input $0.075/1M.",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="openai-gpt-4o-mini",
        layer="llm",
        provider_name="openai",
        model_name="gpt-4o-mini",
        tier="payg",
        pricing_status="doc_verified",
        currency="USD",
        unit="per_1m_tokens",
        input_rate=0.15,
        cached_input_rate=0.075,
        output_rate=0.60,
        source_url=_OPENAI_4O_MINI_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Build tier snippet 5K RPM / 2M TPM; cached input $0.075/1M.",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="openai-compat-gpt-6-luna",
        layer="llm",
        provider_name="openai_compatible",
        model_name="gpt-6-luna",
        tier="payg",
        pricing_status="doc_verified",
        currency="USD",
        unit="per_1m_tokens",
        input_rate=0.10,
        output_rate=0.50,
        source_url=_OPENAI_PRICING_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Economy flagship tier.",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="openai-gpt-6-luna",
        layer="llm",
        provider_name="openai",
        model_name="gpt-6-luna",
        tier="payg",
        pricing_status="doc_verified",
        currency="USD",
        unit="per_1m_tokens",
        input_rate=0.10,
        output_rate=0.50,
        source_url=_OPENAI_PRICING_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Economy flagship tier.",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="gemini-3-8-flash-2026",
        layer="llm",
        provider_name="gemini",
        model_name="gemini-3.8-flash",
        tier="payg",
        pricing_status="doc_verified",
        currency="USD",
        unit="per_1m_tokens",
        input_rate=0.75,
        output_rate=3.75,
        effective_until="2026-12-31",
        source_url=_GEMINI_PRICING_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Paid tier rate through 2026-12-31; doubles to $1.50/$7.50 on 2027-01-01. Thinking tokens billed as output.",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="gemini-3-8-flash-2027",
        layer="llm",
        provider_name="gemini",
        model_name="gemini-3.8-flash",
        tier="payg",
        pricing_status="doc_verified",
        currency="USD",
        unit="per_1m_tokens",
        input_rate=1.50,
        output_rate=7.50,
        effective_from="2027-01-01",
        source_url=_GEMINI_PRICING_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Scheduled Paid tier rate effective 2027-01-01. Thinking tokens billed as output.",
        tax_note=_TAX_EXCL_NOTE,
    ),
    # --- TTS ---
    PricingEntry(
        pricing_id="elevenlabs-flash-v2-5",
        layer="tts",
        provider_name="elevenlabs",
        model_name="eleven_flash_v2_5",
        tier="payg",
        pricing_status="doc_verified",
        currency="USD",
        unit="per_1k_chars",
        input_rate=0.04,
        source_url=_ELEVENLABS_PRICING_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Flash/Turbo marginal API rate (~$0.04/min approx.).",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="elevenlabs-multilingual-v2",
        layer="tts",
        provider_name="elevenlabs",
        model_name="eleven_multilingual_v2",
        tier="payg",
        pricing_status="doc_verified",
        currency="USD",
        unit="per_1k_chars",
        input_rate=0.08,
        source_url=_ELEVENLABS_PRICING_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="Multilingual v2 marginal API rate (~$0.08/min approx.).",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="elevenlabs-v4",
        layer="tts",
        provider_name="elevenlabs",
        model_name="eleven_v4",
        tier="payg",
        pricing_status="doc_verified",
        currency="USD",
        unit="per_1k_chars",
        input_rate=0.08,
        source_url=_ELEVENLABS_PRICING_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="v4 marginal API rate (~$0.08/min approx.).",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="sarvam-bulbul-v4-flash-payg",
        layer="tts",
        provider_name="sarvam",
        model_name="bulbul:v4-flash",
        tier="payg",
        pricing_status="doc_verified",
        currency="INR",
        unit="per_1k_chars",
        input_rate=2.00,
        source_url=_SARVAM_PRICING_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="PAYG rate (Pro 1.85, Growth 1.70, Business 1.60 INR/1K chars).",
        tax_note=_TAX_EXCL_NOTE,
    ),
    PricingEntry(
        pricing_id="sarvam-bulbul-v3-payg",
        layer="tts",
        provider_name="sarvam",
        model_name="bulbul:v3",
        tier="payg",
        pricing_status="doc_verified",
        currency="INR",
        unit="per_1k_chars",
        input_rate=3.00,
        source_url=_SARVAM_PRICING_URL,
        retrieved_date=PRICING_RETRIEVED_DATE,
        pricing_version=PRICING_CATALOG_VERSION,
        effective_note="PAYG rate per 1K chars.",
        tax_note=_TAX_EXCL_NOTE,
    ),
)

DEFAULT_COMPARISON_STACKS: dict[str, dict[PipelineLayer, tuple[str, str]]] = {
    "groq_oss_elevenlabs_flash": {
        "stt": ("groq", "whisper-large-v3-turbo"),
        "llm_classifier": ("groq", "qwen/qwen3.8-27b"),
        "llm_response": ("groq", "openai/gpt-oss-20b"),
        "tts": ("elevenlabs", "eleven_flash_v2_5"),
    },
    "groq_legacy_llama_elevenlabs_flash": {
        "stt": ("groq", "whisper-large-v3-turbo"),
        "llm_classifier": ("groq", "qwen/qwen3.8-27b"),
        "llm_response": ("groq", "llama-3.1-8b-instant"),
        "tts": ("elevenlabs", "eleven_flash_v2_5"),
    },
    "sarvam_indic_full": {
        "stt": ("sarvam", "saaras:v4"),
        "llm_classifier": ("groq", "qwen/qwen3.8-27b"),
        "llm_response": ("sarvam", "sarvam-105b"),
        "tts": ("sarvam", "bulbul:v4-flash"),
    },
    "groq_openai_gpt4o_mini_elevenlabs": {
        "stt": ("groq", "whisper-large-v3-turbo"),
        "llm_classifier": ("groq", "qwen/qwen3.8-27b"),
        "llm_response": ("openai_compatible", "gpt-4o-mini"),
        "tts": ("elevenlabs", "eleven_flash_v2_5"),
    },
    "sarvam_stt_tts_openai_gpt4o_mini": {
        "stt": ("sarvam", "saaras:v4"),
        "llm_classifier": ("groq", "qwen/qwen3.8-27b"),
        "llm_response": ("openai_compatible", "gpt-4o-mini"),
        "tts": ("sarvam", "bulbul:v4-flash"),
    },
}

_DEFAULT_UNIT_BY_LAYER: dict[PricingLayer, str] = {
    "stt": "per_minute_audio",
    "llm": "per_1m_tokens",
    "tts": "per_1k_chars",
}


def pipeline_to_pricing_layer(layer: PipelineLayer) -> PricingLayer:
    """Collapse dual LLM execution roles to the shared 'llm' catalog layer."""
    if layer in ("llm_classifier", "llm_response"):
        return "llm"
    return layer


def _default_unit(layer: PricingLayer) -> str:
    return _DEFAULT_UNIT_BY_LAYER[layer]


def resolve_pricing_entry(
    layer: PipelineLayer,
    provider_name: str,
    model_name: str,
    *,
    pricing_as_of_date: str = PRICING_RETRIEVED_DATE,
    overrides: Sequence[UserPriceOverride] = (),
) -> tuple[PricingEntry, list[str]]:
    """Resolve an active pricing entry honoring overrides, effective dates, and expiry."""
    as_of = validate_iso_date_str(pricing_as_of_date, "pricing_as_of_date")
    p_layer = pipeline_to_pricing_layer(layer)
    prov_norm = provider_name.strip().lower()
    model_norm = model_name.strip().lower()
    warnings: list[str] = []

    for ov in overrides:
        if (
            ov.layer == p_layer
            and ov.provider_name.strip().lower() == prov_norm
            and ov.model_name.strip().lower() == model_norm
        ):
            return (
                PricingEntry(
                    pricing_id=f"override-{p_layer}-{prov_norm}-{model_norm}",
                    layer=p_layer,
                    provider_name=prov_norm,
                    model_name=model_name,
                    tier="user_override",
                    pricing_status="user_supplied",
                    currency=ov.currency,
                    unit=ov.unit,
                    input_rate=ov.input_rate,
                    cached_input_rate=ov.cached_input_rate,
                    output_rate=ov.output_rate,
                    min_billable_seconds=ov.min_billable_seconds,
                    round_seconds_up=ov.round_seconds_up,
                    retrieved_date=as_of,
                    pricing_version="user-override",
                    effective_note=ov.assumption_note,
                    tax_note="User-supplied rate override.",
                ),
                warnings,
            )

    candidates = [
        entry
        for entry in PRICING_CATALOG
        if entry.layer == p_layer
        and entry.provider_name.strip().lower() == prov_norm
        and entry.model_name.strip().lower() == model_norm
    ]
    if not candidates:
        warnings.append(
            f"No catalog pricing found for {layer}:{provider_name}/{model_name}; marked unknown."
        )
        return (
            PricingEntry(
                pricing_id=f"unknown-{p_layer}-{prov_norm}-{model_norm}",
                layer=p_layer,
                provider_name=prov_norm,
                model_name=model_name,
                tier="unknown",
                pricing_status="unknown",
                currency="USD",
                unit=_default_unit(p_layer),  # type: ignore[arg-type]
                retrieved_date=PRICING_RETRIEVED_DATE,
                pricing_version=PRICING_CATALOG_VERSION,
                effective_note="Model absent from verified 2026-12-31 catalog.",
                tax_note=_TAX_EXCL_NOTE,
            ),
            warnings,
        )

    active: list[PricingEntry] = []
    for entry in candidates:
        after_start = entry.effective_from is None or as_of >= entry.effective_from
        before_end = entry.effective_until is None or as_of <= entry.effective_until
        if after_start and before_end:
            active.append(entry)

    if not active:
        first = candidates[0]
        warnings.append(
            f"Pricing expired/inactive for {layer}:{provider_name}/{model_name} "
            f"as of {as_of} (no UserPriceOverride supplied); marked unpriced."
        )
        return (
            PricingEntry(
                pricing_id=f"expired-{p_layer}-{prov_norm}-{model_norm}-{as_of}",
                layer=p_layer,
                provider_name=prov_norm,
                model_name=model_name,
                tier=first.tier,
                pricing_status="unpriced",
                currency=first.currency,
                unit=first.unit,
                source_url=first.source_url,
                retrieved_date=PRICING_RETRIEVED_DATE,
                pricing_version=PRICING_CATALOG_VERSION,
                effective_note=f"Prior rate inactive on {as_of}.",
                tax_note=_TAX_EXCL_NOTE,
            ),
            warnings,
        )

    chosen = active[0]
    if chosen.pricing_id == "gemini-3-8-flash-2026":
        warnings.append(
            "gemini-3.8-flash rate doubles from $0.75/$3.75 to $1.50/$7.50 per 1M tokens on 2027-01-01."
        )
    elif chosen.pricing_id == "gemini-3-8-flash-2027":
        warnings.append(
            f"Applied scheduled 2027-01-01+ rate ($1.50/$7.50 per 1M tokens) for gemini-3.8-flash (as_of={as_of})."
        )
    elif chosen.pricing_id in ("sarvam-105b-intro", "sarvam-105b-conversations-intro"):
        warnings.append(
            f"{chosen.model_name} uses introductory INR 10/25 rate expiring 2026-12-31 (as_of={as_of})."
        )
    elif chosen.pricing_status == "unpriced":
        warnings.append(
            f"{layer}:{provider_name}/{model_name} is unpriced ({chosen.effective_note})."
        )
    return chosen, warnings


def _to_dec(value: float | int) -> Decimal:
    return Decimal(str(value))


def _native_to_usd(native_cost: Decimal, currency: str, fx_inr_per_usd: Decimal) -> Decimal:
    if currency == "INR":
        return native_cost / fx_inr_per_usd
    return native_cost


def _billable_attempts_for_layer(
    call_results: Sequence[CallResult],
    layer: PipelineLayer,
    *,
    bill_failed_attempts: bool,
    execution_mode: ExecutionMode,
) -> tuple[list[tuple[CallResult, object]], set[int]]:
    selected: list[tuple[CallResult, object]] = []
    call_indices: set[int] = set()
    for call in call_results:
        for att in call.usage.attempt_records:
            if att.layer != layer:
                continue
            if bill_failed_attempts:
                if execution_mode == "live_provider":
                    billable = att.reached_upstream
                else:
                    billable = att.reached_upstream or att.usage_provenance != "unavailable"
                if billable:
                    selected.append((call, att))
                    call_indices.add(call.call_index)
            else:
                if call.status == "success" and att.succeeded:
                    selected.append((call, att))
                    call_indices.add(call.call_index)
    return selected, call_indices


def _estimate_single_component(
    *,
    layer: PipelineLayer,
    provider_name: str,
    model_name: str,
    call_results: Sequence[CallResult],
    entry: PricingEntry,
    bill_failed_attempts: bool,
    execution_mode: ExecutionMode,
    fx_dec: Decimal,
    entry_warnings: list[str],
) -> tuple[ComponentCostBreakdown, Optional[Decimal], set[int], list[str], bool]:
    """Compute itemized ComponentCostBreakdown using Decimal arithmetic."""
    limitations: list[str] = list(entry_warnings)
    pairs, billed_call_indices = _billable_attempts_for_layer(
        call_results,
        layer,
        bill_failed_attempts=bill_failed_attempts,
        execution_mode=execution_mode,
    )
    attempt_count = len(pairs)
    unpriced_entry = entry.pricing_status in ("unpriced", "unknown")

    if layer == "stt":
        missing_duration = False
        raw_total = Decimal("0")
        billed_total = Decimal("0")
        nonzero_stt_attempts = 0
        min_applied = False
        provenances: set[UsageProvenance] = set()
        for _, att in pairs:
            dur = att.audio_duration_seconds  # type: ignore[attr-defined]
            if dur is None:
                missing_duration = True
                limitations.append(
                    "STT billable attempt has missing audio_duration_seconds; "
                    "flagged unavailable rather than silently billed $0.00."
                )
                continue
            provenances.add(att.usage_provenance)  # type: ignore[attr-defined]
            if dur == 0.0:
                continue
            nonzero_stt_attempts += 1
            raw_s = _to_dec(math.ceil(dur)) if entry.round_seconds_up else _to_dec(dur)
            min_s = _to_dec(entry.min_billable_seconds)
            billed_s = max(raw_s, min_s)
            if billed_s > raw_s:
                min_applied = True
            raw_total += _to_dec(dur)
            billed_total += billed_s

        if missing_duration:
            prov: UsageProvenance = "unavailable"
        elif "estimated_from_text" in provenances:
            prov = "estimated_from_text"
        elif "configured_assumption" in provenances:
            prov = "configured_assumption"
        else:
            prov = "measured_exact"

        if unpriced_entry or prov == "unavailable":
            return (
                ComponentCostBreakdown(
                    layer=layer,
                    provider_name=provider_name,
                    model_name=model_name,
                    pricing_status=entry.pricing_status,
                    pricing_unit=entry.unit,
                    native_currency=entry.currency,
                    usage_quantity=None if missing_duration else float(raw_total),
                    billed_quantity=None if missing_duration else float(billed_total),
                    usage_provenance=prov,
                    billed_attempt_count=attempt_count,
                    native_cost=None,
                    cost_usd=None,
                    min_billable_seconds_applied=min_applied,
                    source_url=entry.source_url,
                    note=entry.effective_note,
                ),
                None,
                billed_call_indices,
                limitations,
                True,
            )

        assert entry.input_rate is not None
        rate = _to_dec(entry.input_rate)
        if entry.unit == "per_hour_audio":
            native_cost = (billed_total / Decimal("3600")) * rate
        elif entry.unit == "per_minute_audio":
            native_cost = (billed_total / Decimal("60")) * rate
        elif entry.unit == "per_request":
            native_cost = Decimal(nonzero_stt_attempts) * rate
        else:
            native_cost = Decimal("0")
        cost_usd = _native_to_usd(native_cost, entry.currency, fx_dec)
        return (
            ComponentCostBreakdown(
                layer=layer,
                provider_name=provider_name,
                model_name=model_name,
                pricing_status=entry.pricing_status,
                pricing_unit=entry.unit,
                native_currency=entry.currency,
                usage_quantity=float(raw_total),
                billed_quantity=float(billed_total),
                usage_provenance=prov,
                billed_attempt_count=nonzero_stt_attempts,
                native_cost=float(native_cost),
                cost_usd=float(cost_usd),
                min_billable_seconds_applied=min_applied,
                source_url=entry.source_url,
                note=entry.effective_note,
            ),
            cost_usd,
            billed_call_indices,
            limitations,
            False,
        )

    if layer in ("llm_classifier", "llm_response"):
        missing_tokens = False
        inp_total = Decimal("0")
        cached_total = Decimal("0")
        out_total = Decimal("0")
        provenances = set()
        for _, att in pairs:
            inp = att.input_tokens  # type: ignore[attr-defined]
            out = att.output_tokens  # type: ignore[attr-defined]
            cached = att.cached_input_tokens  # type: ignore[attr-defined]
            if inp is None or out is None:
                missing_tokens = True
                continue
            provenances.add(att.usage_provenance)  # type: ignore[attr-defined]
            inp_total += Decimal(inp)
            cached_total += Decimal(cached or 0)
            out_total += Decimal(out)

        if missing_tokens:
            prov = "unavailable"
        elif "estimated_from_text" in provenances:
            prov = "estimated_from_text"
        elif "configured_assumption" in provenances:
            prov = "configured_assumption"
        else:
            prov = "measured_exact"

        if prov == "estimated_from_text":
            limitations.append(
                f"{layer} uses estimated_from_text token counts; Tamil/Tanglish subword fertility "
                "and <think>/reasoning tokens may exceed English char-based estimates."
            )

        if unpriced_entry or prov == "unavailable":
            return (
                ComponentCostBreakdown(
                    layer=layer,
                    provider_name=provider_name,
                    model_name=model_name,
                    pricing_status=entry.pricing_status,
                    pricing_unit=entry.unit,
                    native_currency=entry.currency,
                    input_usage_quantity=None if missing_tokens else float(inp_total),
                    cached_input_usage_quantity=None if missing_tokens else float(cached_total),
                    output_usage_quantity=None if missing_tokens else float(out_total),
                    input_billed_quantity=None if missing_tokens else float(inp_total),
                    output_billed_quantity=None if missing_tokens else float(out_total),
                    usage_provenance=prov,
                    billed_attempt_count=attempt_count,
                    native_cost=None,
                    cost_usd=None,
                    min_billable_seconds_applied=False,
                    source_url=entry.source_url,
                    note=entry.effective_note,
                ),
                None,
                billed_call_indices,
                limitations,
                True,
            )

        assert entry.input_rate is not None
        inp_rate = _to_dec(entry.input_rate)
        cached_rate = (
            _to_dec(entry.cached_input_rate) if entry.cached_input_rate is not None else inp_rate
        )
        out_rate = _to_dec(entry.output_rate) if entry.output_rate is not None else Decimal("0")
        uncached_total = inp_total - cached_total
        million = Decimal("1000000")
        if entry.unit == "per_request":
            native_cost = Decimal(attempt_count) * inp_rate
        else:
            native_cost = (
                (uncached_total / million) * inp_rate
                + (cached_total / million) * cached_rate
                + (out_total / million) * out_rate
            )
        cost_usd = _native_to_usd(native_cost, entry.currency, fx_dec)
        return (
            ComponentCostBreakdown(
                layer=layer,
                provider_name=provider_name,
                model_name=model_name,
                pricing_status=entry.pricing_status,
                pricing_unit=entry.unit,
                native_currency=entry.currency,
                usage_quantity=float(inp_total + out_total),
                billed_quantity=float(inp_total + out_total),
                input_usage_quantity=float(inp_total),
                cached_input_usage_quantity=float(cached_total),
                output_usage_quantity=float(out_total),
                input_billed_quantity=float(inp_total),
                output_billed_quantity=float(out_total),
                usage_provenance=prov,
                billed_attempt_count=attempt_count,
                native_cost=float(native_cost),
                cost_usd=float(cost_usd),
                min_billable_seconds_applied=False,
                source_url=entry.source_url,
                note=entry.effective_note,
            ),
            cost_usd,
            billed_call_indices,
            limitations,
            False,
        )

    # TTS (per_1k_chars or per_request)
    missing_chars = False
    chars_total = Decimal("0")
    provenances = set()
    for _, att in pairs:
        ch = att.tts_input_chars  # type: ignore[attr-defined]
        if ch is None:
            missing_chars = True
            continue
        provenances.add(att.usage_provenance)  # type: ignore[attr-defined]
        chars_total += Decimal(ch)

    if missing_chars:
        prov = "unavailable"
    elif "estimated_from_text" in provenances:
        prov = "estimated_from_text"
    elif "configured_assumption" in provenances:
        prov = "configured_assumption"
    else:
        prov = "measured_exact"

    if attempt_count > 0:
        limitations.append(
            "TTS character billing uses Python Unicode code points (SentenceClauseBuffer.total_emitted_chars); "
            "vendors billing by grapheme cluster or UTF-8 bytes may differ for Tamil script."
        )

    if unpriced_entry or prov == "unavailable":
        return (
            ComponentCostBreakdown(
                layer=layer,
                provider_name=provider_name,
                model_name=model_name,
                pricing_status=entry.pricing_status,
                pricing_unit=entry.unit,
                native_currency=entry.currency,
                usage_quantity=None if missing_chars else float(chars_total),
                billed_quantity=None if missing_chars else float(chars_total),
                usage_provenance=prov,
                billed_attempt_count=attempt_count,
                native_cost=None,
                cost_usd=None,
                min_billable_seconds_applied=False,
                source_url=entry.source_url,
                note=entry.effective_note,
            ),
            None,
            billed_call_indices,
            limitations,
            True,
        )

    assert entry.input_rate is not None
    rate = _to_dec(entry.input_rate)
    if entry.unit == "per_request":
        native_cost = Decimal(attempt_count) * rate
    else:
        native_cost = (chars_total / Decimal("1000")) * rate
    cost_usd = _native_to_usd(native_cost, entry.currency, fx_dec)
    return (
        ComponentCostBreakdown(
            layer=layer,
            provider_name=provider_name,
            model_name=model_name,
            pricing_status=entry.pricing_status,
            pricing_unit=entry.unit,
            native_currency=entry.currency,
            usage_quantity=float(chars_total),
            billed_quantity=float(chars_total),
            usage_provenance=prov,
            billed_attempt_count=attempt_count,
            native_cost=float(native_cost),
            cost_usd=float(cost_usd),
            min_billable_seconds_applied=False,
            source_url=entry.source_url,
            note=entry.effective_note,
        ),
        cost_usd,
        billed_call_indices,
        limitations,
        False,
    )


def estimate_costs(
    call_results: Sequence[CallResult],
    targets: Sequence[ProviderTargetSpec],
    *,
    execution_mode: ExecutionMode,
    assumptions: Optional[CostAssumptions] = None,
    overrides: Sequence[UserPriceOverride] = (),
    target_stack_overrides: Optional[dict[PipelineLayer, tuple[str, str]]] = None,
) -> CostEstimateReport:
    """Compute transparent Decimal-precision cost report separating usage, prices, and assumptions."""
    eff_assumptions = assumptions or CostAssumptions(
        pricing_stack_name="active_targets",
        pricing_as_of_date=PRICING_RETRIEVED_DATE,
        fx_rate=DEFAULT_FX_RATE,
        turns_per_call=1,
        bill_failed_attempts=False,
        monthly_call_volumes=list(DEFAULT_MONTHLY_CALL_VOLUMES),
    )
    fx_dec = _to_dec(eff_assumptions.fx_rate.inr_per_usd)
    limitations: list[str] = []
    components: list[ComponentCostBreakdown] = []
    unpriced_components: list[str] = []
    billed_call_indices: set[int] = set()
    subtotal_dec = Decimal("0")
    override_applied = False

    with localcontext() as ctx:
        ctx.prec = 28
        for target in targets:
            if target_stack_overrides and target.layer in target_stack_overrides:
                prov_name, model_name = target_stack_overrides[target.layer]
            else:
                prov_name, model_name = target.provider_name, target.model_name
            entry, entry_warnings = resolve_pricing_entry(
                target.layer,
                prov_name,
                model_name,
                pricing_as_of_date=eff_assumptions.pricing_as_of_date,
                overrides=overrides,
            )
            if entry.pricing_status == "user_supplied":
                override_applied = True
            comp, comp_cost_dec, layer_call_idxs, comp_lims, is_unpriced = _estimate_single_component(
                layer=target.layer,
                provider_name=prov_name,
                model_name=model_name,
                call_results=call_results,
                entry=entry,
                bill_failed_attempts=eff_assumptions.bill_failed_attempts,
                execution_mode=execution_mode,
                fx_dec=fx_dec,
                entry_warnings=entry_warnings,
            )
            components.append(comp)
            billed_call_indices.update(layer_call_idxs)
            limitations.extend(comp_lims)
            if is_unpriced:
                unpriced_components.append(f"{target.layer}:{prov_name}/{model_name}")
            elif comp_cost_dec is not None:
                subtotal_dec += comp_cost_dec

        billed_call_count = len(billed_call_indices)
        priced_count = len(components) - len(unpriced_components)

        if priced_count == 0:
            completeness: EstimateCompleteness = "unpriced"
        elif unpriced_components:
            completeness = "partial"
        else:
            completeness = "complete"

        complete_total_dec: Optional[Decimal] = (
            subtotal_dec if completeness == "complete" else None
        )

        if any(c.retries > 0 for c in call_results) or any(
            c.status != "success" for c in call_results
        ):
            limitations.append(
                "bill_failed_attempts="
                f"{eff_assumptions.bill_failed_attempts}: retries or non-success calls occurred; "
                "toggle bill_failed_attempts to compare optimistic lower bound (False) vs "
                "conservative upper bound (True)."
            )
        if eff_assumptions.turns_per_call > 1:
            limitations.append(
                f"Multi-turn projection multiplies single-turn benchmark usage by "
                f"turns_per_call={eff_assumptions.turns_per_call} without modeling conversation "
                "history token growth."
            )

        executed_calls = len(call_results)
        successful_calls = sum(1 for c in call_results if c.status == "success")
        per_exec_dec: Optional[Decimal] = None
        per_succ_dec: Optional[Decimal] = None
        per_call_dec: Optional[Decimal] = None
        per_50_dec: Optional[Decimal] = None
        per_100_dec: Optional[Decimal] = None
        per_1000_dec: Optional[Decimal] = None

        if completeness == "complete" and billed_call_count > 0 and complete_total_dec is not None:
            if executed_calls > 0:
                per_exec_dec = complete_total_dec / Decimal(executed_calls)
                per_call_dec = per_exec_dec
                per_50_dec = per_call_dec * Decimal(50)
                per_100_dec = per_call_dec * Decimal(100)
                per_1000_dec = per_call_dec * Decimal(1000)
            if successful_calls > 0:
                per_succ_dec = complete_total_dec / Decimal(successful_calls)

        fixed_dec = _to_dec(eff_assumptions.fixed_monthly_fee_usd)
        credits_dec = _to_dec(eff_assumptions.included_monthly_credits_usd)
        monthly_projections: list[VolumeCostProjection] = []
        for vol in eff_assumptions.monthly_call_volumes:
            if per_call_dec is not None:
                var_dec = per_call_dec * Decimal(eff_assumptions.turns_per_call) * Decimal(vol)
                tot_dec = fixed_dec + max(Decimal("0"), var_dec - credits_dec)
                var_val: Optional[float] = float(var_dec)
                tot_val: Optional[float] = float(tot_dec)
            else:
                var_val = None
                tot_val = None
            monthly_projections.append(
                VolumeCostProjection(
                    volume_label=f"{vol:,}_calls_per_month",
                    call_count=vol,
                    turns_per_call=eff_assumptions.turns_per_call,
                    variable_cost_usd=var_val,
                    fixed_monthly_fee_usd=eff_assumptions.fixed_monthly_fee_usd,
                    included_monthly_credits_usd=eff_assumptions.included_monthly_credits_usd,
                    total_cost_usd=tot_val,
                    estimate_completeness=completeness,
                )
            )

    final_assumptions = eff_assumptions.model_copy(
        update={"user_override_applied": override_applied}
    )
    local_api_cost = 0.0 if execution_mode != "live_provider" else None
    dedup_limitations = list(dict.fromkeys(limitations))

    return CostEstimateReport(
        local_execution_api_cost_usd=local_api_cost,
        estimate_completeness=completeness,
        billed_call_count=billed_call_count,
        known_components_subtotal_usd=float(subtotal_dec),
        complete_total_cost_usd=float(complete_total_dec) if complete_total_dec is not None else None,
        unpriced_components=unpriced_components,
        cost_per_executed_call_usd=float(per_exec_dec) if per_exec_dec is not None else None,
        cost_per_successful_call_usd=float(per_succ_dec) if per_succ_dec is not None else None,
        per_call_cost_usd=float(per_call_dec) if per_call_dec is not None else None,
        per_50_calls_cost_usd=float(per_50_dec) if per_50_dec is not None else None,
        per_100_calls_cost_usd=float(per_100_dec) if per_100_dec is not None else None,
        per_1000_calls_cost_usd=float(per_1000_dec) if per_1000_dec is not None else None,
        monthly_projections=monthly_projections,
        components=components,
        assumptions=final_assumptions,
        limitations=dedup_limitations,
    )


def compare_provider_stacks(
    call_results: Sequence[CallResult],
    targets: Sequence[ProviderTargetSpec],
    *,
    execution_mode: ExecutionMode,
    stacks: Optional[dict[str, dict[PipelineLayer, tuple[str, str]]]] = None,
    pricing_as_of_date: str = PRICING_RETRIEVED_DATE,
    fx_rate: FxRateAssumption = DEFAULT_FX_RATE,
    bill_failed_attempts: bool = False,
    overrides: Sequence[UserPriceOverride] = (),
) -> list[ScenarioCostComparison]:
    """Compare multiple named provider stacks over identical recorded workload usage."""
    eff_stacks = stacks if stacks is not None else DEFAULT_COMPARISON_STACKS
    comparisons: list[ScenarioCostComparison] = []
    for stack_name, mapping in eff_stacks.items():
        assumptions = CostAssumptions(
            pricing_stack_name=stack_name,
            pricing_as_of_date=pricing_as_of_date,
            fx_rate=fx_rate,
            turns_per_call=1,
            bill_failed_attempts=bill_failed_attempts,
            monthly_call_volumes=list(DEFAULT_MONTHLY_CALL_VOLUMES),
        )
        rep = estimate_costs(
            call_results,
            targets,
            execution_mode=execution_mode,
            assumptions=assumptions,
            overrides=overrides,
            target_stack_overrides=mapping,
        )
        comparisons.append(
            ScenarioCostComparison(
                stack_name=stack_name,
                estimate_completeness=rep.estimate_completeness,
                billed_call_count=rep.billed_call_count,
                per_call_cost_usd=rep.per_call_cost_usd,
                per_50_calls_cost_usd=rep.per_50_calls_cost_usd,
                per_100_calls_cost_usd=rep.per_100_calls_cost_usd,
                per_1000_calls_cost_usd=rep.per_1000_calls_cost_usd,
                known_components_subtotal_usd=rep.known_components_subtotal_usd,
                unpriced_components=rep.unpriced_components,
                notes=rep.limitations[:4],
            )
        )
    return comparisons


__all__ = [
    "DEFAULT_COMPARISON_STACKS",
    "DEFAULT_FX_RATE",
    "DEFAULT_MONTHLY_CALL_VOLUMES",
    "PRICING_CATALOG",
    "PRICING_CATALOG_VERSION",
    "PRICING_RETRIEVED_DATE",
    "compare_provider_stacks",
    "estimate_costs",
    "pipeline_to_pricing_layer",
    "resolve_pricing_entry",
]
