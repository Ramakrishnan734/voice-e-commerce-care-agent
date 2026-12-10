import { useCallback, useRef, useState } from "react";

const PREFERRED_MIME_TYPES = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];

export function pickSupportedMimeType(isTypeSupported) {
  if (typeof isTypeSupported !== "function") return "";
  return PREFERRED_MIME_TYPES.find((type) => isTypeSupported(type)) || "";
}

/**
 * Records one microphone clip. `stop()` resolves with the recorded Blob.
 */
export function useVoiceRecorder() {
  const [isRecording, setIsRecording] = useState(false);
  const [isStarting, setIsStarting] = useState(false);
  const [permissionError, setPermissionError] = useState(null);
  const recorderRef = useRef(null);
  const streamRef = useRef(null);
  const chunksRef = useRef([]);
  const isStartingRef = useRef(false);
  const cancelledDuringStartRef = useRef(false);

  const start = useCallback(async () => {
    if (isStartingRef.current || (recorderRef.current && recorderRef.current.state !== "inactive")) {
      return null;
    }

    setPermissionError(null);

    if (!navigator.mediaDevices?.getUserMedia || typeof window.MediaRecorder === "undefined") {
      setPermissionError(
        "Microphone recording is unavailable in this browser or requires a secure (HTTPS/localhost) context."
      );
      return false;
    }

    isStartingRef.current = true;
    cancelledDuringStartRef.current = false;
    setIsStarting(true);

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (cancelledDuringStartRef.current) {
        stream.getTracks().forEach((track) => track.stop());
        isStartingRef.current = false;
        setIsStarting(false);
        return null;
      }

      streamRef.current = stream;
      const mimeType = pickSupportedMimeType(window.MediaRecorder?.isTypeSupported?.bind(window.MediaRecorder));
      const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
      chunksRef.current = [];
      recorder.ondataavailable = (event) => {
        if (event.data.size > 0) chunksRef.current.push(event.data);
      };
      recorderRef.current = recorder;
      recorder.start();
      isStartingRef.current = false;
      setIsStarting(false);
      setIsRecording(true);
      return true;
    } catch (err) {
      isStartingRef.current = false;
      setIsStarting(false);
      setPermissionError(
        err?.name === "NotAllowedError"
          ? "Microphone permission was denied. Please allow access and try again."
          : err?.name === "NotFoundError"
            ? "No microphone device was found. Please connect a microphone and try again."
            : "Could not access the microphone."
      );
      return false;
    }
  }, []);

  const stop = useCallback(
    () =>
      new Promise((resolve) => {
        const recorder = recorderRef.current;
        if (!recorder || recorder.state === "inactive") {
          resolve(null);
          return;
        }
        recorder.onstop = () => {
          const blob = new Blob(chunksRef.current, { type: recorder.mimeType || "audio/webm" });
          streamRef.current?.getTracks().forEach((track) => track.stop());
          streamRef.current = null;
          recorderRef.current = null;
          setIsRecording(false);
          resolve(blob);
        };
        recorder.stop();
      }),
    []
  );

  const cancel = useCallback(() => {
    cancelledDuringStartRef.current = true;
    isStartingRef.current = false;
    setIsStarting(false);
    const recorder = recorderRef.current;
    chunksRef.current = [];
    if (recorder && recorder.state !== "inactive") {
      recorder.onstop = () => {};
      recorder.stop();
    }
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    recorderRef.current = null;
    setIsRecording(false);
  }, []);

  const clearPermissionError = useCallback(() => {
    setPermissionError(null);
  }, []);

  return { isRecording, isStarting, permissionError, start, stop, cancel, clearPermissionError };
}
