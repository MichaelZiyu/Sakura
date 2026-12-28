import { createAsrAvailability } from "../audio/asr-availability.js";
import { createAsrController } from "../audio/asr-controller.js";
import { createAsrPresentation } from "../audio/asr-presentation.js";
import { createAsrWaveform } from "../audio/asr-waveform.js";
import { createTtsControllerHost } from "../audio/tts-controller.js";
import { characterPresentation, presentation, presentationUnavailable } from "./character-state.js";
import { draftVersion, screenAttachment } from "./composer-tools.js";
import { invoke, runtimeDiagnostics, showRecoverableError } from "./desktop-bridge.js";
import { attachmentToggle, composer, input } from "./elements.js";
import { adaptiveSurface, surfaceVisibilityController } from "./panel-runtime.js";
import { inputFocus } from "./pet-controls.js";

export let asrController = null;

export function inputIsPinned() {
  return asrController?.active() === true
    || inputFocus.snapshot().inputFocused
    || input.value.length > 0
    || screenAttachment?.busy() === true;
}

export let ttsController;
export let asrPresentation;
let waveform;
export let asrAvailability;

export async function startVoice(render) {
  ttsController = createTtsControllerHost({
    invoke,
    listen: (eventName, handler) => window.__TAURI__.event.listen(eventName, handler),
    onDiagnostic: (code) => {
      runtimeDiagnostics.record({ level: "warn", event: "webview.tts.degraded", outcome: "failed", code });
    },
  });

  const voiceMic = document.querySelector("#voice-mic");
  const voiceStatus = document.querySelector("#voice-status");
  const voiceRecording = document.querySelector("#voice-recording");
  asrPresentation = createAsrPresentation({
    composer, input, button: voiceMic, status: voiceStatus, recording: voiceRecording,
  });
  waveform = createAsrWaveform({ canvas: document.querySelector("#voice-waveform"), window });
  asrController = createAsrController({
    invoke,
    listen: (eventName, handler) => window.__TAURI__.event.listen(eventName, handler),
    readContext: () => `${characterPresentation.generationId}:${characterPresentation.characterId}`,
    readDraft: () => ({
      value: input.value, version: draftVersion,
      selectionStart: input.selectionStart, selectionEnd: input.selectionEnd,
      selectionDirection: input.selectionDirection,
    }),
    writeDraft: ({ value, caret }) => {
      input.value = value;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.focus({ preventScroll: true });
      input.setSelectionRange(caret, caret);
      asrPresentation.complete();
    },
    restoreSelection: (saved) => {
      input.focus({ preventScroll: true });
      if (saved) input.setSelectionRange(saved.selectionStart, saved.selectionEnd, saved.selectionDirection);
    },
    onState: ({ state }) => {
      const busy = state !== "idle";
      const waiting = state === "preparing" || state === "recognizing";
      asrPresentation.setState(state);
      attachmentToggle.dataset.action = busy ? "cancel" : "tools";
      attachmentToggle.setAttribute("aria-haspopup", busy ? "false" : "menu");
      if (busy) void screenAttachment.close();
      screenAttachment.refreshControls();
      voiceMic.disabled = waiting || presentationUnavailable;
      ttsController.setInputCaptureActive(state === "preparing" || state === "recording");
      if (state === "recording") waveform.start();
      else waveform.stop();
      render(presentation.current());
      adaptiveSurface.invalidate();
      surfaceVisibilityController?.setInputPinned(inputIsPinned());
    },
    onLevel: (level) => waveform.push(level),
    onError: (message) => {
      showRecoverableError(message, { title: "语音输入失败" });
    },
  });
  await asrController.connect();
  asrAvailability = createAsrAvailability({
    invoke,
    onChange: (enabled) => {
      if (!enabled) {
        void asrController.cancel();
        asrPresentation.reset();
      }
      voiceMic.hidden = !enabled;
      composer.dataset.asrEnabled = String(enabled);
      adaptiveSurface.invalidate();
    },
  });
  await asrAvailability.start();
  voiceMic.addEventListener("click", () => {
    if (!asrAvailability.enabled()) return;
    if (asrController.state() === "recording") void asrController.stop();
    else if (!asrController.active()) void asrController.start();
  });
  attachmentToggle.addEventListener("click", () => {
    if (asrController.active()) void asrController.cancel();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !asrController.active()) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    void asrController.cancel();
  }, true);
}

export function disposeVoice() {
  asrController?.dispose();
  asrAvailability.dispose();
  waveform.stop();
  asrPresentation.dispose();
}
