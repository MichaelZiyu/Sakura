import { PetContextMenu } from "./context_menu.js";
import { invoke, showRecoverableError } from "./desktop-bridge.js";
import { contextMenuElement, input } from "./elements.js";
import { createInputFocusController } from "./input-focus.js";
import { inputVisualEffectFallbackNotice } from "./input-visual-effect.js";

const MANUAL_SCREENSHOT_DEFAULT_TEXT = "请根据我框选的截图继续对话。";

export async function readInputEffect() {
  const inputVisualEffect = await invoke("input_visual_effect_status").catch(() => ({
    initialized: false,
    effectiveMode: "solid",
    outcome: "unavailable",
    errorCode: "INPUT_VISUAL_EFFECT_STATUS_UNAVAILABLE",
  }));
  document.documentElement.dataset.inputVisualEffect = inputVisualEffect.effectiveMode || "solid";
}

let lastInputVisualEffectFallback = "";

export async function applyInputVisualEffect(values) {
  const status = await invoke("apply_input_visual_effect", { values }).catch(() => ({
    initialized: false,
    effectiveMode: "solid",
    outcome: "degraded",
    errorCode: "INPUT_VISUAL_EFFECT_APPLY_FAILED",
  }));
  document.documentElement.dataset.inputVisualEffect = ["gaussian_blur", "liquid_glass"]
    .includes(status.effectiveMode)
    ? status.effectiveMode
    : "solid";
  const notice = inputVisualEffectFallbackNotice(values, status);
  const fallbackKey = notice
    ? `${values?.visualEffectMode || "unknown"}:${status.errorCode || status.outcome || "unknown"}`
    : "";
  if (notice && fallbackKey !== lastInputVisualEffectFallback) {
    lastInputVisualEffectFallback = fallbackKey;
    showRecoverableError(notice);
  } else if (!notice) {
    lastInputVisualEffectFallback = "";
  }
  return status;
}

export let contextMenu;
export let inputFocus;

export function createControls(submitMessage, readAttachmentId) {
  contextMenu = new PetContextMenu({
    menu: contextMenuElement,
    invoke,
    onError: (message) => showRecoverableError(message),
    beforeSurfaceResize: () => {
      inputFocus.dismissFocus();
      input.blur();
    },
  });
  inputFocus = createInputFocusController({
    focusInput: () => window.requestAnimationFrame(() => input.focus({ preventScroll: true })),
    readText: () => input.value,
    emptySubmissionText: () => (
      readAttachmentId() ? MANUAL_SCREENSHOT_DEFAULT_TEXT : ""
    ),
    localSubmit: submitMessage,
  });
}
