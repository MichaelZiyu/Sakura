"""Plugin settings section lifecycle, callbacks and page contributions."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from app.core.diagnostics import exception_diagnostics
from app.core.runtime_log import log_event
from app.plugins.host_services import HOST_CALLER, HostServiceError

from . import settings_ui
from .plugin_host_contract import (
    IDENTIFIER,
    application_state,
    bounded_identifier,
    callback_handle,
    mapping,
    new_registration_id,
    optional_callback_handle,
    validate_registration_id,
)
from .settings_collections import (
    SettingsCollection,
    collection_item,
    collection_item_id,
    collection_query_request,
    collection_query_result,
    collection_with_handles,
    public_collection,
    settings_collection,
)
from .settings_fields import (
    editable_settings_values,
    json_compatible,
    settings_action,
    settings_display_values,
    settings_field,
)


@dataclass(eq=False)
class _SettingsRegistration:
    plugin_id: str
    section_id: str
    title: str
    fields: tuple[dict[str, Any], ...]
    actions: tuple[dict[str, Any], ...]
    load_handle: str | None
    save_handle: str | None
    action_handles: dict[str, str]
    order: float
    presentation: dict | None = None
    reason_code: str = "READY"
    descriptor_invalid: bool = False
    surface: tuple[str, str] | None = None
    collections: dict[str, SettingsCollection] = field(default_factory=dict)


def _validate_presentation(presentation: dict, bindings: dict, declared_action_ids: set[str]) -> None:
    requirements = {}
    if "visibleField" in presentation:
        requirements["visibleField"] = "boolean"
    if presentation["component"] == "connection-status":
        requirements.update(statusField="status", imageField="image", actionsField="data")
    for key, kind in requirements.items():
        field = bindings.get(presentation.get(key))
        if field is None or field["type"] != kind or not field["readonly"]:
            raise HostServiceError("SETTINGS_PRESENTATION_INVALID")
    if presentation["component"] == "record-table":
        required = {"itemsField": True, "valueField": False}
        if "inspectAction" in presentation:
            required.update({"requestField": False, "resultField": True})
            if presentation["inspectAction"] not in declared_action_ids:
                raise HostServiceError("SETTINGS_PRESENTATION_INVALID")
            if "statusAction" in presentation and presentation["statusAction"] not in declared_action_ids:
                raise HostServiceError("SETTINGS_PRESENTATION_INVALID")
        for key, readonly in required.items():
            field = bindings.get(presentation.get(key))
            if field is None or field["type"] != "data" or field["readonly"] != readonly:
                raise HostServiceError("SETTINGS_PRESENTATION_INVALID")
        columns = [settings_field(column) for column in presentation["columns"]]
        if len({column["key"] for column in columns}) != len(columns) or any(
            column["type"] not in {"readonly", "string", "boolean", "select"} for column in columns
        ):
            raise HostServiceError("SETTINGS_PRESENTATION_INVALID")
        presentation["columns"] = columns



def _parse_section(
    plugin_id: str, descriptor: Mapping[str, Any], raw_handles: object
) -> _SettingsRegistration:
    try:
        presentation = settings_ui.presentation(descriptor.get("presentation"))
    except ValueError as error:
        raise HostServiceError(str(error)) from error
    section_id = bounded_identifier(
        descriptor.get("sectionId"),
        "SETTINGS_DESCRIPTOR_INVALID",
        64,
    )
    title = descriptor.get("title")
    order = descriptor.get("order", 100.0)
    raw_fields = descriptor.get("fields", [])
    raw_actions = descriptor.get("actions", [])
    if (
        not isinstance(title, str)
        or not title
        or not isinstance(order, (int, float))
        or isinstance(order, bool)
        or not isinstance(raw_fields, list)
        or not isinstance(raw_actions, list)
    ):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    fields = []
    field_keys = set()
    descriptor_invalid = False
    for item in raw_fields:
        try:
            field = settings_field(item)
            if field["key"] in field_keys:
                raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
        except HostServiceError:
            descriptor_invalid = True
            continue
        fields.append(field)
        field_keys.add(field["key"])
    actions = []
    declared_action_ids = set()
    for item in raw_actions:
        try:
            action = settings_action(item)
            if "filePicker" in action:
                picker_field = next((field for field in fields if field["key"] == action["filePicker"]["field"]), None)
                if picker_field is None or picker_field["type"] != "string" or picker_field["readonly"]:
                    raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
            if action["actionId"] in declared_action_ids:
                raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
        except HostServiceError:
            descriptor_invalid = True
            continue
        actions.append(action)
        declared_action_ids.add(action["actionId"])
    valid_fields = [field for field in fields if set(field["actionIds"]).issubset(declared_action_ids)]
    descriptor_invalid |= len(valid_fields) != len(fields)
    fields = valid_fields
    bindings = {field["key"]: field for field in fields}
    if presentation:
        _validate_presentation(presentation, bindings, declared_action_ids)
    for field in fields:
        condition = field["enabledWhen"]
        if condition is not None and (
            condition["field"] not in bindings or condition["field"] == field["key"]
        ):
            field["readonly"] = True
            field["enabledWhen"] = None
            descriptor_invalid = True
    handles = mapping(raw_handles, "SETTINGS_CALLBACK_INVALID")
    if set(handles) != {"load", "save", "actions"}:
        raise HostServiceError("SETTINGS_CALLBACK_INVALID")
    load_handle = optional_callback_handle(handles.get("load"))
    save_handle = optional_callback_handle(handles.get("save"))
    raw_action_handles = mapping(
        handles.get("actions"),
        "SETTINGS_CALLBACK_INVALID",
    )
    if not declared_action_ids.issubset(raw_action_handles):
        raise HostServiceError("SETTINGS_CALLBACK_INVALID")
    action_handles = {
        action_id: callback_handle(raw_action_handles[action_id])
        for action_id in declared_action_ids
    }
    if any(not field["readonly"] for field in fields) and save_handle is None:
        raise HostServiceError("SETTINGS_CALLBACK_INVALID")

    return _SettingsRegistration(
        plugin_id=plugin_id,
        section_id=section_id,
        title=title,
        fields=tuple(fields),
        actions=tuple(actions),
        load_handle=load_handle,
        save_handle=save_handle,
        action_handles=action_handles,
        order=float(order),
        presentation=presentation,
        descriptor_invalid=descriptor_invalid,
    )


class SettingsHostService:
    def __init__(
        self,
        invoke_callback: Callable[..., Any],
    ) -> None:
        self._invoke_callback = invoke_callback
        self._registrations: dict[str, _SettingsRegistration] = {}
        self._ui_registrations: dict[str, tuple[str, dict]] = {}
        self._lock = threading.RLock()

    def call(self, method: str, args: Sequence[Any]) -> object:
        if method == "register" and len(args) == 3:
            return self._register(args[0], args[1], args[2])
        if method == "unregister" and len(args) == 1:
            return {"removed": self._unregister(validate_registration_id(args[0]))}
        raise HostServiceError("HOST_METHOD_INVALID")

    def _register(
        self,
        raw_plugin_id: object,
        raw_descriptor: object,
        raw_handles: object,
    ) -> dict[str, str]:
        plugin_id = bounded_identifier(raw_plugin_id, "PLUGIN_ID_INVALID", 64)
        descriptor = mapping(raw_descriptor, "SETTINGS_DESCRIPTOR_INVALID")
        if HOST_CALLER.get() and HOST_CALLER.get() != plugin_id:
            raise HostServiceError("SETTINGS_OWNER_INVALID")
        if descriptor.get("kind") in {"page", "placement"}:
            return self._register_ui(plugin_id, descriptor)
        registration = _parse_section(plugin_id, descriptor, raw_handles)
        with self._lock:
            if self._find_locked(plugin_id, registration.section_id) is not None:
                raise HostServiceError("SETTINGS_SECTION_CONFLICT")
            registration_id = new_registration_id(self._registrations)
            self._registrations[registration_id] = registration
        return {"registrationId": registration_id}

    def _register_ui(self, owner, raw):
        try:
            if raw["kind"] == "page":
                value = {"kind": "page", **settings_ui.page(owner, raw)}
            else:
                section = settings_ui.identifier(raw.get("sectionId"))
                value = {"kind": "placement", "sectionId": section, **settings_ui.placement(raw)}
        except ValueError as error:
            raise HostServiceError(str(error)) from error
        with self._lock:
            if value["kind"] == "placement":
                registration = self._find_locked(owner, value["sectionId"])
                if registration is None:
                    raise HostServiceError("SETTINGS_SECTION_INVALID")
                if registration.surface is not None:
                    raise HostServiceError("SETTINGS_SURFACE_CONFLICT")
            identity = "pageId" if value["kind"] == "page" else "sectionId"
            if any(p == owner and v["kind"] == value["kind"] and v[identity] == value[identity]
                   for p, v in self._ui_registrations.values()):
                raise HostServiceError("SETTINGS_UI_CONFLICT")
            registration_id = new_registration_id(self._ui_registrations)
            self._ui_registrations[registration_id] = (owner, value)
        return {"registrationId": registration_id}

    def pages_for_plugin(self, owner):
        with self._lock:
            return [dict(value) for plugin, value in self._ui_registrations.values()
                    if plugin == owner and value["kind"] == "page"]

    def _placement(self, registration):
        with self._lock:
            value = next((v for owner, v in self._ui_registrations.values()
                          if owner == registration.plugin_id and v["kind"] == "placement"
                          and v["sectionId"] == registration.section_id), None)
            if value is None:
                return None
            target_owner = value["pageId"].split(":", 1)[0]
            if target_owner == "host":
                available = value["region"] == "content"
            else:
                target = next((v for _, v in self._ui_registrations.values()
                               if v["kind"] == "page" and v["pageId"] == value["pageId"]), None)
                available = target is not None and (value["region"] in target["regions"] or
                            (target_owner == registration.plugin_id and value["region"] == "content"))
            return {**value, "available": available}

    def _unregister(self, registration_id: str) -> bool:
        with self._lock:
            ui = self._ui_registrations.get(registration_id)
            section = self._registrations.get(registration_id)
            owner = ui[0] if ui else section.plugin_id if section else None
            if owner and HOST_CALLER.get() and HOST_CALLER.get() != owner:
                raise HostServiceError("SETTINGS_OWNER_INVALID")
            if ui:
                del self._ui_registrations[registration_id]
                return True
            if section:
                self._ui_registrations = {key: value for key, value in self._ui_registrations.items()
                    if not (value[0] == section.plugin_id and value[1].get("sectionId") == section.section_id)}
            return self._registrations.pop(registration_id, None) is not None

    def register_surface(
        self,
        raw_plugin_id: object,
        raw_section_id: object,
        raw_surface: object,
    ) -> dict[str, str]:
        plugin_id = bounded_identifier(raw_plugin_id, "PLUGIN_ID_INVALID", 64)
        section_id = bounded_identifier(
            raw_section_id,
            "SETTINGS_SURFACE_INVALID",
            64,
        )
        surface = bounded_identifier(raw_surface, "SETTINGS_SURFACE_INVALID", 64)
        with self._lock:
            registration = self._find_locked(plugin_id, section_id)
            if registration is None:
                raise HostServiceError("SETTINGS_SECTION_INVALID")
            if any(owner == plugin_id and value["kind"] == "placement" and value["sectionId"] == section_id
                   for owner, value in self._ui_registrations.values()):
                raise HostServiceError("SETTINGS_SURFACE_CONFLICT")
            if surface == "about":
                referenced_actions = {
                    action_id
                    for field in registration.fields
                    for action_id in field["actionIds"]
                }
                declared_actions = {
                    action["actionId"] for action in registration.actions
                }
                if (
                    registration.load_handle is None
                    or registration.save_handle is not None
                    or not registration.fields
                    or any(
                        field["type"] != "resource" or not field["readonly"]
                        for field in registration.fields
                    )
                    or referenced_actions != declared_actions
                    or registration.collections
                ):
                    raise HostServiceError("SETTINGS_SURFACE_INVALID")
            if registration.surface is not None:
                raise HostServiceError("SETTINGS_SURFACE_CONFLICT")
            registration_id = new_registration_id({
                item.surface[0] for item in self._registrations.values() if item.surface is not None
            })
            registration.surface = (registration_id, surface)
        return {"registrationId": registration_id}

    def unregister_surface(self, registration_id: str) -> bool:
        with self._lock:
            for section in self._registrations.values():
                if section.surface is not None and section.surface[0] == registration_id:
                    section.surface = None
                    return True
            return False

    def register_collection(
        self,
        raw_plugin_id: object,
        raw_section_id: object,
        raw_descriptor: object,
        raw_handles: object,
    ) -> dict[str, str]:
        plugin_id = bounded_identifier(raw_plugin_id, "PLUGIN_ID_INVALID", 64)
        section_id = bounded_identifier(
            raw_section_id,
            "SETTINGS_COLLECTION_INVALID",
            64,
        )
        descriptor = settings_collection(raw_descriptor)
        collection = collection_with_handles(descriptor, raw_handles)
        with self._lock:
            section = self._find_locked(plugin_id, section_id)
            if section is None:
                raise HostServiceError("SETTINGS_SECTION_INVALID")
            if section.surface is not None and section.surface[1] == "about":
                raise HostServiceError("SETTINGS_COLLECTION_INVALID")
            if any(item.collection_id == collection.collection_id for item in section.collections.values()):
                raise HostServiceError("SETTINGS_COLLECTION_CONFLICT")
            registration_id = new_registration_id({
                key for item in self._registrations.values() for key in item.collections
            })
            section.collections[registration_id] = collection
        return {"registrationId": registration_id}

    def unregister_collection(self, registration_id: str) -> bool:
        with self._lock:
            for section in self._registrations.values():
                if section.collections.pop(registration_id, None) is not None:
                    return True
            return False

    def sections_for_plugin(self, plugin_id: str) -> list[dict[str, Any]]:
        with self._lock:
            registrations = sorted(
                (
                    registration
                    for registration in self._registrations.values()
                    if registration.plugin_id == plugin_id
                ),
                key=lambda item: (item.order, item.section_id),
            )
        return [self._section_snapshot(registration) for registration in registrations]

    def sections_for_surface(self, surface: str) -> list[dict[str, Any]]:
        if not isinstance(surface, str) or not IDENTIFIER.fullmatch(surface):
            raise HostServiceError("SETTINGS_SURFACE_INVALID")
        with self._lock:
            registrations = sorted(
                (
                    registration
                    for registration in self._registrations.values()
                    if registration.surface is not None and registration.surface[1] == surface
                ),
                key=lambda item: (item.order, item.plugin_id, item.section_id),
            )
        return [
            {"pluginId": registration.plugin_id, **self._section_snapshot(registration)}
            for registration in registrations
        ]

    def _section_snapshot(self, registration: _SettingsRegistration) -> dict[str, Any]:
        values: Mapping[str, Any] = {}
        diagnostics = {}
        reason_code = registration.reason_code
        if reason_code in {"READY", "SETTINGS_VALUE_INVALID"} and registration.descriptor_invalid:
            reason_code = "SETTINGS_DESCRIPTOR_INVALID"
        if registration.load_handle is not None:
            try:
                loaded = self._invoke_callback(
                    registration.load_handle,
                    "settings.load",
                )
                values = mapping(loaded, "SETTINGS_LOAD_FAILED")
            except Exception as error:
                reason_code = (
                    "PLUGIN_CONFIG_INVALID"
                    if getattr(error, "code", "") == "PLUGIN_CONFIG_INVALID"
                    else "SETTINGS_LOAD_FAILED"
                )
                values = {}
                diagnostics = exception_diagnostics(error, reason_code=reason_code, stage="settings.load")
                log_event("Plugin", "插件设置读取失败", {**diagnostics, "section_id": registration.section_id},
                          event="plugin.settings.load.failed", severity="error", plugin_id=registration.plugin_id)
        projected_values, invalid_value = settings_display_values(registration.fields, values)
        if invalid_value and reason_code == "READY":
            reason_code = "SETTINGS_VALUE_INVALID"
        fields = [
            {**spec, "value": projected_values[spec["key"]]}
            for spec in registration.fields
        ]
        actions = [dict(action) for action in registration.actions]
        with self._lock:
            surface = registration.surface[1] if registration.surface else None
            collections = list(registration.collections.values())
            instance_id = next((key for key, item in self._registrations.items() if item is registration), None)
        return {
            "sectionId": registration.section_id,
            "instanceId": instance_id,
            "presentation": registration.presentation,
            "placement": self._placement(registration),
            "order": registration.order,
            "title": registration.title,
            "surface": surface,
            "reasonCode": reason_code,
            **({"diagnostics": diagnostics} if diagnostics else {}),
            "fields": fields,
            "values": projected_values,
            "actions": actions,
            "collections": [
                public_collection(collection) for collection in collections
            ],
        }

    def collection(
        self,
        operation: str,
        plugin_id: str,
        section_id: str,
        collection_id: str,
        payload: Mapping[str, Any],
    ) -> object:
        with self._lock:
            registration = self._find_locked(plugin_id, section_id)
            if registration is None:
                raise HostServiceError("SETTINGS_COLLECTION_INVALID")
            collection = next(
                (item for item in registration.collections.values() if item.collection_id == collection_id),
                None,
            )
        if collection is None:
            raise HostServiceError("SETTINGS_COLLECTION_INVALID")
        if operation == "query":
            request = collection_query_request(collection, payload)
            result = self._invoke_callback(
                collection.query_handle,
                "settings.collection.query",
                request,
            )
            return collection_query_result(collection, result, request["limit"])
        if operation in {"create", "update"}:
            values = editable_settings_values(collection.fields, mapping(
                payload.get("values"),
                "SETTINGS_COLLECTION_VALUES_INVALID",
            ))
            if operation == "create":
                if set(payload) != {"values"} or collection.create_handle is None:
                    raise HostServiceError("SETTINGS_COLLECTION_OPERATION_UNAVAILABLE")
                if any(
                    field["required"]
                    and not field["readonly"]
                    and (
                        field["key"] not in values
                        or values[field["key"]] is None
                    )
                    for field in collection.fields
                ):
                    raise HostServiceError("SETTINGS_COLLECTION_VALUES_INVALID")
                result = self._invoke_callback(
                    collection.create_handle,
                    "settings.collection.create",
                    values,
                )
            else:
                if set(payload) != {"itemId", "values"} or collection.update_handle is None:
                    raise HostServiceError("SETTINGS_COLLECTION_OPERATION_UNAVAILABLE")
                item_id = collection_item_id(payload.get("itemId"))
                result = self._invoke_callback(
                    collection.update_handle,
                    "settings.collection.update",
                    item_id,
                    values,
                )
            result, state = self._collection_application_state(registration, result)
            item = collection_item(collection, result)
            return {**item, "applicationState": state} if state is not None else item
        if operation == "delete":
            if set(payload) != {"itemId"} or collection.delete_handle is None:
                raise HostServiceError("SETTINGS_COLLECTION_OPERATION_UNAVAILABLE")
            result = self._invoke_callback(
                collection.delete_handle,
                "settings.collection.delete",
                collection_item_id(payload.get("itemId")),
            )
            result, state = self._collection_application_state(registration, result)
            if not isinstance(result, Mapping) or set(result) != {"deleted"} or not isinstance(
                result.get("deleted"), bool
            ):
                raise HostServiceError("SETTINGS_COLLECTION_RESULT_INVALID")
            return {"deleted": result["deleted"], **({"applicationState": state} if state is not None else {})}
        raise HostServiceError("SETTINGS_COLLECTION_OPERATION_INVALID")

    def _record_application_state(self, registration: _SettingsRegistration, state: str) -> str:
        reason = {
            "applied": "READY",
            "restart_required": "CONFIG_RELOAD_REQUIRED",
            "error": "CONFIG_APPLY_FAILED",
        }[state]
        with self._lock:
            if registration in self._registrations.values():
                registration.reason_code = reason
        return reason

    def _collection_application_state(self, registration, result):
        if not isinstance(result, Mapping) or "applicationState" not in result:
            return result, None
        state = application_state(result)
        self._record_application_state(registration, state)
        return {key: value for key, value in result.items() if key != "applicationState"}, state

    def save(
        self,
        plugin_id: str,
        section_id: str,
        values: Mapping[str, Any],
    ) -> tuple[bool, object]:
        registration = self._find(plugin_id, section_id)
        if registration is None:
            return False, None
        editable = editable_settings_values(registration.fields, values)
        if registration.save_handle is None:
            raise HostServiceError("SETTINGS_SAVE_UNAVAILABLE")
        result = self._invoke_callback(
            registration.save_handle,
            "settings.save",
            editable,
        )
        try:
            state = application_state(result)
        except HostServiceError as error:
            # Keep only the returned shape, never settings or arbitrary values.
            has_state = isinstance(result, Mapping) and "applicationState" in result
            error.diagnostics = {
                "plugin_id": registration.plugin_id,
                "section_id": registration.section_id,
                "result_type": type(result).__name__,
                "has_application_state": has_state,
                "application_state_type": type(result["applicationState"]).__name__ if has_state else "missing",
            }
            raise
        reason_code = self._record_application_state(registration, state)
        return True, {
            "saved": True,
            "applicationState": state,
            "reasonCode": reason_code,
        }

    def action(
        self,
        plugin_id: str,
        section_id: str,
        action_id: str,
        values: Mapping[str, Any],
    ) -> tuple[bool, object]:
        registration = self._find(plugin_id, section_id)
        if registration is None:
            return False, None
        editable = editable_settings_values(registration.fields, values)
        handle = registration.action_handles.get(action_id)
        if handle is None:
            raise HostServiceError("SETTINGS_ACTION_INVALID")
        result = self._invoke_callback(handle, "settings.action", editable)
        if not isinstance(result, Mapping) or any(
            key not in {"values", "message", "applicationState"} for key in result
        ):
            raise HostServiceError("SETTINGS_ACTION_RESULT_INVALID")
        public = dict(result)
        state = application_state(public) if "applicationState" in public else None
        invalid_value = False
        if "values" in public:
            if not isinstance(public["values"], Mapping):
                raise HostServiceError("SETTINGS_ACTION_RESULT_INVALID")
            # Action values are a display patch, not another write request.
            # Omitted controls and plugin-private keys cannot invalidate an
            # already executed action; absent fields must not reset UI drafts.
            fields = [field for field in registration.fields if field["key"] in public["values"]]
            public["values"], invalid_value = settings_display_values(fields, public["values"])
        if "message" in public and (
            not isinstance(public["message"], str)
            or len(public["message"]) > 240
        ):
            raise HostServiceError("SETTINGS_ACTION_RESULT_INVALID")
        if not json_compatible(public):
            raise HostServiceError("SETTINGS_ACTION_RESULT_INVALID")
        if state is not None:
            self._record_application_state(registration, state)
        elif "values" in public:
            with self._lock:
                if registration in self._registrations.values() and registration.reason_code in {
                    "READY", "SETTINGS_VALUE_INVALID",
                }:
                    registration.reason_code = "SETTINGS_VALUE_INVALID" if invalid_value else "READY"
        return True, public

    def _find(self, plugin_id: str, section_id: str) -> _SettingsRegistration | None:
        with self._lock:
            return self._find_locked(plugin_id, section_id)

    def _find_locked(
        self,
        plugin_id: str,
        section_id: str,
    ) -> _SettingsRegistration | None:
        return next(
            (
                registration
                for registration in self._registrations.values()
                if registration.plugin_id == plugin_id
                and registration.section_id == section_id
            ),
            None,
        )

    def clear(self) -> None:
        with self._lock:
            self._registrations.clear()
            self._ui_registrations.clear()


class SettingsSurfaceV0HostService:
    def __init__(self, settings: SettingsHostService) -> None:
        self._settings = settings

    def call(self, method: str, args: Sequence[Any]) -> object:
        if method == "register" and len(args) == 3:
            return self._settings.register_surface(args[0], args[1], args[2])
        if method == "unregister" and len(args) == 1:
            return {
                "removed": self._settings.unregister_surface(
                    validate_registration_id(args[0])
                )
            }
        raise HostServiceError("HOST_METHOD_INVALID")


class SettingsCollectionV0HostService:
    def __init__(self, settings: SettingsHostService) -> None:
        self._settings = settings

    def call(self, method: str, args: Sequence[Any]) -> object:
        if method == "register" and len(args) == 4:
            return self._settings.register_collection(
                args[0],
                args[1],
                args[2],
                args[3],
            )
        if method == "unregister" and len(args) == 1:
            return {
                "removed": self._settings.unregister_collection(
                    validate_registration_id(args[0])
                )
            }
        raise HostServiceError("HOST_METHOD_INVALID")
