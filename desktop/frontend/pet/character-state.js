import { createChatPresentationReducer } from "../chat/chat-presentation.js";
import { createAppearanceMutationGuard } from "./appearance.js";

// One WebView owns one active character. Readers use live bindings across a rebind.
export const appearanceMutationGuard = createAppearanceMutationGuard();
export let presentationUnavailable = false;
export let activeAppearance = null;
export let characterPresentation;
export let characterVisualPreviewActive = false;
export let visualScalePercent;
export let presentation;
let pendingCharacterGreeting = false;

export function initializeCharacter(initial, unavailable) {
  characterPresentation = initial;
  presentationUnavailable = unavailable;
  presentation = createChatPresentationReducer({
    initialMessage: initial.initialMessage,
    initialMessageTranslation: initial.initialMessageTranslation,
  });
}

export function publishAppearance(values) {
  activeAppearance = values;
  visualScalePercent = values.portraitScalePercent;
}

export function applyLayoutFrame(adjustments) {
  activeAppearance = Object.freeze({ ...activeAppearance, ...adjustments });
}

export function beginCharacterPreview(scale) {
  characterVisualPreviewActive = true;
  visualScalePercent = scale;
}

export function endCharacterPreview() {
  characterVisualPreviewActive = false;
}

export function replaceCharacter(next, rebound) {
  presentation = rebound.reducer;
  pendingCharacterGreeting = rebound.greetingPending;
  characterPresentation = next;
}

export function markCharacterReady() {
  presentationUnavailable = false;
}

export function takePendingGreeting() {
  const pending = pendingCharacterGreeting;
  pendingCharacterGreeting = false;
  return pending;
}
