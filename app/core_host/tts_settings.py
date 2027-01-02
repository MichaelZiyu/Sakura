"""Read and update a single character's TTS provider selection."""

from __future__ import annotations

from typing import Any, Mapping

from app.core.runtime_log import log_event
from .tts_hub import TTSBoundaryError


def handle_voice_settings(
    name: str,
    payload: object,
    application: object | None,
    character: tuple[str, str] | None,
) -> dict[str, Any]:
    selection = None
    if name == "tts.settings.save":
        selection = _parse_selection(payload)
    elif payload not in ({}, None):
        operation = "status" if name == "tts.status.get" else "settings get"
        raise TTSBoundaryError("INVALID_TTS_SETTINGS", f"{operation} payload must be empty")
    if application is None:
        raise TTSBoundaryError("TTS_SERVICE_UNAVAILABLE", "TTS capability settings are unavailable", retryable=True)
    if selection is None:
        return _snapshot(application, character)

    character_id, enabled, provider_id = selection
    selection_saved = False
    reason_code = "CHARACTER_REQUIRED"
    if character_id is not None:
        if character is None:
            raise TTSBoundaryError("TTS_SERVICE_UNAVAILABLE", "TTS capability settings are unavailable", retryable=True)
        if character_id != character[0]:
            raise TTSBoundaryError("INVALID_TTS_SETTINGS", "character identity changed")
        try:
            getattr(application, "call_service")(
                "sakura.tts",
                "configure",
                character_id,
                {"enabled": enabled, "provider": provider_id},
            )
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise TTSBoundaryError("INVALID_TTS_SETTINGS", "TTS settings could not be saved") from exc
        selection_saved = True
        reason_code = "READY"
    log_event(
        "TTS", "TTS settings saved",
        {
            "provider": provider_id or "",
            "status": "enabled" if enabled else "disabled",
            "selection_saved": selection_saved,
        },
        event="tts.settings.saved",
    )
    return {
        "snapshot": _snapshot(application, character),
        "applicationState": "applied",
        "saveState": "complete",
        "selectionSaved": selection_saved,
        "reasonCode": reason_code,
    }


def _parse_selection(payload: object) -> tuple[str | None, bool, str | None]:
    if not isinstance(payload, Mapping):
        raise TTSBoundaryError("INVALID_TTS_SETTINGS", "settings save payload is invalid")
    draft = payload.get("settings")
    if not isinstance(draft, Mapping) or not {"characterId", "enabled", "providerId"}.issubset(draft):
        raise TTSBoundaryError("INVALID_TTS_SETTINGS", "settings draft is invalid")
    character_id = draft.get("characterId")
    enabled = draft.get("enabled")
    provider_id = draft.get("providerId")
    if (
        (character_id is not None and (not isinstance(character_id, str) or not character_id))
        or not isinstance(enabled, bool)
        or (provider_id is not None and (not isinstance(provider_id, str) or not provider_id))
        or (character_id is None and (enabled or provider_id is not None))
    ):
        raise TTSBoundaryError("INVALID_TTS_SETTINGS", "settings draft is invalid")
    return character_id, enabled, provider_id


def _snapshot(application: object, character: tuple[str, str] | None) -> dict[str, Any]:
    character_id = character[0] if character is not None else ""
    try:
        status = (
            getattr(application, "call_service")("sakura.tts", "status", character_id)
            if character is not None
            else None
        )
        providers = (
            status.get("providers")
            if isinstance(status, Mapping)
            else getattr(application, "call_service")("sakura.tts", "listProviders")
        )
    except Exception as exc:
        if getattr(exc, "code", "") == "SERVICE_MISSING":
            # Plugin state can change after the settings window inspected it.
            # Only a confirmed expected absence is an empty settings state;
            # an active/failed Hub with a missing service remains a failure.
            unavailable = _unavailable_snapshot(application, character)
            if unavailable is not None:
                return unavailable
        raise TTSBoundaryError(
            "TTS_SERVICE_UNAVAILABLE",
            "TTS capability settings are unavailable",
            retryable=True,
        ) from exc
    if character is not None and not isinstance(status, Mapping):
        raise TTSBoundaryError("INVALID_TTS_SETTINGS", "TTS capability response is invalid")
    if not isinstance(providers, list):
        raise TTSBoundaryError("INVALID_TTS_SETTINGS", "TTS Provider list is invalid")
    return {
        "schemaVersion": 1,
        "availability": {"state": "active", "reasonCode": "READY"},
        "character": (
            {
                "characterId": character_id,
                "displayName": character[1][:120],
            }
            if character is not None
            else None
        ),
        "selection": (
            {
                "configured": bool(status.get("configured")),
                "enabled": bool(status.get("enabled")),
                "providerId": (
                    status.get("providerId")
                    if isinstance(status.get("providerId"), str)
                    else None
                ),
                "available": bool(status.get("available")),
                **{key: status[key] for key in ("reasonCode", "stage", "diagnostics") if key in status},
            }
            if isinstance(status, Mapping)
            else None
        ),
        "providers": [dict(item) for item in providers if isinstance(item, Mapping)][:64],
    }


def _unavailable_snapshot(
    application: object,
    character: tuple[str, str] | None,
) -> dict[str, Any] | None:
    runtime = getattr(application, "public_snapshot")()
    if runtime["state"] == "stopped":
        return None
    hubs = [item for item in runtime["plugins"] if "sakura.tts" in item["provides"]]
    enabled_hubs = [item for item in hubs if item["enabled"]]
    if not hubs:
        availability = {"state": "missing", "reasonCode": "TTS_HUB_NOT_INSTALLED"}
    elif not enabled_hubs:
        availability = {"state": "disabled", "reasonCode": "TTS_HUB_DISABLED"}
    elif all(item["state"] == "starting" for item in enabled_hubs):
        availability = {"state": "starting", "reasonCode": "PLUGIN_STARTING"}
    else:
        return None
    return {
        "schemaVersion": 1,
        "availability": availability,
        "character": {"characterId": character[0], "displayName": character[1][:120]}
        if character is not None else None,
        # An unavailable Hub cannot report the persisted character selection.
        "selection": None,
        "providers": [],
    }
