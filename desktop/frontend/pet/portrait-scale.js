import { activeAppearance } from "./character-state.js";
import { screenAttachment } from "./composer-tools.js";
import {
  disposed,
  interactionLatencyTrace,
  invoke,
  listenAppEvent,
  showRecoverableError,
  tracedInteractionInvoke,
} from "./desktop-bridge.js";
import { gestureEventPayload, portraitFrameEventPayload } from "./gesture-payload.js";
import {
  activatePortraitHitTest,
  invalidatePortrait,
  portraitHitRevision,
  runPortraitSurfaceMutation,
} from "./portrait-runtime.js";
import { commitSurfaceApplication, currentSurface, syncPortraitAppearance } from "./window-frame.js";

export let portraitScaleGestureActive = false;
let portraitScaleGestureReady = Promise.resolve(null);
let portraitScaleGestureTrace = null;
let portraitScaleHitFrameRunning = false;
let pendingPortraitScaleHitFrame = null;

async function drainPortraitScaleHitFrames() {
  if (portraitScaleHitFrameRunning) return;
  portraitScaleHitFrameRunning = true;
  while (pendingPortraitScaleHitFrame) {
    const frame = pendingPortraitScaleHitFrame;
    pendingPortraitScaleHitFrame = null;
    if (
      disposed
      || !portraitScaleGestureActive
      || frame.ready !== portraitScaleGestureReady
    ) continue;
    const revision = invalidatePortrait();
    const traceContext = interactionLatencyTrace.atRevision(frame.trace, revision);
    try {
      await activatePortraitHitTest(frame.key, revision, traceContext, {
        portraitScalePercent: frame.portraitScalePercent,
        reportError: false,
      });
    } catch {
      // The stable macOS envelope is already visible. A newer queued frame or the reliable
      // gesture-end transaction replaces this transient hit-router update.
    }
  }
  portraitScaleHitFrameRunning = false;
}

function enqueuePortraitScaleHitFrame(key, portraitScalePercent, trace, ready) {
  pendingPortraitScaleHitFrame = { key, portraitScalePercent, trace, ready };
  void drainPortraitScaleHitFrames();
}

async function previewPortraitScale(key) {
  await runPortraitSurfaceMutation(async () => {
    const revision = invalidatePortrait();
    const preview = await invoke("begin_portrait_scale_preview", { revision });
    if (!preview || revision !== portraitHitRevision) return;
    if (preview.application) commitSurfaceApplication(preview.application);
    await activatePortraitHitTest(key, revision);
    if (revision !== portraitHitRevision) return;
    syncPortraitAppearance();
  });
}

export async function publishPortraitScale() {
  const key = currentSurface.assetKey || "";
  if (portraitScaleGestureActive) {
    const preview = await portraitScaleGestureReady;
    if (disposed || !preview) return;
    if (!preview.deferredNative) {
      const revision = invalidatePortrait();
      const frameTrace = interactionLatencyTrace.atRevision(
        portraitScaleGestureTrace,
        revision,
      );
      await activatePortraitHitTest(key, revision, frameTrace);
      if (!disposed) syncPortraitAppearance(activeAppearance.portraitScalePercent, frameTrace);
    } else {
      const frameTrace = portraitScaleGestureTrace;
      syncPortraitAppearance(activeAppearance.portraitScalePercent, frameTrace);
      if (!preview.deferredHitRegions) {
        enqueuePortraitScaleHitFrame(
          key,
          activeAppearance.portraitScalePercent,
          frameTrace,
          portraitScaleGestureReady,
        );
      }
    }
  } else {
    await previewPortraitScale(key);
  }
}

export async function listenPortraitScale() {
  await listenAppEvent("sakura://portrait-scale-frame", async (event) => {
    const publication = portraitFrameEventPayload(event.payload);
    const portraitScalePercent = publication.portraitScalePercent;
    const frameTrace = publication.trace || portraitScaleGestureTrace;
    if (frameTrace) portraitScaleGestureTrace = frameTrace;
    interactionLatencyTrace.mark("portrait.frame-event-received", frameTrace);
    if (
      !portraitScaleGestureActive
      || !Number.isSafeInteger(portraitScalePercent)
      || portraitScalePercent < 50
      || portraitScalePercent > 150
    ) return;
    const ready = portraitScaleGestureReady;
    const preview = await ready;
    if (
      !preview
      || disposed
      || !portraitScaleGestureActive
      || ready !== portraitScaleGestureReady
    ) return;
    const key = currentSurface.assetKey || "";
    if (preview.deferredNative) {
      const deferredSurface = preview.deferredSurface;
      if (deferredSurface) {
        if (!deferredSurface.ready) {
          deferredSurface.ready = runPortraitSurfaceMutation(async () => {
            if (
              disposed
              || !portraitScaleGestureActive
              || ready !== portraitScaleGestureReady
            ) return null;
            // Publish the prepared geometry on the first real value change; pointer-down itself
            // leaves the native crop and the current portrait unchanged.
            commitSurfaceApplication(deferredSurface.application);
            const revision = invalidatePortrait();
            const nativeFrameTrace = interactionLatencyTrace.atRevision(frameTrace, revision);
            return activatePortraitHitTest(key, revision, nativeFrameTrace, {
              portraitScalePercent,
              reportError: false,
            });
          });
        }
        try {
          await deferredSurface.ready;
        } catch {
          deferredSurface.ready = null;
          return;
        }
        if (
          disposed
          || !portraitScaleGestureActive
          || ready !== portraitScaleGestureReady
        ) return;
      }
      syncPortraitAppearance(portraitScalePercent, frameTrace);
      if (!preview.deferredHitRegions) {
        enqueuePortraitScaleHitFrame(key, portraitScalePercent, frameTrace, ready);
      }
      return;
    }
  });

  await listenAppEvent("sakura://portrait-scale-gesture", async (event) => {
    const publication = gestureEventPayload(event.payload);
    if (publication.active === null) return;
    const sourceTrace = publication.trace || portraitScaleGestureTrace;
    interactionLatencyTrace.mark("portrait.gesture-event-received", sourceTrace);
    if (publication.active === true) {
      await screenAttachment.close();
      pendingPortraitScaleHitFrame = null;
      portraitScaleGestureTrace = sourceTrace;
      portraitScaleGestureActive = true;
      const revision = invalidatePortrait();
      const beginTrace = interactionLatencyTrace.atRevision(sourceTrace, revision);
      portraitScaleGestureReady = runPortraitSurfaceMutation(() => tracedInteractionInvoke(
        "begin_portrait_scale_preview",
        { revision },
        beginTrace,
        "portrait.begin-preview",
      ))
        .then((preview) => {
          if (!preview) return null;
          const surface = preview.application;
          const precommitOnFirstFrame = preview.precommitOnFirstFrame === true;
          if (surface && !precommitOnFirstFrame && !disposed && revision === portraitHitRevision) {
            commitSurfaceApplication(surface);
          }
          return Object.freeze({
            revision,
            deferredNative: preview.deferredNative === true,
            deferredHitRegions: preview.deferredHitRegions === true,
            deferredSurface: surface && precommitOnFirstFrame
              ? {
                  application: surface,
                  ready: null,
                }
              : null,
            trace: beginTrace,
          });
        })
        .catch(() => {
          if (!disposed && revision === portraitHitRevision) {
            showRecoverableError("桌宠缩放预览暂时不可用。");
          }
          return null;
        });
      return;
    }

    portraitScaleGestureActive = false;
    pendingPortraitScaleHitFrame = null;
    const revision = invalidatePortrait();
    const endTrace = interactionLatencyTrace.atRevision(sourceTrace, revision);
    portraitScaleGestureTrace = sourceTrace;
    const ready = portraitScaleGestureReady;
    void ready.then(async (preview) => {
      // Appearance events are emitted before the gesture-end event. Yield once so their synchronous
      // publication update wins even when both callbacks were released by the same native command.
      await Promise.resolve();
      if (!preview) return;
      if (disposed || ready !== portraitScaleGestureReady || revision !== portraitHitRevision) return;
      if (preview.deferredSurface?.ready) {
        await preview.deferredSurface.ready.catch(() => null);
      }
      if (disposed || ready !== portraitScaleGestureReady || revision !== portraitHitRevision) return;
      const key = currentSurface.assetKey || "";
      await runPortraitSurfaceMutation(
        () => activatePortraitHitTest(key, revision, endTrace),
      );
      if (!disposed && revision === portraitHitRevision) {
        syncPortraitAppearance(activeAppearance.portraitScalePercent, endTrace);
      }
      void interactionLatencyTrace.flush();
    }).catch(() => {
      if (!disposed && revision === portraitHitRevision) {
        showRecoverableError("桌宠裁剪区域恢复失败；再次调整缩放可重试。");
      }
    });
  });
}

export function stopPortraitScale() {
  portraitScaleGestureActive = false;
}
