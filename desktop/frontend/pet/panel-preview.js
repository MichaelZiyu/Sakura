import { errorText } from "../core/error-display.js";
import { appearanceMutationGuard, applyLayoutFrame } from "./character-state.js";
import { screenAttachment } from "./composer-tools.js";
import { createControlSurfaceTransactions } from "./control-surface-transactions.js";
import {
  disposed,
  interactionLatencyTrace,
  invoke,
  listenAppEvent,
  showRecoverableError,
  tracedInteractionInvoke,
} from "./desktop-bridge.js";
import { stage } from "./elements.js";
import { gestureEventPayload } from "./gesture-payload.js";
import { normalizeLayoutAdjustments } from "./layout.js";
import { adaptiveSurface, surfaceVisibilityController } from "./panel-runtime.js";
import { commitSurfaceApplication, contract, initialLayoutRevision } from "./window-frame.js";

let layoutGestureActive = false;
let layoutPreviewSessionActive = false;
let settingsAppearanceActive = false;
let layoutGestureReady = Promise.resolve(null);
let layoutSurfaceReady = null;
let layoutNativePrepared = false;
let layoutFrameRevision = 0;
let layoutPreviewEnding = false;
let layoutPreviewEnd = null;
let layoutGestureTrace = null;
let layoutPreviewTimer = null;
let layoutPreviewRevision = 0;
let controlSurfaceGlassPreviewPending = null;
let controlSurfaceGlassPreviewRunning = false;
let controlSurfaceGlassPreviewDrain = Promise.resolve();
let controlSurfaceGlassPreviewKey = "";
const LAYOUT_PREVIEW_SETTLE_MS = 120;

export function initializePreviewRevision() {
  layoutPreviewRevision = initialLayoutRevision;
}

export function deferNativeLayout() {
  return layoutPreviewSessionActive && layoutNativePrepared;
}

export function layoutPreviewActive() {
  return layoutGestureActive || layoutPreviewSessionActive;
}

export function supersedeLayoutFrame() {
  layoutFrameRevision += 1;
}

const runControlSurfaceTransaction = createControlSurfaceTransactions({
  isCurrent: (revision) => revision === layoutPreviewRevision,
  isDisposed: () => disposed,
  commit: commitSurfaceApplication,
});

function controlSurfaceFromLayout(layout) {
  return Object.freeze({
    bubbleRect: layout.bubbleRect,
    inputRect: layout.inputRect,
    controlsRect: layout.controlsRect,
    bubbleVisible: layout.bubbleVisible,
    inputVisible: layout.inputVisible,
  });
}

async function drainControlSurfaceGlassPreviews() {
  if (controlSurfaceGlassPreviewRunning) return;
  controlSurfaceGlassPreviewRunning = true;
  try {
    while (controlSurfaceGlassPreviewPending) {
      const candidate = controlSurfaceGlassPreviewPending;
      controlSurfaceGlassPreviewPending = null;
      if (candidate.previewRevision !== layoutPreviewRevision) continue;
      const ready = await layoutGestureReady;
      if (
        !ready
        || ready.revision !== candidate.previewRevision
        || candidate.previewRevision !== layoutPreviewRevision
      ) continue;
      try {
        await invoke("preview_pet_control_surface", candidate);
      } catch {
        // Lightweight glass frames are latest-wins; the final full layout remains authoritative.
      }
    }
  } finally {
    controlSurfaceGlassPreviewRunning = false;
  }
}

export function scheduleControlSurfaceGlassPreview(layout) {
  const previewRevision = layoutPreviewRevision;
  const controlSurface = controlSurfaceFromLayout(layout);
  const key = JSON.stringify(controlSurface);
  if (key === controlSurfaceGlassPreviewKey) return;
  controlSurfaceGlassPreviewKey = key;
  controlSurfaceGlassPreviewPending = Object.freeze({
    previewRevision,
    controlSurface,
  });
  if (controlSurfaceGlassPreviewRunning) return;
  controlSurfaceGlassPreviewDrain = drainControlSurfaceGlassPreviews();
}

async function flushControlSurfaceGlassPreviews() {
  await controlSurfaceGlassPreviewDrain;
}


function cancelLayoutPreviewTimer() {
  if (layoutPreviewTimer !== null) window.clearTimeout(layoutPreviewTimer);
  layoutPreviewTimer = null;
}

function beginLayoutPreviewSession(traceContext = null) {
  const revision = ++layoutPreviewRevision;
  cancelLayoutPreviewTimer();
  layoutPreviewSessionActive = true;
  layoutSurfaceReady = null;
  layoutNativePrepared = false;
  layoutPreviewEnding = false;
  layoutPreviewEnd = null;
  stage.dataset.layoutPreview = "active";
  layoutGestureReady = Promise.resolve()
    .then(() => screenAttachment.close())
    .then(() => tracedInteractionInvoke(
      "begin_control_surface_preview",
      { revision },
      traceContext,
      "layout.begin-preview",
    ))
    .then((requiresPreparation) => {
      if (disposed || revision !== layoutPreviewRevision) return null;
      return Object.freeze({ revision, trace: traceContext, requiresPreparation: requiresPreparation === true });
    })
    .catch(() => {
      if (!disposed && revision === layoutPreviewRevision) {
        layoutPreviewSessionActive = false;
        delete stage.dataset.layoutPreview;
        showRecoverableError("桌宠布局实时预览暂时不可用。");
      }
      return null;
    });
  return Object.freeze({ revision, ready: layoutGestureReady });
}

async function prepareLayoutPreviewSurface(preview) {
  if (!preview || disposed || preview.revision !== layoutPreviewRevision) return false;
  if (!preview.requiresPreparation) return true;
  if (!layoutSurfaceReady) {
    layoutSurfaceReady = runControlSurfaceTransaction(
      preview.revision,
      () => invoke("prepare_control_surface_preview", { revision: preview.revision }),
    ).then((surface) => {
      if (!surface || disposed || preview.revision !== layoutPreviewRevision) return false;
      layoutNativePrepared = true;
      return true;
    }).catch(() => {
      if (!disposed && preview.revision === layoutPreviewRevision) {
        layoutSurfaceReady = null;
        showRecoverableError("桌宠布局预览准备失败；再次调整可重试。");
      }
      return false;
    });
  }
  return layoutSurfaceReady;
}

function endLayoutPreviewSession(revision, ready, traceContext = null) {
  if (disposed || revision !== layoutPreviewRevision || !layoutPreviewSessionActive) {
    return Promise.resolve();
  }
  if (layoutPreviewEnd) return layoutPreviewEnd;
  layoutPreviewEnding = true;
  layoutPreviewEnd = finishLayoutPreviewSession(revision, ready, traceContext).finally(() => {
    if (revision === layoutPreviewRevision) {
      layoutPreviewEnd = null;
      layoutPreviewEnding = false;
    }
  });
  return layoutPreviewEnd;
}

async function finishLayoutPreviewSession(revision, ready, traceContext) {
  const preview = await ready;
  if (!preview || disposed || preview.revision !== revision || revision !== layoutPreviewRevision) return;
  if (layoutSurfaceReady) await layoutSurfaceReady;
  await flushControlSurfaceGlassPreviews();
  if (disposed || revision !== layoutPreviewRevision || layoutGestureActive) return;
  adaptiveSurface.invalidate({
    visualPreview: true,
    forceNative: true,
    interactionTrace: traceContext,
  });
  await adaptiveSurface.flush({
    visualPreview: true,
    forceNative: true,
    interactionTrace: traceContext,
  });
  if (disposed || revision !== layoutPreviewRevision || layoutGestureActive) return;
  await runControlSurfaceTransaction(
    revision,
    () => tracedInteractionInvoke(
      "end_control_surface_preview",
      { revision },
      traceContext,
      "layout.end-preview",
    ),
  );
  if (revision === layoutPreviewRevision) {
    layoutPreviewSessionActive = false;
    layoutNativePrepared = false;
    delete stage.dataset.layoutPreview;
  }
}

async function settleLayoutPreview(revision) {
  layoutPreviewTimer = null;
  try {
    await endLayoutPreviewSession(revision, layoutGestureReady);
  } catch (error) {
    showRecoverableError(errorText(error));
    return;
  }
}

export async function previewLayoutAppearance() {
  const { revision, ready } = beginLayoutPreviewSession();
  const preview = await ready;
  if (!preview || !await prepareLayoutPreviewSurface(preview)) {
    if (revision === layoutPreviewRevision) adaptiveSurface.invalidate();
    return;
  }
  if (disposed || revision !== layoutPreviewRevision) return;
  adaptiveSurface.invalidate({ visualPreview: true, deferNative: layoutNativePrepared });
  layoutPreviewTimer = window.setTimeout(
    () => void settleLayoutPreview(revision),
    LAYOUT_PREVIEW_SETTLE_MS,
  );
}

export async function publishPreviewLayout(mutationRevision) {
  // Settings flushes its latest lightweight frame before this full publication. Fold the
  // reliable values into the same gesture now; never let its async continuation start a
  // second 120 ms preview after the matching gesture-end event has already arrived.
  const ready = await layoutGestureReady;
  if (!ready || !await prepareLayoutPreviewSurface(ready)
    || !appearanceMutationGuard.isCurrent(mutationRevision)) return false;
  adaptiveSurface.invalidate({
    visualPreview: true,
    deferNative: layoutPreviewSessionActive && ready.revision === layoutPreviewRevision,
    interactionTrace: layoutGestureTrace,
  });
  return true;
}

export async function listenPanelGestures() {
  await listenAppEvent("sakura://control-surface-frame", async (event) => {
    if (!layoutGestureActive || !event.payload || typeof event.payload !== "object") return;
    const frameTrace = event.payload.trace || layoutGestureTrace;
    if (frameTrace) layoutGestureTrace = frameTrace;
    interactionLatencyTrace.mark("layout.frame-event-received", frameTrace);
    const normalized = normalizeLayoutAdjustments(contract, event.payload);
    if (Object.entries(normalized).some(([field, value]) => event.payload[field] !== value)) return;
    const frameRevision = ++layoutFrameRevision;
    appearanceMutationGuard.supersede();
    surfaceVisibilityController?.previewBubble();
    let deferNative = event.payload.deferNative === true;
    // Windows owns a resident backing envelope, so its first visual frame must not wait for the
    // native guard IPC. The guard only expands the current region and normally lands before paint;
    // non-Windows platforms still require native readiness before moving DOM geometry.
    if (!deferNative) {
      const ready = await layoutGestureReady;
      if (!ready || ready.revision !== layoutPreviewRevision) return;
      if (event.payload.prepareNative === true) {
        if (!await prepareLayoutPreviewSurface(ready)) return;
        deferNative = true;
      }
    }
    if (!layoutGestureActive || disposed || frameRevision !== layoutFrameRevision) return;
    applyLayoutFrame(normalized);
    stage.dataset.layoutPreview = "active";
    adaptiveSurface.invalidate({
      visualPreview: true,
      deferNative,
      interactionTrace: frameTrace,
    });
  });

  await listenAppEvent("sakura://control-surface-gesture", async (event) => {
    const publication = gestureEventPayload(event.payload);
    if (publication.active === null) return;
    const sourceTrace = publication.trace || layoutGestureTrace;
    interactionLatencyTrace.mark("layout.gesture-event-received", sourceTrace);
    if (publication.active === true) {
      appearanceMutationGuard.supersede();
      surfaceVisibilityController?.previewBubble();
      layoutGestureTrace = sourceTrace;
      layoutGestureActive = true;
      if (!layoutPreviewSessionActive || layoutPreviewEnding) {
        const nextRevision = layoutPreviewRevision + 1;
        const beginTrace = interactionLatencyTrace.atRevision(sourceTrace, nextRevision);
        beginLayoutPreviewSession(beginTrace);
      }
      return;
    }

    layoutGestureActive = false;
    const revision = layoutPreviewRevision;
    const endTrace = interactionLatencyTrace.atRevision(sourceTrace, revision);
    layoutGestureTrace = sourceTrace;
    const ready = layoutGestureReady;
    void endLayoutPreviewSession(revision, ready, endTrace).then(() => {
      void interactionLatencyTrace.flush();
    }).catch((error) => {
      if (!disposed && revision === layoutPreviewRevision) {
        showRecoverableError(errorText(error));
      }
    });
  });
}

export async function listenAppearanceSettings() {
  await listenAppEvent("sakura://settings-appearance-active", (event) => {
    if (typeof event?.payload !== "boolean") return;
    settingsAppearanceActive = event.payload;
    surfaceVisibilityController?.setSettingsAppearanceActive(settingsAppearanceActive);
    if (settingsAppearanceActive) return;
    layoutGestureActive = false;
    if (!layoutPreviewSessionActive) return;
    const revision = layoutPreviewRevision;
    const ready = layoutGestureReady;
    void endLayoutPreviewSession(revision, ready).catch(() => {
      if (!disposed && revision === layoutPreviewRevision) {
        showRecoverableError("桌宠裁剪区域恢复失败；再次打开设置可重试。");
      }
    });
  });
}

export function disposePanelPreview() {
  layoutPreviewRevision += 1;
  layoutGestureActive = false;
  layoutPreviewSessionActive = false;
  settingsAppearanceActive = false;
  cancelLayoutPreviewTimer();
}
