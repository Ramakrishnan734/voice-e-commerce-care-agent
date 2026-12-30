import CallControls from "./CallControls.jsx";
import ConversationTranscript from "./ConversationTranscript.jsx";
import Header from "./Header.jsx";
import LatencyWaterfallPanel from "./LatencyWaterfallPanel.jsx";
import OtpVerificationCard from "./OtpVerificationCard.jsx";
import SupportContextStrip from "./SupportContextStrip.jsx";
import VoiceOrb from "./VoiceOrb.jsx";
import { useStreamingVoice } from "../hooks/useStreamingVoice.js";

export default function StreamingApp() {
  const {
    sessionId,
    uiState,
    healthStatus,
    messages,
    interimTranscript,
    supportContext,
    otpState,
    devMockOtp,
    isOtpSubmitting,
    isMicActive,
    isAudioSuspended,
    errorMessage,
    warningMessage,
    lastLatency,
    latencySnapshot,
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
  } = useStreamingVoice();

  return (
    <div className="vc-shell">
      <Header healthStatus={healthStatus} callState={uiState} hasSession={Boolean(sessionId)} />

      <main className="vc-main">
        <div className="vc-voice-column">
          <VoiceOrb
            state={uiState}
            hasSession={Boolean(sessionId)}
            audioLevel={audioLevel}
            errorMessage={errorMessage}
            onRetry={clearError}
          />

          {Boolean(sessionId) && isAudioSuspended && (
            <div className="vc-streaming-banner" role="status">
              <span>Audio playback is paused by your browser.</span>
              <button type="button" className="vc-btn-resume-audio" onClick={resumeAudio}>
                Tap to resume audio
              </button>
            </div>
          )}

          {Boolean(warningMessage) && (
            <div className="vc-streaming-banner vc-streaming-warning" role="status">
              <span>{warningMessage}</span>
            </div>
          )}

          {Boolean(sessionId) && otpState.active && (
            <OtpVerificationCard
              otpState={otpState}
              devMockOtp={devMockOtp}
              isSubmitting={isOtpSubmitting}
              onVerify={verifyOtp}
              onResend={resendOtp}
            />
          )}

          <CallControls
            hasSession={Boolean(sessionId)}
            isEnded={uiState === "ended"}
            isRecording={isMicActive}
            isBusy={uiState === "processing" || isOtpSubmitting}
            showStopButton={uiState === "speaking"}
            onStopSpeaking={stopSpeaking}
            micLabel={isMicActive ? "Mute microphone" : "Start live microphone"}
            onStartCall={startCall}
            onMicClick={toggleMic}
            onCancelRecording={cancelMic}
            onEndCall={endCall}
          />

          <SupportContextStrip context={supportContext} />
        </div>

        <ConversationTranscript
          messages={messages}
          lastLatencyMs={lastLatency}
          interimTranscript={interimTranscript}
        />

        <LatencyWaterfallPanel snapshot={latencySnapshot} />
      </main>
    </div>
  );
}
