import { errorText } from "../core/error-display.js";
import { screenAttachment } from "./composer-tools.js";
import {
  interactionLatencyTrace,
  invoke,
  listenAppEvent,
  showRecoverableError,
  tracedInteractionInvoke,
} from "./desktop-bridge.js";
import { dragRegions, portrait, stage } from "./elements.js";
import {
  classifyPointerHit,
  clearTextSelection,
  shouldOpenProductMenu,
  shouldStartNativeDrag,
} from "./hit-regions.js";
import { shouldRevealBubbleAfterNativeDrag } from "./native-drag.js";
import { surfaceVisibilityController } from "./panel-runtime.js";
import { contextMenu } from "./pet-controls.js";
import { portraitSurfaceMutationDepth } from "./portrait-runtime.js";
import { portraitScaleGestureActive } from "./portrait-scale.js";
import {
  activeBounds,
  activePortraitAnchor,
  activeSurfaceRevision,
  canonicalPointerPoint,
  commitSurfaceApplication,
  contentScale,
  currentHitRegions,
  currentSurfaceOffset,
} from "./window-frame.js";

const POINTER_INTERACTIVE_SELECTOR = "[data-interactive], [data-selectable-text]";

function isBubbleScrollbarHit(event) {
  const viewport = event.target.closest?.(".bubble-copy");
  if (!viewport || viewport.scrollHeight <= viewport.clientHeight) return false;
  const bounds = viewport.getBoundingClientRect();
  const renderedScale = viewport.offsetWidth > 0 ? bounds.width / viewport.offsetWidth : 1;
  const scrollbarWidth = Math.max(viewport.offsetWidth - viewport.clientWidth, 10) * renderedScale;
  return event.clientX >= bounds.right - scrollbarWidth;
}

function isInteractivePointerEvent(event) {
  return Boolean(event.target.closest?.(POINTER_INTERACTIVE_SELECTOR)) || isBubbleScrollbarHit(event);
}

export async function bindPointerEvents() {
  for (const eventName of ["dragstart", "selectstart"]) {
    portrait.addEventListener(eventName, (event) => {
      event.preventDefault();
    }, true);
  }

  for (const dragRegion of dragRegions) {
    dragRegion.addEventListener("pointerdown", async (event) => {
      if (!currentHitRegions) return;
      const point = canonicalPointerPoint(event);
      const hitKind = classifyPointerHit({
        model: currentHitRegions,
        point,
        interactiveTarget: isInteractivePointerEvent(event),
      });
      if (!shouldStartNativeDrag({ hitKind, button: event.button, isPrimary: event.isPrimary })) return;
      const dragGesture = interactionLatencyTrace.createGesture("pet-drag");
      const dragTrace = interactionLatencyTrace.atRevision(dragGesture, activeSurfaceRevision);
      const initialPortraitAnchor = activePortraitAnchor;
      const bubbleWasHidden = surfaceVisibilityController?.snapshot().bubbleVisible === false;
      interactionLatencyTrace.mark("pet-drag.pointerdown", dragTrace, { event });
      clearTextSelection(window.getSelection?.());
      event.preventDefault();
      dragRegion.classList.add("is-native-dragging");
      surfaceVisibilityController?.setSuspended(true);
      try {
        const dragResult = await tracedInteractionInvoke(
          "start_pet_drag", {}, dragTrace, "pet-drag.start-native",
        );
        if (dragResult) commitSurfaceApplication(dragResult);
        if (shouldRevealBubbleAfterNativeDrag({
          bubbleWasHidden,
          initialAnchor: initialPortraitAnchor,
          result: dragResult,
        })) {
          surfaceVisibilityController?.activatePet();
        }
      } catch (error) {
        showRecoverableError("窗口拖动暂时不可用。");
      } finally {
        dragRegion.classList.remove("is-native-dragging");
        surfaceVisibilityController?.setSuspended(false);
        void interactionLatencyTrace.flush();
      }
    });
  }

  document.addEventListener("contextmenu", async (event) => {
    if (contextMenu.contains(event.target)) {
      event.preventDefault();
      return;
    }
    if (!currentHitRegions) return;
    if (portraitSurfaceMutationDepth > 0 || portraitScaleGestureActive) {
      event.preventDefault();
      return;
    }
    const point = canonicalPointerPoint(event);
    const hitKind = classifyPointerHit({
      model: currentHitRegions,
      point,
      interactiveTarget: isInteractivePointerEvent(event),
    });
    if (
      !shouldOpenProductMenu({
        hitKind,
        button: event.button,
      })
    ) {
      if (contextMenu.isOpen()) {
        event.preventDefault();
        contextMenu.close().catch(() => {});
      }
      return;
    }
    event.preventDefault();
    try {
      await screenAttachment.close();
      if (portraitSurfaceMutationDepth > 0 || portraitScaleGestureActive) return;
      const manifest = await invoke("open_pet_context_menu");
      if (portraitSurfaceMutationDepth > 0 || portraitScaleGestureActive) {
        await contextMenu.dismissForSurfaceTransition();
        return;
      }
      await contextMenu.openAt(event.clientX, event.clientY, manifest, {
        focusFirst: !event.pointerType && event.button === 0,
        surfaceOffset: currentSurfaceOffset(),
        contentScale,
        viewport: stage.dataset.nativeViewport === "true" ? {
          x: activeBounds[0] * contentScale,
          y: activeBounds[1] * contentScale,
          width: activeBounds[2] * contentScale,
          height: activeBounds[3] * contentScale,
        } : null,
      });
    } catch (error) {
      contextMenu.hide();
      invoke("close_pet_context_menu").catch(() => {});
      showRecoverableError(errorText(error));
    }
  });

  await listenAppEvent("sakura://product-menu-error", () => {
    showRecoverableError("桌宠菜单操作失败，请稍后重试。");
  });
}
