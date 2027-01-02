"""Plugin model catalog and model slot registrations."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from app.core.diagnostics import exception_diagnostics
from app.core.runtime_log import log_event
from app.plugins.host_services import HostServiceError

from .plugin_host_contract import (
    application_state,
    bounded_identifier,
    callback_handle,
    mapping,
    new_registration_id,
    validate_registration_id,
)


@dataclass(frozen=True)
class _ModelSlotRegistration:
    plugin_id: str
    slot_id: str
    label: str
    description: str
    model_kind: str
    required: bool
    order: float
    load_handle: str
    save_handle: str


class ModelSlotsHostService:
    def __init__(
        self,
        invoke_callback: Callable[..., Any],
        resolver: Callable[[Mapping[str, Any]], dict[str, object]] | None = None,
        active_resolver: Callable[[], dict[str, object]] | None = None,
    ) -> None:
        self._invoke_callback = invoke_callback
        self._resolver = resolver
        self._active_resolver = active_resolver
        self._registrations: dict[str, _ModelSlotRegistration] = {}
        self._providers: dict[str, tuple[str, str, str, str]] = {}
        self._lock = threading.RLock()

    def call(self, method: str, args: Sequence[Any]) -> object:
        if method == "active" and not args:
            if self._active_resolver is None:
                raise HostServiceError("MODEL_CATALOG_UNAVAILABLE")
            return self._active_resolver()
        if method == "catalog" and not args:
            return self.catalog()
        if method == "register_provider" and len(args) == 3:
            plugin_id = bounded_identifier(args[0], "PLUGIN_ID_INVALID", 64)
            descriptor = mapping(args[1], "MODEL_PROVIDER_INVALID")
            if set(descriptor) != {"serviceKey", "label"}:
                raise HostServiceError("MODEL_PROVIDER_INVALID")
            service_key = bounded_identifier(descriptor["serviceKey"], "MODEL_PROVIDER_INVALID", 200)
            label = descriptor["label"]
            if not isinstance(label, str) or not 1 <= len(label) <= 120:
                raise HostServiceError("MODEL_PROVIDER_INVALID")
            handle = callback_handle(args[2])
            with self._lock:
                if any(item[1] == service_key for item in self._providers.values()):
                    raise HostServiceError("MODEL_PROVIDER_CONFLICT")
                identity = new_registration_id(self._providers)
                self._providers[identity] = (plugin_id, service_key, label, handle)
            return {"registrationId": identity}
        if method == "unregister_provider" and len(args) == 1:
            with self._lock:
                return {"removed": self._providers.pop(validate_registration_id(args[0]), None) is not None}
        if method == "resolve" and len(args) == 1:
            if self._resolver is None:
                raise HostServiceError("MODEL_CATALOG_UNAVAILABLE")
            selection = _model_slot_selection(args[0])
            try:
                return self._resolver(selection)
            except Exception as error:
                code = str(error)
                raise HostServiceError(
                    code
                    if code in {"MODEL_SLOT_SELECTION_INVALID", "MODEL_REFERENCE_INVALID"}
                    else "MODEL_CATALOG_UNAVAILABLE"
                ) from error
        if method == "register" and len(args) == 3:
            return self._register(args[0], args[1], args[2])
        if method == "unregister" and len(args) == 1:
            registration_id = bounded_identifier(args[0], "MODEL_SLOT_REGISTRATION_INVALID", 200)
            with self._lock:
                return {"removed": self._registrations.pop(registration_id, None) is not None}
        raise HostServiceError("HOST_METHOD_INVALID")

    def _register(self, raw_plugin_id: object, raw_descriptor: object, raw_handles: object) -> dict[str, str]:
        plugin_id = bounded_identifier(raw_plugin_id, "PLUGIN_ID_INVALID", 64)
        descriptor = mapping(raw_descriptor, "MODEL_SLOT_DESCRIPTOR_INVALID")
        if set(descriptor) != {
            "slotId", "label", "description", "modelKind", "required", "order"
        }:
            raise HostServiceError("MODEL_SLOT_DESCRIPTOR_INVALID")
        slot_id = bounded_identifier(descriptor.get("slotId"), "MODEL_SLOT_DESCRIPTOR_INVALID", 64)
        label = descriptor.get("label")
        description = descriptor.get("description")
        model_kind = descriptor.get("modelKind")
        required = descriptor.get("required")
        order = descriptor.get("order")
        if (
            not isinstance(label, str) or not 1 <= len(label) <= 120
            or not isinstance(description, str)
            or model_kind != "chat_completion"
            or not isinstance(required, bool)
            or isinstance(order, bool) or not isinstance(order, (int, float))
        ):
            raise HostServiceError("MODEL_SLOT_DESCRIPTOR_INVALID")
        handles = mapping(raw_handles, "MODEL_SLOT_CALLBACK_INVALID")
        if set(handles) != {"load", "save"}:
            raise HostServiceError("MODEL_SLOT_CALLBACK_INVALID")
        load_handle = callback_handle(handles.get("load"))
        save_handle = callback_handle(handles.get("save"))
        registration = _ModelSlotRegistration(
            plugin_id=plugin_id,
            slot_id=slot_id,
            label=label,
            description=description,
            model_kind=model_kind,
            required=required,
            order=float(order),
            load_handle=load_handle,
            save_handle=save_handle,
        )
        identity = f"plugin:{plugin_id}:{slot_id}"
        with self._lock:
            if any(
                item.plugin_id == plugin_id and item.slot_id == slot_id
                for item in self._registrations.values()
            ):
                raise HostServiceError("MODEL_SLOT_CONFLICT")
            registration_id = new_registration_id(self._registrations)
            self._registrations[registration_id] = registration
        return {"registrationId": registration_id, "identity": identity}

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            registrations = sorted(
                self._registrations.values(),
                key=lambda item: (item.order, item.plugin_id, item.slot_id),
            )
        result: list[dict[str, Any]] = []
        for item in registrations:
            reason_code = "READY"
            diagnostics = {}
            try:
                selection = _model_slot_selection(
                    self._invoke_callback(item.load_handle, "model_slots.load")
                )
            except Exception as error:
                selection = {"serviceKey": "", "profileId": "", "modelId": ""}
                reason_code = "MODEL_SLOT_LOAD_FAILED"
                diagnostics = exception_diagnostics(error, reason_code=reason_code, stage="model_slots.load")
                log_event("Plugin", "模型选择读取失败", {**diagnostics, "slot_id": item.slot_id},
                          event="model.slot.load.failed", severity="error", plugin_id=item.plugin_id)
            result.append({
                "identity": f"plugin:{item.plugin_id}:{item.slot_id}",
                "ownerType": "plugin",
                "ownerId": item.plugin_id,
                "slotId": item.slot_id,
                "label": item.label,
                "description": item.description,
                "modelKind": item.model_kind,
                "required": item.required,
                "order": item.order,
                "selection": selection,
                "reasonCode": reason_code,
                **({"diagnostics": diagnostics} if diagnostics else {}),
            })
        return result

    def save(self, identity: str, raw_selection: Mapping[str, Any]) -> object:
        selection = _model_slot_selection(raw_selection)
        with self._lock:
            registration = next(
                (
                    item for item in self._registrations.values()
                    if f"plugin:{item.plugin_id}:{item.slot_id}" == identity
                ),
                None,
            )
        if registration is None:
            raise HostServiceError("MODEL_SLOT_UNAVAILABLE")
        result = self._invoke_callback(
            registration.save_handle,
            "model_slots.save",
            selection,
        )
        application_state(result)
        return result

    def clear(self) -> None:
        with self._lock:
            self._registrations.clear()
            self._providers.clear()

    def catalog(self) -> list[dict[str, Any]]:
        with self._lock:
            providers = list(self._providers.values())
        result = []
        for plugin_id, service_key, label, callback in providers:
            try:
                profiles = self._invoke_callback(callback, "model_slots.catalog")
                if not isinstance(profiles, list):
                    raise HostServiceError("MODEL_CATALOG_INVALID")
                public = []
                for profile in profiles:
                    profile = mapping(profile, "MODEL_CATALOG_INVALID")
                    profile_id = bounded_identifier(profile.get("profileId"), "MODEL_CATALOG_INVALID", 64)
                    models = profile.get("models", [])
                    if not isinstance(models, list):
                        raise HostServiceError("MODEL_CATALOG_INVALID")
                    public.append({"profileId": profile_id, "label": str(profile.get("label", profile_id))[:120],
                                   "models": [{"modelId": str(model["modelId"])[:256], "label": str(model.get("label", model["modelId"]))[:256]}
                                              for model in models if isinstance(model, Mapping) and isinstance(model.get("modelId"), str)]})
                result.append({"serviceKey": service_key, "pluginId": plugin_id, "label": label, "profiles": public, "reasonCode": "READY"})
            except Exception as error:
                diagnostics = exception_diagnostics(error, reason_code="MODEL_CATALOG_UNAVAILABLE", stage="model_slots.catalog")
                log_event("Plugin", "模型目录读取失败", {**diagnostics, "service_key": service_key},
                          event="model.catalog.failed", severity="error", plugin_id=plugin_id)
                result.append({"serviceKey": service_key, "pluginId": plugin_id, "label": label, "profiles": [], "reasonCode": "MODEL_CATALOG_UNAVAILABLE",
                               "diagnostics": diagnostics})
        return result


def _model_slot_selection(value: object) -> dict[str, str]:
    from app.config.model_references import model_reference

    try:
        return model_reference(value)
    except ValueError as error:
        raise HostServiceError("MODEL_SLOT_SELECTION_INVALID") from error
