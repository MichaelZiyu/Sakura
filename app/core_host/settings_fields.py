"""Validation and projection of plugin settings fields and callback results."""

from __future__ import annotations

import base64
import json
import re
from typing import Any, Mapping, Sequence

from app.plugins.host_services import HostServiceError

from .plugin_host_contract import IDENTIFIER, bounded_identifier, mapping


_SETTINGS_STATUS_STATES = frozenset(
    {"neutral", "ready", "working", "warning", "error"}
)
_SETTINGS_RESOURCE_TASK_STATES = frozenset(
    {"idle", "queued", "running", "succeeded", "failed", "cancelled"}
)
_SETTINGS_RESOURCE_APPLICABILITY = frozenset(
    {"required", "not_required", "unsupported"}
)


def settings_field(
    value: object,
    *,
    allow_required_without_default: bool = False,
    allow_display_types: bool = True,
) -> dict[str, Any]:
    raw = mapping(value, "SETTINGS_DESCRIPTOR_INVALID")
    key = bounded_identifier(raw.get("key"), "SETTINGS_DESCRIPTOR_INVALID", 64)
    label = raw.get("label")
    kind = raw.get("type")
    description = raw.get("description", "")
    kind_map = {
        "data": "data",
        "text": "string",
        "path": "string",
        "secret": "password",
        "toggle": "boolean",
        "slider": "number",
        "string": "string",
        "password": "password",
        "boolean": "boolean",
        "integer": "integer",
        "number": "number",
        "select": "select",
        "readonly": "readonly",
        "status": "status",
        "resource": "resource",
        "image": "image",
    }
    if (
        not isinstance(label, str)
        or not label

        or not isinstance(kind, str)
        or kind not in kind_map
        or not isinstance(description, str)

    ):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    public_kind = kind_map[kind]
    if not allow_display_types and public_kind in {"status", "resource", "image"}:
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    options = settings_options(raw.get("options", []))
    minimum = _optional_number(raw.get("minimum"))
    maximum = _optional_number(raw.get("maximum"))
    step = _optional_number(raw.get("step"))
    max_length = raw.get("maxLength")
    if max_length is not None and (
        not isinstance(max_length, int)
        or isinstance(max_length, bool)
        or not 1 <= max_length <= 16_384
        or public_kind not in {"string", "password", "readonly"}
    ):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    if minimum is not None and maximum is not None and minimum > maximum:
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    if public_kind in {"status", "resource", "image"} and (
        options
        or minimum is not None
        or maximum is not None
        or step is not None
        or max_length is not None
    ):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    placement = raw.get("placement", "row")
    if not isinstance(placement, str) or placement not in {"row", "advanced", "section_header"} or (
        placement == "section_header" and public_kind != "status"
    ):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    raw_action_ids = raw.get("actionIds", [])
    if (
        not isinstance(raw_action_ids, list)

        or any(
            not isinstance(action_id, str)
            or not IDENTIFIER.fullmatch(action_id)
            or len(action_id) > 64
            for action_id in raw_action_ids
        )
        or len(set(raw_action_ids)) != len(raw_action_ids)
        or (raw_action_ids and public_kind != "resource")
    ):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    raw_enabled_when = raw.get("enabledWhen")
    enabled_when = None
    if raw_enabled_when is not None:
        condition = mapping(raw_enabled_when, "SETTINGS_DESCRIPTOR_INVALID")
        if "hide" in condition and not isinstance(condition["hide"], bool):
            raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
        condition_field = bounded_identifier(
            condition.get("field"),
            "SETTINGS_DESCRIPTOR_INVALID",
            64,
        )
        condition_value = condition.get("equals")
        if not isinstance(condition_value, str):
            raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
        enabled_when = {"field": condition_field, "equals": condition_value}
        if "hide" in condition:
            enabled_when["hide"] = condition["hide"]
    flags = {
        name: raw.get(name, default)
        for name, default in {
            "required": False,
            "readonly": public_kind in {"readonly", "status", "resource", "image"},
            "copyable": False,
            "restartRequired": False,
        }.items()
    }
    if any(not isinstance(flag, bool) for flag in flags.values()):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    if public_kind in {"status", "resource", "image"} and not flags["readonly"]:
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    default = raw.get("default")
    field = {
        "key": key,
        "label": label,
        "type": public_kind,
        "default": default,
        "description": description,
        "tooltip": raw.get("tooltip", "") if isinstance(raw.get("tooltip", ""), str) else "",
        "placeholder": raw.get("placeholder", "") if isinstance(raw.get("placeholder", ""), str) else "",
        "unit": raw.get("unit", "") if isinstance(raw.get("unit", ""), str) else "",
        "optionalToggle": raw.get("optionalToggle") is True,
        "displayDefault": raw.get("displayDefault"),
        "options": options,
        "minimum": minimum,
        "maximum": maximum,
        "step": step,
        "maxLength": max_length,
        "placement": placement,
        "actionIds": list(raw_action_ids),
        "enabledWhen": enabled_when,
        **flags,
    }
    field["default"] = default
    if not settings_value_valid(field, default) and not (
        allow_required_without_default and default is None and flags["required"]
    ):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    return field


def settings_options(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    options: list[dict[str, Any]] = []
    for item in value:
        raw = mapping(item, "SETTINGS_DESCRIPTOR_INVALID")
        label = raw.get("label")
        option_value = raw.get("value")
        if (
            not isinstance(label, str)
            or not label

            or isinstance(option_value, (dict, list))
            or not isinstance(option_value, (str, bool, int, float))
        ):
            raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
        options.append({"label": label, "value": option_value})
    return options


def settings_action(value: object) -> dict[str, Any]:
    raw = mapping(value, "SETTINGS_DESCRIPTOR_INVALID")
    action_id = bounded_identifier(
        raw.get("actionId"),
        "SETTINGS_DESCRIPTOR_INVALID",
        64,
    )
    label = raw.get("label")
    description = raw.get("description", "")
    danger = raw.get("danger", False)
    if (
        not isinstance(label, str)
        or not label

        or not isinstance(description, str)

        or danger is not False
    ):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    result = {
        "actionId": action_id,
        "label": label,
        "description": description,
        "danger": False,
    }
    if "filePicker" in raw:
        picker = mapping(raw["filePicker"], "SETTINGS_DESCRIPTOR_INVALID")
        field = bounded_identifier(picker.get("field"), "SETTINGS_DESCRIPTOR_INVALID", 64)
        extensions = picker.get("extensions")
        if not isinstance(extensions, list) or not extensions or any(
            not isinstance(ext, str) or not re.fullmatch(r"[a-z0-9]+", ext) for ext in extensions
        ):
            raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
        result["filePicker"] = {"field": field, "extensions": extensions}
    return result


def _optional_number(value: object) -> int | float | None:
    if value is None:
        return None
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    return value


def settings_value_valid(field: Mapping[str, Any], value: object) -> bool:
    if value is None:
        return not bool(field.get("required"))
    kind = field.get("type")
    if kind == "data":
        return isinstance(value, (list, dict)) and json_compatible(value)
    if kind == "image":
        return _settings_image_value_valid(value)
    if kind == "status":
        return _settings_status_value_valid(value)
    if kind == "resource":
        return settings_resource_value_valid(field, value)
    if kind in {"string", "password", "readonly"}:
        maximum = field.get("maxLength")
        if not isinstance(maximum, int):
            maximum = 4096
        return isinstance(value, str) and len(value) <= maximum
    if kind == "select":
        return any(value == item["value"] for item in field.get("options", []))
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":
        valid = isinstance(value, int) and not isinstance(value, bool)
    elif kind == "number":
        valid = isinstance(value, (int, float)) and not isinstance(value, bool)
    else:
        return False
    if not valid:
        return False
    minimum = field.get("minimum")
    maximum = field.get("maximum")
    return not (
        isinstance(minimum, (int, float)) and value < minimum
        or isinstance(maximum, (int, float)) and value > maximum
    )


def _settings_image_value_valid(value: object) -> bool:
    if not isinstance(value, Mapping) or set(value) != {"dataUrl", "alt"}:
        return False
    if not isinstance(value["alt"], str) or not isinstance(value["dataUrl"], str):
        return False
    match = re.fullmatch(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", value["dataUrl"])
    if not match:
        return False
    try:
        data = base64.b64decode(match[2], validate=True)
    except ValueError:
        return False
    return {"png": data.startswith(b"\x89PNG\r\n\x1a\n"), "jpeg": data.startswith(b"\xff\xd8\xff"),
            "webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP"}[match[1]]


def _settings_status_value_valid(value: object) -> bool:
    if not isinstance(value, Mapping) or set(value) != {"state", "label", "message"}:
        return False
    state = value.get("state")
    label = value.get("label")
    message = value.get("message")
    return (
        isinstance(state, str)
        and state in _SETTINGS_STATUS_STATES
        and isinstance(label, str)
        and 1 <= len(label) <= 120
        and isinstance(message, str)
        and len(message) <= 240
    )


def settings_resource_value_valid(
    field: Mapping[str, Any],
    value: object,
) -> bool:
    if not isinstance(value, Mapping) or set(value) != {
        "applicability",
        "subtitle",
        "ready",
        "taskState",
        "message",
        "detail",
        "progress",
        "availableActionIds",
    }:
        return False
    progress = value.get("progress")
    available_action_ids = value.get("availableActionIds")
    allowed_action_ids = set(field.get("actionIds", []))
    return (
        isinstance(value.get("applicability"), str)
        and value.get("applicability") in _SETTINGS_RESOURCE_APPLICABILITY
        and isinstance(value.get("subtitle"), str)
        and len(value["subtitle"]) <= 512
        and isinstance(value.get("ready"), bool)
        and isinstance(value.get("taskState"), str)
        and value.get("taskState") in _SETTINGS_RESOURCE_TASK_STATES
        and isinstance(value.get("message"), str)
        and len(value["message"]) <= 240
        and isinstance(value.get("detail"), str)
        and len(value["detail"]) <= 240
        and (
            progress is None
            or (
                isinstance(progress, int)
                and not isinstance(progress, bool)
                and 0 <= progress <= 100
            )
        )
        and isinstance(available_action_ids, list)
        and len(available_action_ids) <= 8
        and all(isinstance(action_id, str) for action_id in available_action_ids)
        and len(set(available_action_ids)) == len(available_action_ids)
        and all(
            isinstance(action_id, str) and action_id in allowed_action_ids
            for action_id in available_action_ids
        )
    )


def settings_display_values(
    fields: Sequence[Mapping[str, Any]],
    values: Mapping[str, Any],
) -> tuple[dict[str, Any], bool]:
    projected: dict[str, Any] = {}
    invalid = False
    for field in fields:
        value = values.get(field["key"], field["default"])
        if not settings_value_valid(field, value):
            value = field["default"]
            invalid = True
        projected[field["key"]] = value
    return projected, invalid


def editable_settings_values(
    fields: Sequence[Mapping[str, Any]],
    values: Mapping[str, Any],
) -> dict[str, Any]:
    by_key = {field["key"]: field for field in fields}
    if any(key not in by_key for key in values):
        raise HostServiceError("SETTINGS_VALUES_INVALID")
    editable: dict[str, Any] = {}
    for key, value in values.items():
        field = by_key[key]
        if field["readonly"] or field["type"] in {"readonly", "status", "resource"}:
            continue
        if not settings_value_valid(field, value):
            raise HostServiceError("SETTINGS_VALUES_INVALID")
        editable[key] = value
    return editable


def json_compatible(value: object) -> bool:
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return False
    return True
