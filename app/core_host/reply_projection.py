"""Prepare Assistant segments for durable history and deferred visual playback."""

from __future__ import annotations

from dataclasses import replace
import json

from app.plugin_sdk.sakura_assistant_contract import ChatReply
from app.plugin_sdk.sakura_visual_control import validate_visual_control
from app.storage.timeline import MAX_PAYLOAD_BYTES

from .assistant_adapter import AssistantFailure


def bind_visual_controls(reply, binding):
    if not isinstance(getattr(reply, "segments", None), list):
        raise AssistantFailure({"code": "INVALID_CHAT_REPLY", "message": "Assistant 回复格式无效。", "retryable": False})
    segments = []
    for segment in reply.segments:
        control = None
        if binding is not None:
            # Optional provider work belongs to playback preparation. A slow parser
            # must not hold the committed text or the Assistant operation open.
            control = {"version": 1, "bindingId": binding.id, "resourceId": binding.resource_id,
                "deferred": {"control": segment.control, "portrait": segment.portrait, "tone": segment.tone}}
        segments.append(replace(segment, control=control))
    return ChatReply(segments)


def project_reply(reply: object) -> list[dict[str, object]]:
    from app.core.runtime_log import log_event
    raw_segments = getattr(reply, "segments", None)
    if not isinstance(raw_segments, list):
        raise AssistantFailure({"code": "INVALID_CHAT_REPLY", "message": "Assistant reply was invalid", "retryable": False})
    projected: list[dict[str, object]] = []
    for segment_index, segment in enumerate(raw_segments):
        values = (
            getattr(segment, "text", None),
            getattr(segment, "translation", None),
            getattr(segment, "tone", None),
            getattr(segment, "portrait", None),
            getattr(segment, "suppress_tts", None),
        )
        if not all(isinstance(value, str) for value in values[:4]) or not isinstance(values[4], bool):
            raise AssistantFailure({"code": "INVALID_CHAT_REPLY", "message": "Assistant reply was invalid", "retryable": False})
        projected.append(
            {
                "text": values[0],
                "translation": values[1],
                "tone": values[2],
                "portrait": values[3],
                "suppressTts": values[4],
            }
        )
        control = getattr(segment, "control", None)
        if control is not None:
            try:
                projected[-1]["control"] = validate_visual_control(control)
            except ValueError:
                log_event("Visual", "表现控制无效，保留文字回复", {
                    "reason_code": "VISUAL_CONTROL_INVALID", "stage": "visual.reply.project",
                    "segment_index": segment_index,
                }, event="visual.control.failed", severity="warning")
    # Optional controls must not make a valid text reply exceed Timeline's
    # record limit. Prefer dropping visual data to losing the completed turn.
    if len(json.dumps({"segments": projected}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > MAX_PAYLOAD_BYTES:
        removed = sum("control" in segment for segment in projected)
        for segment in projected:
            segment.pop("control", None)
        if removed:
            log_event("Visual", "表现控制超过回复大小限制，保留文字回复", {
                "reason_code": "VISUAL_CONTROL_TOO_LARGE", "stage": "visual.reply.project",
                "segment_count": removed, "limit_bytes": MAX_PAYLOAD_BYTES,
            }, event="visual.control.failed", severity="warning")
    return projected
