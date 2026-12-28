import { errorText } from "../core/error-display.js";
import { presentation } from "./character-state.js";
import { noteDraftChange, screenAttachment } from "./composer-tools.js";
import { chatClient, hostInteraction, updateAnnouncement } from "./conversation.js";
import { invoke, showRecoverableError } from "./desktop-bridge.js";
import { composer, input, stage } from "./elements.js";
import { inferTextLanguage } from "./multilingual-text.js";
import { adaptiveSurface, surfaceVisibilityController } from "./panel-runtime.js";
import { inputFocus } from "./pet-controls.js";
import { asrController, inputIsPinned } from "./voice-session.js";

export function bindComposer() {
  input.addEventListener("compositionstart", (event) => {
    updateAnnouncement.noteActivity();
    inputFocus.handleCompositionStart(event.data);
    stage.dataset.composing = "true";
    adaptiveSurface.setComposing(true);
  });
  input.addEventListener("compositionupdate", (event) => inputFocus.handleCompositionUpdate(event.data));
  input.addEventListener("compositionend", (event) => {
    inputFocus.handleCompositionEnd(event.data);
    stage.dataset.composing = "false";
    adaptiveSurface.setComposing(false);
  });
  input.addEventListener("input", () => {
    noteDraftChange();
    updateAnnouncement.noteActivity();
    hostInteraction.noteActivity();
    input.lang = inferTextLanguage(input.value);
    adaptiveSurface.schedule();
    surfaceVisibilityController?.setInputPinned(inputIsPinned());
  });
  input.addEventListener("focus", () => {
    if (screenAttachment.isOpen()) void screenAttachment.close();
    inputFocus.handleInputFocus();
    surfaceVisibilityController?.setInputPinned(true);
  });
  input.addEventListener("blur", () => {
    inputFocus.handleInputBlur();
    surfaceVisibilityController?.setInputPinned(inputIsPinned());
  });
  document.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || screenAttachment.contains(event.target)) return;
    screenAttachment.close();
    inputFocus.dismissFocus();
    input.blur();
  }, true);
  input.addEventListener("keydown", (event) => {
    updateAnnouncement.noteActivity();
    hostInteraction.noteActivity();
    if (event.key === "Escape" && screenAttachment.isOpen()) {
      event.preventDefault();
      screenAttachment.close({ focus: true });
      return;
    }
    const result = inputFocus.handleKeyDown(event);
    if (result.handled) event.preventDefault();
  });
  composer.addEventListener("submit", (event) => {
    event.preventDefault();
    if (asrController?.active()) return;
    const state = presentation.current();
    if (state.canCancel) void chatClient.cancel(state.operationId).catch(error => showRecoverableError(errorText(error)));
    else if (state.canRetry) {
      invoke("retry_core").catch(error => showRecoverableError(errorText(error)));
    }
    else inputFocus.submit("button");
  });
  window.addEventListener("focus", () => inputFocus.handleWindowFocus());
  window.addEventListener("blur", () => {
    inputFocus.handleWindowBlur();
    input.blur();
    surfaceVisibilityController?.setInputPinned(inputIsPinned());
  });
  document.addEventListener("visibilitychange", () => {
    const visible = document.visibilityState === "visible";
    if (!visible) void asrController?.cancel({ restore: false });
    inputFocus.handleVisibility(visible);
  });
}
