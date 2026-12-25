"""Isolated confidence, 3-band hysteresis, duration, cooldown, and dedup barge-in gate."""

from collections.abc import Callable
from dataclasses import dataclass
import math
import time
from typing import Optional

from app.core.config import Settings
from app.services.streaming.vad.events import (
    VADErrorEvent,
    VADEvent,
    VADResetEvent,
    VADSpeechContinueEvent,
    VADSpeechEndEvent,
    VADSpeechStartEvent,
)
from app.services.streaming.vad.framing import WINDOW_DURATION_MS


@dataclass(frozen=True)
class BargeInConfig:
    """Validated server-side barge-in gating configuration (M25 Gate 2)."""

    enabled: bool = False
    allow_during_processing: bool = True
    speech_threshold: float = 0.65
    neg_threshold: float = 0.35
    min_speech_ms: int = 160
    cooldown_ms: int = 250
    history_patch_enabled: bool = True
    window_duration_ms: float = WINDOW_DURATION_MS

    def validate(self) -> None:
        if not isinstance(self.enabled, bool):
            raise ValueError("barge_in_enabled must be a bool.")
        if not isinstance(self.allow_during_processing, bool):
            raise ValueError("barge_in_allow_during_processing must be a bool.")
        if not isinstance(self.history_patch_enabled, bool):
            raise ValueError("barge_in_history_patch_enabled must be a bool.")
        if (
            isinstance(self.speech_threshold, bool)
            or not isinstance(self.speech_threshold, (int, float))
            or not math.isfinite(self.speech_threshold)
            or not (0.0 < self.speech_threshold <= 1.0)
        ):
            raise ValueError("barge_in_speech_threshold must be a finite number in (0.0, 1.0].")
        if (
            isinstance(self.neg_threshold, bool)
            or not isinstance(self.neg_threshold, (int, float))
            or not math.isfinite(self.neg_threshold)
            or not (0.0 <= self.neg_threshold <= self.speech_threshold)
        ):
            raise ValueError(
                "neg_threshold must satisfy 0.0 <= neg_threshold <= barge_in_speech_threshold."
            )
        if (
            isinstance(self.min_speech_ms, bool)
            or not isinstance(self.min_speech_ms, int)
            or not (32 <= self.min_speech_ms <= 2000)
        ):
            raise ValueError("barge_in_min_speech_ms must be an integer in [32, 2000].")
        if (
            isinstance(self.cooldown_ms, bool)
            or not isinstance(self.cooldown_ms, int)
            or not (0 <= self.cooldown_ms <= 5000)
        ):
            raise ValueError("barge_in_cooldown_ms must be an integer in [0, 5000].")
        if (
            isinstance(self.window_duration_ms, bool)
            or not isinstance(self.window_duration_ms, (int, float))
            or not math.isfinite(self.window_duration_ms)
            or self.window_duration_ms <= 0.0
        ):
            raise ValueError("window_duration_ms must be a finite positive number.")

    @classmethod
    def from_settings(cls, settings: Settings) -> "BargeInConfig":
        if settings.barge_in_speech_threshold < settings.vad_neg_threshold:
            raise ValueError(
                "barge_in_speech_threshold must be >= vad_neg_threshold."
            )
        cfg = cls(
            enabled=settings.barge_in_enabled,
            allow_during_processing=settings.barge_in_allow_during_processing,
            speech_threshold=settings.barge_in_speech_threshold,
            neg_threshold=settings.vad_neg_threshold,
            min_speech_ms=settings.barge_in_min_speech_ms,
            cooldown_ms=settings.barge_in_cooldown_ms,
            history_patch_enabled=settings.barge_in_history_patch_enabled,
        )
        cfg.validate()
        return cfg


@dataclass(frozen=True)
class BargeInDecision:
    """Deterministic decision returned by `BargeInGate.evaluate()`."""

    should_trigger: bool
    reason: str
    probability: float = 0.0
    sustained_ms: float = 0.0
    generation_id: int = 0


class BargeInGate:
    """Per-session barge-in qualifier decoupled from pure Silero VAD endpointing.

    Applies a 3-band hysteresis rule across 32 ms speech windows:
    - `prob >= speech_threshold`: accumulate `window_duration_ms`
    - `neg_threshold <= prob < speech_threshold`: hold accumulated duration
    - `prob < neg_threshold`: reset accumulated duration to `0.0`
    """

    def __init__(
        self,
        config: Optional[BargeInConfig] = None,
        *,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self._config = config or BargeInConfig()
        self._config.validate()
        self._neg_threshold: float = self._config.neg_threshold
        self._clock: Callable[[], float] = clock or time.monotonic

        self._sustained_ms: float = 0.0
        self._tracked_generation_id: Optional[int] = None
        self._last_cancelled_generation_id: Optional[int] = None
        self._last_trigger_monotonic_ms: Optional[float] = None

    @property
    def config(self) -> BargeInConfig:
        return self._config

    @property
    def neg_threshold(self) -> float:
        return self._neg_threshold

    @property
    def sustained_ms(self) -> float:
        return self._sustained_ms

    @property
    def last_cancelled_generation_id(self) -> Optional[int]:
        return self._last_cancelled_generation_id

    @property
    def last_trigger_monotonic_ms(self) -> Optional[float]:
        return self._last_trigger_monotonic_ms

    def update_neg_threshold(self, neg_threshold: float) -> None:
        """Update the lower hysteresis reset band while clamping to `speech_threshold`."""
        if not math.isfinite(neg_threshold) or neg_threshold < 0.0:
            raise ValueError("neg_threshold must be a finite non-negative number.")
        self._neg_threshold = min(neg_threshold, self._config.speech_threshold)

    def reset(self, reason: str = "reset") -> None:
        """Reset transient speech accumulation while preserving cooldown and generation dedup."""
        _ = reason
        self._sustained_ms = 0.0
        self._tracked_generation_id = None

    def _apply_window_probability(self, probability: float) -> None:
        if probability >= self._config.speech_threshold:
            self._sustained_ms += self._config.window_duration_ms
        elif probability < self._neg_threshold:
            self._sustained_ms = 0.0
        # Else (neg_threshold <= probability < speech_threshold): hold sustained_ms.

    def evaluate(
        self,
        event: VADEvent,
        *,
        effective_enabled: bool,
        has_active_response: bool,
        is_draining_or_terminal: bool,
        stage_allowed: bool,
        active_generation_id: int,
    ) -> BargeInDecision:
        """Score one VAD event against all seven M25 §C.2 qualification rules."""
        if isinstance(event, (VADSpeechEndEvent, VADResetEvent, VADErrorEvent)):
            self.reset(reason=event.event_type)
            return BargeInDecision(should_trigger=False, reason="reset", generation_id=active_generation_id)

        if not isinstance(event, (VADSpeechStartEvent, VADSpeechContinueEvent)):
            return BargeInDecision(should_trigger=False, reason="ignored", generation_id=active_generation_id)

        if not effective_enabled:
            self._sustained_ms = 0.0
            return BargeInDecision(should_trigger=False, reason="disabled", generation_id=active_generation_id)

        if is_draining_or_terminal:
            self._sustained_ms = 0.0
            return BargeInDecision(
                should_trigger=False,
                reason="draining_or_terminal",
                generation_id=active_generation_id,
            )

        if not has_active_response:
            self._sustained_ms = 0.0
            return BargeInDecision(
                should_trigger=False,
                reason="inactive_response",
                generation_id=active_generation_id,
            )

        if not stage_allowed:
            self._sustained_ms = 0.0
            return BargeInDecision(
                should_trigger=False,
                reason="stage_not_allowed",
                generation_id=active_generation_id,
            )

        if active_generation_id != self._tracked_generation_id:
            self._sustained_ms = 0.0
            self._tracked_generation_id = active_generation_id

        if self._last_cancelled_generation_id == active_generation_id:
            return BargeInDecision(
                should_trigger=False,
                reason="already_cancelled",
                probability=event.probability,
                sustained_ms=self._sustained_ms,
                generation_id=active_generation_id,
            )

        if isinstance(event, VADSpeechStartEvent):
            self._sustained_ms = 0.0
            probs = event.pending_probabilities if event.pending_probabilities else (event.probability,)
            for p in probs:
                self._apply_window_probability(p)
        else:
            self._apply_window_probability(event.probability)

        if self._sustained_ms < self._config.min_speech_ms:
            return BargeInDecision(
                should_trigger=False,
                reason="insufficient_speech",
                probability=event.probability,
                sustained_ms=self._sustained_ms,
                generation_id=active_generation_id,
            )

        now_ms = self._clock() * 1000.0
        if (
            self._last_trigger_monotonic_ms is not None
            and (now_ms - self._last_trigger_monotonic_ms) < self._config.cooldown_ms
        ):
            # Preserve sustained_ms so continuous speech qualifies once cooldown expires.
            return BargeInDecision(
                should_trigger=False,
                reason="cooldown",
                probability=event.probability,
                sustained_ms=self._sustained_ms,
                generation_id=active_generation_id,
            )

        qualified_ms = self._sustained_ms
        self._last_cancelled_generation_id = active_generation_id
        self._last_trigger_monotonic_ms = now_ms
        self._sustained_ms = 0.0
        return BargeInDecision(
            should_trigger=True,
            reason="qualified",
            probability=event.probability,
            sustained_ms=qualified_ms,
            generation_id=active_generation_id,
        )
