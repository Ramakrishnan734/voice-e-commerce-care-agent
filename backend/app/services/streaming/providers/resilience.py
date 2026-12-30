"""Monotonic TimeoutBudget, non-amplifying RetryPolicy, and lease-based ProviderCircuitBreaker."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import math
import random
import time
from typing import Any, Literal, Optional, TypeVar

from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.providers.errors import (
    NormalizedProviderError,
    ProviderCircuitOpenError,
    ProviderLayer,
    RETRYABLE_CATEGORIES,
    normalize_provider_error,
)

_T = TypeVar("_T")
CircuitState = Literal["closed", "open", "half_open"]


def _validate_positive_finite(value: Any, name: str, *, max_value: Optional[float] = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite numeric value (bool not allowed).")
    num = float(value)
    if not math.isfinite(num) or num <= 0.0:
        raise ValueError(f"{name} must be finite and > 0.")
    if max_value is not None and num > max_value:
        raise ValueError(f"{name} must be <= {max_value}.")
    return num


def _validate_non_negative_finite(value: Any, name: str, *, max_value: Optional[float] = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite numeric value (bool not allowed).")
    num = float(value)
    if not math.isfinite(num) or num < 0.0:
        raise ValueError(f"{name} must be finite and >= 0.")
    if max_value is not None and num > max_value:
        raise ValueError(f"{name} must be <= {max_value}.")
    return num


def _validate_strict_int(value: Any, name: str, *, min_value: int, max_value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer (bool not allowed).")
    if value < min_value or value > max_value:
        raise ValueError(f"{name} must be in [{min_value}, {max_value}].")
    return value


@dataclass(frozen=True)
class TimeoutBudget:
    """Monotonic per-turn timeout budget shared across attempts to prevent retry amplification."""

    connect_seconds: float
    first_event_seconds: float
    overall_seconds: float
    clock: Callable[[], float] = time.perf_counter
    started_at: float = field(default=0.0)

    def __post_init__(self) -> None:
        conn = _validate_positive_finite(self.connect_seconds, "connect_seconds")
        first = _validate_positive_finite(self.first_event_seconds, "first_event_seconds")
        overall = _validate_positive_finite(self.overall_seconds, "overall_seconds")
        if conn > overall:
            raise ValueError("connect_seconds must be <= overall_seconds.")
        if first > overall:
            raise ValueError("first_event_seconds must be <= overall_seconds.")
        object.__setattr__(self, "connect_seconds", conn)
        object.__setattr__(self, "first_event_seconds", first)
        object.__setattr__(self, "overall_seconds", overall)
        if self.started_at == 0.0:
            object.__setattr__(self, "started_at", float(self.clock()))

    def elapsed_seconds(self) -> float:
        return max(0.0, float(self.clock()) - self.started_at)

    def remaining_overall(self) -> float:
        return max(0.0, self.overall_seconds - self.elapsed_seconds())

    def remaining_connect(self) -> float:
        return max(0.0, min(self.connect_seconds, self.remaining_overall()))

    def remaining_first_event(self) -> float:
        return max(0.0, min(self.first_event_seconds, self.remaining_overall()))


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded, non-amplifying retry policy for pre-output transient failures only."""

    max_attempts: int = 2
    base_delay_seconds: float = 0.1
    max_delay_seconds: float = 1.0
    jitter_ratio: float = 0.1

    def __post_init__(self) -> None:
        attempts = _validate_strict_int(self.max_attempts, "max_attempts", min_value=1, max_value=3)
        base = _validate_non_negative_finite(self.base_delay_seconds, "base_delay_seconds", max_value=10.0)
        cap = _validate_non_negative_finite(self.max_delay_seconds, "max_delay_seconds", max_value=10.0)
        jitter = _validate_non_negative_finite(self.jitter_ratio, "jitter_ratio", max_value=1.0)
        if base > cap:
            raise ValueError("base_delay_seconds must be <= max_delay_seconds.")
        object.__setattr__(self, "max_attempts", attempts)
        object.__setattr__(self, "base_delay_seconds", base)
        object.__setattr__(self, "max_delay_seconds", cap)
        object.__setattr__(self, "jitter_ratio", jitter)

    def compute_delay(
        self,
        attempt: int,
        *,
        retry_after_seconds: Optional[float] = None,
        rng_fn: Callable[[], float] = random.random,
    ) -> float:
        """Compute bounded backoff delay (respecting capped Retry-After and jitter)."""
        if retry_after_seconds is not None and math.isfinite(retry_after_seconds) and retry_after_seconds >= 0.0:
            return min(retry_after_seconds, self.max_delay_seconds)
        raw_delay = min(self.base_delay_seconds * (2 ** max(0, attempt - 1)), self.max_delay_seconds)
        if self.jitter_ratio > 0.0 and raw_delay > 0.0:
            sample = max(0.0, min(1.0, float(rng_fn())))
            raw_delay = min(self.max_delay_seconds, raw_delay * (1.0 + self.jitter_ratio * sample))
        return raw_delay


async def _sleep_or_cancel(
    delay: float,
    *,
    cancel_token: Optional[TurnCancellationToken],
    sleep_fn: Callable[[float], Awaitable[None]],
) -> None:
    if cancel_token is not None and cancel_token.is_cancelled:
        raise asyncio.CancelledError()
    if delay <= 0.0:
        return
    if cancel_token is None:
        await sleep_fn(delay)
        return
    sleep_task = asyncio.create_task(sleep_fn(delay))
    cancel_task = asyncio.create_task(cancel_token.cancel_event.wait())
    try:
        done, _ = await asyncio.wait({sleep_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED)
        if cancel_task in done and cancel_token.is_cancelled:
            raise asyncio.CancelledError()
        if sleep_task in done:
            sleep_task.result()
    finally:
        for task in (sleep_task, cancel_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(sleep_task, cancel_task, return_exceptions=True)


async def execute_with_retry(
    operation: Callable[[int, TimeoutBudget], Awaitable[_T]],
    *,
    policy: RetryPolicy,
    budget: TimeoutBudget,
    layer: ProviderLayer,
    provider: str,
    cancel_token: Optional[TurnCancellationToken] = None,
    has_emitted_output: Optional[Callable[[], bool]] = None,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    rng_fn: Callable[[], float] = random.random,
) -> _T:
    """Execute an async pre-output operation with bounded retry, budget clamping, and cancellation."""
    last_exc: Optional[Exception] = None
    for attempt in range(1, policy.max_attempts + 1):
        if cancel_token is not None and cancel_token.is_cancelled:
            raise asyncio.CancelledError()
        if budget.remaining_overall() <= 0.0:
            if last_exc is not None:
                raise last_exc
            raise NormalizedProviderError(
                layer=layer,
                provider=provider,
                category="timeout",
                code=f"{layer}_connect_timeout",
                message="Provider timeout budget exhausted before attempt.",
                retryable=False,
            )
        try:
            return await operation(attempt, budget)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            last_exc = exc
            emitted = bool(has_emitted_output()) if has_emitted_output is not None else False
            normalized = normalize_provider_error(
                exc,
                layer=layer,
                provider=provider,
                partial_output_emitted=emitted,
            )
            if (
                attempt >= policy.max_attempts
                or not normalized.retryable
                or normalized.category not in RETRYABLE_CATEGORIES
                or emitted
            ):
                raise
            delay = policy.compute_delay(
                attempt,
                retry_after_seconds=normalized.retry_after_seconds,
                rng_fn=rng_fn,
            )
            if budget.remaining_overall() <= delay or budget.remaining_overall() <= 0.0:
                raise
            await _sleep_or_cancel(delay, cancel_token=cancel_token, sleep_fn=sleep_fn)

    assert last_exc is not None
    raise last_exc


class CircuitPermit:
    """Idempotent per-attempt circuit lease guaranteeing half-open probe release on exit."""

    def __init__(
        self,
        breaker: Optional["ProviderCircuitBreaker"],
        *,
        is_probe: bool,
    ) -> None:
        self._breaker = breaker
        self._is_probe = is_probe
        self._settled = False

    @property
    def is_probe(self) -> bool:
        return self._is_probe

    def record_success(self) -> None:
        if self._settled:
            return
        self._settled = True
        if self._breaker is not None:
            self._breaker._on_success(is_probe=self._is_probe)

    def record_failure(self, error: NormalizedProviderError) -> None:
        if self._settled:
            return
        self._settled = True
        if self._breaker is not None:
            self._breaker._on_failure(error, is_probe=self._is_probe)

    def release(self) -> None:
        if self._settled:
            return
        self._settled = True
        if self._breaker is not None:
            self._breaker._on_release(is_probe=self._is_probe)

    def __enter__(self) -> "CircuitPermit":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Literal[False]:
        self.release()
        return False


class ProviderCircuitBreaker:
    """Single-provider circuit breaker with read-only inspection and leak-proof probe leases."""

    def __init__(
        self,
        *,
        layer: ProviderLayer,
        provider: str,
        failure_threshold: int = 5,
        recovery_timeout_seconds: float = 30.0,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._layer = layer
        self._provider = provider
        self._failure_threshold = _validate_strict_int(
            failure_threshold, "failure_threshold", min_value=1, max_value=100
        )
        self._recovery_timeout_seconds = _validate_positive_finite(
            recovery_timeout_seconds, "recovery_timeout_seconds", max_value=3600.0
        )
        self._clock = clock
        self._state: CircuitState = "closed"
        self._consecutive_failures: int = 0
        self._opened_at: Optional[float] = None
        self._half_open_probe_in_flight: bool = False

    def _effective_state(self, *, mutate_open_to_half_open: bool) -> CircuitState:
        if self._state == "open" and self._opened_at is not None:
            if (float(self._clock()) - self._opened_at) >= self._recovery_timeout_seconds:
                if mutate_open_to_half_open:
                    self._state = "half_open"
                    self._half_open_probe_in_flight = False
                return "half_open"
        return self._state

    def peek_state(self) -> CircuitState:
        """Read-only state inspection (never acquires a half-open probe slot)."""
        return self._effective_state(mutate_open_to_half_open=False)

    def check_not_open(self) -> None:
        """Read-only guard for routers: raises if open and recovery window has not elapsed."""
        if self._effective_state(mutate_open_to_half_open=False) == "open":
            raise ProviderCircuitOpenError(layer=self._layer, provider=self._provider)

    def acquire_permit(self) -> CircuitPermit:
        """Atomically acquire a per-attempt lease (claiming the single half-open probe slot if due)."""
        state = self._effective_state(mutate_open_to_half_open=True)
        if state == "open":
            raise ProviderCircuitOpenError(layer=self._layer, provider=self._provider)
        if state == "half_open":
            if self._half_open_probe_in_flight:
                raise ProviderCircuitOpenError(
                    layer=self._layer,
                    provider=self._provider,
                    message=(
                        f"{self._layer.upper()} provider '{self._provider}' "
                        "half-open probe is already in flight."
                    ),
                )
            self._half_open_probe_in_flight = True
            return CircuitPermit(self, is_probe=True)
        return CircuitPermit(self, is_probe=False)

    def _on_success(self, *, is_probe: bool) -> None:
        if self._state != "closed" and not is_probe:
            return
        self._state = "closed"
        self._consecutive_failures = 0
        self._opened_at = None
        self._half_open_probe_in_flight = False

    def _on_failure(self, error: NormalizedProviderError, *, is_probe: bool) -> None:
        if is_probe:
            self._half_open_probe_in_flight = False
        elif self._state != "closed":
            return
        # Never let non-retryable categories (cancel, auth, quota, config, capability,
        # invalid_input, protocol, unknown, circuit_open) trip a healthy provider.
        if error.category not in RETRYABLE_CATEGORIES:
            return
        if is_probe or self._state == "half_open":
            self._state = "open"
            self._opened_at = float(self._clock())
            return
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._failure_threshold:
            self._state = "open"
            self._opened_at = float(self._clock())

    def _on_release(self, *, is_probe: bool) -> None:
        if is_probe:
            self._half_open_probe_in_flight = False


class ProviderCircuitRegistry:
    """Registry of per-(layer, provider) circuit breakers (opt-in, disabled by default)."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        failure_threshold: int = 5,
        recovery_timeout_seconds: float = 30.0,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean.")
        self._enabled = enabled
        self._failure_threshold = _validate_strict_int(
            failure_threshold, "failure_threshold", min_value=1, max_value=100
        )
        self._recovery_timeout_seconds = _validate_positive_finite(
            recovery_timeout_seconds, "recovery_timeout_seconds", max_value=3600.0
        )
        self._clock = clock
        self._breakers: dict[tuple[ProviderLayer, str], ProviderCircuitBreaker] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    def _get_or_create(self, layer: ProviderLayer, provider: str) -> ProviderCircuitBreaker:
        key = (layer, provider.strip().lower())
        breaker = self._breakers.get(key)
        if breaker is None:
            breaker = ProviderCircuitBreaker(
                layer=layer,
                provider=key[1],
                failure_threshold=self._failure_threshold,
                recovery_timeout_seconds=self._recovery_timeout_seconds,
                clock=self._clock,
            )
            self._breakers[key] = breaker
        return breaker

    def peek_state(self, layer: ProviderLayer, provider: str) -> Optional[CircuitState]:
        if not self._enabled:
            return None
        key = (layer, provider.strip().lower())
        breaker = self._breakers.get(key)
        if breaker is None:
            return "closed"
        return breaker.peek_state()

    def check_not_open(self, layer: ProviderLayer, provider: str) -> None:
        if not self._enabled:
            return
        self._get_or_create(layer, provider).check_not_open()

    def acquire_permit(self, layer: ProviderLayer, provider: str) -> CircuitPermit:
        if not self._enabled:
            return CircuitPermit(None, is_probe=False)
        return self._get_or_create(layer, provider).acquire_permit()
