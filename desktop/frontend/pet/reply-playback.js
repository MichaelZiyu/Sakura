import { composerPlaceholder } from "../chat/chat-presentation.js";
import { createReplyQueue } from "../chat/reply-queue.js";
import { createWaitingIndicator } from "../chat/waiting-indicator.js";
import { isChatReadyLifecycle } from "../lifecycle.js";
import { createBubbleScroll } from "./bubble-scroll.js";
import {
  characterPresentation,
  characterVisualPreviewActive,
  presentation,
  presentationUnavailable,
  takePendingGreeting,
} from "./character-state.js";
import { composerActionIndicator } from "./composer-tools.js";
import { invoke, listenAppEvent, runtimeDiagnostics, showRecoverableError } from "./desktop-bridge.js";
import {
  bubbleCopy,
  chatPhase,
  input,
  replyHistoryNext,
  replyHistoryPrevious,
  send,
  stage,
} from "./elements.js";
import { renderSubtitleText } from "./multilingual-text.js";
import { adaptiveSurface, surfaceVisibilityController } from "./panel-runtime.js";
import { rendererHost } from "./portrait-runtime.js";
import { createTypewriter, selectSegmentText, selectSegmentTracks } from "./typewriter.js";
import { asrController, ttsController } from "./voice-session.js";

export const bubbleScroll = createBubbleScroll({ viewport: bubbleCopy, renderText: renderSubtitleText });

const phaseLabels = Object.freeze({
  booting: "正在准备",
  ready: "在线",
  thinking: "正在思考",
  typing: "正在回复",
  settled: "在线",
  error: "回复失败",
});

let chatTiming;
let subtitleLanguage;

export async function loadReplySettings() {
  chatTiming = Object.freeze({
    subtitleTypingIntervalMs: 28,
    replySegmentPauseMs: 160,
    silentSegmentPauseMs: 2000,
  });
  try {
    const persistedTiming = await invoke("current_chat_presentation_timing");
    if (
      Number.isSafeInteger(persistedTiming?.subtitleTypingIntervalMs)
      && Number.isSafeInteger(persistedTiming?.replySegmentPauseMs)
      && Number.isSafeInteger(persistedTiming?.silentSegmentPauseMs)
    ) chatTiming = Object.freeze(persistedTiming);
  } catch {
    // Defaults remain valid when the isolated ui.json timing slice cannot be read.
  }

  subtitleLanguage = "zh";
  try {
    const persistedLanguage = await invoke("current_subtitle_language");
    if (["zh", "ja", "bilingual", "bilingual_ja"].includes(persistedLanguage)) subtitleLanguage = persistedLanguage;
  } catch {
    // Chinese remains the fail-safe default when the isolated setting cannot be read.
  }
}

export let typewriter;
export let waitingIndicator;
let chatErrorLog;
export let replyQueue;

export function createPlayback(presentCoreEvent) {
  typewriter = createTypewriter({
    intervalMs: chatTiming.subtitleTypingIntervalMs,
    segmentPauseMs: chatTiming.replySegmentPauseMs,
    silentSegmentPauseMs: chatTiming.silentSegmentPauseMs,
    language: subtitleLanguage,
    onStart: () => bubbleScroll.beginReply(),
    onText: (text, bubbleUpdate) => {
      const result = presentation.setTypingText(text, bubbleUpdate.subtitleTracks, bubbleUpdate.fullSubtitleTracks, bubbleUpdate.subtitleLanguage);
      if (result.applied) render(result.state, bubbleUpdate);
    },
    onSegment: (segment, index) => {
      const state = presentation.current();
      if (state.phase === "typing" && state.segments[index] === segment) {
        let control = null;
        return ttsController.beforeSegment(segment, index, {
          prepareVisual: async () => { control = await rendererHost.prepare(segment.control, state.operationId); },
          onStarted: () => {
            const current = presentation.current();
            if (current.operationId !== state.operationId || current.segments[index] !== segment) return;
            if (index === 0) {
              waitingIndicator.stop();
              if (state.operationId) notifyReplyPresentation(state, "started");
            }
            const result = presentation.setTypingSegment(segment, index);
            if (result.applied) {
              void rendererHost.play(control, state.operationId, index, segment);
              void render(result.state);
            }
          },
        });
      }
      return undefined;
    },
    onSegmentComplete: (_segment, index) => ttsController.afterSegment(index),
    onComplete: () => {
      const before = presentation.current();
      const result = presentation.finishTyping();
      if (result.applied) {
        render(result.state);
        if (before.operationId) notifyReplyPresentation(before, "completed");
      }
      replyQueue.flush();
    },
  });

  waitingIndicator = createWaitingIndicator({
    onFrame: (frame) => {
      const result = presentation.setWaitingText(frame);
      if (result.applied) render(result.state);
    },
  });

  chatErrorLog = document.getElementById("chat-error-log");
  chatErrorLog.addEventListener("click", () => {
    void invoke("activate_pet_context_menu_action", { actionId: "sakura.runtime-log.open" })
      .catch(error => showRecoverableError(error));
  });
  replyQueue = createReplyQueue({
    isPresenting: () => typewriter.isActive(), publish: presentCoreEvent,
    onDiscard: event => notifyReplyPresentation(event, "cancelled"),
  });
}

export function playGreeting() {
  const greeting = presentation.beginGreeting();
  if (!greeting.applied) return;
  render(greeting.state);
  typewriter.start(greeting.state.segments);
}

export function applyPlaybackEvent(event, before, state) {
  if (event.type === "chat.started") rendererHost.begin(event.operationId);
  if (["chat.failed", "chat.cancelled"].includes(event.type) || (event.type === "lifecycle" && !isChatReadyLifecycle(event.status))) rendererHost.cancel("interrupted");
  const waitingForFirstSegment = event.type === "chat.completed" && state.phase === "typing";
  if (before.phase === "thinking" && state.phase !== "thinking" && !waitingForFirstSegment) {
    waitingIndicator.stop();
  }
  if (before.phase === "typing" && state.phase !== "typing") {
    typewriter.cancel(state.bubbleText);
  }
  render(state);
  if (event.type === "chat.completed" && before.canCancel) composerActionIndicator.complete();
  if (
    event.type === "lifecycle"
    && isChatReadyLifecycle(state.lifecycle)
    && takePendingGreeting()
  ) {
    playGreeting();
  }
  if (event.type === "chat.started" && state.phase === "thinking") {
    waitingIndicator.start();
    ttsController.cancel();
  }
  if (event.type === "chat.completed" && state.phase === "typing"
      && state.operationId === event.operationId) {
    rendererHost.begin(event.operationId);
    ttsController.beginReply(event.operationId, state.segments);
    typewriter.start(state.segments);
  }
}

export function render(state, bubbleUpdate = {}) {
  chatErrorLog.hidden = characterVisualPreviewActive || state.showingReplyHistorySegment
    || !(state.phase === "error" || state.lifecycle === "failed");
  surfaceVisibilityController?.setPhase(state.phase);
  let bubbleCommitted = false;
  const commitBubble = () => {
    if (bubbleCommitted) return;
    bubbleCommitted = true;
    bubbleScroll.updateText(state.bubbleText, {
      ...bubbleUpdate, subtitleTracks: state.subtitleTracks, fullSubtitleTracks: state.fullSubtitleTracks,
      subtitleLanguage: state.subtitleLanguage,
    });
    adaptiveSurface.schedule();
  };
  chatPhase.textContent = phaseLabels[state.phase] || "在线";
  if (!characterVisualPreviewActive) {
    commitBubble();
  }
  input.placeholder = composerPlaceholder(characterPresentation.displayName, state.phase);
  send.dataset.action = state.canCancel ? "cancel" : state.canRetry ? "retry" : "send";
  const actionLabel = state.canCancel ? "停止回复" : state.canRetry ? "重试连接" : "发送消息";
  send.setAttribute("aria-label", actionLabel);
  composerActionIndicator.setBusy(state.canCancel);
  input.disabled = presentationUnavailable;
  send.disabled = asrController?.active() === true || presentationUnavailable || state.silentInteraction || (
    !state.canRetry
    && !isChatReadyLifecycle(state.lifecycle)
  );
  replyHistoryPrevious.disabled = !state.canReviewPrevious;
  replyHistoryNext.disabled = !state.canReviewNext;
  document.body.dataset.chatState = state.phase;
  stage.dataset.chatState = state.phase;
  return Promise.resolve({ applied: true });
}

export function notifyReplyPresentation(event, status) {
  void invoke("host_interaction_presented", { payload: {
    generationId: event.generationId, operationId: event.operationId, status,
  } }).catch(error => runtimeDiagnostics.reportError(error, {
    code: "CHAT_PRESENTATION_NOTIFY_FAILED", stage: "chat.presentation",
  }));
}

function reviewReplyBy(offset) {
  const state = presentation.current();
  const targetIndex = state.replyHistoryIndex + offset;
  const segment = state.replyHistorySegments[targetIndex];
  if (!segment) return;
  const result = presentation.reviewReplyAt(
    targetIndex, selectSegmentText(segment, subtitleLanguage), selectSegmentTracks(segment, subtitleLanguage), subtitleLanguage,
  );
  if (result.applied) {
    void rendererHost.review(segment);
    render(result.state, { reason: "history", forceEnd: true });
  }
}

export async function listenSubtitleLanguage() {
  await listenAppEvent("sakura://subtitle-language-changed", (event) => {
    const language = ["zh", "ja", "bilingual", "bilingual_ja"].includes(event?.payload) ? event.payload : null;
    if (!language) return;
    subtitleLanguage = language;
    const wasTyping = typewriter.isActive();
    typewriter.updateLanguage(language);
    if (!wasTyping) {
      const state = presentation.current();
      const segment = state.replyHistorySegments[state.replyHistoryIndex];
      if (!segment) return;
      const refreshed = presentation.refreshVisibleReply(
        selectSegmentText(segment, language), selectSegmentTracks(segment, language), language,
      );
      if (refreshed.applied) render(refreshed.state, { reason: "language", forceEnd: true });
    }
  });
}

export async function listenReplyTiming() {
  await listenAppEvent("sakura://chat-presentation-timing-changed", (event) => {
    const values = event?.payload;
    if (
      !Number.isSafeInteger(values?.subtitleTypingIntervalMs)
      || !Number.isSafeInteger(values?.replySegmentPauseMs)
      || !Number.isSafeInteger(values?.silentSegmentPauseMs)
    ) return;
    chatTiming = Object.freeze(values);
    typewriter.updateTiming({
      intervalMs: values.subtitleTypingIntervalMs,
      segmentPauseMs: values.replySegmentPauseMs,
      silentSegmentPauseMs: values.silentSegmentPauseMs,
    });
  });
}

export function bindHistory() {
  replyHistoryPrevious.addEventListener("click", () => reviewReplyBy(-1));
  replyHistoryNext.addEventListener("click", () => reviewReplyBy(1));
}

export function disposePlayback() {
  typewriter.dispose();
  waitingIndicator.dispose();
  bubbleScroll.dispose();
}
