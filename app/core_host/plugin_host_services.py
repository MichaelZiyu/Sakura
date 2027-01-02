"""Core-owned implementations of Plugin API v4 Host Services."""

from __future__ import annotations

import json
import math
import re
import secrets
import shutil
import threading
from copy import deepcopy
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from app.core.runtime_log import log_message
from app.plugin_sdk.sakura_context import ContextFragment
from app.plugin_sdk.sakura_tools import Tool
from app.plugins.host_services import (
    HOST_ARTIFACTS_SERVICE,
    HOST_CALLER,
    HOST_CALLER_LOG_METADATA,
    HOST_CALLER_SCOPE,
    HOST_CHARACTER_SERVICE,
    HOST_COMPOSER_TOOLS_V0_SERVICE,
    HOST_CONTEXT_SERVICE,
    HOST_DIAGNOSTICS_SERVICE,
    HOST_HOOKS_SERVICE,
    HOST_LOGGING_SERVICE,
    HOST_MODEL_SLOTS_SERVICE,
    HOST_SETTINGS_COLLECTION_V0_SERVICE,
    HOST_SETTINGS_SERVICE,
    HOST_SETTINGS_SURFACE_V0_SERVICE,
    HOST_STORAGE_SERVICE,
    HOST_TIMELINE_SERVICE,
    HOST_TOOLS_SERVICE,
    HOST_USAGE_SERVICE,
    HostServiceError,
)
from app.storage.timeline import TimelineEntry

from .model_slots_host import ModelSlotsHostService
from .plugin_hooks import HookHostService
from .plugin_host_contract import (
    IDENTIFIER,
    bounded_identifier,
    callback_handle,
    mapping,
    new_registration_id,
    validate_registration_id,
)
from .settings_host import (
    SettingsCollectionV0HostService,
    SettingsHostService,
    SettingsSurfaceV0HostService,
)


_TIMELINE_RESPONSE_ENTRY_BYTES = 700 * 1024
_TOOL_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_COMPOSER_TOOL_PUBLIC_ID = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}:[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"
)
_COMPOSER_TOOL_ICONS = frozenset(
    {"camera", "folder", "globe", "link", "note", "settings", "sparkles", "terminal"}
)


class _DiagnosticsHostService:
    """Compatibility adapter for plugins using the original diagnostic API."""

    def call(self, method: str, args: Sequence[Any]) -> object:
        if method != "emit" or len(args) != 2:
            raise HostServiceError("HOST_METHOD_INVALID")
        descriptor = mapping(args[1], "DIAGNOSTIC_DESCRIPTOR_INVALID")
        event = descriptor.get("event")
        attributes = descriptor.get("attributes")
        if not isinstance(event, str) or not event.strip() or not isinstance(attributes, Mapping):
            raise HostServiceError("DIAGNOSTIC_DESCRIPTOR_INVALID")
        # Identity, redaction, size limits and persistence all use the logger.
        # args[0] is retained for wire compatibility; the caller owns identity.
        return _LoggingHostService().call("emit", [[{
            "severity": descriptor.get("severity"),
            "message": event,
            "fields": {"event": event, **attributes},
        }], 0])


class _LoggingHostService:
    def call(self, method: str, args: Sequence[Any]) -> object:
        plugin_id = HOST_CALLER.get()
        if plugin_id is None:
            raise HostServiceError("LOG_CALLER_REQUIRED")
        if method != "emit" or len(args) != 2:
            raise HostServiceError("HOST_METHOD_INVALID")
        plugin_name, provides = HOST_CALLER_LOG_METADATA.get()
        channel = "tts" if any(key == "sakura.tts" or key.startswith("sakura.tts.provider.") for key in provides) else "plugin"
        batch, dropped = args
        if (not isinstance(batch, list) or not 1 <= len(batch) <= 8
                or type(dropped) is not int or not 0 <= dropped <= 2**63 - 1):
            raise HostServiceError("LOG_PAYLOAD_INVALID")
        if dropped:
            log_message("warning", "插件日志发送拥塞或中断，部分记录已丢弃",
                fields={"dropped_count": dropped}, component=channel, plugin_id=plugin_id, plugin_name=plugin_name or None)
        for item in batch:
            if not isinstance(item, Mapping):
                continue
            fields = item.get("fields") or {}
            if isinstance(fields, Mapping) and fields.get("event") == "model.call.metric":
                from app.core_host.runtime_logging import submit_telemetry_model_call
                submit_telemetry_model_call(fields.get("modelCall", {}))
                # Metric fields never enter the free-form log or breadcrumbs,
                # including rejected payloads supplied by a plugin.
                continue
            log_message(item.get("severity", "info"), item.get("message", ""), fields=fields,
                component=channel, plugin_id=plugin_id, plugin_name=plugin_name or None)
        # Core owns downstream loss accounting; the SDK counts transport loss only.
        return {"accepted": True}


class _UsageHostService:
    def __init__(self, store):
        self.store = store

    def call(self, method, args):
        from app.plugin_sdk.sakura_usage import CATEGORIES
        if method == "describe" and not args:
            return {"categories": [{"id": key, "label": label} for key, label in CATEGORIES.items()]}
        if method != "record" or len(args) != 1:
            raise HostServiceError("HOST_METHOD_INVALID")
        plugin_id = HOST_CALLER.get()
        if plugin_id is None:
            raise HostServiceError("USAGE_CALLER_REQUIRED")
        return self.store.record(mapping(args[0], "USAGE_RECORD_INVALID"),
                                 plugin_id=plugin_id, plugin_name=HOST_CALLER_LOG_METADATA.get()[0])


class _TimelineHostService:
    def __init__(
        self,
        store: object,
        current_character_id: Callable[[], str | None],
        assistant_identity: Callable[[], Mapping[str, str]] | None = None,
    ) -> None:
        self._store = store
        self._current_character_id = current_character_id
        self._assistant_identity = assistant_identity

    def _read_turn_page(self, request: Mapping[str, Any]) -> object:
        from datetime import datetime

        page = self._store.read_turn_page(
            request.get("characterId") or self._current_character_id(),
            category=request.get("category"), limit=request.get("limit", 16),
            before_cursor=request.get("beforeCursor"), snapshot_cursor=request.get("snapshotCursor"),
            chat_byte_budget=request.get("chatByteBudget"),
            observation_since=datetime.fromisoformat(request["observationSince"]),
            proactive_since=datetime.fromisoformat(request["proactiveSince"]),
        )
        return {"turns": [[{**_timeline_entry_mapping(entry), "sequence": entry.seq} for entry in turn]
                          for turn in page.turns],
                **({"minChatBytes": page.min_chat_bytes} if page.min_chat_bytes is not None else {}),
                **({"minPairSizes": page.min_pair_sizes} if page.min_pair_sizes is not None else {}),
                "nextCursor": page.next_cursor, "snapshotCursor": page.snapshot_cursor}

    def call(self, method: str, args: Sequence[Any]) -> object:
        if method == "read_turn_page" and len(args) == 1:
            # Only the bound Assistant can page a frozen conversation across a character switch.
            if HOST_CALLER.get() is not None:
                caller = {"providerId": HOST_CALLER.get(), "scopeId": HOST_CALLER_SCOPE.get()}
                if self._assistant_identity is None or caller != self._assistant_identity():
                    raise HostServiceError("TIMELINE_HISTORY_UNAVAILABLE")
            try:
                request = mapping(args[0], "TIMELINE_ARGUMENTS_INVALID")
                return self._read_turn_page(request)
            except HostServiceError:
                raise
            except Exception as exc:
                code = str(exc)
                raise HostServiceError(code if code.startswith("TIMELINE_") else "TIMELINE_READ_FAILED") from exc
        character_id = self._current_character_id()
        if not isinstance(character_id, str) or not character_id:
            raise HostServiceError("TIMELINE_CHARACTER_UNAVAILABLE")
        try:
            if method == "latest_cursor" and not args:
                return {"cursor": getattr(self._store, "latest_cursor")(character_id)}
            if method == "get_entry" and len(args) == 1:
                from app.storage.timeline import MAX_ID_CHARS

                request = mapping(args[0], "TIMELINE_ARGUMENTS_INVALID")
                entry_id = request.get("entryId")
                if (set(request) != {"entryId"} or not isinstance(entry_id, str)
                        or not entry_id.strip() or len(entry_id) > MAX_ID_CHARS):
                    raise HostServiceError("TIMELINE_ARGUMENTS_INVALID")
                entry = self._store.get_entry(character_id, entry_id)
                return {"entry": _timeline_entry_mapping(entry) if entry is not None else None}
            if method == "read_recent" and len(args) == 1:
                request = mapping(args[0], "TIMELINE_ARGUMENTS_INVALID")
                if set(request) != {"limit"}:
                    raise HostServiceError("TIMELINE_ARGUMENTS_INVALID")
                entries, cursor = getattr(self._store, "read_recent")(
                    character_id,
                    request["limit"],
                    max_bytes=_TIMELINE_RESPONSE_ENTRY_BYTES,
                )
                return {
                    "entries": [_timeline_entry_mapping(entry) for entry in entries],
                    "cursor": cursor,
                }
            if method == "read_since" and len(args) == 1:
                request = mapping(args[0], "TIMELINE_ARGUMENTS_INVALID")
                if set(request) != {"cursor", "limit"}:
                    raise HostServiceError("TIMELINE_ARGUMENTS_INVALID")
                entries, cursor, has_more = getattr(self._store, "read_since")(
                    character_id,
                    request["cursor"],
                    request["limit"],
                    max_bytes=_TIMELINE_RESPONSE_ENTRY_BYTES,
                )
                return {
                    "entries": [_timeline_entry_mapping(entry) for entry in entries],
                    "nextCursor": cursor,
                    "hasMore": has_more,
                }
        except HostServiceError:
            raise
        except Exception as exc:
            code = str(exc)
            if code in {
                "TIMELINE_CURSOR_INVALID",
                "TIMELINE_LIMIT_INVALID",
                "TIMELINE_NOT_ACTIVATED",
                "TIMELINE_DATABASE_INVALID",
            }:
                raise HostServiceError(code) from exc
            raise HostServiceError("TIMELINE_READ_FAILED") from exc
        raise HostServiceError("HOST_METHOD_UNAVAILABLE")


@dataclass(frozen=True)
class _ArtifactDelivery:
    sender: tuple[str, str]
    receiver: tuple[str, str]
    operation_id: str


class _ArtifactsHostService:
    def __init__(self, store: object, commit_scope: Callable[..., Any] | None = None) -> None:
        self._store = store
        self._commit_scope = commit_scope
        self._received: dict[str, tuple[str, str]] = {}
        self._deliveries: dict[str, _ArtifactDelivery] = {}
        self._speech_exports: set[str] = set()
        self._revoked_speech: set[str] = set()
        self._received_lock = threading.RLock()

    def call(self, method: str, args: Sequence[Any]) -> object:
        try:
            if method == "deliver" and len(args) == 3:
                return self._deliver(args[0], args[1], args[2])
            if method == "release_delivered" and len(args) == 2:
                with self._received_lock:
                    delivery = self._deliveries.get(args[0]) if isinstance(args[0], str) else None
                    if delivery is None:
                        return {"released": False}
                    if (delivery.sender != (HOST_CALLER.get(), HOST_CALLER_SCOPE.get())
                            or delivery.operation_id != args[1]):
                        raise HostServiceError("ARTIFACT_NOT_FOUND")
                    return {"released": self._release_owned(delivery.receiver[0], args[0])}
            if method == "resolve" and len(args) == 1:
                with self._received_lock:
                    artifact = self._resolve_received(str(args[0]))
                    result = {"artifactId": artifact.artifact_id, "path": str(artifact.path),
                              "mediaType": artifact.media_type, "byteLength": artifact.byte_length}
                    delivery = self._deliveries.get(artifact.artifact_id)
                    if delivery is not None:
                        result["delivery"] = {"senderId": delivery.sender[0], "senderScope": delivery.sender[1],
                                              "operationId": delivery.operation_id}
                    return result
            if method == "release_received" and len(args) == 1:
                with self._received_lock:
                    self._resolve_received(str(args[0]), releasing=True)
                    return {"released": self.release_committed(str(args[0]))}
            if method == "allocate" and len(args) == 2:
                return getattr(self._store, "allocate")(
                    bounded_identifier(args[0], "PLUGIN_ID_INVALID", 64),
                    mapping(args[1], "ARTIFACT_DESCRIPTOR_INVALID"),
                )
            if method == "commit" and len(args) == 2:
                return getattr(self._store, "commit")(
                    bounded_identifier(args[0], "PLUGIN_ID_INVALID", 64),
                    bounded_identifier(args[1], "ARTIFACT_NOT_FOUND", 200),
                )
            if method == "release" and len(args) == 2:
                return {
                    "released": self._release_owned(
                        bounded_identifier(args[0], "PLUGIN_ID_INVALID", 64),
                        bounded_identifier(args[1], "ARTIFACT_NOT_FOUND", 200),
                    )
                }
        except Exception as error:
            code = getattr(error, "code", "ARTIFACT_OPERATION_FAILED")
            raise HostServiceError(code if isinstance(code, str) else "ARTIFACT_OPERATION_FAILED") from error
        raise HostServiceError("HOST_METHOD_INVALID")

    def _deliver(self, raw_id, raw_receiver, raw_operation):
        artifact_id = bounded_identifier(raw_id, "ARTIFACT_NOT_FOUND", 200)
        receiver = mapping(raw_receiver, "ARTIFACT_RECEIVER_INVALID")
        if set(receiver) != {"providerId", "scopeId"}:
            raise HostServiceError("ARTIFACT_RECEIVER_INVALID")
        receiver_id = bounded_identifier(receiver["providerId"], "ARTIFACT_RECEIVER_INVALID", 64)
        receiver_scope = bounded_identifier(receiver["scopeId"], "ARTIFACT_RECEIVER_INVALID", 200)
        operation_id = bounded_identifier(raw_operation, "ARTIFACT_OPERATION_INVALID", 200)
        sender, sender_scope = HOST_CALLER.get(), HOST_CALLER_SCOPE.get()
        if not sender or not sender_scope or self._commit_scope is None:
            raise HostServiceError("ARTIFACT_SENDER_INVALID")

        def accept():
            with self._received_lock:
                artifact = self._resolve_received(artifact_id)
                if artifact_id in self._deliveries:
                    raise HostServiceError("ARTIFACT_ALREADY_DELIVERED")
                self._store.transfer_committed(sender, artifact_id, receiver_id)
                self._received[artifact_id] = (receiver_id, receiver_scope)
                self._deliveries[artifact_id] = _ArtifactDelivery(
                    (sender, sender_scope), (receiver_id, receiver_scope), operation_id,
                )
                return {"artifactId": artifact_id, "mediaType": artifact.media_type,
                        "byteLength": artifact.byte_length}

        return self._commit_scope(sender, sender_scope,
            lambda: self._commit_scope(receiver_id, receiver_scope, accept))

    def _release_owned(self, plugin_id: str, artifact_id: str) -> bool:
        with self._received_lock:
            released = self._store.release(plugin_id, artifact_id)
            if released:
                self._received.pop(artifact_id, None)
                self._deliveries.pop(artifact_id, None)
                self._speech_exports.discard(artifact_id)
                self._revoked_speech.discard(artifact_id)
            return released

    def _resolve_received(self, artifact_id, *, releasing=False):
        with self._received_lock:
            if artifact_id in self._revoked_speech and not releasing:
                raise HostServiceError("ARTIFACT_NOT_FOUND")
            artifact = self.resolve_committed(artifact_id)
            caller = HOST_CALLER.get()
            received = self._received.get(artifact_id)
            if (artifact.plugin_id != caller or received is not None and
                    received != (caller, HOST_CALLER_SCOPE.get())):
                raise HostServiceError("ARTIFACT_NOT_FOUND")
            return artifact

    def create_json(self, plugin_id, value):
        return self.create_bytes(plugin_id, json.dumps(value, ensure_ascii=False).encode(), "application/json", ".json")

    def create_bytes(self, plugin_id, data, media_type, suffix):
        allocation = self._store.allocate(plugin_id, {"mediaType": media_type, "suffix": suffix})
        try:
            Path(allocation["path"]).write_bytes(data)
            return self._store.commit(plugin_id, allocation["artifactId"])
        except BaseException:
            self._store.release(plugin_id, allocation["artifactId"])
            raise

    def export_speech(self, owner: tuple[str, str], recording) -> dict[str, Any]:
        """Grant a copy of a retained recording to one authenticated process."""
        # Copy while scope cleanup is excluded, without holding the runtime lock.
        # The final small grant then uses the same runtime -> artifact lock order
        # as other Host deliveries. A departed scope cannot receive the result.
        with self._received_lock:
            allocation = self._store.allocate(owner[0], {"mediaType": recording.media_type, "suffix": ".wav"})
            artifact_id = allocation["artifactId"]
            try:
                shutil.copyfile(recording.audio_path, allocation["path"])
                descriptor = self._store.commit(owner[0], artifact_id)
            except BaseException:
                self._store.release(owner[0], artifact_id)
                raise
        def grant():
            with self._received_lock:
                self._received[artifact_id] = owner
                self._speech_exports.add(artifact_id)
                return descriptor
        try:
            return self._commit_scope(*owner, grant)
        except BaseException:
            with self._received_lock:
                self._store.release(owner[0], artifact_id)
            raise

    def release_speech(self, artifact_id: str) -> None:
        with self._received_lock:
            if artifact_id in self._speech_exports:
                owner = self._received[artifact_id]
                self._release_owned(owner[0], artifact_id)

    def revoke_speech(self, plugin_id: str | None = None) -> None:
        with self._received_lock:
            for artifact_id in tuple(self._speech_exports):
                if plugin_id is None or self._received[artifact_id][0] == plugin_id:
                    # An already issued path may still be read by the process.
                    # Deny new reads; explicit release or scope-stop deletes it.
                    self._revoked_speech.add(artifact_id)

    def clear(self) -> None:
        with self._received_lock:
            self._received.clear()
            self._deliveries.clear()
            self._speech_exports.clear()
            self._revoked_speech.clear()
            getattr(self._store, "clear")()

    def revoke_scope(self, plugin_id: str) -> None:
        with self._received_lock:
            for artifact_id, delivery in list(self._deliveries.items()):
                if plugin_id in {delivery.sender[0], delivery.receiver[0]}:
                    self._release_owned(delivery.receiver[0], artifact_id)
            self._received = {artifact_id: identity for artifact_id, identity in self._received.items()
                              if identity[0] != plugin_id}
            self._speech_exports.intersection_update(self._received)
            self._revoked_speech.intersection_update(self._received)
            getattr(self._store, "release_plugin")(plugin_id)

    def resolve_committed(self, artifact_id: str) -> object:
        return getattr(self._store, "resolve_committed_by_id")(artifact_id)

    def release_committed(self, artifact_id: str) -> bool:
        with self._received_lock:
            self._received.pop(artifact_id, None)
            self._deliveries.pop(artifact_id, None)
            self._speech_exports.discard(artifact_id)
            self._revoked_speech.discard(artifact_id)
            artifact = self.resolve_committed(artifact_id)
            return bool(
                getattr(self._store, "release")(
                    getattr(artifact, "plugin_id"), artifact_id,
                )
            )

    def consume_tool_result(self, value: object, *, source_plugin_id: str | None = None) -> object:
        """Resolve one explicit tool artifact envelope without crossing it back over RPC."""

        if not isinstance(value, Mapping) or set(value) != {"content", "artifact"}:
            return value
        descriptor = mapping(value.get("artifact"), "TOOL_ARTIFACT_INVALID")
        artifact_id = descriptor.get("artifactId")
        if not isinstance(artifact_id, str):
            raise HostServiceError("TOOL_ARTIFACT_INVALID")
        cleanup_owner = None
        try:
            artifact = self.resolve_committed(artifact_id)
            if source_plugin_id is not None and artifact.plugin_id != source_plugin_id:
                raise HostServiceError("TOOL_ARTIFACT_INVALID")
            cleanup_owner = artifact.plugin_id
            media_type = getattr(artifact, "media_type", "")
            byte_length = getattr(artifact, "byte_length", -1)
            if (
                set(descriptor) != {"artifactId", "mediaType", "byteLength"}
                or descriptor.get("mediaType") != media_type
                or descriptor.get("byteLength") != byte_length
                or not isinstance(media_type, str)
                or not media_type.startswith("image/")
            ):
                raise HostServiceError("TOOL_ARTIFACT_INVALID")
            receiver_id, scope_id = HOST_CALLER.get(), HOST_CALLER_SCOPE.get()
            if receiver_id not in {None, "sakura.core"}:
                def accept():
                    nonlocal cleanup_owner
                    with self._received_lock:
                        self._store.transfer_committed(artifact.plugin_id, artifact_id, receiver_id)
                        cleanup_owner = receiver_id
                        self._received[artifact_id] = (receiver_id, scope_id)

                if not scope_id or self._commit_scope is None:
                    raise HostServiceError("ARTIFACT_RECEIVER_INVALID")
                self._commit_scope(receiver_id, scope_id, accept)
            return {"content": value.get("content"), "artifact": {
                "artifactId": artifact_id, "mediaType": media_type, "byteLength": byte_length,
            }}
        except Exception as error:
            # Invalid descriptors and late callbacks both relinquish their
            # original file; never delete an artifact another consumer owns.
            if cleanup_owner is not None:
                try:
                    self._release_owned(cleanup_owner, artifact_id)
                except Exception as cleanup_error:
                    if getattr(cleanup_error, "code", "") != "ARTIFACT_NOT_FOUND":
                        raise cleanup_error from error
            if isinstance(error, HostServiceError):
                raise
            raise HostServiceError("TOOL_ARTIFACT_INVALID") from error

    @property
    def count(self) -> int:
        return int(getattr(self._store, "count", 0))


class _CharacterHostService:
    def __init__(self, store: object) -> None:
        self._store = store
        self._workspaces = {}
        self._workspace_lock = threading.Lock()

    def grant_visual_workspace(self, plugin_id, package_dir):
        token = "studio-" + secrets.token_hex(16)
        with self._workspace_lock:
            self._workspaces[token] = (plugin_id, Path(package_dir).resolve(strict=True))
        return token

    def revoke_visual_workspace(self, token):
        with self._workspace_lock:
            self._workspaces.pop(token, None)

    def clear(self) -> None:
        with self._workspace_lock:
            self._workspaces.clear()

    def call(self, method: str, args: Sequence[Any]) -> object:
        try:
            if method in {"list", "presentation"} and not args:
                return getattr(self._store, method)()
            if method == "current" and len(args) == 1:
                return getattr(self._store, "current")(
                    bounded_identifier(args[0], "PLUGIN_ID_INVALID", 64),
                )
            if method == "get" and len(args) == 2:
                return getattr(self._store, "get")(
                    bounded_identifier(args[0], "PLUGIN_ID_INVALID", 64),
                    bounded_identifier(args[1], "CHARACTER_NOT_FOUND", 128),
                )
            if method in {"update", "declare_resources"} and len(args) == 3:
                if method == "declare_resources" and HOST_CALLER.get() not in {None, args[0]}:
                    raise HostServiceError("CHARACTER_RESOURCE_OWNER_INVALID")
                return getattr(self._store, method)(
                    bounded_identifier(args[0], "PLUGIN_ID_INVALID", 64),
                    bounded_identifier(args[1], "CHARACTER_NOT_FOUND", 128),
                    mapping(args[2], "CHARACTER_EXTENSION_INVALID"),
                )
            if method == "resolve_resource" and len(args) == 3:
                bounded_identifier(args[0], "PLUGIN_ID_INVALID", 64)
                with self._workspace_lock:
                    workspace = self._workspaces.get(args[1])
                if workspace is not None:
                    from app.plugins.visuals import relative_resource_path, resolve_resource_path
                    if workspace[0] != args[0]:
                        raise HostServiceError("VISUAL_WORKSPACE_DENIED")
                    return str(resolve_resource_path(workspace[1], relative_resource_path(args[2])))
                return getattr(self._store, "resolve_resource")(
                    bounded_identifier(args[1], "CHARACTER_NOT_FOUND", 128),
                    args[2],
                )
        except Exception as error:
            code = getattr(error, "code", "CHARACTER_OPERATION_FAILED")
            raise HostServiceError(code if isinstance(code, str) else "CHARACTER_OPERATION_FAILED", str(error)) from error
        raise HostServiceError("HOST_METHOD_INVALID")


class _StorageHostService:
    """Resolve explicitly shared user-data directories without plugin-ID branches."""

    def __init__(self, user_root: Path) -> None:
        self._data_root = Path(user_root) / "data"

    def call(self, method: str, args: Sequence[Any]) -> object:
        if method != "resolve" or len(args) != 2:
            raise HostServiceError("HOST_METHOD_INVALID")
        bounded_identifier(args[0], "PLUGIN_ID_INVALID", 64)
        descriptor = mapping(args[1], "STORAGE_DESCRIPTOR_INVALID")
        if set(descriptor) != {"scope", "name"}:
            raise HostServiceError("STORAGE_DESCRIPTOR_INVALID")
        scope = descriptor.get("scope")
        name = bounded_identifier(
            descriptor.get("name"),
            "STORAGE_DESCRIPTOR_INVALID",
            64,
        )
        if scope == "data":
            parent = self._data_root
        elif scope == "cache":
            parent = self._data_root / "cache"
        elif scope == "tts":
            parent = self._data_root.parent / "tts"
        else:
            raise HostServiceError("STORAGE_DESCRIPTOR_INVALID")
        path = (parent / name).resolve(strict=False)
        try:
            path.relative_to(parent.resolve(strict=False))
        except ValueError as error:
            raise HostServiceError("STORAGE_DESCRIPTOR_INVALID") from error
        return {"scope": scope, "name": name, "path": str(path)}


@dataclass
class _ToolRegistration:
    name: str
    tool: Tool


class _ToolsHostService:
    def __init__(
        self,
        tool_registry: object,
        invoke_callback: Callable[..., Any],
        consume_result: Callable[..., object] | None = None,
        hooks: HookHostService | None = None,
    ) -> None:
        self._tool_registry = tool_registry
        self._invoke_callback = invoke_callback
        self._consume_result = consume_result or (lambda value, **_kwargs: value)
        self._hooks = hooks
        self._registrations: dict[str, _ToolRegistration] = {}

    def call(self, method: str, args: Sequence[Any]) -> object:
        if method == "catalog" and not args:
            return [{"registrationId": tool.registration_id, "name": tool.name,
                     "description": tool.description, "parameters": tool.parameters,
                     "group": tool.group, "risk": tool.risk, "capability": tool.capability,
                     "source": tool.source, "timeoutSeconds": None}
                    for tool in self._tool_registry.all()]
        if method == "execute" and len(args) == 3:
            registration_id, name, arguments = args
            tool = self._tool_registry.get(name)
            if tool is None or tool.registration_id != registration_id:
                raise HostServiceError("TOOL_REGISTRATION_EXPIRED")
            # Execute the captured object; a concurrent same-name replacement cannot be substituted.
            metadata = {"toolName": name, "callerId": HOST_CALLER.get()}
            if self._hooks is not None:
                from app.plugin_sdk.sakura_hooks import HookError
                try:
                    arguments = self._hooks.run("tool.before_execute", {"arguments": dict(arguments)}, metadata)["arguments"]
                except HookError as error:
                    if error.code != "HOOK_ABORTED":
                        raise
                    return {"tool_name": name, "success": False, "content": "",
                            "error": str(error), "reason_code": error.code}
                if self._tool_registry.get(name) is not tool:
                    raise HostServiceError("TOOL_REGISTRATION_EXPIRED")
            result = self._tool_registry.execute(name, dict(arguments), expected=tool).to_dict()
            if self._hooks is not None:
                result["content"] = self._hooks.run("tool.after_execute", {"content": result["content"]},
                    {**metadata, "success": result["success"], "error": result.get("error", "")})["content"]
            return result
        if method == "register" and len(args) == 2:
            return self._register(args[0], args[1])
        if method == "unregister" and len(args) == 1:
            return {"removed": self._unregister(validate_registration_id(args[0]))}
        raise HostServiceError("HOST_METHOD_INVALID")

    def _register(self, raw_descriptor: object, raw_handle: object) -> dict[str, str]:
        descriptor = mapping(raw_descriptor, "TOOL_DESCRIPTOR_INVALID")
        handle = callback_handle(raw_handle)
        name = descriptor.get("name")
        description = descriptor.get("description")
        parameters = descriptor.get("parameters", {})
        if (
            not isinstance(name, str)
            or not _TOOL_NAME.fullmatch(name)
            or not isinstance(description, str)
            or not description

            or not isinstance(parameters, Mapping)
        ):
            raise HostServiceError("TOOL_DESCRIPTOR_INVALID")
        if getattr(self._tool_registry, "get")(name) is not None:
            raise HostServiceError("TOOL_NAME_CONFLICT")
        group = descriptor.get("group", "plugin")
        risk = descriptor.get("risk", "low")
        capability = descriptor.get("capability")
        if not isinstance(group, str) or not group or len(group) > 64:
            raise HostServiceError("TOOL_DESCRIPTOR_INVALID")
        if risk not in {"low", "medium", "high"}:
            raise HostServiceError("TOOL_DESCRIPTOR_INVALID")
        if capability is not None and (
            not isinstance(capability, str) or len(capability) > 64
        ):
            raise HostServiceError("TOOL_DESCRIPTOR_INVALID")

        source_plugin_id = HOST_CALLER.get()

        def handler(arguments: dict[str, Any]) -> object:
            return self._consume_result(
                self._invoke_callback(
                    handle,
                    "tools.handler",
                    arguments,
                ),
                source_plugin_id=source_plugin_id,
            )

        tool = Tool(
            name=name,
            description=description,
            parameters=dict(parameters),
            handler=handler,
            group=group,
            risk=risk,
            capability=capability,
            source="plugin",
        )
        registration_id = new_registration_id(self._registrations)
        try:
            getattr(self._tool_registry, "register")(tool, replace=False)
        except ValueError as error:
            raise HostServiceError("TOOL_NAME_CONFLICT") from error
        self._registrations[registration_id] = _ToolRegistration(name, tool)
        return {"registrationId": registration_id}

    def _unregister(self, registration_id: str) -> bool:
        registration = self._registrations.pop(registration_id, None)
        if registration is None:
            return False
        return bool(
            getattr(self._tool_registry, "unregister")(
                registration.name,
                expected=registration.tool,
            )
        )

    def clear(self) -> None:
        for registration_id in list(self._registrations):
            self._unregister(registration_id)


@dataclass
class _ContextRegistration:
    provider_id: str
    description: str
    order: float
    enabled: bool
    scope: str
    failure_policy: str
    plugin_id: str
    callback_handle: str


class _ContextHostService:
    def __init__(
        self,
        invoke_callback: Callable[..., Any],
    ) -> None:
        self._invoke_callback = invoke_callback
        self._registrations: dict[str, _ContextRegistration] = {}

    def call(self, method: str, args: Sequence[Any]) -> object:
        if method == "catalog" and not args:
            return [{"registrationId": key, "providerId": item.provider_id,
                     "description": item.description, "order": item.order,
                     "enabled": item.enabled, "scope": item.scope,
                     "failurePolicy": item.failure_policy, "pluginId": item.plugin_id}
                    for key, item in self._registrations.items()]
        if method == "collect" and len(args) == 2:
            registration = self._registrations.get(validate_registration_id(args[0]))
            if registration is None:
                raise HostServiceError("CONTEXT_REGISTRATION_EXPIRED")
            payload = self._invoke_callback(registration.callback_handle, "context.contributor",
                                            dict(mapping(args[1], "CONTEXT_REQUEST_INVALID")))
            if not isinstance(payload, list):
                raise HostServiceError("CONTEXT_RESULT_INVALID")
            return [asdict(_context_fragment(item, index, scope=registration.scope))
                    for index, item in enumerate(payload)]
        if method == "describe" and not args:
            return {
                "schemaVersion": 2,
                "scopes": ["step", "turn"],
                "failurePolicies": ["skip", "abort"],
            }
        if method == "register" and len(args) == 2:
            return self._register(args[0], args[1])
        if method == "unregister" and len(args) == 1:
            return {"removed": self._unregister(validate_registration_id(args[0]))}
        raise HostServiceError("HOST_METHOD_INVALID")

    def _register(self, raw_descriptor: object, raw_handle: object) -> dict[str, str]:
        descriptor = mapping(raw_descriptor, "CONTEXT_DESCRIPTOR_INVALID")
        handle = callback_handle(raw_handle)
        provider_id = descriptor.get("providerId")
        description = descriptor.get("description", "")
        order = descriptor.get("order", 100.0)
        enabled = descriptor.get("enabled", True)
        scope = descriptor.get("scope", "step")
        failure_policy = descriptor.get("failurePolicy", "skip")
        if (
            not isinstance(provider_id, str)
            or not IDENTIFIER.fullmatch(provider_id)
            or not isinstance(description, str)

            or not isinstance(order, (int, float))
            or isinstance(order, bool)
            or not math.isfinite(order)
            or not isinstance(enabled, bool)
            or scope not in ("step", "turn")
            or failure_policy not in ("skip", "abort")
        ):
            raise HostServiceError("CONTEXT_DESCRIPTOR_INVALID")
        if any(
            item.provider_id == provider_id
            for item in self._registrations.values()
        ):
            raise HostServiceError("CONTEXT_PROVIDER_CONFLICT")

        registration_id = new_registration_id(self._registrations)
        self._registrations[registration_id] = _ContextRegistration(
            provider_id=provider_id,
            description=description,
            order=float(order),
            enabled=enabled,
            scope=scope,
            failure_policy=failure_policy,
            plugin_id=HOST_CALLER.get() or "",
            callback_handle=handle,
        )
        return {"registrationId": registration_id}

    def _unregister(self, registration_id: str) -> bool:
        return self._registrations.pop(registration_id, None) is not None

    def clear(self) -> None:
        self._registrations.clear()


@dataclass
class _ComposerToolRegistration:
    registration_id: str
    plugin_id: str
    tool_id: str
    label: str
    description: str
    icon: str
    order: float
    handle: str

    @property
    def public_id(self) -> str:
        return f"{self.plugin_id}:{self.tool_id}"


class _ComposerToolsV0HostService:
    """Own declarative, host-rendered actions for the composer tool dock."""

    def __init__(self, invoke_callback: Callable[..., Any]) -> None:
        self._invoke_callback = invoke_callback
        self._registrations: dict[str, _ComposerToolRegistration] = {}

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
        raw_handle: object,
    ) -> dict[str, str]:
        plugin_id = bounded_identifier(raw_plugin_id, "PLUGIN_ID_INVALID", 64)
        descriptor = mapping(raw_descriptor, "COMPOSER_TOOL_DESCRIPTOR_INVALID")
        handle = callback_handle(raw_handle)
        if not set(descriptor).issubset(
            {"toolId", "label", "description", "icon", "order"}
        ):
            raise HostServiceError("COMPOSER_TOOL_DESCRIPTOR_INVALID")
        tool_id = descriptor.get("toolId")
        label = descriptor.get("label")
        description = descriptor.get("description", "")
        icon = descriptor.get("icon", "sparkles")
        order = descriptor.get("order", 100.0)
        if (
            not isinstance(tool_id, str)
            or not IDENTIFIER.fullmatch(tool_id)
            or len(tool_id) > 64
            or not isinstance(label, str)
            or not label.strip()

            or not isinstance(description, str)

            or icon not in _COMPOSER_TOOL_ICONS
            or not isinstance(order, (int, float))
            or isinstance(order, bool)
            or not -10_000 <= float(order) <= 10_000
        ):
            raise HostServiceError("COMPOSER_TOOL_DESCRIPTOR_INVALID")
        public_id = f"{plugin_id}:{tool_id}"
        if any(item.public_id == public_id for item in self._registrations.values()):
            raise HostServiceError("COMPOSER_TOOL_CONFLICT")
        registration_id = new_registration_id(self._registrations)
        self._registrations[registration_id] = _ComposerToolRegistration(
            registration_id=registration_id,
            plugin_id=plugin_id,
            tool_id=tool_id,
            label=label.strip(),
            description=description.strip(),
            icon=icon,
            order=float(order),
            handle=handle,
        )
        return {"registrationId": registration_id}

    def _unregister(self, registration_id: str) -> bool:
        return self._registrations.pop(registration_id, None) is not None

    def snapshot(self) -> list[dict[str, object]]:
        ordered = sorted(
            self._registrations.values(),
            key=lambda item: (item.order, item.label.casefold(), item.public_id),
        )
        return [
            {
                "id": item.public_id,
                "pluginId": item.plugin_id,
                "toolId": item.tool_id,
                "label": item.label,
                "description": item.description,
                "icon": item.icon,
                "order": item.order,
            }
            for item in ordered
        ]

    def invoke(self, public_id: str) -> dict[str, str]:
        if not isinstance(public_id, str) or not _COMPOSER_TOOL_PUBLIC_ID.fullmatch(public_id):
            raise HostServiceError("COMPOSER_TOOL_ID_INVALID")
        registration = next(
            (item for item in self._registrations.values() if item.public_id == public_id),
            None,
        )
        if registration is None:
            raise HostServiceError("COMPOSER_TOOL_NOT_FOUND")
        result = self._invoke_callback(
            registration.handle,
            "ui.composer_tool.invoke",
            {"source": "composer"},
        )
        if result is None:
            return {"status": "completed", "message": ""}
        if not isinstance(result, Mapping) or not set(result).issubset({"status", "message"}):
            raise HostServiceError("COMPOSER_TOOL_RESULT_INVALID")
        status = result.get("status", "completed")
        message = result.get("message", "")
        if status != "completed" or not isinstance(message, str) or len(message) > 200:
            raise HostServiceError("COMPOSER_TOOL_RESULT_INVALID")
        return {"status": status, "message": message}

    def clear(self) -> None:
        self._registrations.clear()


class PluginHostServices:
    """Generation-bound generic dispatcher; it does not import plugin code."""

    def grant_visual_workspace(self, plugin_id, package_dir):
        return self._character.grant_visual_workspace(plugin_id, package_dir)

    def revoke_visual_workspace(self, token):
        self._character.revoke_visual_workspace(token)

    def __init__(
        self,
        tool_registry: object,
        *,
        artifact_store: object,
        character_store: object,
        timeline_store: object,
        current_character_id: Callable[[], str | None],
        invoke_callback: Callable[..., Any],
        storage_root: Path | None = None,
        model_resolver: Callable[[Mapping[str, Any]], dict[str, object]] | None = None,
        active_model_resolver: Callable[[], dict[str, object]] | None = None,
        assistant_identity: Callable[[], Mapping[str, str]] | None = None,
        commit_plugin_scope: Callable[..., Any] | None = None,
    ) -> None:
        self._artifacts = _ArtifactsHostService(artifact_store, commit_plugin_scope)
        from app.storage.usage import UsageStore
        usage_store = UsageStore(storage_root) if storage_root is not None else None
        self.hooks = HookHostService(invoke_callback, self._artifacts, commit_plugin_scope,
                                     usage_store=usage_store)
        self._character = _CharacterHostService(character_store)
        self._tools = _ToolsHostService(
            tool_registry,
            invoke_callback,
            self._artifacts.consume_tool_result,
            self.hooks,
        )
        self._context = _ContextHostService(invoke_callback)
        self._settings = SettingsHostService(invoke_callback)
        self._model_slots = ModelSlotsHostService(
            invoke_callback,
            resolver=model_resolver,
            active_resolver=active_model_resolver,
        )
        self._composer_tools_v0 = _ComposerToolsV0HostService(invoke_callback)
        self._services = {
            HOST_LOGGING_SERVICE: _LoggingHostService(),
            HOST_ARTIFACTS_SERVICE: self._artifacts,
            HOST_DIAGNOSTICS_SERVICE: _DiagnosticsHostService(),
            HOST_CHARACTER_SERVICE: self._character,
            HOST_TOOLS_SERVICE: self._tools,
            HOST_CONTEXT_SERVICE: self._context,
            HOST_HOOKS_SERVICE: self.hooks,
            HOST_MODEL_SLOTS_SERVICE: self._model_slots,
            HOST_SETTINGS_SERVICE: self._settings,
            HOST_SETTINGS_SURFACE_V0_SERVICE: SettingsSurfaceV0HostService(self._settings),
            HOST_SETTINGS_COLLECTION_V0_SERVICE: SettingsCollectionV0HostService(self._settings),
            HOST_COMPOSER_TOOLS_V0_SERVICE: self._composer_tools_v0,
            HOST_TIMELINE_SERVICE: _TimelineHostService(timeline_store, current_character_id, assistant_identity),
        }
        if storage_root is not None:
            self._services[HOST_STORAGE_SERVICE] = _StorageHostService(storage_root)
            self._services[HOST_USAGE_SERVICE] = _UsageHostService(usage_store)

    @property
    def available_keys(self) -> tuple[str, ...]:
        return tuple(self._services)

    def call(self, service_key: str, method: str, args: Sequence[Any]) -> object:
        service = self._services.get(service_key)
        if service is None:
            raise HostServiceError("HOST_SERVICE_UNAVAILABLE")
        return service.call(method, args)

    def model_catalog(self):
        return self._model_slots.catalog()

    def decorate_settings_snapshot(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        return {
            **snapshot,
            "plugins": [
                {
                    **plugin,
                    "pages": self._settings.pages_for_plugin(plugin["pluginId"]),
                    "sections": self._settings.sections_for_plugin(plugin["pluginId"]),
                } if plugin["state"] == "active" else plugin
                for plugin in snapshot["plugins"]
            ],
        }

    def settings_save(
        self,
        plugin_id: str,
        section_id: str,
        values: Mapping[str, Any],
    ) -> tuple[bool, object]:
        return self._settings.save(plugin_id, section_id, values)

    def settings_action(
        self,
        plugin_id: str,
        section_id: str,
        action_id: str,
        values: Mapping[str, Any],
    ) -> tuple[bool, object]:
        return self._settings.action(plugin_id, section_id, action_id, values)

    def settings_collection(
        self,
        operation: str,
        plugin_id: str,
        section_id: str,
        collection_id: str,
        payload: Mapping[str, Any],
    ) -> object:
        return self._settings.collection(
            operation,
            plugin_id,
            section_id,
            collection_id,
            payload,
        )

    def settings_sections(self, surface: str) -> list[dict[str, Any]]:
        """Return declarative sections for a capability-owned settings shell."""

        return self._settings.sections_for_surface(surface)

    def model_slots(self) -> list[dict[str, Any]]:
        return self._model_slots.snapshot()

    def model_slot_save(self, identity: str, selection: Mapping[str, Any]) -> object:
        return self._model_slots.save(identity, selection)

    def composer_tools(self) -> list[dict[str, object]]:
        return self._composer_tools_v0.snapshot()

    def invoke_composer_tool(self, public_id: str) -> dict[str, str]:
        return self._composer_tools_v0.invoke(public_id)

    def resolve_committed_artifact(self, artifact_id: str) -> object:
        """Core-only lookup; this method is never routed through host.call."""

        return self._artifacts.resolve_committed(artifact_id)

    def create_screen_artifact(self, plugin_id, data):
        return self._artifacts.create_bytes(plugin_id, data, "image/jpeg", ".jpg")

    def create_json_artifact(self, plugin_id, value):
        return self._artifacts.create_json(plugin_id, value)

    def export_speech_audio(self, owner, recording):
        return self._artifacts.export_speech(owner, recording)

    def release_speech_audio(self, artifact_id):
        self._artifacts.release_speech(artifact_id)

    def revoke_speech_audio(self, plugin_id=None):
        self._artifacts.revoke_speech(plugin_id)

    def release_owned_artifact(self, plugin_id, artifact_id):
        return self._artifacts._store.release(plugin_id, artifact_id)

    def release_committed_artifact(self, artifact_id: str) -> bool:
        return self._artifacts.release_committed(artifact_id)

    def revoke_scope(self, service_key: str, plugin_id: str) -> None:
        service = self._services.get(service_key)
        callback = getattr(service, "revoke_scope", None)
        if callable(callback):
            callback(plugin_id)

    @property
    def artifact_count(self) -> int:
        return self._artifacts.count

    def clear(self) -> None:
        self.hooks.clear()
        self._artifacts.clear()
        self._character.clear()
        self._tools.clear()
        self._context.clear()
        self._model_slots.clear()
        self._settings.clear()
        self._composer_tools_v0.clear()


def _context_fragment(value: object, index: int, *, scope: str = "step") -> ContextFragment:
    raw = mapping(value, "CONTEXT_RESULT_INVALID")
    if "kind" in raw:
        raise HostServiceError("CONTEXT_SCHEMA_INCOMPATIBLE")
    content = raw.get("content")
    if not isinstance(content, str) or not content.strip():
        raise HostServiceError("CONTEXT_RESULT_INVALID")
    required = raw.get("required", False)
    if not isinstance(required, bool):
        raise HostServiceError("CONTEXT_RESULT_INVALID")
    sensitivity = raw.get("sensitivity", "private")
    return ContextFragment(
        fragment_id=str(raw.get("id") or index)[:64],
        source="plugin",
        content=content,
        priority=_bounded_int(raw.get("priority"), 0, 100, 50),
        token_budget=_bounded_int(raw.get("budgetHint"), 1, 4096, 512),
        sensitivity=(
            sensitivity
            if sensitivity in {"public", "private", "sensitive"}
            else "private"
        ),
        cache_scope=scope,
        required=required,
    )


def _bounded_int(value: object, minimum: int, maximum: int, default: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        return default
    return min(maximum, max(minimum, value))


def _timeline_entry_mapping(entry: TimelineEntry) -> dict[str, Any]:
    return {
        "entryId": entry.entry_id,
        "turnId": entry.turn_id,
        "characterId": entry.character_id,
        "kind": entry.kind.value,
        "origin": entry.origin,
        "createdAt": entry.created_at,
        "payload": deepcopy(entry.payload),
    }


__all__ = ["HostServiceError", "PluginHostServices"]
