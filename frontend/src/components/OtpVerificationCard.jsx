import { useEffect, useRef, useState } from "react";
import {
  OTP_LENGTH,
  applyDigitInput,
  applyOtpBackspace,
  applyOtpPaste,
  createEmptyOtpDigits,
  isCompleteOtp,
  joinOtpDigits,
} from "../utils/otpHelpers.js";

export default function OtpVerificationCard({
  otpState,
  devMockOtp = null,
  isSubmitting = false,
  onVerify,
  onResend,
}) {
  const [digits, setDigits] = useState(() => createEmptyOtpDigits(OTP_LENGTH));
  const [localError, setLocalError] = useState("");
  const inputRefs = useRef([]);

  useEffect(() => {
    setDigits(createEmptyOtpDigits(OTP_LENGTH));
    setLocalError("");
    const firstInput = inputRefs.current[0];
    if (firstInput && typeof firstInput.focus === "function") {
      firstInput.focus();
    }
  }, [otpState.resetDigitsSignal]);

  const focusBox = (index) => {
    const target = inputRefs.current[index];
    if (target && typeof target.focus === "function") {
      target.focus();
      if (typeof target.select === "function") target.select();
    }
  };

  const handleDigitChange = (index, event) => {
    setLocalError("");
    const { digits: nextDigits, nextFocusIndex } = applyDigitInput(
      digits,
      index,
      event.target.value,
      OTP_LENGTH
    );
    setDigits(nextDigits);
    if (nextFocusIndex !== index || event.target.value.length > 1) {
      focusBox(nextFocusIndex);
    }
  };

  const handleKeyDown = (index, event) => {
    if (event.key === "Backspace") {
      event.preventDefault();
      setLocalError("");
      const { digits: nextDigits, nextFocusIndex } = applyOtpBackspace(
        digits,
        index,
        OTP_LENGTH
      );
      setDigits(nextDigits);
      focusBox(nextFocusIndex);
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      focusBox(Math.max(0, index - 1));
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      focusBox(Math.min(OTP_LENGTH - 1, index + 1));
    }
  };

  const handlePaste = (index, event) => {
    event.preventDefault();
    setLocalError("");
    const pasted = event.clipboardData?.getData("text") || "";
    const { digits: nextDigits, nextFocusIndex } = applyOtpPaste(
      digits,
      index,
      pasted,
      OTP_LENGTH
    );
    setDigits(nextDigits);
    focusBox(nextFocusIndex);
  };

  const handleAutofillDevOtp = () => {
    if (!import.meta.env.DEV || !devMockOtp) return;
    setLocalError("");
    const { digits: nextDigits, nextFocusIndex } = applyOtpPaste(
      digits,
      0,
      devMockOtp,
      OTP_LENGTH
    );
    setDigits(nextDigits);
    focusBox(nextFocusIndex);
  };

  const code = joinOtpDigits(digits);
  const complete = isCompleteOtp(code, OTP_LENGTH);

  const handleSubmit = (event) => {
    event.preventDefault();
    if (isSubmitting) return;
    if (otpState.isExpired) {
      setLocalError("This code has expired. Please select Resend Code to request a new one.");
      return;
    }
    if (!complete) {
      setLocalError("Please enter all 6 digits to verify.");
      const firstEmpty = digits.findIndex((d) => !d);
      focusBox(firstEmpty >= 0 ? firstEmpty : 0);
      return;
    }
    setLocalError("");
    onVerify(code);
  };

  const activeMessage = localError || otpState.feedbackMessage;
  const activeTone = localError ? "error" : otpState.feedbackTone;
  const resendDisabled =
    isSubmitting || otpState.maxResendsReached || otpState.cooldownSeconds > 0;

  return (
    <section className="vc-otp-card" aria-labelledby="vc-otp-heading">
      <div className="vc-otp-header">
        <div className="vc-otp-title-wrap">
          <span className="vc-otp-icon" aria-hidden="true">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none">
              <path
                d="M12 3L4 6.5V11.8C4 16.84 7.41 21.54 12 22.8C16.59 21.54 20 16.84 20 11.8V6.5L12 3Z"
                stroke="currentColor"
                strokeWidth="1.9"
                strokeLinejoin="round"
              />
              <path
                d="M9 12.2L11.1 14.3L15.2 10.2"
                stroke="currentColor"
                strokeWidth="1.9"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </span>
          <h2 id="vc-otp-heading" className="vc-otp-title">
            Enter verification code
          </h2>
        </div>

        {!otpState.isExpired && typeof otpState.attemptsRemaining === "number" && (
          <span className="vc-otp-attempts">
            {otpState.attemptsRemaining}{" "}
            {otpState.attemptsRemaining === 1 ? "attempt left" : "attempts left"}
          </span>
        )}
      </div>

      <p className="vc-otp-desc">
        Enter the 6-digit code sent to{" "}
        <strong>{otpState.maskedMobile || "your registered number"}</strong>. For your security,
        spoken codes are not accepted.
      </p>

      {import.meta.env.DEV && devMockOtp && (
        <div className="vc-otp-dev-badge" data-testid="dev-mock-otp-badge">
          <span className="vc-otp-dev-label">Dev Mode Mock OTP</span>
          <code className="vc-otp-dev-code">{devMockOtp}</code>
          <button
            type="button"
            className="vc-otp-dev-fill"
            onClick={handleAutofillDevOtp}
            disabled={isSubmitting}
          >
            Fill
          </button>
        </div>
      )}

      <form className="vc-otp-form" onSubmit={handleSubmit} noValidate>
        <div className="vc-otp-grid" role="group" aria-label="6-digit verification code">
          {digits.map((digit, index) => (
            <input
              key={index}
              ref={(el) => {
                inputRefs.current[index] = el;
              }}
              type="text"
              inputMode="numeric"
              pattern="[0-9]*"
              autoComplete={index === 0 ? "one-time-code" : "off"}
              maxLength={1}
              className={`vc-otp-digit ${activeTone === "error" ? "has-error" : ""}`}
              value={digit}
              onChange={(e) => handleDigitChange(index, e)}
              onKeyDown={(e) => handleKeyDown(index, e)}
              onPaste={(e) => handlePaste(index, e)}
              onFocus={(e) => e.target.select()}
              disabled={isSubmitting}
              aria-label={`Digit ${index + 1} of ${OTP_LENGTH}`}
              aria-invalid={activeTone === "error"}
            />
          ))}
        </div>

        {activeMessage && (
          <p
            className={`vc-otp-feedback vc-otp-feedback-${activeTone}`}
            role={activeTone === "error" ? "alert" : "status"}
            aria-live="polite"
          >
            {activeMessage}
          </p>
        )}

        <div className="vc-otp-actions">
          <button
            type="submit"
            className="vc-otp-submit"
            disabled={!complete || isSubmitting || otpState.isExpired}
          >
            {isSubmitting ? "Verifying..." : "Verify Code"}
          </button>

          <button
            type="button"
            className="vc-otp-resend"
            onClick={onResend}
            disabled={resendDisabled}
          >
            {otpState.maxResendsReached
              ? "Max Resends Reached"
              : otpState.cooldownSeconds > 0
                ? `Resend in ${otpState.cooldownSeconds}s`
                : "Resend Code"}
          </button>
        </div>
      </form>
    </section>
  );
}
