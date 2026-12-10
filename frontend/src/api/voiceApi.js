export function resolveApiBase(baseUrl = import.meta.env?.VITE_API_BASE_URL) {
  return (baseUrl ?? "http://127.0.0.1:8000").replace(/\/$/, "");
}

export function resolveApiV1(baseUrl = import.meta.env?.VITE_API_BASE_URL) {
  return `${resolveApiBase(baseUrl)}/api/v1`;
}

const API_BASE = resolveApiBase();
const API_V1 = resolveApiV1();

export async function checkHealth(fetchImpl = fetch) {
  try {
    const response = await fetchImpl(`${API_BASE}/health`);
    if (!response.ok) return { ok: false, status: "unavailable" };
    const data = await response.json();
    const isHealthy =
      data?.status === "ok" && data?.postgres === "ok" && data?.redis === "ok";
    return { ok: isHealthy, ...data };
  } catch {
    return { ok: false, status: "unreachable" };
  }
}

async function parseError(response) {
  let detail = `Request failed (${response.status})`;
  try {
    const body = await response.json();
    if (body?.detail) detail = String(body.detail);
  } catch {
    /* ignore non-JSON error bodies */
  }
  const error = new Error(detail);
  error.status = response.status;
  return error;
}

export async function startSession(fetchImpl = fetch, options = {}) {
  const init = { method: "POST" };
  if (options?.signal) init.signal = options.signal;
  const response = await fetchImpl(`${API_V1}/sessions`, init);
  if (!response.ok) throw await parseError(response);
  return response.json();
}

export async function sendVoiceTurn(sessionId, audioBlob, fetchImpl = fetch, options = {}) {
  const form = new FormData();
  const ext = (audioBlob.type || "audio/webm").includes("mp4")
    ? "m4a"
    : (audioBlob.type || "").includes("ogg")
      ? "ogg"
      : "webm";
  form.append("audio", audioBlob, `recording.${ext}`);
  const init = {
    method: "POST",
    body: form,
  };
  if (options?.signal) init.signal = options.signal;
  const response = await fetchImpl(`${API_V1}/sessions/${encodeURIComponent(sessionId)}/voice`, init);
  if (!response.ok) throw await parseError(response);
  return response.json();
}

export async function verifyOtp(sessionId, otpCode, fetchImpl = fetch, options = {}) {
  const init = {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ otp: String(otpCode) }),
  };
  if (options?.signal) init.signal = options.signal;
  const response = await fetchImpl(
    `${API_V1}/sessions/${encodeURIComponent(sessionId)}/auth/otp/verify`,
    init
  );
  if (!response.ok) throw await parseError(response);
  return response.json();
}

export async function resendOtp(sessionId, fetchImpl = fetch, options = {}) {
  const init = {
    method: "POST",
  };
  if (options?.signal) init.signal = options.signal;
  const response = await fetchImpl(
    `${API_V1}/sessions/${encodeURIComponent(sessionId)}/auth/otp/resend`,
    init
  );
  if (!response.ok) throw await parseError(response);
  return response.json();
}

export async function fetchDevMockOtp(
  sessionId,
  fetchImpl = fetch,
  isDev = import.meta.env.DEV
) {
  if (!isDev || !sessionId) return null;
  try {
    const response = await fetchImpl(`${API_V1}/dev/otp/${encodeURIComponent(sessionId)}`);
    if (!response.ok) return null;
    const data = await response.json();
    return typeof data?.otp === "string" ? data.otp : null;
  } catch {
    return null;
  }
}

export async function endSession(sessionId, fetchImpl = fetch) {
  const response = await fetchImpl(`${API_V1}/sessions/${encodeURIComponent(sessionId)}`, {
    method: "DELETE",
  });
  if (!response.ok && response.status !== 404) throw await parseError(response);
  return true;
}

export function base64ToAudioUrl(audioBase64, mimeType = "audio/mpeg") {
  const binary = atob(audioBase64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return URL.createObjectURL(new Blob([bytes], { type: mimeType }));
}
