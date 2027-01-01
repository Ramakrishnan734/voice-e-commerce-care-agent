"""Silero VAD v6.3 ONNX Runtime CPU engine with isolated per-session LSTM state.

Verified tensor contract for `snakers4/silero-vad@v6.3` (`src/silero_vad/data/silero_vad.onnx`, MIT):
- `input`: `float32[1, 576]` (16 kHz: 64-sample left context + 512-sample frame)
           or `float32[1, 288]` (8 kHz: 32-sample left context + 256-sample frame)
- `state`: `float32[2, 1, 128]` recurrent LSTM state (owned privately by each session)
- `sr`:    `int64` scalar (`16000` or `8000`)
- outputs: `(output: float32[1, 1], stateN: float32[2, 1, 128])`

Never downloads models at startup. Fails explicitly with `VADInitializationError` if missing/corrupt.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import threading
import time
from typing import Any, Optional

import numpy as np
import onnxruntime as ort

from app.services.streaming.vad.base import VADEngine, VADSessionState
from app.services.streaming.vad.events import (
    VADInferenceError,
    VADInferenceResult,
    VADInitializationError,
)
from app.services.streaming.vad.framing import SUPPORTED_SAMPLE_RATES, window_samples_for_rate

SILERO_VAD_V6_3_SHA256 = "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31"
_REQUIRED_INPUT_NAMES = frozenset({"input", "state", "sr"})
_STATE_SHAPE = (2, 1, 128)
_INV_INT16_SCALE = np.float32(1.0 / 32768.0)
_SR_ARRAYS: dict[int, np.ndarray] = {
    16000: np.array(16000, dtype=np.int64),
    8000: np.array(8000, dtype=np.int64),
}
for _arr in _SR_ARRAYS.values():
    _arr.setflags(write=False)


def _context_samples_for_rate(sample_rate: int) -> int:
    if sample_rate == 16000:
        return 64
    if sample_rate == 8000:
        return 32
    raise VADInferenceError(
        "unsupported_sample_rate",
        f"Silero VAD supports {SUPPORTED_SAMPLE_RATES}, got {sample_rate}.",
    )


def resolve_vad_model_path(model_path: str | Path) -> Path:
    """Resolve `model_path` relative to CWD, repo root, or `backend/` without downloading."""
    raw = Path(model_path).expanduser()
    if raw.is_absolute() or raw.exists():
        return raw
    # backend/app/services/streaming/vad/silero_onnx.py -> parents[4]=backend, parents[5]=repo root
    repo_root = Path(__file__).resolve().parents[5]
    backend_dir = repo_root / "backend"
    for candidate in (repo_root / raw, backend_dir / raw):
        if candidate.exists():
            return candidate
    return repo_root / raw


def verify_model_file(
    model_path: str | Path,
    expected_sha256: Optional[str] = SILERO_VAD_V6_3_SHA256,
) -> Path:
    """Verify local ONNX model exists and matches its pinned SHA-256 digest."""
    resolved = resolve_vad_model_path(model_path)
    if not resolved.is_file():
        raise VADInitializationError(
            "vad_model_not_found",
            (
                f"Silero VAD ONNX model not found at '{resolved}'. "
                "Run `python backend/scripts/download_silero_vad.py` before enabling VAD_ENABLED=true."
            ),
        )
    if expected_sha256:
        digest = hashlib.sha256()
        try:
            with open(resolved, "rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    digest.update(chunk)
        except OSError as exc:
            raise VADInitializationError(
                "vad_model_unreadable",
                f"Failed to read Silero VAD ONNX model at '{resolved}': {exc}",
            ) from exc
        actual = digest.hexdigest().lower()
        expected = expected_sha256.strip().lower()
        if actual != expected:
            raise VADInitializationError(
                "vad_model_checksum_mismatch",
                (
                    f"Silero VAD ONNX SHA-256 mismatch at '{resolved}': "
                    f"got {actual}, expected {expected}."
                ),
            )
    return resolved


class SileroVADSessionState(VADSessionState):
    """Private mutable LSTM state and left-context tensor owned by a single session."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._epoch: int = 0
        self._state: np.ndarray = np.zeros(_STATE_SHAPE, dtype=np.float32)
        self._context: Optional[np.ndarray] = None
        self._last_sr: int = 0

    def _on_reset(self) -> None:
        with self._lock:
            self._epoch += 1
            self._state = np.zeros(_STATE_SHAPE, dtype=np.float32)
            self._context = None
            self._last_sr = 0

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._epoch += 1
            self._state = np.zeros(_STATE_SHAPE, dtype=np.float32)
            self._context = None
            self._last_sr = 0

    def snapshot_state(self) -> np.ndarray:
        """Return a defensive copy of the current recurrent LSTM state (diagnostics/tests)."""
        with self._lock:
            return self._state.copy()


class SileroONNXVADEngine(VADEngine):
    """Shared immutable CPU-only ONNX Runtime session for Silero VAD v6.3."""

    engine_name: str = "silero_onnx_v6.3"

    def __init__(
        self,
        *,
        model_path: str | Path = "backend/models/silero_vad.onnx",
        expected_sha256: Optional[str] = SILERO_VAD_V6_3_SHA256,
        intra_op_num_threads: int = 1,
        inter_op_num_threads: int = 1,
        executor_max_workers: Optional[int] = None,
    ) -> None:
        if intra_op_num_threads < 1 or inter_op_num_threads < 1:
            raise ValueError("ONNX thread counts must be >= 1.")
        if executor_max_workers is not None and (
            isinstance(executor_max_workers, bool)
            or not isinstance(executor_max_workers, int)
            or executor_max_workers < 1
        ):
            raise ValueError("executor_max_workers must be an integer >= 1.")

        resolved_workers = (
            executor_max_workers
            if executor_max_workers is not None
            else max(1, min(2, (os.cpu_count() or 2) // 2))
        )

        self._model_path = verify_model_file(model_path, expected_sha256=expected_sha256)
        self._expected_sha256 = expected_sha256

        opts = ort.SessionOptions()
        opts.inter_op_num_threads = inter_op_num_threads
        opts.intra_op_num_threads = intra_op_num_threads

        available = ort.get_available_providers()
        if "CPUExecutionProvider" not in available:
            raise VADInitializationError(
                "vad_cpu_provider_unavailable",
                f"ONNX Runtime CPUExecutionProvider not available (got {available}).",
            )

        try:
            self._session: Optional[ort.InferenceSession] = ort.InferenceSession(
                str(self._model_path),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
        except Exception as exc:
            raise VADInitializationError(
                "vad_model_load_failed",
                f"Failed to initialize ONNX Runtime session for '{self._model_path}': {exc}",
            ) from exc

        input_names = {inp.name for inp in self._session.get_inputs()}
        if not _REQUIRED_INPUT_NAMES.issubset(input_names):
            self._session = None
            raise VADInitializationError(
                "vad_model_incompatible",
                (
                    f"Silero VAD ONNX model missing required inputs "
                    f"{sorted(_REQUIRED_INPUT_NAMES)} (found {sorted(input_names)})."
                ),
            )
        outputs = self._session.get_outputs()
        if len(outputs) < 2:
            self._session = None
            raise VADInitializationError(
                "vad_model_incompatible",
                f"Silero VAD ONNX model must return at least 2 outputs (found {len(outputs)}).",
            )

        self._output_names = [outputs[0].name, outputs[1].name]
        self._executor_max_workers = resolved_workers
        # Instantiate worker pool strictly AFTER checksum, ORT load, and schema validation succeed.
        self._executor: Optional[ThreadPoolExecutor] = ThreadPoolExecutor(
            max_workers=resolved_workers,
            thread_name_prefix="silero-vad",
        )

    @property
    def model_path(self) -> Path:
        return self._model_path

    @property
    def executor_max_workers(self) -> int:
        return self._executor_max_workers

    def create_session_state(self) -> SileroVADSessionState:
        return SileroVADSessionState()

    def _run_sync(
        self,
        pcm_window: bytes,
        sample_rate: int,
        session_state: SileroVADSessionState,
    ) -> VADInferenceResult:
        session = self._session
        if session is None:
            raise VADInferenceError("vad_engine_closed", "Silero VAD engine is closed.")

        num_samples = window_samples_for_rate(sample_rate)
        expected_bytes = num_samples * 2
        if len(pcm_window) != expected_bytes:
            raise VADInferenceError(
                "invalid_vad_window_size",
                f"Expected {expected_bytes} bytes for {sample_rate} Hz, got {len(pcm_window)}.",
            )

        ctx_size = _context_samples_for_rate(sample_rate)
        with session_state._lock:
            if session_state.is_closed:
                raise VADInferenceError("vad_session_closed", "Silero VAD session state is closed.")
            if session_state._last_sr and session_state._last_sr != sample_rate:
                session_state._epoch += 1
                session_state._state = np.zeros(_STATE_SHAPE, dtype=np.float32)
                session_state._context = None
                session_state._last_sr = 0
            if session_state._context is None or session_state._context.shape != (1, ctx_size):
                session_state._context = np.zeros((1, ctx_size), dtype=np.float32)
            state_in = session_state._state.copy()
            ctx_in = session_state._context.copy()
            epoch = session_state._epoch

        started = time.perf_counter()
        try:
            pcm_i16 = np.frombuffer(pcm_window, dtype="<i2")
            model_input = np.empty((1, ctx_size + num_samples), dtype=np.float32)
            model_input[:, :ctx_size] = ctx_in
            model_input[0, ctx_size:] = pcm_i16
            model_input[0, ctx_size:] *= _INV_INT16_SCALE
            sr_arr = _SR_ARRAYS[sample_rate]

            ort_inputs: dict[str, Any] = {
                "input": model_input,
                "state": state_in,
                "sr": sr_arr,
            }
            out_prob, next_state = session.run(self._output_names, ort_inputs)
            prob = float(np.asarray(out_prob, dtype=np.float32).reshape(-1)[0])
            if not np.isfinite(prob):
                raise VADInferenceError("vad_non_finite_output", "Silero VAD returned non-finite score.")
            prob = max(0.0, min(1.0, prob))
            next_state_arr = np.asarray(next_state, dtype=np.float32)
            next_ctx = model_input[:, -ctx_size:].copy()
        except VADInferenceError:
            raise
        except Exception as exc:
            raise VADInferenceError(
                "vad_inference_error",
                f"Silero VAD ONNX inference failed ({type(exc).__name__}).",
            ) from exc

        with session_state._lock:
            if not session_state.is_closed and session_state._epoch == epoch:
                session_state._state = next_state_arr
                session_state._context = next_ctx
                session_state._last_sr = sample_rate

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return VADInferenceResult(
            probability=prob,
            inference_ms=round(elapsed_ms, 3),
            sample_rate=sample_rate,
            num_samples=num_samples,
        )

    async def infer(
        self,
        pcm_window: bytes,
        *,
        sample_rate: int,
        session_state: VADSessionState,
    ) -> VADInferenceResult:
        if not isinstance(session_state, SileroVADSessionState):
            raise TypeError("SileroONNXVADEngine requires SileroVADSessionState.")
        if sample_rate not in SUPPORTED_SAMPLE_RATES:
            raise VADInferenceError(
                "unsupported_sample_rate",
                f"Silero VAD supports {SUPPORTED_SAMPLE_RATES}, got {sample_rate}.",
            )
        executor = self._executor
        if executor is None or self._session is None:
            raise VADInferenceError("vad_engine_closed", "Silero VAD engine is closed.")

        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(
                executor, self._run_sync, pcm_window, sample_rate, session_state
            )
        except RuntimeError as exc:
            if self._session is None or self._executor is None:
                raise VADInferenceError("vad_engine_closed", "Silero VAD engine is closed.") from exc
            raise
        except asyncio.CancelledError as exc:
            cur = asyncio.current_task()
            if (self._session is None or self._executor is None) and (
                cur is None or cur.cancelling() == 0
            ):
                raise VADInferenceError("vad_engine_closed", "Silero VAD engine is closed.") from exc
            raise

    def close(self) -> None:
        self._session = None
        executor = self._executor
        self._executor = None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
