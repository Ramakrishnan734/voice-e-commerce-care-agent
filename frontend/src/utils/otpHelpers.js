/**
 * Pure state and input manipulation helpers for the 6-digit typed OTP keypad.
 * Always preserves digits as strings so leading zeros (e.g. "004912") are never lost.
 */

export const OTP_LENGTH = 6;

export const INITIAL_OTP_UI_STATE = {
  active: false,
  challengeNonce: 0,
  maskedMobile: null,
  attemptsRemaining: 3,
  cooldownSeconds: 0,
  isExpired: false,
  maxResendsReached: false,
  feedbackMessage: "",
  feedbackTone: "neutral", // "neutral" | "info" | "warning" | "error"
  resetDigitsSignal: 0,
};

export function createEmptyOtpDigits(length = OTP_LENGTH) {
  return Array.from({ length }, () => "");
}

export function joinOtpDigits(digits) {
  return Array.isArray(digits) ? digits.join("") : "";
}

export function isCompleteOtp(code, length = OTP_LENGTH) {
  if (typeof code !== "string" || code.length !== length) return false;
  return /^\d+$/.test(code);
}

/**
 * Apply a single-box character edit and compute next focus index.
 */
export function applyDigitInput(digits, index, rawValue, length = OTP_LENGTH) {
  const next = Array.from({ length }, (_, idx) => digits[idx] ?? "");
  const cleaned = String(rawValue ?? "").replace(/\D/g, "");

  if (!cleaned) {
    next[index] = "";
    return { digits: next, nextFocusIndex: index };
  }

  // If multiple digits arrived in onChange (e.g. mobile autofill), distribute across boxes
  if (cleaned.length > 1) {
    return applyOtpPaste(next, cleaned.length >= length ? 0 : index, cleaned, length);
  }

  next[index] = cleaned[0];
  const nextFocusIndex = Math.min(length - 1, index + 1);
  return { digits: next, nextFocusIndex };
}

/**
 * Distribute pasted digits across the 6 boxes while preserving leading zeros.
 */
export function applyOtpPaste(digits, startIndex, pastedText, length = OTP_LENGTH) {
  const next = Array.from({ length }, (_, idx) => digits[idx] ?? "");
  const cleaned = String(pastedText ?? "").replace(/\D/g, "");
  if (!cleaned) {
    return { digits: next, nextFocusIndex: startIndex };
  }

  // If user pastes a full 6-digit code into any box, fill from box 0
  const offset = cleaned.length >= length ? 0 : Math.max(0, Math.min(length - 1, startIndex));
  let lastFilled = offset;
  for (let i = 0; i < cleaned.length && offset + i < length; i += 1) {
    next[offset + i] = cleaned[i];
    lastFilled = offset + i;
  }

  return {
    digits: next,
    nextFocusIndex: Math.min(length - 1, lastFilled),
  };
}

/**
 * Handle Backspace key navigation and clearing across the 6 digit boxes.
 */
export function applyOtpBackspace(digits, index, length = OTP_LENGTH) {
  const next = Array.from({ length }, (_, idx) => digits[idx] ?? "");
  if (next[index]) {
    next[index] = "";
    return { digits: next, nextFocusIndex: index };
  }
  if (index > 0) {
    next[index - 1] = "";
    return { digits: next, nextFocusIndex: index - 1 };
  }
  return { digits: next, nextFocusIndex: 0 };
}

/**
 * Derive the next OTP keypad UI state from a backend `VoiceTurnResponse`.
 */
export function deriveOtpUiState(prev = INITIAL_OTP_UI_STATE, turn = {}, source = "voice") {
  if (!turn || typeof turn !== "object") return prev;

  const sd = turn.structured_data && typeof turn.structured_data === "object" ? turn.structured_data : {};
  const errCode = turn.error?.code || null;

  if (turn.session_ended || errCode === "auth_locked" || sd.locked === true) {
    return INITIAL_OTP_UI_STATE;
  }

  // Unclear audio or transient STT error leaves backend Redis session untouched
  if (turn.status === "unclear_audio" || turn.status === "stt_error") {
    return prev;
  }

  const isOtpPending = turn.status === "otp_required" || sd.otp_required === true;
  if (!isOtpPending) {
    return INITIAL_OTP_UI_STATE;
  }

  const maskedMobile = sd.mobile_number_masked || prev.maskedMobile || null;
  const attemptsRemaining =
    typeof sd.attempts_remaining === "number" ? sd.attempts_remaining : prev.attemptsRemaining;

  if (errCode === "invalid_otp" || errCode === "invalid_otp_format") {
    return {
      ...prev,
      active: true,
      maskedMobile,
      attemptsRemaining,
      isExpired: false,
      feedbackMessage:
        turn.response_text || "That verification code is invalid. Please check and try again.",
      feedbackTone: "error",
      resetDigitsSignal: prev.resetDigitsSignal + 1,
    };
  }

  if (errCode === "otp_expired") {
    return {
      ...prev,
      active: true,
      maskedMobile,
      attemptsRemaining: 0,
      cooldownSeconds: 0,
      isExpired: true,
      feedbackMessage:
        turn.response_text || "Your verification code has expired. Select Resend Code for a new one.",
      feedbackTone: "warning",
      resetDigitsSignal: prev.resetDigitsSignal + 1,
    };
  }

  if (errCode === "otp_resend_cooldown") {
    return {
      ...prev,
      active: true,
      maskedMobile,
      cooldownSeconds:
        typeof sd.cooldown_remaining_seconds === "number"
          ? sd.cooldown_remaining_seconds
          : prev.cooldownSeconds,
      feedbackMessage: turn.response_text || "Please wait before requesting another code.",
      feedbackTone: "warning",
    };
  }

  if (errCode === "otp_max_resends") {
    return {
      ...prev,
      active: true,
      maskedMobile,
      cooldownSeconds: 0,
      maxResendsReached: true,
      feedbackMessage:
        turn.response_text || "Maximum resend limit reached. You can still enter your latest code.",
      feedbackTone: "warning",
    };
  }

  if (errCode === "spoken_otp_not_allowed") {
    return {
      ...prev,
      active: true,
      maskedMobile,
      attemptsRemaining,
      feedbackMessage:
        "Spoken codes are disabled for your security. Please type the 6-digit code below.",
      feedbackTone: "warning",
    };
  }

  // Fresh challenge issued via voice OR rotated challenge issued via Resend Code
  const isResend = source === "resend";
  return {
    active: true,
    challengeNonce: prev.challengeNonce + 1,
    maskedMobile,
    attemptsRemaining: typeof sd.attempts_remaining === "number" ? sd.attempts_remaining : 3,
    cooldownSeconds:
      typeof sd.cooldown_remaining_seconds === "number" ? sd.cooldown_remaining_seconds : 30,
    isExpired: false,
    maxResendsReached: Boolean(sd.max_resends_reached),
    feedbackMessage: isResend ? "A new 6-digit code has been sent." : "",
    feedbackTone: isResend ? "info" : "neutral",
    resetDigitsSignal: prev.resetDigitsSignal + 1,
  };
}
