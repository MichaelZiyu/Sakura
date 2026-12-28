import { installDevtoolsShortcutGuard } from "../core/devtools-guard.js";
import { errorText } from "../core/error-display.js";
import { createInteractionLatencyTracer } from "../core/interaction-latency.js";
import { createRuntimeDiagnostics } from "../core/runtime-diagnostics.js";

installDevtoolsShortcutGuard();
export const nativeInvoke = window.__TAURI__.core.invoke;
export const runtimeDiagnostics = createRuntimeDiagnostics({ invoke: nativeInvoke });
export const invoke = runtimeDiagnostics.invoke;

export let interactionLatencyTrace;

export async function startTracing() {
  const interactionLatencyEnabled = await invoke("interaction_latency_diagnostics_enabled")
    .catch(() => false);
  interactionLatencyTrace = createInteractionLatencyTracer({
    source: "main",
    invoke,
    enabled: interactionLatencyEnabled,
  });
}

export function tracedInteractionInvoke(command, args, context, stage) {
  if (interactionLatencyTrace.enabled && context) {
    return interactionLatencyTrace.tracedInvoke(command, args, context, stage);
  }
  return invoke(command, args);
}

let interactionPaintProbeFrame = null;
let interactionPaintProbe = null;
export function scheduleInteractionPaintProbe(kind, context) {
  if (!interactionLatencyTrace.enabled || !context) return;
  interactionPaintProbe = { kind, context };
  if (interactionPaintProbeFrame !== null) return;
  interactionPaintProbeFrame = window.requestAnimationFrame(() => {
    const first = interactionPaintProbe;
    interactionLatencyTrace.mark(`${first.kind}.paint-raf`, first.context);
    interactionPaintProbeFrame = window.requestAnimationFrame(() => {
      interactionPaintProbeFrame = null;
      const latest = interactionPaintProbe;
      interactionLatencyTrace.mark(`${latest.kind}.paint-opportunity`, latest.context);
    });
  });
}

export let disposed = false;
const appEventUnlisteners = [];

export async function listenAppEvent(eventName, handler) {
  const eventApi = window.__TAURI__?.event;
  if (typeof eventApi?.listen !== "function") throw new Error("TAURI_EVENT_LISTENER_UNAVAILABLE");
  const unlisten = await eventApi.listen(eventName, handler);
  if (typeof unlisten === "function") appEventUnlisteners.push(unlisten);
}

export function showRecoverableError(error, { title = "操作失败", message = "" } = {}) {
  void invoke("show_error_dialog", { payload: { title, message, details: errorText(error) } })
    .catch(failure => runtimeDiagnostics.reportError(failure, { command: "show_error_dialog" }));
}

export function stopBridge() {
  disposed = true;
  if (interactionPaintProbeFrame !== null) window.cancelAnimationFrame(interactionPaintProbeFrame);
  interactionPaintProbeFrame = null;
  interactionPaintProbe = null;
  for (const unlisten of appEventUnlisteners.splice(0)) {
    try {
      Promise.resolve(unlisten()).catch(() => {});
    } catch {
      // The native host may already be gone during WebView teardown.
    }
  }
}
