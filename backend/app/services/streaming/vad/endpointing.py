"""Configurable hysteresis endpointing state machine for streaming PCM16 audio."""

from dataclasses import dataclass
import math
import time
from typing import Any, Optional

from app.core.config import Settings
from app.services.streaming.vad.base import VADEngine, VADSessionState
from app.services.streaming.vad.events import (
    VADAudioError,
    VADAudioRejectedEvent,
    VADErrorEvent,
    VADEvent,
    VADInferenceError,
    VADResetEvent,
    VADSpeechContinueEvent,
    VADSpeechEndEvent,
    VADSpeechStartEvent,
    VADState,
)
from app.services.streaming.vad.framing import PCM16Window, PCM16WindowFramer, WINDOW_DURATION_MS


@dataclass(frozen=True)
class EndpointingConfig:
    """Configurable initial endpointing thresholds (conservative Gate 1 defaults)."""

    speech_threshold: float = 0.50
    neg_threshold: float = 0.35
    min_speech_ms: int = 96
    min_silence_ms: int = 544
    min_utterance_ms: int = 160
    max_utterance_ms: int = 30000
    preroll_ms: int = 256
    idle_state_reset_seconds: float = 10.0

    def validate(self) -> None:
        if not math.isfinite(self.speech_threshold) or not (0.0 < self.speech_threshold <= 1.0):
            raise ValueError("vad_speech_threshold must be a finite number in (0.0, 1.0].")
        if not math.isfinite(self.neg_threshold) or not (0.0 <= self.neg_threshold < self.speech_threshold):
            raise ValueError("vad_neg_threshold must satisfy 0.0 <= neg_threshold < speech_threshold.")
        if self.min_speech_ms < int(WINDOW_DURATION_MS):
            raise ValueError("vad_min_speech_ms must be >= 32.")
        if self.min_silence_ms < int(WINDOW_DURATION_MS):
            raise ValueError("vad_min_silence_ms must be >= 32.")
        if self.min_utterance_ms < self.min_speech_ms:
            raise ValueError("vad_min_utterance_ms must be >= vad_min_speech_ms.")
        if not (self.min_utterance_ms <= self.max_utterance_ms <= 120000):
            raise ValueError("vad_max_utterance_ms must satisfy min_utterance_ms <= max <= 120000.")
        if not (0 <= self.preroll_ms <= 2000):
            raise ValueError("vad_preroll_ms must be in [0, 2000].")
        if not math.isfinite(self.idle_state_reset_seconds) or not (
            0.0 < self.idle_state_reset_seconds <= 3600.0
        ):
            raise ValueError("vad_idle_state_reset_seconds must be in (0, 3600].")

    @classmethod
    def from_settings(cls, settings: Settings) -> "EndpointingConfig":
        cfg = cls(
            speech_threshold=settings.vad_speech_threshold,
            neg_threshold=settings.vad_neg_threshold,
            min_speech_ms=settings.vad_min_speech_ms,
            min_silence_ms=settings.vad_min_silence_ms,
            min_utterance_ms=settings.vad_min_utterance_ms,
            max_utterance_ms=settings.vad_max_utterance_ms,
            preroll_ms=settings.vad_preroll_ms,
            idle_state_reset_seconds=settings.vad_idle_state_reset_seconds,
        )
        cfg.validate()
        return cfg

    def with_overrides(self, overrides: dict[str, Any]) -> "EndpointingConfig":
        """Validate and return a new `EndpointingConfig` applying `session.config.vad` keys."""
        allowed = {
            "speech_threshold",
            "neg_threshold",
            "min_speech_ms",
            "min_silence_ms",
            "min_utterance_ms",
            "max_utterance_ms",
            "preroll_ms",
            "idle_state_reset_seconds",
        }
        unknown = sorted(set(overrides.keys()) - allowed)
        if unknown:
            raise ValueError(f"Unsupported VAD config field(s): {', '.join(unknown)}.")

        def _float(key: str, default: float) -> float:
            val = overrides.get(key, default)
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise ValueError(f"vad.{key} must be a number.")
            return float(val)

        def _int(key: str, default: int) -> int:
            val = overrides.get(key, default)
            if isinstance(val, bool) or not isinstance(val, int):
                raise ValueError(f"vad.{key} must be an integer.")
            return val

        updated = EndpointingConfig(
            speech_threshold=_float("speech_threshold", self.speech_threshold),
            neg_threshold=_float("neg_threshold", self.neg_threshold),
            min_speech_ms=_int("min_speech_ms", self.min_speech_ms),
            min_silence_ms=_int("min_silence_ms", self.min_silence_ms),
            min_utterance_ms=_int("min_utterance_ms", self.min_utterance_ms),
            max_utterance_ms=_int("max_utterance_ms", self.max_utterance_ms),
            preroll_ms=_int("preroll_ms", self.preroll_ms),
            idle_state_reset_seconds=_float(
                "idle_state_reset_seconds", self.idle_state_reset_seconds
            ),
        )
        updated.validate()
        return updated


class EndpointingStateMachine:
    """Per-session VAD state machine: IDLE -> PENDING_SPEECH -> SPEAKING -> TRAILING_SILENCE -> IDLE."""

    def __init__(
        self,
        *,
        engine: VADEngine,
        config: Optional[EndpointingConfig] = None,
        sample_rate: int = 16000,
        max_chunk_bytes: int = 65536,
    ) -> None:
        self._engine = engine
        self._config = config or EndpointingConfig()
        self._config.validate()
        self._framer = PCM16WindowFramer(
            sample_rate=sample_rate,
            preroll_ms=self._config.preroll_ms,
            max_chunk_bytes=max_chunk_bytes,
        )
        self._vad_state: VADSessionState = engine.create_session_state()

        self._state: VADState = VADState.IDLE
        self._pending_windows: list[PCM16Window] = []
        self._pending_probabilities: list[float] = []
        self._pending_speech_ms: float = 0.0
        self._pending_onset_frame_seq: int = 0
        self._speech_duration_ms: float = 0.0
        self._silence_duration_ms: float = 0.0
        self._utterance_duration_ms: float = 0.0
        self._idle_silence_ms: float = 0.0
        self._onset_perf_ts: float = 0.0
        self._is_closed: bool = False
        self._epoch: int = 0
        self._session_created_ts: float = time.perf_counter()

        # Diagnostic metrics
        self.windows_processed: int = 0
        self.last_inference_ms: float = 0.0
        self.last_probability: float = 0.0

    @property
    def state(self) -> VADState:
        return self._state

    @property
    def config(self) -> EndpointingConfig:
        return self._config

    @property
    def framer(self) -> PCM16WindowFramer:
        return self._framer

    @property
    def vad_session_state(self) -> VADSessionState:
        return self._vad_state

    @property
    def is_closed(self) -> bool:
        return self._is_closed

    def _elapsed_ms(self) -> float:
        return round((time.perf_counter() - self._session_created_ts) * 1000.0, 2)

    def _clear_utterance_counters(self) -> None:
        self._pending_windows.clear()
        self._pending_probabilities.clear()
        self._pending_speech_ms = 0.0
        self._pending_onset_frame_seq = 0
        self._speech_duration_ms = 0.0
        self._silence_duration_ms = 0.0
        self._utterance_duration_ms = 0.0
        self._onset_perf_ts = 0.0
        self._state = VADState.IDLE

    async def process_pcm(
        self,
        pcm_bytes: bytes,
        *,
        sample_rate: int = 16000,
        frame_seq: int = 0,
    ) -> list[VADEvent]:
        """Frame PCM16 audio, execute off-loop VAD inference, and emit endpointing events."""
        if self._is_closed:
            return []

        try:
            windows, rate_changed = self._framer.feed(
                pcm_bytes, sample_rate=sample_rate, frame_seq=frame_seq
            )
        except VADAudioError as exc:
            return [VADAudioRejectedEvent(code=exc.code, message=exc.message, frame_seq=frame_seq)]

        events: list[VADEvent] = []
        if rate_changed:
            self._epoch += 1
            self._clear_utterance_counters()
            self._idle_silence_ms = 0.0
            self._vad_state.reset("sample_rate_changed")
            events.append(VADResetEvent(reason="sample_rate_changed"))

        for win in windows:
            epoch = self._epoch
            try:
                result = await self._engine.infer(
                    win.pcm_bytes,
                    sample_rate=win.sample_rate,
                    session_state=self._vad_state,
                )
            except VADInferenceError as exc:
                if self._is_closed or self._epoch != epoch:
                    return events
                self.reset("vad_inference_error")
                events.append(VADErrorEvent(code=exc.code, message=exc.message, recoverable=True))
                return events

            if self._is_closed or self._epoch != epoch:
                return events

            self.windows_processed += 1
            self.last_inference_ms = result.inference_ms
            self.last_probability = result.probability
            events.extend(self._step_window(win, result.probability, result.inference_ms))

        return events

    def _step_window(
        self,
        win: PCM16Window,
        prob: float,
        inference_ms: float,
    ) -> list[VADEvent]:
        cfg = self._config
        dur = win.duration_ms
        out: list[VADEvent] = []

        if self._state == VADState.IDLE:
            if prob >= cfg.speech_threshold:
                self._state = VADState.PENDING_SPEECH
                self._pending_windows = [win]
                self._pending_probabilities = [prob]
                self._pending_speech_ms = dur
                self._pending_onset_frame_seq = win.frame_seq
                self._onset_perf_ts = time.perf_counter()
                self._idle_silence_ms = 0.0
                if self._pending_speech_ms >= cfg.min_speech_ms:
                    out.append(self._confirm_speech_start(prob, inference_ms))
            else:
                self._framer.push_preroll(win)
                self._idle_silence_ms += dur
                if self._idle_silence_ms >= cfg.idle_state_reset_seconds * 1000.0:
                    self._idle_silence_ms = 0.0
                    self._vad_state.reset("idle_silence_reset")
                    out.append(VADResetEvent(reason="idle_silence_reset"))
            return out

        if self._state == VADState.PENDING_SPEECH:
            if prob >= cfg.neg_threshold:
                self._pending_windows.append(win)
                self._pending_probabilities.append(prob)
                self._pending_speech_ms += dur
                if self._pending_speech_ms >= cfg.min_speech_ms:
                    out.append(self._confirm_speech_start(prob, inference_ms))
            else:
                # False start: fold pending windows back into pre-roll ring and return to IDLE.
                for pending in self._pending_windows:
                    self._framer.push_preroll(pending)
                self._framer.push_preroll(win)
                self._pending_windows.clear()
                self._pending_probabilities.clear()
                self._pending_speech_ms = 0.0
                self._pending_onset_frame_seq = 0
                self._onset_perf_ts = 0.0
                self._state = VADState.IDLE
            return out

        if self._state == VADState.SPEAKING:
            self._utterance_duration_ms += dur
            if prob >= cfg.neg_threshold:
                self._speech_duration_ms += dur
                self._silence_duration_ms = 0.0
                out.append(
                    VADSpeechContinueEvent(
                        pcm_bytes=win.pcm_bytes,
                        probability=prob,
                        frame_seq=win.frame_seq,
                        speech_duration_ms=self._speech_duration_ms,
                        inference_ms=inference_ms,
                    )
                )
            else:
                out.append(
                    VADSpeechContinueEvent(
                        pcm_bytes=win.pcm_bytes,
                        probability=prob,
                        frame_seq=win.frame_seq,
                        speech_duration_ms=self._speech_duration_ms,
                        inference_ms=inference_ms,
                    )
                )
                self._silence_duration_ms = dur
                self._state = VADState.TRAILING_SILENCE
                if self._silence_duration_ms >= cfg.min_silence_ms:
                    out.append(self._finalize_utterance())
                    return out

            if self._utterance_duration_ms >= cfg.max_utterance_ms:
                out.append(self._finalize_utterance(force_reason="max_utterance"))
            return out

        # TRAILING_SILENCE
        self._utterance_duration_ms += dur
        if prob >= cfg.speech_threshold:
            # Speaker resumed after brief intra-utterance pause.
            self._speech_duration_ms += dur
            self._silence_duration_ms = 0.0
            self._state = VADState.SPEAKING
            out.append(
                VADSpeechContinueEvent(
                    pcm_bytes=win.pcm_bytes,
                    probability=prob,
                    frame_seq=win.frame_seq,
                    speech_duration_ms=self._speech_duration_ms,
                    inference_ms=inference_ms,
                )
            )
            if self._utterance_duration_ms >= cfg.max_utterance_ms:
                out.append(self._finalize_utterance(force_reason="max_utterance"))
            return out

        out.append(
            VADSpeechContinueEvent(
                pcm_bytes=win.pcm_bytes,
                probability=prob,
                frame_seq=win.frame_seq,
                speech_duration_ms=self._speech_duration_ms,
                inference_ms=inference_ms,
            )
        )
        self._silence_duration_ms += dur
        if self._silence_duration_ms >= cfg.min_silence_ms:
            out.append(self._finalize_utterance())
        elif self._utterance_duration_ms >= cfg.max_utterance_ms:
            out.append(self._finalize_utterance(force_reason="max_utterance"))
        return out

    def _confirm_speech_start(self, prob: float, inference_ms: float) -> VADSpeechStartEvent:
        preroll_items = self._framer.drain_preroll()
        combined = tuple(w.pcm_bytes for w in preroll_items) + tuple(
            w.pcm_bytes for w in self._pending_windows
        )
        pending_probs = tuple(self._pending_probabilities)
        onset_seq = self._pending_onset_frame_seq
        speech_ms = self._pending_speech_ms
        self._pending_windows.clear()
        self._pending_probabilities.clear()
        self._pending_speech_ms = 0.0
        self._pending_onset_frame_seq = 0
        self._speech_duration_ms = speech_ms
        self._utterance_duration_ms = speech_ms
        self._silence_duration_ms = 0.0
        self._state = VADState.SPEAKING
        return VADSpeechStartEvent(
            probability=prob,
            frame_seq=onset_seq,
            vad_onset_ms=self._elapsed_ms(),
            preroll_pcm=combined,
            inference_ms=inference_ms,
            pending_probabilities=pending_probs,
        )

    def _finalize_utterance(
        self,
        *,
        force_reason: Optional[str] = None,
        trailing_pcm: bytes = b"",
    ) -> VADSpeechEndEvent:
        speech_ms = self._speech_duration_ms
        silence_ms = self._silence_duration_ms
        if force_reason == "manual_eos":
            is_valid = True
            reason = "manual_eos"
        elif force_reason == "max_utterance":
            is_valid = speech_ms >= self._config.min_utterance_ms
            reason = "max_utterance" if is_valid else "short_utterance_rejected"
        elif speech_ms < self._config.min_utterance_ms:
            is_valid = False
            reason = "short_utterance_rejected"
        else:
            is_valid = True
            reason = "silence"

        self._clear_utterance_counters()
        self._idle_silence_ms = 0.0
        # Preserve unconsumed sub-window carry across utterance endpoints (e.g. 20 ms chunks).
        self._framer.clear_preroll()
        self._vad_state.reset(f"utterance_end:{reason}")
        return VADSpeechEndEvent(
            speech_duration_ms=speech_ms,
            silence_duration_ms=silence_ms,
            vad_endpoint_ms=self._elapsed_ms(),
            reason=reason,  # type: ignore[arg-type]
            is_valid_utterance=is_valid,
            trailing_pcm=trailing_pcm,
        )

    def flush_manual_eos(self) -> list[VADEvent]:
        """Flush active utterance on explicit manual EOS without triggering STT on silence."""
        if self._is_closed:
            return []
        if self._state in (VADState.SPEAKING, VADState.TRAILING_SILENCE):
            trailing = self._framer.drain_carry()
            return [self._finalize_utterance(force_reason="manual_eos", trailing_pcm=trailing)]
        if self._state == VADState.PENDING_SPEECH:
            self.reset("manual_eos_pending_dropped")
            return []
        # IDLE (silence-only): discard partial carry and never invoke STT.
        self._framer.drain_carry()
        return []

    def update_config(self, new_config: EndpointingConfig) -> VADResetEvent:
        """Apply validated config updates and reset buffers/recurrent state cleanly."""
        new_config.validate()
        self._epoch += 1
        self._config = new_config
        self._framer.reconfigure(preroll_ms=new_config.preroll_ms)
        self._clear_utterance_counters()
        self._idle_silence_ms = 0.0
        self._vad_state.reset("config_changed")
        return VADResetEvent(reason="config_changed")

    def reset(self, reason: str = "reset") -> VADResetEvent:
        """Idempotently clear utterance counters, framing buffers, and model LSTM state."""
        self._epoch += 1
        self._clear_utterance_counters()
        self._idle_silence_ms = 0.0
        self._framer.reset()
        self._vad_state.reset(reason)
        return VADResetEvent(reason=reason)

    def close(self) -> None:
        """Idempotently release framing buffers and private VAD session state."""
        if self._is_closed:
            return
        self._is_closed = True
        self._epoch += 1
        self._clear_utterance_counters()
        self._idle_silence_ms = 0.0
        self._framer.reset()
        self._vad_state.close()
