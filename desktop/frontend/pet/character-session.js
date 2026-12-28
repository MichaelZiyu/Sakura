import { composerPlaceholder } from "../chat/chat-presentation.js";
import { applyTheme } from "../core/theme.js";
import { applyAppearanceVariables, validateAppearancePublication } from "./appearance.js";
import { rebindCharacterPresentation } from "./character-generation.js";
import {
  loadCurrentCharacterPresentation,
  normalizeCharacterPresentation,
} from "./character-presentation.js";
import {
  activeAppearance,
  beginCharacterPreview,
  characterPresentation,
  endCharacterPreview,
  markCharacterReady,
  presentation,
  initializeCharacter,
  presentationUnavailable,
  publishAppearance,
  replaceCharacter,
} from "./character-state.js";
import { createCharacterVisualPreviewSessionController } from "./character-visual-preview.js";
import { screenAttachment } from "./composer-tools.js";
import {
  disposed,
  invoke,
  listenAppEvent,
  runtimeDiagnostics,
  showRecoverableError,
} from "./desktop-bridge.js";
import { characterName, input, portrait, portraitFallbackName } from "./elements.js";
import { adaptiveSurface } from "./panel-runtime.js";
import { applyInputVisualEffect } from "./pet-controls.js";
import { invalidatePortrait, rendererHost } from "./portrait-runtime.js";
import { bubbleScroll, render } from "./reply-playback.js";

const presentationLoad = new AbortController();
window.addEventListener("beforeunload", () => presentationLoad.abort(), { once: true });

export async function loadCharacter() {
  let initial;
  try {
    initial = await loadCurrentCharacterPresentation({
      invoke,
      signal: presentationLoad.signal,
    });
  } catch (error) {
    runtimeDiagnostics.reportError(error, { command: "visual_startup", code: "VISUAL_STARTUP_FAILED" });
    showRecoverableError(error, { title: "角色加载失败" });
  }
  const unavailable = !initial;
  if (unavailable) {
    initial = normalizeCharacterPresentation({
      generationId: "unavailable",
      characterId: "unavailable",
      displayName: "当前角色",
      initialMessage: "当前角色表现暂时不可用。",
      schemaVersion: 2, visual: null, visualReasonCode: "VISUAL_NOT_BOUND",
    });
  }

  initializeCharacter(initial, unavailable);
  let values = Object.freeze({
    portraitScalePercent: 100,
    controlPanelWidth: 640,
    bubbleMaxHeight: 128,
    bubbleAutoExpand: false,
    controlPanelVerticalOffset: 0,
    inputBarOffset: 0,
    speechFontSize: 19,
    nameFontSize: 13,
    inputFontSize: 15,
    visualEffectMode: "gaussian_blur",
    themeTokens: characterPresentation.themeTokens,
  });
  try {
    values = validateAppearancePublication(
      await invoke("current_character_appearance"),
      characterPresentation,
    );
  } catch {
    // Package theme/default sizes remain a complete safe baseline.
  }
  publishAppearance(values);
  applyTheme(activeAppearance.themeTokens);
  applyAppearanceVariables(activeAppearance);
  await applyInputVisualEffect(activeAppearance);
  characterName.textContent = characterPresentation.displayName;
  input.placeholder = composerPlaceholder(characterPresentation.displayName, "ready");
  portraitFallbackName.textContent = characterPresentation.displayName;
  portrait.setAttribute("aria-label", `${characterPresentation.displayName} 的立绘，可拖动窗口`);
}

let coreRebindRevision = 0;
let coreRebindTarget = "";
let coreRebindLoad = null;

const characterVisualPreviewSessions = createCharacterVisualPreviewSessionController({
  currentCoreGenerationId: () => characterPresentation.generationId,
  blocked: () => disposed || Boolean(coreRebindTarget),
});

export async function rebindCoreGeneration(generationId, resetGeneration, { refresh = false } = {}) {
  if (!refresh && !presentationUnavailable && generationId === characterPresentation.generationId
    && (!characterPresentation.visual || rendererHost.current()?.bindingId === characterPresentation.visual.bindingId)) return true;
  if (disposed || !generationId || coreRebindTarget === generationId) return false;
  coreRebindLoad?.abort();
  const load = new AbortController();
  coreRebindLoad = load;
  const revision = ++coreRebindRevision;
  coreRebindTarget = generationId;
  try {
    const next = await loadCurrentCharacterPresentation({ invoke, expectedGenerationId: generationId, signal: load.signal });
    if (!next || disposed || revision !== coreRebindRevision) return false;
    if (next.generationId === characterPresentation.generationId && next.characterId === characterPresentation.characterId
      && next.visual?.bindingId === characterPresentation.visual?.bindingId && next.visualReasonCode === characterPresentation.visualReasonCode
      && (!next.visual || rendererHost.current()?.bindingId === next.visual.bindingId)) return true;
    characterVisualPreviewSessions.invalidate();
    endCharacterPreview();
    invalidatePortrait();
    const rebound = rebindCharacterPresentation({ currentCharacterId: characterPresentation.characterId, nextPresentation: next, currentReducer: presentation });
    if (rebound.characterChanged || next.generationId !== characterPresentation.generationId) {
      resetGeneration(next.generationId);
    }
    replaceCharacter(next, rebound);
    let appearance;
    try {
      appearance = validateAppearancePublication(await invoke("current_character_appearance"), next);
    } catch { /* retain valid appearance */ }
    if (disposed || revision !== coreRebindRevision) return false;
    publishAppearance(appearance ?? activeAppearance);
    await rendererHost.bind(next);
    if (disposed || revision !== coreRebindRevision) return false;
    markCharacterReady();
    characterName.textContent = next.displayName;
    portraitFallbackName.textContent = next.displayName;
    portrait.setAttribute("aria-label", `${next.displayName}，可拖动窗口`);
    applyTheme(activeAppearance.themeTokens);
    applyAppearanceVariables(activeAppearance);
    adaptiveSurface.invalidate();
    render(presentation.current());
    return true;
  } catch (error) {
    if (!disposed && revision === coreRebindRevision) {
      runtimeDiagnostics.reportError(error, { command: "visual_rebind", code: "VISUAL_REBIND_FAILED" });
      showRecoverableError("角色资源加载失败，请稍后重试。");
    }
    return false;
  }
  finally {
    if (revision === coreRebindRevision) {
      coreRebindTarget = "";
      coreRebindLoad = null;
    }
  }
}

export async function listenCharacterPreview(resetGeneration) {
  await listenAppEvent("sakura://character-visual-preview", async (event) => {
    try {
      const publication = event?.payload;
      const token = characterVisualPreviewSessions.begin(publication);
      if (!token) return;
      const next = normalizeCharacterPresentation(publication.presentation);
      const appearance = validateAppearancePublication(publication.appearance, next);
      if (next.generationId !== token.coreGenerationId) return;
      if (next.characterId === characterPresentation.characterId) {
        // Selecting the active character restores its current publication. The
        // cached binding (and the preview token) may have been revoked by reload.
        await rebindCoreGeneration(next.generationId, resetGeneration, { refresh: true });
        return;
      }
      await screenAttachment.close();
      if (!characterVisualPreviewSessions.isCurrent(token)) return;
      invalidatePortrait();
      beginCharacterPreview(appearance.portraitScalePercent);
      await rendererHost.bind(next);
      if (!characterVisualPreviewSessions.isCurrent(token)) return;
      bubbleScroll.updateText(next.initialMessage, { forceEnd: true });
      applyTheme(appearance.themeTokens);
    } catch (error) {
      runtimeDiagnostics.reportError(error, { command: "visual_preview", code: "VISUAL_PREVIEW_FAILED" });
      showRecoverableError("角色预览失败。");
    }
  });
}

export function stopCharacterSession() {
  presentationLoad.abort();
  coreRebindLoad?.abort();
  coreRebindRevision += 1;
  coreRebindTarget = "";
}
