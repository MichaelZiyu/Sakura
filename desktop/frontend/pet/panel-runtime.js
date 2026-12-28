import { createAdaptiveControlSurface } from "./adaptive-control-surface.js";
import { activeAppearance } from "./character-state.js";
import { invoke, listenAppEvent, nativeInvoke, showRecoverableError } from "./desktop-bridge.js";
import {
  bubbleBody,
  bubbleCopy,
  bubbleHeader,
  chatBubble,
  composer,
  input,
  portrait,
  stage,
} from "./elements.js";
import { createInputPresentationQueue } from "./input-visual-effect.js";
import {
  SURFACE_VISIBILITY_FADE_MS,
  createSurfaceHoverProbe,
  createSurfaceHoverTracker,
  createSurfaceVisibilityController,
  waitForSurfaceFadeCompletion,
} from "./surface-visibility.js";
import { contract, layoutController } from "./window-frame.js";

const surfaceVisibility = { bubbleVisible: true, inputVisible: true };
const surfaceVisibilityRevision = { bubble: 0, input: 0 };
export let surfaceVisibilityController = null;
let surfaceHoverTracker = null;
let surfaceHoverProbe = null;
let surfaceVisibilityCommitQueue = Promise.resolve();

function surfaceVisibilityKey(kind) {
  if (kind === "bubble") return "bubbleVisible";
  if (kind === "input") return "inputVisible";
  throw new Error("unknown pet surface visibility kind");
}

function surfaceVisibilityElement(kind) {
  return kind === "bubble" ? chatBubble : composer;
}

function waitForSurfaceFade(element) {
  return waitForSurfaceFadeCompletion(element, {
    setTimer: (callback, delay) => window.setTimeout(callback, delay),
    clearTimer: (handle) => window.clearTimeout(handle),
    requestFrame: (callback) => window.requestAnimationFrame(callback),
  });
}

function surfaceFadeDuration() {
  return SURFACE_VISIBILITY_FADE_MS;
}

const nativeInputPresentationQueue = createInputPresentationQueue({
  isCurrent: (revision) => surfaceVisibilityRevision.input === revision,
  apply: (presented) => invoke("set_pet_input_surface_presented", {
    presented,
    durationMs: surfaceFadeDuration(),
  }),
});

async function setNativeInputPresented(presented, revision) {
  return nativeInputPresentationQueue.schedule(presented, revision);
}

async function commitSurfaceVisibility(kind, key, visible, revision) {
  if (surfaceVisibilityRevision[kind] !== revision) return;
  const previous = surfaceVisibility[key];
  surfaceVisibility[key] = visible;
  adaptiveSurface.invalidate();
  let result = await adaptiveSurface.flush();
  if (!result?.applied && !result?.unchanged && !result?.disposed && !result?.failed) {
    adaptiveSurface.invalidate();
    result = await adaptiveSurface.flush();
  }
  if (result?.disposed) return;
  if (result?.failed || (!result?.applied && !result?.unchanged)) {
    surfaceVisibility[key] = previous;
    if (kind === "input") await setNativeInputPresented(previous, revision);
    if (surfaceVisibilityRevision[kind] === revision) {
      surfaceVisibilityElement(kind).dataset.surfaceVisible = previous ? "true" : "false";
    }
    throw new Error("PET_SURFACE_VISIBILITY_COMMIT_FAILED");
  }
  if (surfaceVisibilityRevision[kind] === revision) {
    const element = surfaceVisibilityElement(kind);
    const nativePresentation = kind === "input" && visible
      ? setNativeInputPresented(true, revision)
      : Promise.resolve();
    element.dataset.surfaceVisible = visible ? "true" : "false";
    await nativePresentation;
    if (surfaceVisibilityRevision[kind] !== revision) return;
  }
}

async function applySurfaceVisibility(kind, visible) {
  // Surface suspension during a pet drag is presentation-only; the window and ASR context live on.
  const key = surfaceVisibilityKey(kind);
  const next = Boolean(visible);
  const revision = ++surfaceVisibilityRevision[kind];
  if (!next) {
    const element = surfaceVisibilityElement(kind);
    const nativePresentation = kind === "input"
      ? setNativeInputPresented(false, revision)
      : Promise.resolve();
    element.dataset.surfaceVisible = "false";
    try {
      await nativePresentation;
    } catch (error) {
      if (surfaceVisibilityRevision[kind] === revision) {
        element.dataset.surfaceVisible = "true";
      }
      throw error;
    }
    if (surfaceVisibilityRevision[kind] !== revision) return;
    await waitForSurfaceFade(element);
    if (surfaceVisibilityRevision[kind] !== revision) return;
  }
  const commit = surfaceVisibilityCommitQueue.then(
    () => commitSurfaceVisibility(kind, key, next, revision),
  );
  surfaceVisibilityCommitQueue = commit.catch(() => {});
  await commit;
}

export let adaptiveSurface;

export function createPanel(readDeferNative) {
  chatBubble.dataset.surfaceVisible = "true";
  composer.dataset.surfaceVisible = "true";
  adaptiveSurface = createAdaptiveControlSurface({
    root: stage,
    bubble: document.querySelector("#chat-bubble"),
    bubbleHeader,
    bubbleBody,
    bubbleCopy,
    composer,
    input,
    contract,
    layoutController,
    startNativeExpansion: ({ targetHeight, stagingHeight, durationMs, startAtUnixMs }) => invoke(
      "start_pet_input_expansion",
      { targetHeight, stagingHeight, durationMs, startAtUnixMs },
    ),
    startNativeTransition: (revision, startAtUnixMs) => invoke(
      "start_pet_input_transition",
      { revision, startAtUnixMs },
    ),
    startNativeBubbleTransition: (revision, startAtUnixMs) => invoke(
      "start_pet_bubble_transition",
      { revision, startAtUnixMs },
    ),
    readAdjustments: () => ({
      controlPanelWidth: activeAppearance.controlPanelWidth,
      bubbleMaxHeight: activeAppearance.bubbleMaxHeight,
      controlPanelVerticalOffset: activeAppearance.controlPanelVerticalOffset,
      inputBarOffset: activeAppearance.inputBarOffset,
    }),
    readBubbleAutoExpand: () => activeAppearance.bubbleAutoExpand,
    readDeferNative,
    readVisibility: () => ({ ...surfaceVisibility }),
  });
}

let bubbleAutoHideSettings;

export async function startVisibility(inputIsPinned) {
  bubbleAutoHideSettings = Object.freeze({
    autoHideEnabled: true,
    autoHideDelaySeconds: 5,
  });
  const surfaceVisibilityCapabilities = await invoke("pet_surface_visibility_capabilities")
    .catch(() => ({ bubbleAutoHide: false, inputHoverReveal: false }));
  if (surfaceVisibilityCapabilities.bubbleAutoHide && surfaceVisibilityCapabilities.inputHoverReveal) {
    try {
      const persistedBubbleSettings = await invoke("current_bubble_auto_hide");
      if (
        typeof persistedBubbleSettings?.autoHideEnabled === "boolean"
        && Number.isSafeInteger(persistedBubbleSettings?.autoHideDelaySeconds)
      ) bubbleAutoHideSettings = Object.freeze(persistedBubbleSettings);
    } catch {
      // Keep the defaults when the saved visibility settings cannot be read.
    }

    surfaceVisibilityController = createSurfaceVisibilityController({
      settings: bubbleAutoHideSettings,
      onVisibilityChange: applySurfaceVisibility,
      onError: () => showRecoverableError("桌宠控件暂时无法更新。"),
    });
    surfaceHoverTracker = createSurfaceHoverTracker({
      onHoverChange: (active) => surfaceVisibilityController.setHoverActive(active),
    });
    for (const [name, element] of [
      ["portrait", portrait],
      ["bubble", chatBubble],
      ["input", composer],
    ]) {
      element.addEventListener("pointerenter", () => surfaceHoverTracker.enter(name));
      element.addEventListener("pointerleave", () => surfaceHoverTracker.leave(name));
    }
    surfaceVisibilityController.setInputPinned(inputIsPinned());
    surfaceHoverProbe = createSurfaceHoverProbe({
      readHover: () => nativeInvoke("pet_surface_hovered"),
      onHoverChange: (active) => {
        if (active) surfaceHoverTracker.enter("native-surface");
        else surfaceHoverTracker.leave("native-surface");
      },
    });
  }
}

export async function listenAutoHide() {
  await listenAppEvent("sakura://bubble-auto-hide-changed", (event) => {
    const values = event?.payload;
    if (
      typeof values?.autoHideEnabled !== "boolean"
      || !Number.isSafeInteger(values?.autoHideDelaySeconds)
    ) return;
    bubbleAutoHideSettings = Object.freeze(values);
    surfaceVisibilityController?.setSettings(values);
  });
}

export function disposePanel() {
  adaptiveSurface.dispose();
  surfaceHoverProbe?.dispose();
  surfaceHoverTracker?.dispose();
  surfaceVisibilityController?.dispose();
}
