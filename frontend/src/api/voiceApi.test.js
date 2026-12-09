import { describe, expect, it, vi } from "vitest";
import { endSession, resolveApiV1, sendVoiceTurn, startSession } from "./voiceApi.js";
import { pickSupportedMimeType } from "../hooks/useVoiceRecorder.js";

const jsonResponse = (body, status = 200) => ({
  ok: status < 400,
  status,
  json: async () => body,
});

describe("voiceApi", () => {
  it("startSession POSTs to /api/v1/sessions and returns session JSON", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ session_id: "abc" }, 201));
    const data = await startSession(fetchMock);
    expect(data.session_id).toBe("abc");
    expect(fetchMock.mock.calls[0][0]).toMatch(/\/api\/v1\/sessions$/);
    expect(fetchMock.mock.calls[0][1].method).toBe("POST");
  });

  it("sendVoiceTurn uploads multipart audio field and returns the voice envelope", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ response_text: "hi", tts_fallback: false }));
    const blob = new Blob([new Uint8Array(4)], { type: "audio/webm" });
    const data = await sendVoiceTurn("sess 1", blob, fetchMock);
    expect(data.response_text).toBe("hi");
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toMatch(/\/api\/v1\/sessions\/sess%201\/voice$/);
    expect(init.body.get("audio").name).toBe("recording.webm");
  });

  it("surfaces backend error detail and status", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ detail: "Session not found" }, 404));
    await expect(sendVoiceTurn("x", new Blob(["a"]), fetchMock)).rejects.toMatchObject({
      message: "Session not found",
      status: 404,
    });
  });

  it("endSession tolerates 404", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ detail: "Session not found" }, 404));
    await expect(endSession("x", fetchMock)).resolves.toBe(true);
  });

  it("resolveApiV1 supports empty string same-origin proxy and default localhost", () => {
    expect(resolveApiV1("")).toBe("/api/v1");
    expect(resolveApiV1(undefined)).toBe("http://127.0.0.1:8000/api/v1");
    expect(resolveApiV1("https://care.example.com/")).toBe("https://care.example.com/api/v1");
  });
});

describe("pickSupportedMimeType", () => {
  it("prefers webm opus, falls back, or returns empty", () => {
    expect(pickSupportedMimeType(() => true)).toBe("audio/webm;codecs=opus");
    expect(pickSupportedMimeType((t) => t === "audio/mp4")).toBe("audio/mp4");
    expect(pickSupportedMimeType(() => false)).toBe("");
    expect(pickSupportedMimeType(undefined)).toBe("");
  });
});
