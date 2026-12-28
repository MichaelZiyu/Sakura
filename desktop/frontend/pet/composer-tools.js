import { createComposerActionIndicator } from "../chat/composer-action-indicator.js";
import { createComposerToolRegistry } from "../chat/composer-tool-dock.js";
import { createScreenAttachmentController } from "../chat/screen-attachment-controller.js";
import { invoke, listenAppEvent, showRecoverableError } from "./desktop-bridge.js";
import {
  attachmentList,
  attachmentMenu,
  attachmentToggle,
  captureScreen,
  composer,
  composerToolList,
  send,
} from "./elements.js";
import { adaptiveSurface, surfaceVisibilityController } from "./panel-runtime.js";
import { productLayout } from "./window-frame.js";

export let draftVersion = 0;
export const composerActionIndicator = createComposerActionIndicator({ button: send });
export let screenAttachment;

export function noteDraftChange() {
  draftVersion += 1;
}

export let composerToolRegistry;

export function createAttachments(inputIsPinned) {
  composerToolRegistry = createComposerToolRegistry({
    list: composerToolList,
    invoke,
    beforeActivate: () => screenAttachment.close(),
    onError: (message) => showRecoverableError(message),
  });
  screenAttachment = createScreenAttachmentController({
    composer,
    toggle: attachmentToggle,
    menu: attachmentMenu,
    captureItem: captureScreen,
    attachmentList,
    invoke,
    onError: (message) => showRecoverableError(message),
    onAttachmentsChanged: () => adaptiveSurface.invalidate(),
    onStateChanged: () => surfaceVisibilityController?.setInputPinned(inputIsPinned()),
    beforeOpen: () => composerToolRegistry.refresh(),
    surfaceAnchor: () => "below",
    measureSurface: () => {
      const count = Math.max(1, composerToolList.querySelectorAll(".composer-tool-dock__item").length);
      const [x, y, , height] = productLayout.inputRect;
      return [x, y + height + 12, 216, Math.min(4, count) * 24 + 8];
    },
    openSurface: (rect) => invoke("set_pet_tool_dock_surface", { rect }),
    closeSurface: () => invoke("set_pet_tool_dock_surface", { rect: null }),
  });
}

export async function listenAttachments() {
  await listenAppEvent("sakura://screen-attachment", (event) => {
    screenAttachment.handleAttached(event?.payload);
  });
  await listenAppEvent("sakura://screen-capture-cancelled", (event) => {
    screenAttachment.handleCancelled(event?.payload);
  });
  await listenAppEvent("sakura://screen-capture-error", (event) => {
    screenAttachment.handleError(event?.payload?.message, event?.payload?.captureRevision);
  });
}
