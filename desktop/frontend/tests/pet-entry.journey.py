"""Load the real desktop entry and exercise pet modules with an isolated Tauri bridge."""
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

FRONTEND = Path(__file__).resolve().parents[1]
BRIDGE = """
window.commands = [];
window.listeners = new Map();
window.role = "alpha";
window.__TAURI__ = {
  event: {
    async listen(name, handler) {
      listeners.set(name, handler);
      return () => listeners.delete(name);
    },
  },
  core: {
    Channel: class {},
    async invoke(command, args = {}) {
      commands.push(command);
      const identity = { generationId: "g1", generationNumber: 1 };
      const character = {
        ...identity, characterId: role, displayName: role, initialMessage: "Hello " + role,
        visual: { bindingId: role === "alpha" ? "a".repeat(32) : "b".repeat(32),
          resourceId: role, renderer: "/fixture.js", assets: {} },
      };
      switch (command) {
        case "current_pet_layout_revision": return 0;
        case "begin_portrait_scale_preview": return {deferredNative: true, deferredHitRegions: true};
        case "apply_pet_layout":
        case "activate_portrait_hit_test":
        case "prepare_portrait_transition":
        case "commit_portrait_transition":
          return { applied: true, contractVersion: 1, revision: args.revision,
            contentScale: 1, activeBounds: [0, 0, 900, 1774], portraitAnchor: [450, 984] };
        case "current_character_presentation": return character;
        case "runtime_lifecycle_snapshot":
          return { supervisor: { ...identity, state: "running", appShutdown: false },
            snapshot: { ...identity, revision: 1, readiness: "ready" }, characterPresentation: character };
        case "current_character_appearance":
          return {coreGenerationId: "g1", characterId: role, values: {}};
        case "input_visual_effect_status":
        case "apply_input_visual_effect": return { initialized: true, effectiveMode: "solid" };
        case "current_chat_presentation_timing":
          return {subtitleTypingIntervalMs: 1, replySegmentPauseMs: 1, silentSegmentPauseMs: 1};
        case "pet_surface_visibility_capabilities": return {bubbleAutoHide: false, inputHoverReveal: false};
        case "asr_availability": return { enabled: false };
        case "chat_send": {
          const op = {...identity, operationId: "turn-1"};
          window.sent = args.payload.message;
          args.onEvent.onmessage({...op, type: "chat.started"});
          setTimeout(() => args.onEvent.onmessage({...op, type: "chat.completed",
            reply: {segments: [{text: "Test reply"}]}}), 30);
          return {...op, accepted: true, cancelHandle: "stop"};
        }
        case "show_error_dialog": window.dialog = args.payload; break;
        default: return null;
      }
    },
  },
};
"""
RENDERER = """
export async function mount({ container, host, resource }) {
  await host.setSurface({ width: 320, height: 480 });
  container.dataset.role = resource.resourceId;
  return {applyState() {}, destroy() {}};
}
"""


def serve(route):
    url = urlsplit(route.request.url)
    if url.hostname != "pet.test":
        return route.abort()
    if url.path == "/fixture.js":
        return route.fulfill(content_type="text/javascript", body=RENDERER)
    path = (FRONTEND / url.path.lstrip("/")).resolve()
    if path.is_relative_to(FRONTEND) and path.is_file():
        return route.fulfill(path=path, content_type="text/javascript" if path.suffix == ".js" else None)
    return route.fulfill(status=404, body="")


def run():
    with sync_playwright() as playwright:
        channel = os.environ.get("SAKURA_BROWSER_CHANNEL") or ("msedge" if sys.platform == "win32" else None)
        browser = playwright.chromium.launch(channel=channel)
        try:
            page = browser.new_page(viewport={"width": 900, "height": 1774})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", serve)
            page.add_init_script(BRIDGE)
            page.set_default_timeout(8000)
            page.goto("http://pet.test/index.html")
            try:
                page.wait_for_function("commands.includes('reveal_pet_window')")
                page.wait_for_function("document.body.dataset.chatState === 'settled'")
                assert page.locator("#character-name").inner_text() == "alpha"
                assert page.locator("#visual-renderer [data-role=alpha]").count() == 1
                page.evaluate("""async () => {
                    const emit = (name, payload) => listeners.get("sakura://" + name)({payload});
                    await emit("portrait-scale-gesture", true);
                    await emit("portrait-scale-frame", 80);
                    const scale = document.querySelector("#pet-stage").style.getPropertyValue("--portrait-render-scale");
                    if (scale !== "0.8") throw new Error("Unexpected preview scale " + scale);
                    await emit("character-appearance-changed", {
                        coreGenerationId: "g1", characterId: role, values: {portraitScalePercent: 75}
                    });
                    await emit("portrait-scale-gesture", false);
                }""")
                page.wait_for_function("""document.querySelector('#pet-stage')
                    .style.getPropertyValue('--portrait-render-scale') === '0.75'""")
                page.dispatch_event("#portrait", "pointerdown", {
                    "clientX": 450, "clientY": 650, "isPrimary": True, "button": 0, "pointerType": "mouse",
                })
                page.wait_for_function("commands.includes('start_pet_drag')")
                field = page.locator("#composer-input")
                field.fill("Hello")
                field.press("Enter")
                page.wait_for_function("window.sent === 'Hello' && document.body.dataset.chatState === 'settled'")
                assert "Test reply" in page.locator("#bubble-copy").text_content()
                assert field.input_value() == ""
                field.fill("draft")
                page.evaluate("window.role = 'beta'")
                page.wait_for_function("document.querySelector('#character-name').textContent === 'beta'")
                assert field.input_value() == "draft"
                assert page.locator("#visual-renderer [data-role=beta]").count() == 1
                page.evaluate("window.dispatchEvent(new Event('beforeunload'))")
                assert page.evaluate("listeners.size") == 0
                assert not errors, errors
                assert not page.evaluate("window.dialog")
            except Exception:
                print(errors, page.evaluate("({calls: [...new Set(commands)], dialog: window.dialog, state: document.body.dataset.chatState})"))
                raise
        finally:
            browser.close()


if __name__ == "__main__":
    run()
