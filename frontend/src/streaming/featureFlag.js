/**
 * Strict fail-safe feature flag parser for VoiceCare v2 streaming voice mode (Decision D1).
 * Defaults to false so VoiceCare v1 REST remains active unless explicitly opted in.
 */

export function isStreamingVoiceEnabled(rawValue = import.meta.env?.VITE_STREAMING_VOICE_ENABLED) {
  if (rawValue === true) return true;
  if (typeof rawValue !== "string") return false;
  return rawValue.trim().toLowerCase() === "true";
}
