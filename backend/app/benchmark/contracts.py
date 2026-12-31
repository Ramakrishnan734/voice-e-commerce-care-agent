"""Strict frozen Pydantic v2 contracts and invariants for Milestone 30 benchmarking."""

from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import math
import re
from typing import Any, Literal, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.services.streaming.providers.capabilities import ApiProtocol
from app.services.streaming.providers.errors import ProviderErrorCategory

SCHEMA_VERSION = "1.0.0"

RUN_ID_RE = re.compile(r"^bench-\d{4}-\d{2}-\d{2}-r-[0-9a-f]{8}\Z")
SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")
GIT_REV_RE = re.compile(r"^(?:[0-9a-f]{40}|unknown)\Z")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
TIMESTAMP_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z\Z")
CONTROL_OR_ANSI_RE = re.compile(r"[\x00-\x1f\x7f\x1b]")

ExecutionMode = Literal["offline_mock", "offline_simulated", "live_provider"]
ExecutorKind = Literal["full_pipeline", "stt_only", "llm_only", "tts_only"]
CompletionStatus = Literal["completed", "partial_cancelled", "partial_error", "aborted_empty"]
CallStatus = Literal["success", "failed", "timeout", "rate_limited", "cancelled"]
FirstResponseMetricKind = Literal["ttfa_audio", "ttft_text", "unavailable"]
STTAnchor = Literal["audio_submit_to_final", "eos_to_final", "unavailable"]
PricingLayer = Literal["stt", "llm", "tts"]
PipelineLayer = Literal["stt", "llm_classifier", "llm_response", "tts"]
PricingStatus = Literal["doc_verified", "user_supplied", "unpriced", "unknown"]
UsageProvenance = Literal[
    "measured_exact", "estimated_from_text", "configured_assumption", "unavailable"
]
EstimateCompleteness = Literal["complete", "partial", "unpriced"]
CurrencyCode = Literal["USD", "INR"]
BillingUnit = Literal[
    "per_hour_audio", "per_minute_audio", "per_1m_tokens", "per_1k_chars", "per_request"
]
WorkloadSourceKind = Literal["synthetic_in_memory", "tanglish_v1_metadata_only"]

EXECUTION_MODE_BANNERS: dict[ExecutionMode, str] = {
    "offline_mock": "OFFLINE MOCK BENCHMARK — NOT LIVE PROVIDER LATENCY",
    "offline_simulated": "OFFLINE SIMULATED BENCHMARK — NOT LIVE PROVIDER LATENCY",
    "live_provider": "LIVE PROVIDER BENCHMARK",
}

MAX_ERROR_MESSAGE_CHARS = 240
_MAX_MONTHLY_VOLUME = 10_000_000
_PIPELINE_STAGE_FIELDS: tuple[str, ...] = (
    "stt_ms",
    "llm_classifier_ms",
    "llm_ttft_ms",
    "llm_total_ms",
    "tts_ttfa_ms",
    "tts_total_ms",
    "pipeline_ttfa_ms",
)


def canonical_sha256(payload: Any) -> str:
    """Return lowercase hex SHA-256 of canonical sorted JSON payload."""
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compute_config_sha256(config_data: dict[str, Any]) -> str:
    """Hash benchmark config parameters deterministically (excluding run_id and config_sha256)."""
    filtered = {k: v for k, v in config_data.items() if k not in {"run_id", "config_sha256"}}
    return canonical_sha256(filtered)


def compute_workload_sha256(workload_data: dict[str, Any]) -> str:
    """Hash workload definition deterministically (excluding workload_sha256)."""
    filtered = {k: v for k, v in workload_data.items() if k != "workload_sha256"}
    return canonical_sha256(filtered)


def validate_iso_date_str(value: Any, field_name: str) -> str:
    """Validate strict YYYY-MM-DD calendar date without trailing newline."""
    if not isinstance(value, str) or not ISO_DATE_RE.fullmatch(value):
        raise ValueError(f"{field_name} must match strict YYYY-MM-DD format: {value!r}")
    date.fromisoformat(value)
    return value


def validate_timestamp_utc_str(value: Any, field_name: str = "timestamp_utc") -> str:
    """Validate strict bounded UTC timestamp with 0-6 fractional digits and no trailing newline."""
    if not isinstance(value, str) or not TIMESTAMP_UTC_RE.fullmatch(value):
        raise ValueError(
            f"{field_name} must match YYYY-MM-DDTHH:MM:SS(.ffffff)?Z: {value!r}"
        )
    datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value


def _reject_bool(value: Any, field_name: str) -> Any:
    if isinstance(value, bool):
        raise TypeError(f"{field_name} must be numeric, not bool.")
    return value


def _reject_bool_in_list(value: Any, field_name: str) -> Any:
    if isinstance(value, (list, tuple, set, frozenset)):
        for idx, item in enumerate(value):
            if isinstance(item, bool):
                raise TypeError(f"{field_name}[{idx}] must be numeric, not bool.")
    return value


def _reject_bool_in_dict(value: Any, field_name: str) -> Any:
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, bool):
                raise TypeError(f"{field_name}[{key!r}] must be numeric, not bool.")
    return value


def _validate_https_source_url(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or CONTROL_OR_ANSI_RE.search(value):
        raise ValueError("source_url must be non-empty HTTPS URL without control characters.")
    cleaned = value.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError(f"source_url must use https:// with a hostname: {value!r}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("source_url must not contain userinfo credentials.")
    if parsed.query or parsed.fragment or "?" in cleaned or "#" in cleaned:
        raise ValueError("source_url must not contain query strings or fragments.")
    return cleaned


def determine_completion_status(
    *,
    planned_calls: int,
    executed_calls: int,
    unstarted_calls: int,
    cancelled_calls: int,
    external_stop_triggered: bool,
) -> CompletionStatus:
    """Compute mutually exclusive, collectively exhaustive CompletionStatus."""
    if executed_calls == 0:
        return "aborted_empty"
    if cancelled_calls > 0 or (external_stop_triggered and unstarted_calls > 0):
        return "partial_cancelled"
    if not external_stop_triggered and unstarted_calls > 0:
        return "partial_error"
    if executed_calls == planned_calls and cancelled_calls == 0:
        return "completed"
    raise ValueError(
        "Unreachable completion_status state: "
        f"planned={planned_calls}, executed={executed_calls}, "
        f"unstarted={unstarted_calls}, cancelled={cancelled_calls}, "
        f"external_stop_triggered={external_stop_triggered}"
    )


class _StrictFrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)


class ProviderTargetSpec(_StrictFrozenModel):
    """Target provider metadata for one pipeline layer."""

    layer: PipelineLayer
    provider_name: str = Field(min_length=1)
    model_name: str = Field(min_length=1)
    adapter_version: str = Field(default="m28-v1", min_length=1)
    is_mock: bool
    api_protocol: ApiProtocol

    @model_validator(mode="after")
    def _check_mock_consistency(self) -> ProviderTargetSpec:
        expected_mock = self.api_protocol == "in_memory_mock"
        if self.is_mock != expected_mock:
            raise ValueError(
                "is_mock must equal (api_protocol == 'in_memory_mock'): "
                f"is_mock={self.is_mock}, api_protocol={self.api_protocol!r}"
            )
        return self


class WorkloadItem(_StrictFrozenModel):
    """Non-PII synthetic or metadata-only workload descriptor (zero raw transcripts)."""

    item_id: str = Field(min_length=1)
    scenario_tag: str = Field(min_length=1)
    language_bucket: str = Field(min_length=1)
    language_tag: str = Field(min_length=1)
    synthetic_intent: str = Field(min_length=1)
    synthetic_verified_facts: dict[str, str] = Field(default_factory=dict)
    audio_bytes_len: int = Field(ge=0)
    audio_sample_rate: int = Field(gt=0)
    audio_duration_seconds: float = Field(ge=0.0)
    estimated_classifier_input_tokens: int = Field(ge=0)
    estimated_classifier_output_tokens: int = Field(ge=0)
    estimated_response_input_tokens: int = Field(ge=0)
    estimated_response_output_tokens: int = Field(ge=0)
    response_chars: int = Field(ge=0)

    @field_validator(
        "audio_bytes_len",
        "audio_sample_rate",
        "audio_duration_seconds",
        "estimated_classifier_input_tokens",
        "estimated_classifier_output_tokens",
        "estimated_response_input_tokens",
        "estimated_response_output_tokens",
        "response_chars",
        mode="before",
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @model_validator(mode="after")
    def _check_audio_geometry(self) -> WorkloadItem:
        if self.audio_bytes_len % 2 != 0:
            raise ValueError("audio_bytes_len must be even for PCM16 audio.")
        if self.audio_bytes_len > 0:
            expected_s = self.audio_bytes_len / float(self.audio_sample_rate * 2)
            if abs(self.audio_duration_seconds - expected_s) > 1e-3:
                raise ValueError(
                    "audio_duration_seconds inconsistent with PCM16 audio_bytes_len and sample rate: "
                    f"actual={self.audio_duration_seconds}, expected={expected_s:.6f}"
                )
        return self


class WorkloadDefinition(_StrictFrozenModel):
    """Immutable workload specification hashed with SHA-256."""

    workload_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    source_kind: WorkloadSourceKind
    description: str = Field(min_length=1)
    items: list[WorkloadItem] = Field(min_length=1)
    workload_sha256: str

    @field_validator("workload_sha256")
    @classmethod
    def _check_sha(cls, value: str) -> str:
        if not SHA256_RE.fullmatch(value):
            raise ValueError(f"workload_sha256 must be 64 lowercase hex chars: {value!r}")
        return value

    @model_validator(mode="after")
    def _check_unique_item_ids(self) -> WorkloadDefinition:
        seen: set[str] = set()
        for item in self.items:
            if item.item_id in seen:
                raise ValueError(f"Duplicate workload item_id: {item.item_id!r}")
            seen.add(item.item_id)
        return self


class ConcurrencyConfig(_StrictFrozenModel):
    """Closed-loop worker-pool concurrency and optional fixed-slot pacing settings."""

    concurrency: int = Field(ge=1, le=16)
    max_calls_per_second: Optional[float] = Field(default=None, gt=0.0, le=100.0)
    queue_strategy: Literal["closed_loop_worker_pool"] = "closed_loop_worker_pool"

    @field_validator("concurrency", "max_calls_per_second", mode="before")
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)


class BenchmarkRunConfig(_StrictFrozenModel):
    """Validated immutable configuration for one benchmark run."""

    run_id: str
    scenario_name: str = Field(min_length=1)
    execution_mode: ExecutionMode
    executor_kind: ExecutorKind = "full_pipeline"
    total_calls: int = Field(ge=1, le=50)
    warmup_calls: int = Field(ge=0, le=10)
    seed: int
    concurrency: ConcurrencyConfig
    connect_timeout_seconds: float = Field(gt=0.0)
    first_event_timeout_seconds: float = Field(gt=0.0)
    overall_timeout_seconds: float = Field(gt=0.0)
    max_attempts: int = Field(ge=1, le=3)
    retry_base_delay_seconds: float = Field(ge=0.0, le=10.0)
    retry_max_delay_seconds: float = Field(ge=0.0, le=10.0)
    retry_jitter_ratio: float = Field(default=0.1, ge=0.0, le=1.0)
    measure_memory: bool = True
    providers: list[ProviderTargetSpec] = Field(min_length=1)
    explicit_live_opt_in: bool = False
    config_sha256: str

    @field_validator(
        "total_calls",
        "warmup_calls",
        "seed",
        "connect_timeout_seconds",
        "first_event_timeout_seconds",
        "overall_timeout_seconds",
        "max_attempts",
        "retry_base_delay_seconds",
        "retry_max_delay_seconds",
        "retry_jitter_ratio",
        mode="before",
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @field_validator("run_id")
    @classmethod
    def _check_run_id(cls, value: str) -> str:
        if not RUN_ID_RE.fullmatch(value):
            raise ValueError(
                f"run_id must match ^bench-YYYY-MM-DD-r-[0-9a-f]{{8}}$: {value!r}"
            )
        return value

    @field_validator("config_sha256")
    @classmethod
    def _check_sha(cls, value: str) -> str:
        if not SHA256_RE.fullmatch(value):
            raise ValueError(f"config_sha256 must be 64 lowercase hex chars: {value!r}")
        return value

    @model_validator(mode="after")
    def _check_cross_fields(self) -> BenchmarkRunConfig:
        if self.connect_timeout_seconds > self.overall_timeout_seconds:
            raise ValueError("connect_timeout_seconds must be <= overall_timeout_seconds.")
        if self.first_event_timeout_seconds > self.overall_timeout_seconds:
            raise ValueError("first_event_timeout_seconds must be <= overall_timeout_seconds.")
        if self.retry_base_delay_seconds > self.retry_max_delay_seconds:
            raise ValueError("retry_base_delay_seconds must be <= retry_max_delay_seconds.")

        layers = [p.layer for p in self.providers]
        if len(layers) != len(set(layers)):
            raise ValueError("providers must contain unique layer entries.")
        layer_set = set(layers)
        required_by_kind: dict[ExecutorKind, set[PipelineLayer]] = {
            "stt_only": {"stt"},
            "llm_only": {"llm_response"},
            "tts_only": {"tts"},
            "full_pipeline": {"stt", "llm_response", "tts"},
        }
        missing = required_by_kind[self.executor_kind] - layer_set
        if missing:
            raise ValueError(
                f"executor_kind={self.executor_kind!r} missing required layers: {sorted(missing)}"
            )

        if self.execution_mode == "live_provider":
            if not self.explicit_live_opt_in:
                raise ValueError("live_provider mode requires explicit_live_opt_in=True.")
            if self.concurrency.concurrency > 4:
                raise ValueError("live_provider concurrency must be <= 4.")
            if self.max_attempts > 2:
                raise ValueError("live_provider max_attempts must be <= 2.")
            if (
                self.concurrency.max_calls_per_second is None
                or self.concurrency.max_calls_per_second > 4.0
            ):
                raise ValueError(
                    "live_provider requires max_calls_per_second to be set and <= 4.0."
                )
            if self.total_calls + self.warmup_calls > 50:
                raise ValueError("live_provider requires total_calls + warmup_calls <= 50.")
            for p in self.providers:
                if (
                    p.is_mock
                    or p.provider_name.strip().lower() == "mock"
                    or p.api_protocol == "in_memory_mock"
                ):
                    raise ValueError(
                        f"Mock provider target forbidden in live_provider mode: {p.provider_name!r}"
                    )
        else:
            if self.explicit_live_opt_in:
                raise ValueError("explicit_live_opt_in must be False in offline modes.")
        return self


def validate_config_and_workload(
    config: BenchmarkRunConfig,
    workload: WorkloadDefinition,
) -> None:
    """Validate joint config + workload constraints (STT audio duration & mock sample rates)."""
    stt_targets = [p for p in config.providers if p.layer == "stt"]
    if not stt_targets:
        return
    stt_target = stt_targets[0]
    for item in workload.items:
        if item.audio_bytes_len == 0 and item.audio_duration_seconds != 0.0:
            raise ValueError(
                f"Workload item {item.item_id!r} has audio_bytes_len=0 with positive "
                f"audio_duration_seconds={item.audio_duration_seconds} while STT is active."
            )
        if stt_target.is_mock and item.audio_sample_rate not in (8000, 16000):
            raise ValueError(
                f"Workload item {item.item_id!r} sample rate {item.audio_sample_rate} "
                "unsupported by MockStreamingSTTProvider (expected 8000 or 16000)."
            )


class StageLatencyMs(_StrictFrozenModel):
    """Per-call monotonic stage latencies (winning attempt per stage; full call for end_to_end_ms)."""

    stt_ms: Optional[float] = Field(default=None, ge=0.0)
    stt_anchor: STTAnchor = "unavailable"
    llm_classifier_ms: Optional[float] = Field(default=None, ge=0.0)
    llm_ttft_ms: Optional[float] = Field(default=None, ge=0.0)
    llm_total_ms: Optional[float] = Field(default=None, ge=0.0)
    tts_ttfa_ms: Optional[float] = Field(default=None, ge=0.0)
    tts_total_ms: Optional[float] = Field(default=None, ge=0.0)
    pipeline_ttfa_ms: Optional[float] = Field(default=None, ge=0.0)
    first_response_metric_kind: FirstResponseMetricKind = "unavailable"
    end_to_end_ms: float = Field(ge=0.0)
    scheduled_delay_ms: Optional[float] = Field(default=None, ge=0.0)

    @field_validator(
        "stt_ms",
        "llm_classifier_ms",
        "llm_ttft_ms",
        "llm_total_ms",
        "tts_ttfa_ms",
        "tts_total_ms",
        "pipeline_ttfa_ms",
        "end_to_end_ms",
        "scheduled_delay_ms",
        mode="before",
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @model_validator(mode="after")
    def _check_latency_invariants(self) -> StageLatencyMs:
        if (self.stt_anchor == "unavailable") != (self.stt_ms is None):
            raise ValueError("stt_anchor == 'unavailable' iff stt_ms is None.")
        if (self.first_response_metric_kind == "unavailable") != (self.pipeline_ttfa_ms is None):
            raise ValueError(
                "first_response_metric_kind == 'unavailable' iff pipeline_ttfa_ms is None."
            )
        if self.llm_ttft_ms is not None and self.llm_total_ms is not None:
            if self.llm_total_ms + 1e-6 < self.llm_ttft_ms:
                raise ValueError("llm_total_ms must be >= llm_ttft_ms.")
        if self.tts_ttfa_ms is not None and self.tts_total_ms is not None:
            if self.tts_total_ms + 1e-6 < self.tts_ttfa_ms:
                raise ValueError("tts_total_ms must be >= tts_ttfa_ms.")
        if (
            self.first_response_metric_kind == "ttfa_audio"
            and self.pipeline_ttfa_ms is not None
            and self.tts_ttfa_ms is not None
            and self.pipeline_ttfa_ms + 1e-6 < self.tts_ttfa_ms
        ):
            raise ValueError("pipeline_ttfa_ms must be >= tts_ttfa_ms for ttfa_audio.")
        for field_name in _PIPELINE_STAGE_FIELDS:
            val = getattr(self, field_name)
            if val is not None and self.end_to_end_ms + 1e-6 < val:
                raise ValueError(
                    f"end_to_end_ms ({self.end_to_end_ms}) must be >= {field_name} ({val})."
                )
        return self


class StageAttemptUsage(_StrictFrozenModel):
    """Per-attempt resource usage record for attempt-scoped billing (STT min duration, retries)."""

    layer: PipelineLayer
    attempt_index: int = Field(ge=1)
    reached_upstream: bool
    succeeded: bool
    audio_duration_seconds: Optional[float] = Field(default=None, ge=0.0)
    input_tokens: Optional[int] = Field(default=None, ge=0)
    cached_input_tokens: Optional[int] = Field(default=None, ge=0)
    output_tokens: Optional[int] = Field(default=None, ge=0)
    tts_input_chars: Optional[int] = Field(default=None, ge=0)
    usage_provenance: UsageProvenance

    @field_validator(
        "attempt_index",
        "audio_duration_seconds",
        "input_tokens",
        "cached_input_tokens",
        "output_tokens",
        "tts_input_chars",
        mode="before",
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @model_validator(mode="after")
    def _check_cached_bounds(self) -> StageAttemptUsage:
        if self.input_tokens is None and self.cached_input_tokens is not None:
            raise ValueError("cached_input_tokens must be None when input_tokens is None.")
        if self.input_tokens is not None and self.cached_input_tokens is not None:
            if self.cached_input_tokens > self.input_tokens:
                raise ValueError("cached_input_tokens must be <= input_tokens.")
        return self


class CallUsageRecord(_StrictFrozenModel):
    """Per-call usage breakdown with independent per-role LLM provenance."""

    audio_duration_seconds: Optional[float] = Field(default=None, ge=0.0)
    audio_duration_provenance: UsageProvenance
    classifier_input_tokens: Optional[int] = Field(default=None, ge=0)
    classifier_cached_input_tokens: Optional[int] = Field(default=None, ge=0)
    classifier_output_tokens: Optional[int] = Field(default=None, ge=0)
    classifier_token_provenance: UsageProvenance
    response_input_tokens: Optional[int] = Field(default=None, ge=0)
    response_cached_input_tokens: Optional[int] = Field(default=None, ge=0)
    response_output_tokens: Optional[int] = Field(default=None, ge=0)
    response_token_provenance: UsageProvenance
    tts_input_chars: Optional[int] = Field(default=None, ge=0)
    tts_chars_provenance: UsageProvenance
    request_count: int = Field(ge=0)
    attempt_records: list[StageAttemptUsage] = Field(default_factory=list)

    @field_validator(
        "audio_duration_seconds",
        "classifier_input_tokens",
        "classifier_cached_input_tokens",
        "classifier_output_tokens",
        "response_input_tokens",
        "response_cached_input_tokens",
        "response_output_tokens",
        "tts_input_chars",
        "request_count",
        mode="before",
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @model_validator(mode="before")
    @classmethod
    def _default_cached_tokens(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        copied = dict(data)
        for prefix in ("classifier", "response"):
            prov = copied.get(f"{prefix}_token_provenance")
            cached_key = f"{prefix}_cached_input_tokens"
            if prov is not None and prov != "unavailable" and copied.get(cached_key) is None:
                copied[cached_key] = 0
        return copied

    @model_validator(mode="after")
    def _check_provenance_invariants(self) -> CallUsageRecord:
        if (self.audio_duration_seconds is None) != (
            self.audio_duration_provenance == "unavailable"
        ):
            raise ValueError(
                "audio_duration_seconds is None iff audio_duration_provenance == 'unavailable'."
            )
        if (self.tts_input_chars is None) != (self.tts_chars_provenance == "unavailable"):
            raise ValueError(
                "tts_input_chars is None iff tts_chars_provenance == 'unavailable'."
            )
        for prefix in ("classifier", "response"):
            prov = getattr(self, f"{prefix}_token_provenance")
            inp = getattr(self, f"{prefix}_input_tokens")
            cached = getattr(self, f"{prefix}_cached_input_tokens")
            out = getattr(self, f"{prefix}_output_tokens")
            if prov == "unavailable":
                if inp is not None or cached is not None or out is not None:
                    raise ValueError(
                        f"{prefix} token fields must all be None when provenance is 'unavailable'."
                    )
            else:
                if inp is None or cached is None or out is None:
                    raise ValueError(
                        f"{prefix} token fields must be non-None when provenance != 'unavailable'."
                    )
                if cached > inp:
                    raise ValueError(
                        f"{prefix}_cached_input_tokens ({cached}) must be <= {prefix}_input_tokens ({inp})."
                    )
        return self


class CallResult(_StrictFrozenModel):
    """Measured call outcome (attempts >= 1; warm-up calls strictly excluded)."""

    is_warmup: Literal[False] = False
    call_index: int = Field(ge=0)
    workload_item_id: str = Field(min_length=1)
    status: CallStatus
    attempts: int = Field(ge=1)
    retries: int = Field(ge=0)
    error_category: Optional[ProviderErrorCategory] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    provider_used: dict[str, str] = Field(default_factory=dict)
    latencies: StageLatencyMs
    usage: CallUsageRecord

    @field_validator("call_index", "attempts", "retries", mode="before")
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @model_validator(mode="after")
    def _check_call_invariants(self) -> CallResult:
        if self.retries != self.attempts - 1:
            raise ValueError("retries must equal attempts - 1.")
        if self.error_message is not None:
            if len(self.error_message) > MAX_ERROR_MESSAGE_CHARS:
                raise ValueError(f"error_message exceeds {MAX_ERROR_MESSAGE_CHARS} chars.")
            if CONTROL_OR_ANSI_RE.search(self.error_message):
                raise ValueError("error_message must not contain control or ANSI characters.")
        if self.status == "success":
            if (
                self.error_category is not None
                or self.error_code is not None
                or self.error_message is not None
            ):
                raise ValueError("Successful call must have null error fields.")
        elif self.status == "cancelled":
            if self.error_category not in (None, "cancelled"):
                raise ValueError(
                    f"Cancelled call error_category must be None or 'cancelled', got {self.error_category!r}."
                )
        else:
            if self.error_category is None:
                raise ValueError(f"Call with status={self.status!r} requires error_category.")
            if self.error_category == "cancelled":
                raise ValueError(
                    f"Call with status={self.status!r} must not use error_category='cancelled'."
                )
            if self.status == "timeout" and self.error_category != "timeout":
                raise ValueError("status='timeout' requires error_category='timeout'.")
            if self.status == "rate_limited" and self.error_category != "rate_limited":
                raise ValueError("status='rate_limited' requires error_category='rate_limited'.")
        return self


class LatencyDistribution(_StrictFrozenModel):
    """Nearest-rank R-1 latency summary statistics over finite non-negative observations."""

    sample_count: int = Field(ge=1)
    min: float = Field(ge=0.0)
    p50: float = Field(ge=0.0)
    p95: float = Field(ge=0.0)
    p99: float = Field(ge=0.0)
    max: float = Field(ge=0.0)
    mean: float = Field(ge=0.0)
    stddev: Optional[float] = Field(default=None, ge=0.0)
    percentile_method: Literal["nearest_rank_R1"] = "nearest_rank_R1"

    @field_validator(
        "sample_count", "min", "p50", "p95", "p99", "max", "mean", "stddev", mode="before"
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @model_validator(mode="after")
    def _check_ordering(self) -> LatencyDistribution:
        if not (self.min <= self.p50 <= self.p95 <= self.p99 <= self.max):
            raise ValueError("Percentiles must satisfy min <= p50 <= p95 <= p99 <= max.")
        if not (self.min - 1e-9 <= self.mean <= self.max + 1e-9):
            raise ValueError("mean must lie within [min, max].")
        if self.sample_count < 2 and self.stddev is not None:
            raise ValueError("stddev must be None when sample_count < 2.")
        if self.sample_count >= 2 and self.stddev is None:
            raise ValueError("stddev must be non-None when sample_count >= 2.")
        return self


class WarmupSummary(_StrictFrozenModel):
    """Summary of excluded pre-measurement warm-up calls."""

    planned_warmup_calls: int = Field(ge=0)
    executed_warmup_calls: int = Field(ge=0)
    successful_warmup_calls: int = Field(ge=0)
    failed_warmup_calls: int = Field(ge=0)
    cancelled_warmup_calls: int = Field(ge=0)
    warmup_wall_clock_seconds: float = Field(ge=0.0)
    projected_warmup_cost_usd: Optional[float] = Field(default=None, ge=0.0)

    @field_validator(
        "planned_warmup_calls",
        "executed_warmup_calls",
        "successful_warmup_calls",
        "failed_warmup_calls",
        "cancelled_warmup_calls",
        "warmup_wall_clock_seconds",
        "projected_warmup_cost_usd",
        mode="before",
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @model_validator(mode="after")
    def _check_counts(self) -> WarmupSummary:
        if self.executed_warmup_calls > self.planned_warmup_calls:
            raise ValueError("executed_warmup_calls must be <= planned_warmup_calls.")
        if (
            self.successful_warmup_calls
            + self.failed_warmup_calls
            + self.cancelled_warmup_calls
            != self.executed_warmup_calls
        ):
            raise ValueError("Warm-up outcomes must sum to executed_warmup_calls.")
        return self


class ReliabilitySummary(_StrictFrozenModel):
    """Mutually exclusive reliability, retry, and throughput metrics."""

    planned_calls: int = Field(ge=1)
    executed_calls: int = Field(ge=0)
    unstarted_calls: int = Field(ge=0)
    external_stop_triggered: bool = False
    successful_calls: int = Field(ge=0)
    failed_calls: int = Field(ge=0)
    timeout_calls: int = Field(ge=0)
    rate_limited_calls: int = Field(ge=0)
    cancelled_calls: int = Field(ge=0)
    total_retries: int = Field(ge=0)
    calls_with_retries: int = Field(ge=0)
    success_rate: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    error_rate: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    timeout_rate: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    rate_limit_rate: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    cancellation_rate: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    retry_rate: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    mean_retries_per_call: Optional[float] = Field(default=None, ge=0.0)
    error_category_counts: dict[ProviderErrorCategory, int] = Field(default_factory=dict)
    measured_wall_clock_seconds: float = Field(ge=0.0)
    throughput_calls_per_sec: Optional[float] = Field(default=None, ge=0.0)
    successful_calls_per_sec: Optional[float] = Field(default=None, ge=0.0)

    @field_validator(
        "planned_calls",
        "executed_calls",
        "unstarted_calls",
        "successful_calls",
        "failed_calls",
        "timeout_calls",
        "rate_limited_calls",
        "cancelled_calls",
        "total_retries",
        "calls_with_retries",
        "success_rate",
        "error_rate",
        "timeout_rate",
        "rate_limit_rate",
        "cancellation_rate",
        "retry_rate",
        "mean_retries_per_call",
        "measured_wall_clock_seconds",
        "throughput_calls_per_sec",
        "successful_calls_per_sec",
        mode="before",
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @field_validator("error_category_counts", mode="before")
    @classmethod
    def _no_bool_counts(cls, value: Any) -> Any:
        return _reject_bool_in_dict(value, "error_category_counts")

    @model_validator(mode="after")
    def _check_reliability_invariants(self) -> ReliabilitySummary:
        if self.executed_calls > self.planned_calls:
            raise ValueError("executed_calls must be <= planned_calls.")
        if self.unstarted_calls != self.planned_calls - self.executed_calls:
            raise ValueError("unstarted_calls must equal planned_calls - executed_calls.")
        outcome_sum = (
            self.successful_calls
            + self.failed_calls
            + self.timeout_calls
            + self.rate_limited_calls
            + self.cancelled_calls
        )
        if outcome_sum != self.executed_calls:
            raise ValueError("Call outcome counts must sum exactly to executed_calls.")
        if "cancelled" in self.error_category_counts:
            raise ValueError("'cancelled' must be excluded from error_category_counts.")
        if any(v < 0 for v in self.error_category_counts.values()):
            raise ValueError("error_category_counts values must be >= 0.")
        total_errors = self.failed_calls + self.timeout_calls + self.rate_limited_calls
        if sum(self.error_category_counts.values()) != total_errors:
            raise ValueError(
                "sum(error_category_counts.values()) must equal failed + timeout + rate_limited."
            )
        if self.calls_with_retries > self.executed_calls:
            raise ValueError("calls_with_retries must be <= executed_calls.")
        if self.calls_with_retries == 0 and self.total_retries != 0:
            raise ValueError("calls_with_retries == 0 requires total_retries == 0.")
        if self.calls_with_retries > 0 and self.total_retries < self.calls_with_retries:
            raise ValueError("total_retries must be >= calls_with_retries.")

        rate_fields = (
            self.success_rate,
            self.error_rate,
            self.timeout_rate,
            self.rate_limit_rate,
            self.cancellation_rate,
            self.retry_rate,
            self.mean_retries_per_call,
        )
        if self.executed_calls == 0:
            if any(v is not None for v in rate_fields):
                raise ValueError("Rates must be None when executed_calls == 0.")
            if self.measured_wall_clock_seconds != 0.0:
                raise ValueError("measured_wall_clock_seconds must be 0.0 when executed_calls == 0.")
            if (
                self.throughput_calls_per_sec is not None
                or self.successful_calls_per_sec is not None
            ):
                raise ValueError("Throughput must be None when executed_calls == 0.")
        else:
            if any(v is None for v in rate_fields):
                raise ValueError("Rates must be non-None when executed_calls > 0.")
            assert self.success_rate is not None
            assert self.error_rate is not None
            assert self.cancellation_rate is not None
            if not math.isclose(
                self.success_rate + self.error_rate + self.cancellation_rate,
                1.0,
                abs_tol=1e-9,
            ):
                raise ValueError("success_rate + error_rate + cancellation_rate must equal 1.0.")
            if self.measured_wall_clock_seconds <= 0.0:
                if (
                    self.throughput_calls_per_sec is not None
                    or self.successful_calls_per_sec is not None
                ):
                    raise ValueError(
                        "Throughput must be None when measured_wall_clock_seconds <= 0.0."
                    )
        return self


class ResourceUsageSummary(_StrictFrozenModel):
    """Process-local resource footprint (never measures remote vendor GPU/RAM)."""

    measurement_scope: Literal["benchmark_process_local"] = "benchmark_process_local"
    tracemalloc_net_bytes: Optional[int] = Field(default=None, ge=0)
    tracemalloc_peak_bytes: Optional[int] = Field(default=None, ge=0)
    cpu_user_seconds: float = Field(ge=0.0)
    cpu_system_seconds: float = Field(ge=0.0)
    max_rss_kib: int = Field(ge=0)
    active_tasks_before: int = Field(ge=0)
    active_tasks_after: int = Field(ge=0)
    task_leak_delta: int

    @field_validator(
        "tracemalloc_net_bytes",
        "tracemalloc_peak_bytes",
        "cpu_user_seconds",
        "cpu_system_seconds",
        "max_rss_kib",
        "active_tasks_before",
        "active_tasks_after",
        "task_leak_delta",
        mode="before",
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @model_validator(mode="after")
    def _check_delta(self) -> ResourceUsageSummary:
        if self.task_leak_delta != self.active_tasks_after - self.active_tasks_before:
            raise ValueError("task_leak_delta must equal active_tasks_after - active_tasks_before.")
        return self


class PricingEntry(_StrictFrozenModel):
    """Versioned provider pricing catalog row with effective-date window."""

    pricing_id: str = Field(min_length=1)
    layer: PricingLayer
    provider_name: str = Field(min_length=1)
    model_name: str = Field(min_length=1)
    tier: str = Field(min_length=1)
    pricing_status: PricingStatus
    currency: CurrencyCode
    unit: BillingUnit
    input_rate: Optional[float] = Field(default=None, ge=0.0)
    cached_input_rate: Optional[float] = Field(default=None, ge=0.0)
    output_rate: Optional[float] = Field(default=None, ge=0.0)
    min_billable_seconds: float = Field(default=0.0, ge=0.0)
    round_seconds_up: bool = False
    effective_from: Optional[str] = None
    effective_until: Optional[str] = None
    source_url: Optional[str] = None
    retrieved_date: str
    pricing_version: str = Field(min_length=1)
    effective_note: str
    tax_note: str

    @field_validator(
        "input_rate", "cached_input_rate", "output_rate", "min_billable_seconds", mode="before"
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @field_validator("retrieved_date", "effective_from", "effective_until")
    @classmethod
    def _check_dates(cls, value: Optional[str], info: Any) -> Optional[str]:
        if value is None:
            return None
        return validate_iso_date_str(value, info.field_name)

    @field_validator("source_url")
    @classmethod
    def _check_url(cls, value: Optional[str]) -> Optional[str]:
        return _validate_https_source_url(value)

    @model_validator(mode="after")
    def _check_pricing_rules(self) -> PricingEntry:
        if self.effective_from is not None and self.effective_until is not None:
            if self.effective_from > self.effective_until:
                raise ValueError("effective_from must be <= effective_until.")
        if self.pricing_status in ("unpriced", "unknown"):
            if (
                self.input_rate is not None
                or self.cached_input_rate is not None
                or self.output_rate is not None
            ):
                raise ValueError("unpriced/unknown entry must have null rate fields.")
        else:
            if self.input_rate is None:
                raise ValueError("doc_verified/user_supplied entry requires input_rate.")
            if self.unit == "per_1m_tokens" and self.output_rate is None:
                raise ValueError("per_1m_tokens entry requires output_rate.")
            if self.unit != "per_1m_tokens" and (
                self.output_rate is not None or self.cached_input_rate is not None
            ):
                raise ValueError(
                    "Non-token pricing entry must have null output_rate and cached_input_rate."
                )
        return self


class UserPriceOverride(_StrictFrozenModel):
    """Explicit operator-supplied rate override tagged pricing_status='user_supplied'."""

    layer: PricingLayer
    provider_name: str = Field(min_length=1)
    model_name: str = Field(min_length=1)
    currency: CurrencyCode
    unit: BillingUnit
    input_rate: float = Field(ge=0.0)
    cached_input_rate: Optional[float] = Field(default=None, ge=0.0)
    output_rate: Optional[float] = Field(default=None, ge=0.0)
    min_billable_seconds: float = Field(default=0.0, ge=0.0)
    round_seconds_up: bool = False
    assumption_note: str = Field(min_length=1)

    @field_validator(
        "input_rate", "cached_input_rate", "output_rate", "min_billable_seconds", mode="before"
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @model_validator(mode="after")
    def _check_override_unit(self) -> UserPriceOverride:
        if self.unit == "per_1m_tokens" and self.output_rate is None:
            raise ValueError("per_1m_tokens override requires output_rate.")
        if self.unit != "per_1m_tokens" and (
            self.output_rate is not None or self.cached_input_rate is not None
        ):
            raise ValueError(
                "Non-token override must have null output_rate and cached_input_rate."
            )
        return self


class FxRateAssumption(_StrictFrozenModel):
    """Explicit INR-to-USD modeling assumption."""

    inr_per_usd: float = Field(gt=0.0)
    source_label: str = Field(min_length=1)
    retrieved_date: str
    is_assumption: Literal[True] = True

    @field_validator("inr_per_usd", mode="before")
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @field_validator("retrieved_date")
    @classmethod
    def _check_date(cls, value: str) -> str:
        return validate_iso_date_str(value, "retrieved_date")


class CostAssumptions(_StrictFrozenModel):
    """Explicit assumptions controlling cost calculation and monthly scaling."""

    pricing_stack_name: str = Field(min_length=1)
    pricing_as_of_date: str = "2026-12-31"
    fx_rate: FxRateAssumption
    turns_per_call: int = Field(ge=1)
    bill_failed_attempts: bool = False
    monthly_call_volumes: list[int] = Field(min_length=1)
    fixed_monthly_fee_usd: float = Field(default=0.0, ge=0.0)
    included_monthly_credits_usd: float = Field(default=0.0, ge=0.0)
    user_override_applied: bool = False

    @field_validator(
        "turns_per_call", "fixed_monthly_fee_usd", "included_monthly_credits_usd", mode="before"
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @field_validator("monthly_call_volumes", mode="before")
    @classmethod
    def _no_bool_vols(cls, value: Any) -> Any:
        return _reject_bool_in_list(value, "monthly_call_volumes")

    @field_validator("pricing_as_of_date")
    @classmethod
    def _check_date(cls, value: str) -> str:
        return validate_iso_date_str(value, "pricing_as_of_date")

    @model_validator(mode="after")
    def _check_volumes(self) -> CostAssumptions:
        for vol in self.monthly_call_volumes:
            if vol < 1 or vol > _MAX_MONTHLY_VOLUME:
                raise ValueError(
                    f"monthly_call_volumes entry {vol} out of range [1, {_MAX_MONTHLY_VOLUME}]."
                )
        return self


class ComponentCostBreakdown(_StrictFrozenModel):
    """Per-layer itemized usage and cost estimate."""

    layer: PipelineLayer
    provider_name: str = Field(min_length=1)
    model_name: str = Field(min_length=1)
    pricing_status: PricingStatus
    pricing_unit: BillingUnit
    native_currency: CurrencyCode
    usage_quantity: Optional[float] = Field(default=None, ge=0.0)
    billed_quantity: Optional[float] = Field(default=None, ge=0.0)
    input_usage_quantity: Optional[float] = Field(default=None, ge=0.0)
    cached_input_usage_quantity: Optional[float] = Field(default=None, ge=0.0)
    output_usage_quantity: Optional[float] = Field(default=None, ge=0.0)
    input_billed_quantity: Optional[float] = Field(default=None, ge=0.0)
    output_billed_quantity: Optional[float] = Field(default=None, ge=0.0)
    usage_provenance: UsageProvenance
    billed_attempt_count: int = Field(ge=0)
    native_cost: Optional[float] = Field(default=None, ge=0.0)
    cost_usd: Optional[float] = Field(default=None, ge=0.0)
    min_billable_seconds_applied: bool = False
    source_url: Optional[str] = None
    note: str = ""

    @field_validator(
        "usage_quantity",
        "billed_quantity",
        "input_usage_quantity",
        "cached_input_usage_quantity",
        "output_usage_quantity",
        "input_billed_quantity",
        "output_billed_quantity",
        "billed_attempt_count",
        "native_cost",
        "cost_usd",
        mode="before",
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @field_validator("source_url")
    @classmethod
    def _check_url(cls, value: Optional[str]) -> Optional[str]:
        return _validate_https_source_url(value)

    @model_validator(mode="after")
    def _check_nulling(self) -> ComponentCostBreakdown:
        if (
            self.pricing_status in ("unpriced", "unknown")
            or self.usage_provenance == "unavailable"
        ):
            if self.native_cost is not None or self.cost_usd is not None:
                raise ValueError(
                    "unpriced/unknown or unavailable-usage component must have null costs."
                )
        return self


class VolumeCostProjection(_StrictFrozenModel):
    """Projected monthly spend at a target call volume."""

    volume_label: str = Field(min_length=1)
    call_count: int = Field(ge=1)
    turns_per_call: int = Field(ge=1)
    variable_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    fixed_monthly_fee_usd: float = Field(ge=0.0)
    included_monthly_credits_usd: float = Field(ge=0.0)
    total_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    estimate_completeness: EstimateCompleteness

    @field_validator(
        "call_count",
        "turns_per_call",
        "variable_cost_usd",
        "fixed_monthly_fee_usd",
        "included_monthly_credits_usd",
        "total_cost_usd",
        mode="before",
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @model_validator(mode="after")
    def _check_projection(self) -> VolumeCostProjection:
        if self.variable_cost_usd is None or self.estimate_completeness != "complete":
            if self.total_cost_usd is not None:
                raise ValueError(
                    "total_cost_usd must be None when variable_cost_usd is None or incomplete."
                )
        else:
            expected_total = self.fixed_monthly_fee_usd + max(
                0.0, self.variable_cost_usd - self.included_monthly_credits_usd
            )
            if self.total_cost_usd is None or not math.isclose(
                self.total_cost_usd, expected_total, rel_tol=1e-6, abs_tol=1e-12
            ):
                raise ValueError(
                    f"total_cost_usd ({self.total_cost_usd}) != expected ({expected_total})."
                )
        return self


class CostEstimateReport(_StrictFrozenModel):
    """Complete, partial, or unpriced cost breakdown separated from local execution cost."""

    local_execution_api_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    estimate_completeness: EstimateCompleteness
    billed_call_count: int = Field(ge=0)
    known_components_subtotal_usd: float = Field(ge=0.0)
    complete_total_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    unpriced_components: list[str] = Field(default_factory=list)
    cost_per_executed_call_usd: Optional[float] = Field(default=None, ge=0.0)
    cost_per_successful_call_usd: Optional[float] = Field(default=None, ge=0.0)
    per_call_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    per_50_calls_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    per_100_calls_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    per_1000_calls_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    monthly_projections: list[VolumeCostProjection] = Field(default_factory=list)
    components: list[ComponentCostBreakdown] = Field(default_factory=list)
    assumptions: CostAssumptions
    limitations: list[str] = Field(default_factory=list)

    @field_validator(
        "local_execution_api_cost_usd",
        "billed_call_count",
        "known_components_subtotal_usd",
        "complete_total_cost_usd",
        "cost_per_executed_call_usd",
        "cost_per_successful_call_usd",
        "per_call_cost_usd",
        "per_50_calls_cost_usd",
        "per_100_calls_cost_usd",
        "per_1000_calls_cost_usd",
        mode="before",
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @model_validator(mode="after")
    def _check_cost_invariants(self) -> CostEstimateReport:
        priced_with_usage = [
            c
            for c in self.components
            if c.pricing_status in ("doc_verified", "user_supplied")
            and c.usage_provenance != "unavailable"
        ]
        for comp in priced_with_usage:
            if comp.native_cost is None or comp.cost_usd is None:
                raise ValueError(
                    f"Priced component {comp.layer}:{comp.model_name} with usage requires costs."
                )
            if comp.native_currency == "INR":
                expected_usd = comp.native_cost / self.assumptions.fx_rate.inr_per_usd
                if not math.isclose(comp.cost_usd, expected_usd, rel_tol=1e-6, abs_tol=1e-12):
                    raise ValueError(
                        f"INR FX mismatch on {comp.layer}: {comp.cost_usd} vs {expected_usd}."
                    )
            else:
                if not math.isclose(comp.cost_usd, comp.native_cost, rel_tol=1e-9, abs_tol=1e-12):
                    raise ValueError(
                        f"USD mismatch on {comp.layer}: {comp.cost_usd} vs {comp.native_cost}."
                    )

        override_used = any(c.pricing_status == "user_supplied" for c in self.components)
        if self.assumptions.user_override_applied != override_used:
            raise ValueError(
                "assumptions.user_override_applied must match presence of user_supplied components."
            )

        if self.estimate_completeness == "complete":
            if len(self.components) < 1 or self.unpriced_components:
                raise ValueError(
                    "complete estimate requires len(components) >= 1 and empty unpriced_components."
                )
            if len(priced_with_usage) != len(self.components):
                raise ValueError(
                    "complete estimate requires all components priced with available usage."
                )
            if self.complete_total_cost_usd is None or not math.isclose(
                self.complete_total_cost_usd,
                self.known_components_subtotal_usd,
                rel_tol=1e-9,
                abs_tol=1e-12,
            ):
                raise ValueError(
                    "complete_total_cost_usd must match known_components_subtotal_usd."
                )
        elif self.estimate_completeness == "unpriced":
            if self.complete_total_cost_usd is not None:
                raise ValueError("complete_total_cost_usd must be None when unpriced.")
            if priced_with_usage or self.known_components_subtotal_usd != 0.0:
                raise ValueError(
                    "unpriced estimate must have zero priced-with-usage components and 0.0 subtotal."
                )
        else:
            if self.complete_total_cost_usd is not None:
                raise ValueError("complete_total_cost_usd must be None when partial.")
            if not priced_with_usage or not self.unpriced_components:
                raise ValueError(
                    "partial estimate requires both priced-with-usage and unpriced components."
                )

        if self.billed_call_count == 0 or self.estimate_completeness != "complete":
            scaled_fields = (
                self.cost_per_executed_call_usd,
                self.cost_per_successful_call_usd,
                self.per_call_cost_usd,
                self.per_50_calls_cost_usd,
                self.per_100_calls_cost_usd,
                self.per_1000_calls_cost_usd,
            )
            if any(v is not None for v in scaled_fields):
                raise ValueError(
                    "Per-call and scaled cost fields must be None when incomplete or billed_call_count == 0."
                )
            for proj in self.monthly_projections:
                if proj.variable_cost_usd is not None or proj.total_cost_usd is not None:
                    raise ValueError(
                        "Monthly projections must have null variable/total cost when incomplete or billed_call_count == 0."
                    )
        return self


class ScenarioCostComparison(_StrictFrozenModel):
    """Cross-stack comparison summary computed over identical recorded workload usage."""

    stack_name: str = Field(min_length=1)
    estimate_completeness: EstimateCompleteness
    billed_call_count: int = Field(ge=0)
    per_call_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    per_50_calls_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    per_100_calls_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    per_1000_calls_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    known_components_subtotal_usd: float = Field(ge=0.0)
    unpriced_components: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @field_validator(
        "billed_call_count",
        "per_call_cost_usd",
        "per_50_calls_cost_usd",
        "per_100_calls_cost_usd",
        "per_1000_calls_cost_usd",
        "known_components_subtotal_usd",
        mode="before",
    )
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @model_validator(mode="after")
    def _check_comparison_nulling(self) -> ScenarioCostComparison:
        if self.estimate_completeness != "complete" or self.billed_call_count == 0:
            if any(
                v is not None
                for v in (
                    self.per_call_cost_usd,
                    self.per_50_calls_cost_usd,
                    self.per_100_calls_cost_usd,
                    self.per_1000_calls_cost_usd,
                )
            ):
                raise ValueError(
                    "ScenarioCostComparison scaled costs must be None when incomplete or billed_call_count == 0."
                )
        return self


class ReproducibilityMetadata(_StrictFrozenModel):
    """Run provenance metadata for deterministic reproduction and auditability."""

    git_revision: str
    git_dirty: bool
    python_version: str = Field(min_length=1)
    platform: str = Field(min_length=1)
    timestamp_utc: str
    config_sha256: str
    workload_sha256: str
    pricing_catalog_version: str = Field(min_length=1)
    pricing_retrieved_date: str
    seed: int

    @field_validator("seed", mode="before")
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @field_validator("git_revision")
    @classmethod
    def _check_git_rev(cls, value: str) -> str:
        if not GIT_REV_RE.fullmatch(value):
            raise ValueError(f"git_revision must be 40-char hex or 'unknown': {value!r}")
        return value

    @field_validator("timestamp_utc")
    @classmethod
    def _check_ts(cls, value: str) -> str:
        return validate_timestamp_utc_str(value, "timestamp_utc")

    @field_validator("config_sha256", "workload_sha256")
    @classmethod
    def _check_sha(cls, value: str, info: Any) -> str:
        if not SHA256_RE.fullmatch(value):
            raise ValueError(f"{info.field_name} must be 64 lowercase hex chars: {value!r}")
        return value

    @field_validator("pricing_retrieved_date")
    @classmethod
    def _check_date(cls, value: str) -> str:
        return validate_iso_date_str(value, "pricing_retrieved_date")


class BenchmarkReport(_StrictFrozenModel):
    """Top-level serializable Milestone 30 benchmark and cost-model report."""

    schema_version: Literal["1.0.0"] = SCHEMA_VERSION
    label: str = Field(min_length=1)
    execution_mode: ExecutionMode
    is_live: bool
    completion_status: CompletionStatus
    config: BenchmarkRunConfig
    workload_id: str = Field(min_length=1)
    reproducibility: ReproducibilityMetadata
    warmup_summary: WarmupSummary
    reliability: ReliabilitySummary
    latencies: dict[str, Optional[LatencyDistribution]]
    resource_usage: ResourceUsageSummary
    cost_estimate: Optional[CostEstimateReport] = None
    cost_comparisons: list[ScenarioCostComparison] = Field(default_factory=list)
    call_results: list[CallResult] = Field(default_factory=list)
    live_provider_calls: int = Field(ge=0)
    limitations: list[str] = Field(default_factory=list)

    @field_validator("live_provider_calls", mode="before")
    @classmethod
    def _no_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, info.field_name)

    @model_validator(mode="after")
    def _check_report_invariants(self) -> BenchmarkReport:
        if self.is_live != (self.execution_mode == "live_provider"):
            raise ValueError("is_live must equal (execution_mode == 'live_provider').")
        expected_banner = EXECUTION_MODE_BANNERS[self.execution_mode]
        if self.label != expected_banner:
            raise ValueError(
                f"label must equal {expected_banner!r} for execution_mode={self.execution_mode!r}."
            )
        if not self.is_live:
            if self.live_provider_calls != 0:
                raise ValueError("live_provider_calls must be 0 in offline modes.")
            if (
                self.cost_estimate is not None
                and self.cost_estimate.local_execution_api_cost_usd != 0.0
            ):
                raise ValueError(
                    "local_execution_api_cost_usd must be 0.0 in offline modes."
                )
        if len(self.call_results) != self.reliability.executed_calls:
            raise ValueError("len(call_results) must equal reliability.executed_calls.")
        if self.reliability.planned_calls != self.config.total_calls:
            raise ValueError("reliability.planned_calls must equal config.total_calls.")
        if self.reproducibility.config_sha256 != self.config.config_sha256:
            raise ValueError("reproducibility.config_sha256 must match config.config_sha256.")
        if self.reproducibility.seed != self.config.seed:
            raise ValueError("reproducibility.seed must match config.seed.")
        expected_status = determine_completion_status(
            planned_calls=self.reliability.planned_calls,
            executed_calls=self.reliability.executed_calls,
            unstarted_calls=self.reliability.unstarted_calls,
            cancelled_calls=self.reliability.cancelled_calls,
            external_stop_triggered=self.reliability.external_stop_triggered,
        )
        if self.completion_status != expected_status:
            raise ValueError(
                f"completion_status={self.completion_status!r} != expected {expected_status!r}."
            )
        return self
