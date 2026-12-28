import { applyTheme } from "../core/theme.js";
import { appearanceChanges, applyAppearanceVariables, validateAppearancePublication } from "./appearance.js";
import {
  activeAppearance,
  appearanceMutationGuard,
  characterPresentation,
  characterVisualPreviewActive,
  publishAppearance,
} from "./character-state.js";
import { screenAttachment } from "./composer-tools.js";
import { listenAppEvent } from "./desktop-bridge.js";
import {
  layoutPreviewActive,
  previewLayoutAppearance,
  publishPreviewLayout,
  supersedeLayoutFrame,
} from "./panel-preview.js";
import { adaptiveSurface, surfaceVisibilityController } from "./panel-runtime.js";
import { applyInputVisualEffect } from "./pet-controls.js";
import { publishPortraitScale } from "./portrait-scale.js";
import { bubbleScroll } from "./reply-playback.js";

export async function listenAppearanceChanges() {
  await listenAppEvent("sakura://character-appearance-changed", async (event) => {
    try {
      if (characterVisualPreviewActive) return;
      const nextAppearance = validateAppearancePublication(event.payload, characterPresentation);
      const changes = appearanceChanges(activeAppearance, nextAppearance);
      const layoutPreviewAtPublication = changes.layout && layoutPreviewActive();
      const mutationRevision = appearanceMutationGuard.begin();
      supersedeLayoutFrame();
      // Event callbacks are ordered, but their asynchronous preparation is not. Publish the values
      // before waiting so a newer slider frame can supersede them without a late full-object write.
      publishAppearance(nextAppearance);
      if (changes.layout || changes.fonts || changes.theme) {
        surfaceVisibilityController?.previewBubble();
      }
      if (layoutPreviewAtPublication && !await publishPreviewLayout(mutationRevision)) return;
      if (changes.fonts || changes.portrait || (changes.layout && !layoutPreviewAtPublication)) {
        await screenAttachment.close();
      }
      if (!appearanceMutationGuard.isCurrent(mutationRevision)) return;
      if (changes.theme) applyTheme(activeAppearance.themeTokens);
      if (changes.fonts) {
        applyAppearanceVariables(activeAppearance);
        bubbleScroll.refresh();
      }
      if (changes.theme || changes.visualEffect) await applyInputVisualEffect(activeAppearance);
      if (!appearanceMutationGuard.isCurrent(mutationRevision)) return;
      if (changes.layout) {
        if (!layoutPreviewAtPublication) await previewLayoutAppearance();
      }
      else if (changes.fonts) adaptiveSurface.invalidate();
      if (changes.portrait) await publishPortraitScale();
    } catch {
      // Old generation, forged fields, and stale callbacks are ignored deterministically.
    }
  });
}
