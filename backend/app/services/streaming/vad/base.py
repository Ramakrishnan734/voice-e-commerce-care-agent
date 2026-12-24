"""Abstract VAD engine contracts and deterministic mock engine for unit/integration tests."""

from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable, Iterable
import time
from typing import Optional

from app.services.streaming.vad.events import VADInferenceError, VADInferenceResult
from app.services.streaming.vad.framing import window_samples_for_rate


class VADSessionState(ABC):
    """Per-session isolated mutable state owned by a single WebSocket stream."""

    def __init__(self) -> None:
        self._closed: bool = False
        self._reset_count: int = 0
        self._last_reset_reason: Optional[str] = None

    @property
    def is_closed(self) -> bool:
        return self._closed

    @property
    def reset_count(self) -> int:
        return self._reset_count

    @property
    def last_reset_reason(self) -> Optional[str]:
        return self._last_reset_reason

    def reset(self, reason: str = "reset") -> None:
        """Reset recurrent model state for a fresh utterance or idle recovery."""
        self._reset_count += 1
        self._last_reset_reason = reason
        self._on_reset()

    def close(self) -> None:
        """Idempotently release per-session state buffers."""
        if self._closed:
            return
        self._closed = True
        self._on_reset()

    @abstractmethod
    def _on_reset(self) -> None: ...


class VADEngine(ABC):
    """Stateless-per-call local VAD engine using caller-owned `VADSessionState`."""

    engine_name: str = "base"

    @abstractmethod
    def create_session_state(self) -> VADSessionState:
        """Allocate a fresh, isolated per-session state object."""

    @abstractmethod
    async def infer(
        self,
        pcm_window: bytes,
        *,
        sample_rate: int,
        session_state: VADSessionState,
    ) -> VADInferenceResult:
        """Score one exact-size PCM16 window without blocking the asyncio event loop."""

    def close(self) -> None:
        """Release any engine-level resources (optional for mocks)."""


class MockVADSessionState(VADSessionState):
    """Per-session mock state tracking call count and reset isolation."""

    def __init__(self) -> None:
        super().__init__()
        self.call_count: int = 0
        self.last_sample_rate: int = 0
        self.history: list[float] = []

    def _on_reset(self) -> None:
        self.last_sample_rate = 0
        self.history.clear()


class MockVADEngine(VADEngine):
    """Deterministic test VAD supporting scripted probabilities, callables, or errors."""

    engine_name: str = "mock"

    def __init__(
        self,
        *,
        probabilities: Optional[Iterable[float | Exception]] = None,
        scorer: Optional[Callable[[bytes, int, MockVADSessionState], float | Exception]] = None,
        default_probability: float = 0.0,
        simulated_inference_ms: float = 0.1,
    ) -> None:
        self._script: deque[float | Exception] = deque(probabilities or ())
        self._scorer = scorer
        self._default_probability = float(default_probability)
        self._simulated_inference_ms = float(simulated_inference_ms)
        self.total_calls: int = 0
        self.closed: bool = False

    def create_session_state(self) -> MockVADSessionState:
        return MockVADSessionState()

    async def infer(
        self,
        pcm_window: bytes,
        *,
        sample_rate: int,
        session_state: VADSessionState,
    ) -> VADInferenceResult:
        if not isinstance(session_state, MockVADSessionState):
            raise TypeError("MockVADEngine requires MockVADSessionState.")
        if session_state.is_closed:
            raise VADInferenceError("vad_session_closed", "VAD session state is closed.")

        started = time.perf_counter()
        num_samples = window_samples_for_rate(sample_rate)
        expected_bytes = num_samples * 2
        if len(pcm_window) != expected_bytes:
            raise VADInferenceError(
                "invalid_vad_window_size",
                f"Expected {expected_bytes} bytes for {sample_rate} Hz, got {len(pcm_window)}.",
            )

        if self._scorer is not None:
            outcome = self._scorer(pcm_window, sample_rate, session_state)
        elif self._script:
            outcome = self._script.popleft()
        else:
            outcome = self._default_probability

        if isinstance(outcome, Exception):
            if isinstance(outcome, VADInferenceError):
                raise outcome
            raise VADInferenceError("vad_inference_error", str(outcome)) from outcome

        prob = max(0.0, min(1.0, float(outcome)))
        session_state.call_count += 1
        session_state.last_sample_rate = sample_rate
        session_state.history.append(prob)
        self.total_calls += 1

        elapsed_ms = max(self._simulated_inference_ms, (time.perf_counter() - started) * 1000.0)
        return VADInferenceResult(
            probability=prob,
            inference_ms=round(elapsed_ms, 3),
            sample_rate=sample_rate,
            num_samples=num_samples,
        )

    def close(self) -> None:
        self.closed = True
