"""Validate and isolate the character data published to desktop clients."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy

_SUMMARY_KEYS = (
    "id",
    "displayName",
    "initialMessage",
    "replyTones",
    "portraitChoices",
)
_PRESENTATION_KEYS = (
    "schemaVersion",
    "generationId",
    "characterId",
    "displayName",
    "initialMessage",
    "themeTokens",
    "defaultPortraitKey",
    "portraitKeys",
    "portraitResourceIds",
)


def project_summary(summary: object) -> dict[str, object] | None:
    if summary is None:
        return None
    if not isinstance(summary, Mapping):
        raise TypeError("current character summary must be a mapping")
    projected = {key: summary[key] for key in _SUMMARY_KEYS}
    if any(not isinstance(projected[key], str) for key in _SUMMARY_KEYS[:3]):
        raise TypeError("current character summary strings are invalid")
    for key in _SUMMARY_KEYS[3:]:
        values = projected[key]
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            raise TypeError("current character summary arrays are invalid")
        projected[key] = [*values]
    return projected

def project_presentation(presentation: object, generation_id: str) -> dict[str, object] | None:
    if presentation is None:
        return None
    if not isinstance(presentation, Mapping):
        raise TypeError("character presentation must be a mapping")
    projected = dict(presentation)
    projected["generationId"] = generation_id
    if projected.get("schemaVersion") == 2:
        if set(projected) != {
            "schemaVersion", "generationId", "characterId", "displayName", "initialMessage",
            "initialMessageTranslation", "themeTokens", "visual", "visualReasonCode",
        }:
            raise TypeError("character presentation fields are invalid")
        translation = projected.get("initialMessageTranslation")
        if not isinstance(translation, str):
            raise TypeError("character presentation translation is invalid")
        for key in ("generationId", "characterId", "displayName", "initialMessage", "visualReasonCode"):
            if not isinstance(projected[key], str) or not projected[key].strip():
                raise TypeError("character presentation strings are invalid")
        if not isinstance(projected["themeTokens"], dict) or (projected["visual"] is not None and not isinstance(projected["visual"], dict)):
            raise TypeError("character presentation visual is invalid")
        return deepcopy(projected)
    if set(projected) != set(_PRESENTATION_KEYS):
        raise TypeError("character presentation fields are invalid")
    if projected["schemaVersion"] != 1:
        raise TypeError("character presentation schema is invalid")
    for key in (
        "generationId",
        "characterId",
        "displayName",
        "initialMessage",
        "defaultPortraitKey",
    ):
        if not isinstance(projected[key], str) or not str(projected[key]).strip():
            raise TypeError("character presentation strings are invalid")
    theme = projected["themeTokens"]
    resource_ids = projected["portraitResourceIds"]
    portrait_keys = projected["portraitKeys"]
    if not isinstance(theme, dict) or any(
        not isinstance(name, str) or not isinstance(value, str)
        for name, value in theme.items()
    ):
        raise TypeError("character presentation theme is invalid")
    if not isinstance(portrait_keys, list) or any(
        not isinstance(value, str) or not value for value in portrait_keys
    ):
        raise TypeError("character presentation portrait keys are invalid")
    if not isinstance(resource_ids, dict) or any(
        not isinstance(name, str) or not isinstance(value, str)
        for name, value in resource_ids.items()
    ):
        raise TypeError("character presentation resource IDs are invalid")
    if set(portrait_keys) != set(resource_ids):
        raise TypeError("character presentation portrait mapping is invalid")
    return deepcopy(projected)



def character_matches(summary, presentation) -> bool:
    if summary is None or presentation is None:
        return True
    return (
        presentation["characterId"] == summary["id"]
        and presentation["displayName"] == summary["displayName"]
        and presentation["initialMessage"] == summary["initialMessage"]
    )
