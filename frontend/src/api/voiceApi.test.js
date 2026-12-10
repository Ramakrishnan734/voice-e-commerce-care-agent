import { describe, expect, it, vi } from "vitest";
import {
  checkHealth,
  endSession,
  fetchDevMockOtp,
  resendOtp,
  resolveApiV1,
  sendVoiceTurn,
  startSession,
  verifyOtp,
} from "./voiceApi.js";
import { pickSupportedMimeType } from "../hooks/useVoiceRecorder.js";
import {
  INITIAL_SUPPORT_CONTEXT,
  classifyMessageCategory,
  extractSupportContext,
} from "../utils/sessionContext.js";
import {
  INITIAL_OTP_UI_STATE,
  applyDigitInput,
  applyOtpBackspace,
  applyOtpPaste,
  createEmptyOtpDigits,
  deriveOtpUiState,
  isCompleteOtp,
  joinOtpDigits,
} from "../utils/otpHelpers.js";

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
    const fetchMock = vi
      .fn()
      .mockResolvedValue(jsonResponse({ response_text: "hi", tts_fallback: false }));
    const blob = new Blob([new Uint8Array(4)], { type: "audio/webm" });
    const data = await sendVoiceTurn("sess 1", blob, fetchMock);
    expect(data.response_text).toBe("hi");
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toMatch(/\/api\/v1\/sessions\/sess%201\/voice$/);
    expect(init.body.get("audio").name).toBe("recording.webm");
  });

  it("verifyOtp POSTs JSON string preserving leading zeros to /auth/otp/verify", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(jsonResponse({ status: "success", response_text: "Verified" }));
    const data = await verifyOtp("sess-otp-1", "004912", fetchMock);
    expect(data.status).toBe("success");
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toMatch(/\/api\/v1\/sessions\/sess-otp-1\/auth\/otp\/verify$/);
    expect(init.method).toBe("POST");
    expect(init.headers["Content-Type"]).toBe("application/json");
    expect(JSON.parse(init.body)).toEqual({ otp: "004912" });
  });

  it("resendOtp POSTs to /auth/otp/resend", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ status: "otp_required" }));
    const data = await resendOtp("sess-otp-1", fetchMock);
    expect(data.status).toBe("otp_required");
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toMatch(/\/api\/v1\/sessions\/sess-otp-1\/auth\/otp\/resend$/);
    expect(init.method).toBe("POST");
  });

  it("fetchDevMockOtp never calls network when isDev is false and returns null on 404 decoy", async () => {
    const prodFetch = vi.fn();
    await expect(fetchDevMockOtp("sess-1", prodFetch, false)).resolves.toBeNull();
    expect(prodFetch).not.toHaveBeenCalled();

    const decoyFetch = vi.fn().mockResolvedValue(jsonResponse({ detail: "Not found" }, 404));
    await expect(fetchDevMockOtp("sess-decoy", decoyFetch, true)).resolves.toBeNull();

    const okFetch = vi
      .fn()
      .mockResolvedValue(jsonResponse({ session_id: "sess-1", otp: "007123", dev_mode: true }));
    await expect(fetchDevMockOtp("sess-1", okFetch, true)).resolves.toBe("007123");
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
    const okFetch = vi
      .fn()
      .mockResolvedValue(jsonResponse({ status: "ok", postgres: "ok", redis: "ok" }, 200));
    await expect(checkHealth(okFetch)).resolves.toMatchObject({ ok: true, status: "ok" });

    const degradedFetch = vi
      .fn()
      .mockResolvedValue(jsonResponse({ status: "degraded", postgres: "error", redis: "ok" }, 200));
    await expect(checkHealth(degradedFetch)).resolves.toMatchObject({
      ok: false,
      status: "degraded",
    });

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

  it("classifies message categories accurately including otp_required", () => {
    expect(classifyMessageCategory({ status: "requires_auth" })).toEqual({
      key: "auth",
      label: "Verification",
    });
    expect(classifyMessageCategory({ status: "otp_required" })).toEqual({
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

describe("otpHelpers", () => {
  it("auto-advances focus, handles backspace, paste, and preserves leading zeros", () => {
    let digits = createEmptyOtpDigits();
    let step = applyDigitInput(digits, 0, "0");
    expect(step.digits[0]).toBe("0");
    expect(step.nextFocusIndex).toBe(1);

    step = applyDigitInput(step.digits, 1, "0");
    expect(step.digits[1]).toBe("0");
    expect(step.nextFocusIndex).toBe(2);

    // Backspace on empty index 2 clears index 1 and moves focus back to 1
    const back = applyOtpBackspace(step.digits, 2);
    expect(back.digits[1]).toBe("");
    expect(back.nextFocusIndex).toBe(1);

    // Paste full 6-digit code with spaces/dashes and leading zeros into box 3 -> fills all 6 from 0
    const pasted = applyOtpPaste(back.digits, 3, " 004-912 ");
    expect(joinOtpDigits(pasted.digits)).toBe("004912");
    expect(pasted.nextFocusIndex).toBe(5);
    expect(isCompleteOtp(joinOtpDigits(pasted.digits))).toBe(true);
    expect(isCompleteOtp("00491")).toBe(false);
    expect(isCompleteOtp("00491a")).toBe(false);
  });

  it("derives OTP UI state across challenge, invalid, expired, cooldown, spoken-reject, and success/resume", () => {
    const issued = deriveOtpUiState(INITIAL_OTP_UI_STATE, {
      status: "otp_required",
      structured_data: {
        otp_required: true,
        mobile_number_masked: "******3210",
        attempts_remaining: 3,
        cooldown_remaining_seconds: 30,
      },
    });
    expect(issued.active).toBe(true);
    expect(issued.maskedMobile).toBe("******3210");
    expect(issued.cooldownSeconds).toBe(30);
    expect(issued.challengeNonce).toBe(1);

    // Unclear audio while OTP keypad is open must NOT close the keypad
    const afterUnclear = deriveOtpUiState(issued, { status: "unclear_audio" });
    expect(afterUnclear.active).toBe(true);

    // Spoken OTP rejection keeps keypad open with clear security warning
    const spokenRej = deriveOtpUiState(issued, {
      status: "otp_required",
      error: { code: "spoken_otp_not_allowed" },
      structured_data: { otp_required: true, attempts_remaining: 3 },
    });
    expect(spokenRej.active).toBe(true);
    expect(spokenRej.feedbackTone).toBe("warning");
    expect(spokenRej.feedbackMessage).toMatch(/Spoken codes are disabled/i);

    // Invalid OTP increments resetDigitsSignal and shows remaining attempts
    const invalid = deriveOtpUiState(issued, {
      status: "otp_required",
      response_text: "Invalid code. 2 attempts remaining.",
      error: { code: "invalid_otp" },
      structured_data: { otp_required: true, attempts_remaining: 2 },
    });
    expect(invalid.active).toBe(true);
    expect(invalid.attemptsRemaining).toBe(2);
    expect(invalid.feedbackTone).toBe("error");
    expect(invalid.resetDigitsSignal).toBe(issued.resetDigitsSignal + 1);

    // Expired OTP marks isExpired and sets cooldown to 0 so Resend is immediately clickable
    const expired = deriveOtpUiState(invalid, {
      status: "otp_required",
      response_text: "Your verification code has expired.",
      error: { code: "otp_expired" },
      structured_data: { otp_required: true },
    });
    expect(expired.active).toBe(true);
    expect(expired.isExpired).toBe(true);
    expect(expired.cooldownSeconds).toBe(0);

    // Max resends keeps keypad open (otp_required: true) while disabling further resends
    const maxResend = deriveOtpUiState(issued, {
      status: "business_rule_violation",
      response_text: "Max resends reached.",
      error: { code: "otp_max_resends" },
      structured_data: { otp_required: true, max_resends_reached: true },
    });
    expect(maxResend.active).toBe(true);
    expect(maxResend.maxResendsReached).toBe(true);

    // Auto-resumed domain turn (even business_rule_violation on order_agent) closes OTP keypad
    const resumedDomain = deriveOtpUiState(issued, {
      status: "business_rule_violation",
      intent: "order",
      agent: "order_agent",
      error: { code: "cancel_not_allowed" },
      structured_data: { customer_name: "Aarav Sharma", order_id: "ORD-1002" },
    });
    expect(resumedDomain.active).toBe(false);

    // Auth lockout closes keypad
    const locked = deriveOtpUiState(issued, {
      status: "business_rule_violation",
      error: { code: "auth_locked" },
      structured_data: { locked: true },
    });
    expect(locked.active).toBe(false);
  });
});
