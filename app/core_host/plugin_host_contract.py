"""Shared validation for host registrations and plugin callback results."""

from __future__ import annotations

import re
import secrets
from collections.abc import Container
from typing import Any, Mapping

from app.plugins.host_services import HostServiceError


IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,199}$")


def mapping(value: object, code: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise HostServiceError(code)
    return value


def bounded_identifier(value: object, code: str, maximum: int) -> str:
    if (
        not isinstance(value, str)
        or len(value) > maximum
        or not IDENTIFIER.fullmatch(value)
    ):
        raise HostServiceError(code)
    return value


def callback_handle(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value.startswith("cb_")
        or len(value) != 35
        or any(character not in "0123456789abcdef" for character in value[3:])
    ):
        raise HostServiceError("CALLBACK_HANDLE_INVALID")
    return value


def optional_callback_handle(value: object) -> str | None:
    return None if value is None else callback_handle(value)


def validate_registration_id(value: object) -> str:
    if not isinstance(value, str) or not value.startswith("reg_") or len(value) != 36:
        raise HostServiceError("HOST_REGISTRATION_INVALID")
    return value


def new_registration_id(existing: Container[str]) -> str:
    registration_id = ""
    while not registration_id or registration_id in existing:
        registration_id = f"reg_{secrets.token_hex(16)}"
    return registration_id


def application_state(value: object) -> str:
    if value is None:
        return "applied"
    if isinstance(value, str):
        states = [value]
    elif isinstance(value, list):
        states = value
    elif isinstance(value, Mapping):
        if "applicationState" not in value:
            raise HostServiceError("SETTINGS_SAVE_RESULT_INVALID",
                "设置保存结果缺少 applicationState。", field="applicationState")
        state = value.get("applicationState")
        states = [state]
    else:
        raise HostServiceError("SETTINGS_SAVE_RESULT_INVALID",
            f"设置保存回调必须返回应用状态字符串、状态列表、含 applicationState 的对象或 null；实际类型为 {type(value).__name__}。",
            field="result")
    if not states:
        raise HostServiceError("SETTINGS_SAVE_RESULT_INVALID",
            "设置保存结果的应用状态列表不能为空。", field="result")
    for index, state in enumerate(states):
        field = "applicationState" if isinstance(value, Mapping) else f"/{index}" if isinstance(value, list) else "result"
        if not isinstance(state, str):
            raise HostServiceError("SETTINGS_SAVE_RESULT_INVALID",
                f"应用状态必须是字符串；实际类型为 {type(state).__name__}。", field=field)
        if state not in {"applied", "restart_required", "error"}:
            raise HostServiceError("SETTINGS_SAVE_RESULT_INVALID",
                "应用状态必须为 applied、restart_required 或 error。", field=field)
    if "error" in states:
        return "error"
    if "restart_required" in states:
        return "restart_required"
    return "applied"
