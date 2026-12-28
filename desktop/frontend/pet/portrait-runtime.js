import { activeAppearance, visualScalePercent } from "./character-state.js";
import {
  disposed,
  invoke,
  nativeInvoke,
  runtimeDiagnostics,
  showRecoverableError,
  tracedInteractionInvoke,
} from "./desktop-bridge.js";
import { attachDynamicHitTest } from "./dynamic-hit-test.js";
import { portraitFallback, visualContainer } from "./elements.js";
import { contextMenu } from "./pet-controls.js";
import { createRendererHost } from "./renderer-host.js";
import {
  commitSurfaceApplication,
  currentSurface,
  setPortraitSurface,
  syncPortraitAppearance,
} from "./window-frame.js";

const PORTRAIT_HIT_TEST_NOTICE = "桌宠透明区域穿透暂时不可用。";
export let portraitHitRevision = 0;
export let portraitSurfaceMutationDepth = 0;

export function invalidatePortrait() {
  return ++portraitHitRevision;
}

export async function runPortraitSurfaceMutation(mutation) {
  portraitSurfaceMutationDepth += 1;
  try {
    await contextMenu.dismissForSurfaceTransition();
    return await mutation();
  } finally {
    portraitSurfaceMutationDepth = Math.max(0, portraitSurfaceMutationDepth - 1);
  }
}

function waitForPortraitPaint() {
  // requestAnimationFrame callbacks run before their frame is painted. Yield a second
  // frame so the new image, stage offset, and cross-fade have crossed one compositor
  // paint before the native transition transaction is allowed to finish.
  return new Promise((resolve) => window.requestAnimationFrame(
    () => window.requestAnimationFrame(resolve),
  ));
}

async function finishPortraitSurfaceTransition() {
  const revision = portraitHitRevision;
  await waitForPortraitPaint();
  if (revision !== portraitHitRevision) return false;
  const surface = await runPortraitSurfaceMutation(() => invoke("commit_portrait_transition", { revision }));
  if (surface && revision === portraitHitRevision) commitSurfaceApplication(surface);
  return true;
}

export function activatePortraitHitTest(
  key,
  revision = ++portraitHitRevision,
  traceContext = null,
  {
    portraitScalePercent = activeAppearance.portraitScalePercent,
    portraitResourceId = null,
    reportError = true,
    surface = currentSurface,
    signal = null,
    operationSignal = null,
    retainTransitionLayout = false,
  } = {},
) {
  const isCurrent = () => !disposed && revision === portraitHitRevision
    && !signal?.aborted && !operationSignal?.aborted;
  return tracedInteractionInvoke(
    "activate_portrait_hit_test",
    {
      portraitKey: key,
      revision,
      portraitScalePercent,
      retainTransitionLayout,
      ...(portraitResourceId || surface.assetId ? { portraitResourceId: portraitResourceId || surface.assetId } : { surfaceSize: [surface.width, surface.height] }),
    },
    traceContext,
    "portrait.activate-hit-test",
  ).then((surface) => {
    if (!surface || !isCurrent()) return null;
    commitSurfaceApplication(surface);
    return surface;
  }).catch((error) => {
    if (!isCurrent()) return null;
    if (reportError) {
      showRecoverableError(PORTRAIT_HIT_TEST_NOTICE);
    }
    throw error;
  });
}


function reportVisualError(code, error, stage) {
  runtimeDiagnostics.reportError(error || code, { command: "visual_control", code,
    stage: typeof stage === "string" ? stage : "visual.control" });
}

function visualUnavailable(code, error, stage) {
  portraitFallback.hidden = false;
  setPortraitSurface({ width: 320, height: 480, assetKey: null, assetId: null });
  void activatePortraitHitTest("").then(async () => {
    syncPortraitAppearance();
    await finishPortraitSurfaceTransition();
  }, error => reportVisualError("VISUAL_HIT_TEST_FAILED", error, "visual.fallback.hit-test"))
    .catch(error => reportVisualError("VISUAL_SURFACE_FINISH_FAILED", error, "visual.fallback"));
  showRecoverableError("角色表现加载失败");
  // Core already recorded failed binds. Here only the renderer owns an exception.
  if (error) runtimeDiagnostics.reportError(error, { command: "visual_renderer", code,
    stage: typeof stage === "string" ? stage : "visual.renderer" });
}

export let rendererHost;

export function createPortraitRenderer() {
  rendererHost = createRendererHost({
    container: visualContainer,
    resolveControl: (payload) => invoke("visual_control_parse", { payload }),
    onUnavailable: visualUnavailable,
    onError: reportVisualError,
    services: {
      setHitTest(hitTest, { signal, container }) {
        return attachDynamicHitTest({ invoke: nativeInvoke, listen: window.__TAURI__.event.listen,
          container, hitTest, signal,
          onError: error => reportVisualError("DYNAMIC_HIT_TEST_FAILED", error, "visual.hit-test") });
      },
      unavailable: visualUnavailable,
      reportError: reportVisualError,
      cancelSurface() {
        void activatePortraitHitTest(currentSurface.assetKey || "", ++portraitHitRevision, null, { portraitScalePercent: visualScalePercent }).catch(() => {});
      },
      async prepareSurface({ assetKey }, { signal }) {
        const revision = ++portraitHitRevision;
        const surface = await runPortraitSurfaceMutation(() => invoke("prepare_portrait_transition", { portraitKey: assetKey, revision }));
        if (signal.aborted || revision !== portraitHitRevision) return false;
        if (surface) commitSurfaceApplication(surface);
        return true;
      },
      async setSurface({ assetKey = null, width, height }, { signal, operationSignal, visual, replacing }) {
        if (!Number.isSafeInteger(width) || !Number.isSafeInteger(height) || width < 1 || height < 1) throw new Error("SURFACE_SIZE_INVALID");
        const url = assetKey ? visual.assets[assetKey] : null;
        if (assetKey && !url) throw new Error("VISUAL_ASSET_UNKNOWN");
        const surface = { width, height, assetKey, assetId: url ? url.split("/").at(-1) : null };
        const revision = ++portraitHitRevision;
        const applied = await runPortraitSurfaceMutation(async () => {
          if (signal.aborted || operationSignal?.aborted || revision !== portraitHitRevision) return false;
          if (replacing) {
            const prepared = await invoke("prepare_portrait_transition", {
              portraitKey: assetKey || "", revision, deferNativeCommit: true,
              ...(surface.assetId ? { portraitResourceId: surface.assetId } : { surfaceSize: [width, height] }),
            });
            if (signal.aborted || revision !== portraitHitRevision || !prepared) return false;
            commitSurfaceApplication(prepared);
          }
          return activatePortraitHitTest(assetKey || "", revision, null, {
            surface, portraitScalePercent: visualScalePercent, signal, operationSignal,
            retainTransitionLayout: replacing,
          });
        });
        if (signal.aborted || operationSignal?.aborted || revision !== portraitHitRevision || !applied) return false;
        setPortraitSurface(surface);
        syncPortraitAppearance(visualScalePercent);
        portraitFallback.hidden = true;
        return true;
      },
      finishSurface: finishPortraitSurfaceTransition,
    },
  });
}
