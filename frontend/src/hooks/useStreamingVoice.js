import { useCallback, useEffect, useRef, useState } from "react";
import { fetchDevMockOtp } from "../api/voiceApi.js";
import {
  StreamingSessionController,
  createInitialStreamingState,
} from "../streaming/streamingSessionController.js";

export function useStreamingVoice() {
  const controllerRef = useRef(null);
  if (!controllerRef.current) {
    controllerRef.current = new StreamingSessionController();
  }

  const [state, setState] = useState(() => controllerRef.current.state || createInitialStreamingState());
  const [audioLevel, setAudioLevel] = useState(0);
  const rafRef = useRef(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    const controller = controllerRef.current;
    mountedRef.current = true;
    controller.resetForMount();
    const unsubscribe = controller.subscribe((next) => {
      if (mountedRef.current) {
        setState(next);
      }
    });
    controller.refreshHealth();

    return () => {
      mountedRef.current = false;
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      unsubscribe();
      controller.dispose();
    };
  }, []);

  // Poll AnalyserNode smoothly while speaking (honoring prefers-reduced-motion).
  useEffect(() => {
    if (state.uiState !== "speaking") {
      setAudioLevel(0);
      return undefined;
    }
    const prefersReducedMotion =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    if (prefersReducedMotion) {
      setAudioLevel(0);
      return undefined;
    }

    const tick = () => {
      if (!mountedRef.current || !controllerRef.current) return;
      setAudioLevel(controllerRef.current.player.getOutputAudioLevel());
      rafRef.current = requestAnimationFrame(tick);
    };
    rafRef.current = requestAnimationFrame(tick);
    return () => {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, [state.uiState]);

  // Live 1-second resend cooldown timer while OTP keypad is active.
  useEffect(() => {
    if (!state.otpState.active || state.otpState.cooldownSeconds <= 0) return undefined;
    const timer = window.setInterval(() => {
      controllerRef.current?.tickOtpCooldown();
    }, 1000);
    return () => window.clearInterval(timer);
  }, [state.otpState.active, state.otpState.cooldownSeconds]);

  // Local development only: fetch active mock OTP when a challenge is issued or rotated.
  useEffect(() => {
    const controller = controllerRef.current;
    if (!import.meta.env.DEV) return undefined;
    if (!state.otpState.active || !state.sessionId || state.otpState.isExpired) {
      controller?.setDevMockOtp(null);
      return undefined;
    }
    let cancelled = false;
    fetchDevMockOtp(state.sessionId).then((code) => {
      if (!cancelled && mountedRef.current) {
        controller?.setDevMockOtp(code);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [state.otpState.active, state.otpState.challengeNonce, state.otpState.isExpired, state.sessionId]);

  const startCall = useCallback(() => controllerRef.current?.startCall(), []);
  const endCall = useCallback(() => controllerRef.current?.endCall(), []);
  const toggleMic = useCallback(() => controllerRef.current?.toggleMic(), []);
  const cancelMic = useCallback(() => controllerRef.current?.cancelMicInput(), []);
  const stopSpeaking = useCallback(() => controllerRef.current?.stopSpeaking(), []);
  const resumeAudio = useCallback(() => controllerRef.current?.resumeAudio(), []);
  const verifyOtp = useCallback((code) => controllerRef.current?.verifyOtp(code), []);
  const resendOtp = useCallback(() => controllerRef.current?.resendOtp(), []);
  const clearError = useCallback(() => controllerRef.current?.clearError(), []);
  const getDiagnostics = useCallback(() => controllerRef.current?.getDiagnostics() ?? null, []);
  const getLatencyReport = useCallback(() => controllerRef.current?.getLatencyReport() ?? null, []);

  return {
    ...state,
    audioLevel,
    startCall,
    endCall,
    toggleMic,
    cancelMic,
    stopSpeaking,
    resumeAudio,
    verifyOtp,
    resendOtp,
    clearError,
    getDiagnostics,
    getLatencyReport,
  };
}
