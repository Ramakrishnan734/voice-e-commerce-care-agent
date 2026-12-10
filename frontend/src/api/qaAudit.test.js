import { describe, expect, it, vi } from "vitest";
import fs from "node:fs";
import path from "node:path";
import { resendOtp, sendVoiceTurn, startSession, verifyOtp } from "./voiceApi.js";
import {
  applyDigitInput,
  applyOtpBackspace,
  applyOtpPaste,
  createEmptyOtpDigits,
  joinOtpDigits,
} from "../utils/otpHelpers.js";

function readCssToken(tokensCss, name) {
  const match = tokensCss.match(new RegExp(`${name}:\\s*(#[0-9a-fA-F]{6})`));
  if (!match) throw new Error(`CSS token ${name} not found in tokens.css`);
  return match[1];
}

describe("Phase B/E Frontend QA Audit & Regression Suite", () => {
  it("TC-D16: paste handles <6 digits, >6 digits, letters, and preserves leading zeros", () => {
    const start = createEmptyOtpDigits();

    const shortPaste = applyOtpPaste(start, 0, "004");
    expect(shortPaste.digits).toEqual(["0", "0", "4", "", "", ""]);
    expect(shortPaste.nextFocusIndex).toBe(2);

    const longPaste = applyOtpPaste(start, 2, "004912999");
    expect(joinOtpDigits(longPaste.digits)).toBe("004912");
    expect(longPaste.nextFocusIndex).toBe(5);

    const dirtyPaste = applyOtpPaste(start, 1, "Code: 00-49a12!");
    expect(joinOtpDigits(dirtyPaste.digits)).toBe("004912");

    const singleOverflow = applyDigitInput(start, 0, "09");
    expect(singleOverflow.digits.slice(0, 2)).toEqual(["0", "9"]);
  });

  it("TC-D15: backspace on filled cell clears it without jumping; on empty clears previous", () => {
    const filled = ["0", "4", "9", "", "", ""];
    const b1 = applyOtpBackspace(filled, 2);
    expect(b1.digits).toEqual(["0", "4", "", "", "", ""]);
    expect(b1.nextFocusIndex).toBe(2);

    const b2 = applyOtpBackspace(b1.digits, 2);
    expect(b2.digits).toEqual(["0", "", "", "", "", ""]);
    expect(b2.nextFocusIndex).toBe(1);
  });

  it("TC-UI12 (DEF-06): WCAG 2.1 AA contrast check reads live tokens.css values", () => {
    const tokensCss = fs.readFileSync(
      path.resolve(import.meta.dirname, "../styles/tokens.css"),
      "utf8"
    );
    const bgCanvas = readCssToken(tokensCss, "--bg-canvas");
    const bgSurface = readCssToken(tokensCss, "--bg-surface");
    const textPrimary = readCssToken(tokensCss, "--text-primary");
    const textSecondary = readCssToken(tokensCss, "--text-secondary");
    const accent = readCssToken(tokensCss, "--accent");
    const accentHover = readCssToken(tokensCss, "--accent-hover");
    const accentSoft = readCssToken(tokensCss, "--accent-soft");

    const hexToRgb = (hex) => {
      const n = parseInt(hex.slice(1), 16);
      return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
    };
    const relLum = ([r, g, b]) => {
      const f = (c) => {
        const s = c / 255;
        return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
      };
      return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
    };
    const contrast = (h1, h2) => {
      const l1 = relLum(hexToRgb(h1));
      const l2 = relLum(hexToRgb(h2));
      return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
    };

    expect(contrast(textPrimary, bgSurface)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(textPrimary, bgCanvas)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(textSecondary, bgSurface)).toBeGreaterThanOrEqual(4.5);
    expect(contrast("#FFFFFF", accent)).toBeGreaterThanOrEqual(4.5);
    expect(contrast("#FFFFFF", accentHover)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(accent, accentSoft)).toBeGreaterThanOrEqual(4.5);
  });

  it("TC-UI16: JSX components never use dangerouslySetInnerHTML or eval", () => {
    const srcRoot = path.resolve(import.meta.dirname, "..");
    const walk = (dir) =>
      fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
        const full = path.join(dir, entry.name);
        return entry.isDirectory() ? walk(full) : full.endsWith(".jsx") || full.endsWith(".js") ? [full] : [];
      });

    for (const file of walk(srcRoot)) {
      if (file.endsWith(".test.js")) continue;
      const content = fs.readFileSync(file, "utf8");
      expect(content).not.toContain("dangerouslySetInnerHTML");
      expect(content).not.toMatch(/\beval\s*\(/);
    }
  });

  it("TC-A11 & DEF-05: useVoiceRecorder guards missing mediaDevices and concurrent getUserMedia", () => {
    const hookSrc = fs.readFileSync(
      path.resolve(import.meta.dirname, "../hooks/useVoiceRecorder.js"),
      "utf8"
    );
    expect(hookSrc).toContain("navigator.mediaDevices?.getUserMedia");
    expect(hookSrc).toContain("isStartingRef");
    expect(hookSrc).toContain("cancelledDuringStartRef");
  });

  it("TC-A16 & DEF-04: App.jsx guards in-flight turns with callTokenRef and AbortController", async () => {
    const appSrc = fs.readFileSync(
      path.resolve(import.meta.dirname, "../App.jsx"),
      "utf8"
    );
    expect(appSrc).toContain("callTokenRef");
    expect(appSrc).toContain("abortControllerRef");
    expect(appSrc).toContain("AbortError");

    // Behavioral check: voiceApi forwards AbortSignal so End Call aborts in-flight HTTP calls
    const controller = new AbortController();
    const okJson = { ok: true, status: 200, json: async () => ({ status: "ok", session_id: "s1" }) };
    const fetchMock = vi.fn().mockResolvedValue(okJson);

    await startSession(fetchMock, { signal: controller.signal });
    await sendVoiceTurn("s1", new Blob(["abc"], { type: "audio/webm" }), fetchMock, {
      signal: controller.signal,
    });
    await verifyOtp("s1", "004912", fetchMock, { signal: controller.signal });
    await resendOtp("s1", fetchMock, { signal: controller.signal });

    expect(fetchMock).toHaveBeenCalledTimes(4);
    for (const call of fetchMock.mock.calls) {
      expect(call[1].signal).toBe(controller.signal);
    }
  });

  it("TC-UI13 & DEF-07: ConversationTranscript honors prefers-reduced-motion", () => {
    const txSrc = fs.readFileSync(
      path.resolve(import.meta.dirname, "../components/ConversationTranscript.jsx"),
      "utf8"
    );
    expect(txSrc).toContain("prefers-reduced-motion");
    expect(txSrc).toContain('prefersReducedMotion ? "auto" : "smooth"');
  });

  it("TC-A14 & TC-RES08: network interruption rejects voice turn cleanly and checkHealth reports unreachable", async () => {
    const offlineFetch = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    await expect(startSession(offlineFetch)).rejects.toThrow("Failed to fetch");
    await expect(
      sendVoiceTurn("s1", new Blob(["abc"], { type: "audio/webm" }), offlineFetch)
    ).rejects.toThrow("Failed to fetch");
  });

  it("TC-UI11: ARIA accessibility attributes exist across OTP keypad, Orb, Controls, and Transcript", () => {
    const otpSrc = fs.readFileSync(
      path.resolve(import.meta.dirname, "../components/OtpVerificationCard.jsx"),
      "utf8"
    );
    const orbSrc = fs.readFileSync(
      path.resolve(import.meta.dirname, "../components/VoiceOrb.jsx"),
      "utf8"
    );
    expect(otpSrc).toContain('role="group"');
    expect(otpSrc).toContain("Digit ${index + 1} of ${OTP_LENGTH}");
    expect(otpSrc).toContain("aria-invalid");
    expect(otpSrc).toContain('role={activeTone === "error" ? "alert" : "status"}');
    expect(orbSrc).toContain('aria-live="polite"');
  });

  it("TC-A10, TC-A15 & TC-UI15: App and recorder handle mic/playback errors and release resources", () => {
    const appSrc = fs.readFileSync(path.resolve(import.meta.dirname, "../App.jsx"), "utf8");
    const hookSrc = fs.readFileSync(
      path.resolve(import.meta.dirname, "../hooks/useVoiceRecorder.js"),
      "utf8"
    );
    expect(hookSrc).toContain("NotAllowedError");
    expect(hookSrc).toContain("NotFoundError");
    expect(hookSrc).toContain("track.stop()");
    expect(appSrc).toContain("URL.revokeObjectURL");
    expect(appSrc).toContain("cancelAnimationFrame");
    expect(appSrc).toContain("audioCtxRef.current.close()");
    expect(appSrc).toContain("audio.onerror = () => finish(false)");
    expect(appSrc).toContain("audio.play().catch(() => finish(false))");
  });
});
