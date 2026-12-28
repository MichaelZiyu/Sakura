export function gestureEventPayload(payload) {
  if (typeof payload === "boolean") return Object.freeze({ active: payload, trace: null });
  if (!payload || typeof payload !== "object" || typeof payload.active !== "boolean") {
    return Object.freeze({ active: null, trace: null });
  }
  return Object.freeze({ active: payload.active, trace: payload.trace || null });
}

export function portraitFrameEventPayload(payload) {
  if (Number.isSafeInteger(payload)) {
    return Object.freeze({ portraitScalePercent: payload, trace: null });
  }
  if (!payload || typeof payload !== "object") {
    return Object.freeze({ portraitScalePercent: null, trace: null });
  }
  return Object.freeze({
    portraitScalePercent: payload.portraitScalePercent,
    trace: payload.trace || null,
  });
}
