import { describe, expect, it, vi } from "vitest";
import { checkHealth, endSession, resolveApiV1, sendVoiceTurn, startSession } from "./voiceApi.js";
import { pickSupportedMimeType } from "../hooks/useVoiceRecorder.js";
import {
  INITIAL_SUPPORT_CONTEXT,
  classifyMessageCategory,
  extractSupportContext,
} from "../utils/sessionContext.js";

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

describe("checkHealth", () => {
  it("returns ok: true only when status, postgres, and redis are ok", async () => {
    const okFetch = vi.fn().mockResolvedValue(jsonResponse({ status: "ok", postgres: "ok", redis: "ok" }, 200));
    await expect(checkHealth(okFetch)).resolves.toMatchObject({ ok: true, status: "ok" });

    const degradedFetch = vi
      .fn()
      .mockResolvedValue(jsonResponse({ status: "degraded", postgres: "error", redis: "ok" }, 200));
    await expect(checkHealth(degradedFetch)).resolves.toMatchObject({ ok: false, status: "degraded" });

    const failFetch = vi.fn().mockRejectedValue(new Error("offline"));
    await expect(checkHealth(failFetch)).resolves.toEqual({ ok: false, status: "unreachable" });
  });
});

describe("sessionContext helpers", () => {
  it("extracts only genuine backend context fields without fabricating data", () => {
    const afterOrder = extractSupportContext(INITIAL_SUPPORT_CONTEXT, {
      intent: "order",
      agent: "order_agent",
      structured_data: { order_id: "ORD-1002", status: "shipped" },
    });
    expect(afterOrder.orderId).toBe("ORD-1002");
    expect(afterOrder.orderStatus).toBe("shipped");
    expect(afterOrder.customerName).toBeNull();

    const afterAuth = extractSupportContext(afterOrder, {
      intent: "auth",
      agent: "auth_agent",
      structured_data: { customer_name: "Aarav Sharma", mobile_number_masked: "******3210" },
    });
    expect(afterAuth.customerName).toBe("Aarav Sharma");
    expect(afterAuth.customerMobileMasked).toBe("******3210");
    expect(afterAuth.orderId).toBe("ORD-1002");
    expect(afterAuth.orderStatus).toBe("shipped");
  });

  it("classifies message categories accurately", () => {
    expect(classifyMessageCategory({ status: "requires_auth" })).toEqual({
      key: "auth",
      label: "Verification",
    });
    expect(classifyMessageCategory({ intent: "complaint", agent: "complaint_agent" })).toEqual({
      key: "complaint",
      label: "Complaint",
    });
    expect(classifyMessageCategory({ intent: "refund", agent: "refund_agent" })).toEqual({
      key: "refund",
      label: "Refund",
    });
    expect(classifyMessageCategory({ status: "unclear_audio" })).toEqual({
      key: "system",
      label: "System",
    });
  });
});
