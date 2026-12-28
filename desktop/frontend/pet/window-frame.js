import {
  BUBBLE_MOTION_DURATION_MS,
  COMPOSER_MOTION_DURATION_MS,
  composerStagingHeight,
} from "./adaptive-control-surface.js";
import { activeAppearance } from "./character-state.js";
import {
  interactionLatencyTrace,
  invoke,
  runtimeDiagnostics,
  scheduleInteractionPaintProbe,
  showRecoverableError,
  tracedInteractionInvoke,
} from "./desktop-bridge.js";
import { stage } from "./elements.js";
import { createLayoutController, runInitialLayoutWithBootstrapRecovery } from "./layout-controller.js";
import {
  PRODUCT_LAYOUT_STATE,
  applyBootstrapPetLayout,
  applyPetLayout,
  computePetLayout,
  samePetSurfaceGeometry,
} from "./layout.js";
import { inputFocus } from "./pet-controls.js";
import { applyVisualSurfaceAppearance } from "./visual-surface.js";

const LAYOUT_DEGRADED_NOTICE = "窗口布局异常，已临时重置。";
export let currentSurface = { width: 320, height: 480, assetKey: null, assetId: null };
export let contentScale = 1;
export let activeBounds = [0, 0, 900, 1112];
export let activeSurfaceRevision = 0;
export let activePortraitAnchor = null;
export let currentHitRegions = null;

export let contract;
export let productLayout;
export let initialLayoutRevision;
export let layoutController;

export async function initializeWindow(onDeferredPreview) {
  const contractResponse = await fetch("./pet/layout-contract.json", { cache: "no-store" });
  if (!contractResponse.ok) throw new Error("failed to load pet layout contract");
  contract = await contractResponse.json();
  productLayout = computePetLayout(contract, PRODUCT_LAYOUT_STATE);
  initialLayoutRevision = await invoke("current_pet_layout_revision");
  let layoutInitialized = false;
  layoutController = createLayoutController({
    initialRevision: initialLayoutRevision,
    computeLayout: (_state, _placeholder, request = {}) => computePetLayout(
      contract,
      PRODUCT_LAYOUT_STATE,
      "",
      request.adjustments,
      request.measurements,
      request.visibility,
    ),
    applyNativeLayout: ({ revision, layout, interactionTrace: traceContext }) => tracedInteractionInvoke(
      "apply_pet_layout",
      {
        state: PRODUCT_LAYOUT_STATE,
        revision,
        controlSurface: {
          bubbleRect: layout.bubbleRect,
          inputRect: layout.inputRect,
          controlsRect: layout.controlsRect,
          bubbleVisible: layout.bubbleVisible,
          inputVisible: layout.inputVisible,
        },
        inputTransition: productLayout?.inputRect?.[1] === layout.inputRect[1]
          && productLayout?.inputRect?.[2] === layout.inputRect[2]
          && productLayout?.inputRect?.[3] !== layout.inputRect[3]
          ? {
            durationMs: COMPOSER_MOTION_DURATION_MS,
            stagingHeight: composerStagingHeight({
              beforeHeight: productLayout.inputRect[3],
              afterHeight: layout.inputRect[3],
              baseHeight: contract.controlPanel.inputBaseHeight,
              toolbarHeight: contract.controlPanel.inputToolbarHeight,
              expandedGap: contract.controlPanel.inputExpandedGap,
            }),
          }
          : null,
        bubbleAutoExpand: activeAppearance?.bubbleAutoExpand === true,
        bubbleTransition: activeAppearance?.bubbleAutoExpand === true
          && productLayout?.inputRect?.join(",") === layout.inputRect.join(",")
          && productLayout?.bubbleRect?.[0] === layout.bubbleRect[0]
          && productLayout?.bubbleRect?.[2] === layout.bubbleRect[2]
          && productLayout?.bubbleRect?.[1] + productLayout?.bubbleRect?.[3]
            === layout.bubbleRect[1] + layout.bubbleRect[3]
          && productLayout?.bubbleRect?.[3] !== layout.bubbleRect[3]
          ? {
            durationMs: BUBBLE_MOTION_DURATION_MS,
            stagingHeight: null,
          }
          : null,
      },
      traceContext,
      "layout.apply-native",
    ),
    // Explicit settings gestures paint inside the already-stable Windows backing envelope before
    // the final native region commit. Ordinary adaptive layout still commits through Rust first.
    previewLayout: (layout, metadata = {}) => {
      productLayout = layout;
      applyPetLayout(stage, layout, contentScale, activeBounds);
      if (metadata.deferNative === true) {
        onDeferredPreview(layout);
      }
      interactionLatencyTrace.mark("layout.css-commit", metadata.interactionTrace);
      scheduleInteractionPaintProbe("layout", metadata.interactionTrace);
      currentHitRegions = applyVisualSurfaceAppearance(stage, layout, currentSurface, activeAppearance?.portraitScalePercent ?? 100);
    },
    commitLayout: (layout, result, metadata = {}) => {
      stage.dataset.nativeViewport = String(result.backendMode === "macos_cursor_router");
      contentScale = result.contentScale;
      activeBounds = result.activeBounds;
      activeSurfaceRevision = result.revision;
      activePortraitAnchor = result.portraitAnchor;
      productLayout = layout;
      applyPetLayout(stage, layout, contentScale, activeBounds);
      interactionLatencyTrace.mark("layout.native-css-commit", metadata.interactionTrace);
      scheduleInteractionPaintProbe("layout", metadata.interactionTrace);
      currentHitRegions = applyVisualSurfaceAppearance(stage, layout, currentSurface, activeAppearance?.portraitScalePercent ?? 100);
      if (!layoutInitialized) {
        layoutInitialized = true;
        inputFocus.setPresentation(PRODUCT_LAYOUT_STATE);
      }
    },
  });
  const initialLayout = await runInitialLayoutWithBootstrapRecovery({
    transition: () => layoutController.transition(PRODUCT_LAYOUT_STATE, "fixed-product-shell"),
    readBootstrapDiagnostics: () => invoke("current_pet_surface_diagnostics"),
    restoreBootstrap: (diagnostics) => applyBootstrapPetLayout(stage, productLayout, diagnostics),
  });
  if (initialLayout.degraded) {
    const { bootstrap, diagnostics } = initialLayout;
    contentScale = bootstrap.contentScale;
    activeBounds = [...bootstrap.activeBounds];
    activeSurfaceRevision = bootstrap.revision;
    activePortraitAnchor = diagnostics.globalAnchor;
    currentHitRegions = applyVisualSurfaceAppearance(stage, productLayout, currentSurface, activeAppearance?.portraitScalePercent ?? 100);
    layoutInitialized = true;
    inputFocus.setPresentation(PRODUCT_LAYOUT_STATE);
    showRecoverableError(LAYOUT_DEGRADED_NOTICE);
    const work = diagnostics.physicalWorkArea || {};
    runtimeDiagnostics.record({
      level: "warn",
      event: "webview.command.failed",
      command: "apply_pet_layout",
      outcome: "failed",
      code: "PET_LAYOUT_BOOTSTRAP_RECOVERED",
      revision: bootstrap.revision,
      diagnostic: [
        `work=${work.width || 0}x${work.height || 0}`,
        `dpi=${Number(diagnostics.dpiScale || 0).toFixed(3)}`,
        `fit=${(diagnostics.visibleFitBounds || []).join("x")}`,
        `backing=${(diagnostics.residentBackingBounds || []).join("x")}`,
      ].join(";"),
    });
  }
}

export function setPortraitSurface(surface) {
  currentSurface = surface;
}

export function syncPortraitAppearance(portraitScalePercent = activeAppearance.portraitScalePercent, traceContext = null) {
  currentHitRegions = applyVisualSurfaceAppearance(stage, productLayout, currentSurface, portraitScalePercent);
  interactionLatencyTrace.mark("portrait.css-commit", traceContext);
  scheduleInteractionPaintProbe("portrait", traceContext);
}

export function commitSurfaceApplication(surface) {
  if (surface.backendMode) {
    stage.dataset.nativeViewport = String(surface.backendMode === "macos_cursor_router");
  }
  const geometryUnchanged = samePetSurfaceGeometry(contentScale, activeBounds, surface);
  contentScale = surface.contentScale;
  activeBounds = surface.activeBounds;
  activeSurfaceRevision = surface.revision;
  activePortraitAnchor = surface.portraitAnchor ?? activePortraitAnchor;
  if (geometryUnchanged) return;
  applyPetLayout(stage, productLayout, contentScale, activeBounds);
}

export function currentSurfaceOffset() {
  const x = Number(stage.dataset.surfaceX);
  const y = Number(stage.dataset.surfaceY);
  return [Number.isFinite(x) ? x : activeBounds[0], Number.isFinite(y) ? y : activeBounds[1]];
}

export function canonicalPointerPoint(event) {
  const [surfaceX, surfaceY] = currentSurfaceOffset();
  return [event.clientX / contentScale + surfaceX, event.clientY / contentScale + surfaceY];
}
