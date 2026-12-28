import { waitForRuntimeFonts } from "../core/font-loader.js";
import { listenAppearanceChanges } from "./appearance-events.js";
import { listenCharacterPreview, loadCharacter, stopCharacterSession } from "./character-session.js";
import {
  characterPresentation,
  presentation,
  presentationUnavailable,
} from "./character-state.js";
import { bindComposer } from "./composer-events.js";
import {
  composerActionIndicator,
  composerToolRegistry,
  createAttachments,
  listenAttachments,
  screenAttachment,
} from "./composer-tools.js";
import {
  chatClient,
  createConversation,
  disposeConversation,
  hostInteraction,
  listenHostEvents,
  presentCoreEvent,
  resetGeneration,
  submitMessage,
  updateAnnouncement,
} from "./conversation.js";
import { disposed, invoke, runtimeDiagnostics, startTracing, stopBridge } from "./desktop-bridge.js";
import {
  deferNativeLayout,
  disposePanelPreview,
  initializePreviewRevision,
  listenAppearanceSettings,
  listenPanelGestures,
  scheduleControlSurfaceGlassPreview,
} from "./panel-preview.js";
import {
  adaptiveSurface,
  createPanel,
  disposePanel,
  listenAutoHide,
  startVisibility,
  surfaceVisibilityController,
} from "./panel-runtime.js";
import { contextMenu, createControls, readInputEffect } from "./pet-controls.js";
import { bindPointerEvents } from "./pointer-events.js";
import { createPortraitRenderer, invalidatePortrait, rendererHost } from "./portrait-runtime.js";
import { listenPortraitScale, stopPortraitScale } from "./portrait-scale.js";
import {
  bindHistory,
  createPlayback,
  disposePlayback,
  listenReplyTiming,
  listenSubtitleLanguage,
  loadReplySettings,
  render,
  playGreeting,
} from "./reply-playback.js";
import { disposeVoice, inputIsPinned, startVoice, ttsController } from "./voice-session.js";
import { initializeWindow } from "./window-frame.js";

function dispose() {
  if (disposed) return;
  stopBridge();
  stopCharacterSession();
  disposeVoice();
  composerActionIndicator.dispose();
  disposePanelPreview();
  invalidatePortrait();
  stopPortraitScale();
  disposePlayback();
  ttsController.dispose();
  disposePanel();
  rendererHost.destroy();
  disposeConversation();
  contextMenu.dispose();
  composerToolRegistry.dispose();
  runtimeDiagnostics.dispose();
}

export async function startPet() {
  await startTracing();
  await readInputEffect();
  createControls(submitMessage, () => screenAttachment?.attachmentId());
  await initializeWindow(scheduleControlSurfaceGlassPreview);
  initializePreviewRevision();
  await loadCharacter();
  createPortraitRenderer();
  createPanel(deferNativeLayout);
  createAttachments(inputIsPinned);
  await loadReplySettings();
  await startVisibility(inputIsPinned);
  await startVoice(render);
  createPlayback(presentCoreEvent);
  createConversation();

  // Attach listeners only after the controllers they call are ready.
  await bindPointerEvents();
  await listenSubtitleLanguage();
  await listenCharacterPreview(resetGeneration);
  await listenPanelGestures();
  await listenAppearanceChanges();
  await listenAppearanceSettings();
  await listenPortraitScale();
  await listenReplyTiming();
  await listenAutoHide();
  await listenAttachments();
  await listenHostEvents();
  bindComposer();
  bindHistory();
  window.addEventListener("beforeunload", dispose, { once: true });

  // Publish the initial geometry and renderer before revealing the native window.
  invalidatePortrait();
  await rendererHost.bind(characterPresentation);
  surfaceVisibilityController?.start(presentation.current().phase);
  render(presentation.current());
  await chatClient.start();
  hostInteraction.start();
  await waitForRuntimeFonts();
  await adaptiveSurface.refresh();
  document.body.dataset.shellState = presentationUnavailable ? "presentation-failed" : "product-ready";
  await invoke("reveal_pet_window");
  invoke("startup_whats_new").catch(error => runtimeDiagnostics.record({
    level: "warn", event: "whats_new.startup.failed", error: String(error),
  }));
  runtimeDiagnostics.markReady();
  if (!presentationUnavailable) playGreeting();
  updateAnnouncement.start();
}
