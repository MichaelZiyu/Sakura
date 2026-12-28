import { createHostInteractionController, createHostVisualController } from "../chat/host-interaction.js";
import { createRealChatClient } from "../chat/real-chat-client.js";
import { createUpdateAnnouncementController } from "../chat/update-announcement-controller.js";
import { checkUpdates } from "../chat/update-check.js";
import { errorText } from "../core/error-display.js";
import { isChatReadyLifecycle } from "../lifecycle.js";
import { isNewCharacterGeneration } from "./character-generation.js";
import { rebindCoreGeneration } from "./character-session.js";
import {
  characterPresentation,
  presentation,
  presentationUnavailable,
} from "./character-state.js";
import { composerActionIndicator, composerToolRegistry, screenAttachment } from "./composer-tools.js";
import { invoke, listenAppEvent, runtimeDiagnostics, showRecoverableError } from "./desktop-bridge.js";
import { input, stage } from "./elements.js";
import { adaptiveSurface, surfaceVisibilityController } from "./panel-runtime.js";
import { invalidatePortrait, rendererHost } from "./portrait-runtime.js";
import {
  notifyReplyPresentation,
  applyPlaybackEvent,
  replyQueue,
  typewriter,
  waitingIndicator,
} from "./reply-playback.js";
import {
  asrAvailability,
  asrController,
  asrPresentation,
  inputIsPinned,
  ttsController,
} from "./voice-session.js";

function handleCoreEvent(event) {
  replyQueue.receive(event);
}

export function presentCoreEvent(event) {
  updateAnnouncement.handleChatEvent(event);
  if (["chat.completed", "chat.failed", "chat.cancelled"].includes(event.type)) {
    runtimeDiagnostics.record({
      level: event.type === "chat.failed" ? "warn" : "info",
      event: "webview.chat.terminal",
      outcome: event.type === "chat.completed" ? "completed" : (
        event.type === "chat.cancelled" ? "cancelled" : "failed"
      ),
      operationId: event.operationId,
    });
  }
  const before = presentation.current();
  if (event.type === "lifecycle" && isNewCharacterGeneration(before.generationId, event.generationId)) {
    void asrController?.cancel({ restore: false });
    asrPresentation.reset();
    composerActionIndicator.reset();
    void asrAvailability.refresh();
    ttsController.cancel();
    screenAttachment.invalidate();
    hostInteraction.invalidate(event.generationId);
    updateAnnouncement.generationChanged();
    composerToolRegistry.invalidate();
    invalidatePortrait();
    rendererHost.freeze("generation_changed");
  }
  const result = presentation.reduce(event);
  if (!result.applied) return;
  if (before.phase === "typing" && before.operationId && before.operationId !== result.state.operationId) {
    notifyReplyPresentation(before, "cancelled");
  }
  if (event.type === "chat.failed" && !before.silentInteraction) {
    showRecoverableError(event.error, { title: "回复失败" });
  } else if (event.type === "lifecycle" && event.status === "failed"
      && (before.lifecycle !== "failed" || before.generationId !== event.generationId)) {
    showRecoverableError(event.failure || "CORE_UNAVAILABLE", { title: "桌宠服务不可用" });
  }
  if (event.type === "lifecycle") hostInteraction.handleLifecycle(event);
  applyPlaybackEvent(event, before, result.state);
}

export let chatClient;
export let updateAnnouncement;
export let hostInteraction;
let hostVisualController;

export function createConversation() {
  chatClient = createRealChatClient({
    invoke,
    createChannel: () => new window.__TAURI__.core.Channel(),
    onCancelError: () => showRecoverableError("取消失败，请重试。"),
    onDiagnostic: (error) => runtimeDiagnostics.reportError(error, { code: "CHAT_EVENT_INVALID", stage: "chat.event" }),
    onEvent: handleCoreEvent,
    listenHost: onEvent => invoke("host_chat_listen", { onEvent }),
    initialPreparedGenerationId: characterPresentation.generationId,
    prepareGeneration: async ({ generationId, refresh }) => {
      const prepared = await rebindCoreGeneration(generationId, resetGeneration, { refresh });
      if (prepared) await ttsController.rebind(generationId);
      return prepared;
    },
  });

  updateAnnouncement = createUpdateAnnouncementController({
    check: () => checkUpdates(invoke, error => runtimeDiagnostics.record({ level: "warn", event: "update.auto_check.failed", error: String(error) })),
    announce: () => chatClient.announceUpdate(),
    isIdle: () => {
      const state = presentation.current();
      return !presentationUnavailable
        && isChatReadyLifecycle(state.lifecycle)
        && !chatClient.isBusy()
        && !state.canCancel
        && !waitingIndicator.active()
        && !typewriter.isActive()
        && input.value === ""
        && stage.dataset.composing !== "true"
        && !screenAttachment.busy()
        && !asrController?.active();
    },
    onDiagnostic: (event, details) => runtimeDiagnostics.record({
      level: event.endsWith("failed") ? "warn" : "info",
      event,
      outcome: event.endsWith("failed") ? "failed" : "completed",
      ...details,
    }),
  });
  hostInteraction = createHostInteractionController({
    invoke,
    generationId: () => presentation.current().generationId,
    isReady: () => isChatReadyLifecycle(presentation.current().lifecycle),
    isIdle: isHostIdle,
    onDiagnostic: (event, details) => runtimeDiagnostics.record({ level: "warn", event, ...details }),
  });
  hostVisualController = createHostVisualController({
    invoke, renderer: rendererHost,
    generationId: () => presentation.current().generationId,
    characterId: () => characterPresentation.characterId,
    isIdle: isHostIdle,
    onError: error => runtimeDiagnostics.record({ level: "warn", event: "visual.plugin_control.failed",
      code: String(error).split(":")[0] }),
  });
}

function isHostIdle() {
  const state = presentation.current();
  return !presentationUnavailable && isChatReadyLifecycle(state.lifecycle)
    && !chatClient.isBusy() && !state.canCancel && !waitingIndicator.active()
    && !typewriter.isActive() && input.value === "" && stage.dataset.composing !== "true"
    && !screenAttachment.busy() && !asrController?.active() && !updateAnnouncement.isPending()
    && !hostVisualController.busy();
}

export async function submitMessage({ text }) {
  if (asrController?.active()) return;
  const state = presentation.current();
  if (presentationUnavailable || chatClient.isBusy() || state.canCancel || !isChatReadyLifecycle(state.lifecycle)) return;
  updateAnnouncement.noteActivity();
  hostInteraction.noteActivity();
  typewriter.cancel("");
  ttsController.cancel();
  rendererHost.cancel("interrupted");
  const submittedDraft = input.value;
  const submittedAttachmentId = screenAttachment.attachmentId();
  if (submittedAttachmentId) screenAttachment.setSubmitting(true);
  try {
    const response = await chatClient.send({
      message: text,
      attachmentId: submittedAttachmentId,
    });
    runtimeDiagnostics.record({
      level: "info",
      event: "webview.chat.send",
      outcome: "completed",
      operationId: response.operationId,
    });
    if (input.value === submittedDraft) {
      input.value = "";
      input.lang = "zh-CN";
      adaptiveSurface.resetInput();
      surfaceVisibilityController?.setInputPinned(inputIsPinned());
    }
    screenAttachment.markSent(submittedAttachmentId);
  } catch (error) {
    if (submittedAttachmentId) screenAttachment.setSubmitting(false);
    showRecoverableError(errorText(error));
  }
}

export async function listenHostEvents() {
  await listenAppEvent("sakura-host-visual", event => {
    void hostVisualController.receive(event?.payload);
  });
  await listenAppEvent("sakura://update-preferences-changed", (event) => {
    updateAnnouncement.applyPreferences(event?.payload);
  });
  await listenAppEvent("sakura://plugin-updates-changed", () => { void updateAnnouncement.refresh(); });
}

export function resetGeneration(generationId) {
  replyQueue.clear();
  waitingIndicator.stop(); typewriter.cancel(""); ttsController.cancel();
  void asrController?.cancel({ restore: false });
  asrPresentation.reset();
  composerActionIndicator.reset();
  screenAttachment.invalidate();
  hostInteraction.invalidate(generationId);
  updateAnnouncement.generationChanged();
  composerToolRegistry.invalidate();
}

export function disposeConversation() {
  chatClient.dispose();
  hostInteraction.dispose();
  updateAnnouncement.dispose();
}
