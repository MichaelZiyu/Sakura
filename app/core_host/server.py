"""Qt-free control dispatcher and single-writer host loop."""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Callable

from app.storage.runtime_roots import RuntimeRoots

from .protocol import CAPABILITIES, PROTOCOL_MAJOR, PROTOCOL_MINOR, error_payload, read_frame, response
from .readiness import HostConfig, InitializeError, ReadinessController, create_assistant_initializer
from .response_writer import ResponseWriter

if TYPE_CHECKING:
    from app.plugin_sdk.sakura_tools import ToolRegistry


CORE_VERSION = "0.1.0"
ROUTER_CAPABILITY = "transport.concurrent-router"
PROVIDER_SETTINGS_CAPABILITY = "settings.provider-model"
TOOLS_CAPABILITY = "assistant.tools-v1"
PLUGINS_CAPABILITY = "assistant.plugins-v1"
TTS_CAPABILITY = "assistant.tts-v1"
SCREEN_CAPTURE_CAPABILITY = "assistant.screen-capture-v2"
HOST_DESKTOP_REQUESTS = frozenset({"host.interaction.current", "host.interaction.state", "host.interaction.detach",
    "host.interaction.presented", "host.screen.result", "host.visual.claim", "host.visual.result"})
SUPPORTED_CAPABILITIES = (
    *CAPABILITIES,
    ROUTER_CAPABILITY,
    PROVIDER_SETTINGS_CAPABILITY,
    TOOLS_CAPABILITY,
    PLUGINS_CAPABILITY,
    TTS_CAPABILITY,
    SCREEN_CAPTURE_CAPABILITY,
)
MIN_PROTOCOL_MINOR = 0
REQUIRED_CAPABILITIES = frozenset(CAPABILITIES)


class TransportFailure(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class NegotiationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ControlDispatcher:
    def __init__(
        self,
        config: HostConfig,
        *,
        initializer_factory: Callable[
            [RuntimeRoots, ToolRegistry], object
        ] = create_assistant_initializer,
        chat_boundary: object | None = None,
    ) -> None:
        self._config = config
        self._readiness = ReadinessController(
            config,
            initializer_factory=initializer_factory,
        )
        self._chat_boundary = chat_boundary
        self._provider_settings_boundary: object | None = None
        self._tts_boundary: object | None = None
        self._asr_boundary: object | None = None
        self._handshake = "pending"
        self._protocol_minor = PROTOCOL_MINOR
        self._negotiated_capabilities: tuple[str, ...] = ()
        self._events_enabled = False
        self._close_lock = threading.Lock()
        self._closed = False

    def attach_chat_boundary(self, chat_boundary: object) -> None:
        if self._chat_boundary is not None:
            raise RuntimeError("chat boundary is already configured")
        self._chat_boundary = chat_boundary
        self._readiness.bind_chat_boundary(chat_boundary)

    def attach_provider_settings_boundary(self, boundary: object) -> None:
        if self._provider_settings_boundary is not None:
            raise RuntimeError("provider settings boundary is already configured")
        self._provider_settings_boundary = boundary

    def attach_tts_boundary(self, boundary: object) -> None:
        if self._tts_boundary is not None:
            raise RuntimeError("TTS boundary is already configured")
        self._tts_boundary = boundary
        self._readiness.bind_tts_boundary(boundary)
        warmup = getattr(boundary, "warmup_current_selection", None)
        if callable(warmup):
            self._readiness.set_session_published_callback(warmup)

    def attach_asr_boundary(self, boundary: object) -> None:
        self._asr_boundary = boundary

    def invalidate_chat_generation(self) -> None:
        if self._chat_boundary is not None:
            cancel_all = getattr(self._chat_boundary, "cancel_all", None)
            if callable(cancel_all):
                cancel_all()

    def invalidate_generation_work(self) -> None:
        """Cancel domain work before the Router waits for fixture workers."""

        plugin_application = self.published_plugin_application()
        quiesce = getattr(plugin_application, "quiesce", None)
        if callable(quiesce):
            quiesce()
        self.invalidate_chat_generation()
        if self._asr_boundary is not None:
            self._asr_boundary.cancel_all()
        if self._tts_boundary is not None:
            cancel_all = getattr(self._tts_boundary, "cancel_all", None)
            if callable(cancel_all):
                cancel_all()

    @contextmanager
    def prepare_voice_resource_update(self):
        """Release only voice model readers; desired plugin enablement is unchanged."""
        application = self.published_plugin_application()
        if self._tts_boundary is not None:
            self._tts_boundary.cancel_all()
        if application is None:
            yield []
        else:
            with application.prepare_voice_resources() as errors:
                yield errors

    @contextmanager
    def prepare_character_switch(self):
        if self._readiness.readiness() == "initializing":
            raise ValueError("角色正在初始化，请稍后再切换。")
        chat_scope = self._chat_boundary.suspend_for_character_change() if self._chat_boundary else nullcontext()
        asr_scope = self._asr_boundary.suspend_for_character_change() if self._asr_boundary else nullcontext()
        with chat_scope, asr_scope:
            if self._tts_boundary is not None:
                self._tts_boundary.reset_character()
            application = self.published_plugin_application()
            scope = application.prepare_character_switch() if application else nullcontext()
            with scope as errors:
                yield
            if errors:
                raise ValueError("角色已切换，但部分角色插件恢复失败，请查看运行日志。")

    @contextmanager
    def prepare_character_publish(self, previous, incoming, changed_files):
        def voice_config(profile):
            raw = json.loads((profile.package_dir / "character.json").read_text(encoding="utf-8"))
            extensions = raw.get("extensions", {})
            return raw.get("voice"), {key: value for key, value in extensions.items() if key.startswith("sakura.tts")}
        voice_changed = voice_config(previous) != voice_config(incoming) or any(
            Path(path).suffix.lower() in {".ckpt", ".pth", ".onnx", ".wav", ".flac", ".mp3", ".ogg"}
            or path.startswith("voice/") for path in changed_files)
        if voice_changed:
            with self.prepare_voice_resource_update() as errors:
                yield errors
        else:
            yield []

    def apply_character_configuration(self) -> None:
        if self._chat_boundary is not None:
            self._chat_boundary.apply_runtime_update(self._readiness.apply_character_configuration)
        else:
            self._readiness.apply_character_configuration()

    def drain_generation_work(self) -> None:
        """Wait for detached event producers before the Router closes its writer."""

        if self._chat_boundary is not None:
            close = getattr(self._chat_boundary, "close", None)
            if callable(close):
                close()

    def published_session(self) -> object | None:
        return self._readiness.published_session()

    def switch_character_session(self) -> None:
        self._readiness.switch_character_session()

    def published_character_presentation(self) -> dict[str, object] | None:
        return self._readiness.published_character_presentation()

    def published_plugin_application(self) -> object | None:
        return self._readiness.published_plugin_application()

    def plugin_initialization_failed(self) -> bool:
        return self._readiness.readiness() == "failed"

    def bind_visual_selector(self, callback) -> None:
        self._readiness.bind_visual_selector(callback)


    def apply_provider_configuration(self) -> None:
        self._readiness.apply_provider_configuration()

    def refresh_assistant_binding(self) -> None:
        self._readiness.refresh_assistant_binding()

    def apply_tool_runtime_settings(self, settings: object) -> None:
        self._readiness.apply_tool_runtime_settings(settings)

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        primary: BaseException | None = None
        if self._asr_boundary is not None:
            self._asr_boundary.close()
        if self._chat_boundary is not None:
            try:
                getattr(self._chat_boundary, "close")()
            except BaseException as error:  # noqa: BLE001
                if primary is None:
                    primary = error
                else:
                    primary.add_note(f"Additional cleanup failure: {type(error).__name__}")
        if self._provider_settings_boundary is not None:
            try:
                getattr(self._provider_settings_boundary, "close")()
            except BaseException as error:  # noqa: BLE001
                if primary is None:
                    primary = error
                else:
                    primary.add_note(f"Additional cleanup failure: {type(error).__name__}")
        if self._tts_boundary is not None:
            try:
                getattr(self._tts_boundary, "close")()
            except BaseException as error:  # noqa: BLE001
                if primary is None:
                    primary = error
                else:
                    primary.add_note(f"Additional cleanup failure: {type(error).__name__}")
        try:
            self._readiness.close()
        except BaseException as error:  # noqa: BLE001
            if primary is None:
                primary = error
            else:
                primary.add_note(f"Additional cleanup failure: {type(error).__name__}")
        if primary is not None:
            raise primary

    def dispatch(self, request: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if request["generationId"] != self._config.generation_id:
            return (
                response(
                    request,
                    generation_id=self._config.generation_id,
                    protocol_minor=self._protocol_minor,
                    error=error_payload("GENERATION_MISMATCH", "request belongs to another generation"),
                ),
                False,
            )
        if request["kind"] != "request":
            return (
                response(
                    request,
                    generation_id=self._config.generation_id,
                    protocol_minor=self._protocol_minor,
                    error=error_payload("INVALID_CONTROL", "control plane accepts requests only"),
                ),
                False,
            )

        name = request["name"]
        if self._handshake == "failed":
            return self._error_response(
                request, "HANDSHAKE_FAILED", "protocol negotiation already failed"
            ), False
        if self._handshake == "pending" and name != "system.hello":
            if name == "system.shutdown":
                return self._error_response(
                    request,
                    "SHUTDOWN_DURING_HANDSHAKE",
                    "shutdown interrupted protocol negotiation",
                ), True
            return self._error_response(
                request, "HANDSHAKE_REQUIRED", "system.hello must be the first request"
            ), False
        if self._handshake == "complete" and name == "system.hello":
            return self._error_response(
                request, "HANDSHAKE_ALREADY_COMPLETE", "system.hello cannot be repeated"
            ), False

        if name == "system.hello":
            try:
                payload = self._negotiate(request)
            except NegotiationError as error:
                self._handshake = "failed"
                return self._error_response(request, error.code, str(error)), False
        elif name == "system.health":
            payload = {"hostState": self._readiness.readiness(), "status": "healthy"}
        elif name == "core.initialize":
            try:
                payload = self._readiness.begin(request["payload"])
            except InitializeError as error:
                return (
                    response(
                        request,
                        generation_id=self._config.generation_id,
                        protocol_minor=self._protocol_minor,
                        error=error_payload("INVALID_INITIALIZE", str(error)),
                    ),
                    False,
                )
        elif name == "core.snapshot":
            payload = (
                self._readiness.minimal_snapshot(self._chat_boundary)
                if self._protocol_minor >= 2
                else self._readiness.snapshot()
            )
        elif name == "chat.cancel":
            if not self._events_enabled or self._chat_boundary is None:
                return self._error_response(
                    request,
                    "CAPABILITY_NEGOTIATION_FAILED",
                    "chat cancellation requires the concurrent router",
                ), False
            try:
                return getattr(self._chat_boundary, "handle_cancel")(request), False
            except ValueError as error:
                return self._error_response(request, "INVALID_CHAT_CANCEL", str(error)), False
        elif name in {"screen.session", "screen.attach", "screen.remove", "screen.release"}:
            if (
                SCREEN_CAPTURE_CAPABILITY not in self._negotiated_capabilities
                or self._chat_boundary is None
            ):
                return self._error_response(
                    request,
                    "CAPABILITY_NEGOTIATION_FAILED",
                    "screen capture capability was not negotiated",
                ), False
            try:
                handler = {
                    "screen.session": "handle_screen_session",
                    "screen.attach": "handle_screen_attach",
                    "screen.remove": "handle_screen_remove",
                    "screen.release": "handle_screen_release",
                }[name]
                return getattr(self._chat_boundary, handler)(request), False
            except (ValueError, LookupError) as error:
                return self._error_response(request, "SCREEN_ATTACHMENT_REJECTED", str(error)), False
        elif name == "system.shutdown":
            if request["payload"].get("appExiting") is True:
                self._readiness.record_normal_shutdown()
            payload = {"accepted": True}
        else:
            return (
                    response(
                        request,
                        generation_id=self._config.generation_id,
                        protocol_minor=self._protocol_minor,
                    error=error_payload("UNKNOWN_CONTROL", "unsupported control request"),
                ),
                False,
            )
        return (
            response(
                request,
                generation_id=self._config.generation_id,
                protocol_minor=self._protocol_minor,
                payload=payload,
            ),
            name == "system.shutdown",
        )

    def _error_response(
        self, request: dict[str, Any], code: str, message: str
    ) -> dict[str, Any]:
        return response(
            request,
            generation_id=self._config.generation_id,
            protocol_minor=self._protocol_minor,
            error=error_payload(code, message),
        )

    def _negotiate(self, request: dict[str, Any]) -> dict[str, Any]:
        payload = request["payload"]
        if set(payload) != {"protocol", "requiredCapabilities", "optionalCapabilities"}:
            raise NegotiationError("INVALID_NEGOTIATION", "hello payload fields are invalid")
        protocol = payload.get("protocol")
        if not isinstance(protocol, Mapping) or set(protocol) != {"major", "minMinor", "maxMinor"}:
            raise NegotiationError("INVALID_NEGOTIATION", "protocol range is invalid")
        major = _negotiation_integer(protocol, "major")
        minimum = _negotiation_integer(protocol, "minMinor")
        maximum = _negotiation_integer(protocol, "maxMinor")
        if minimum > maximum:
            raise NegotiationError("INVALID_NEGOTIATION", "protocol minor range is invalid")
        required = _capability_list(payload, "requiredCapabilities")
        optional = _capability_list(payload, "optionalCapabilities")
        if set(required) & set(optional):
            raise NegotiationError("INVALID_NEGOTIATION", "capability lists overlap")
        if major != PROTOCOL_MAJOR or request["protocolMajor"] != major:
            raise NegotiationError("PROTOCOL_MAJOR_MISMATCH", "protocol major is incompatible")
        selected_minimum = max(minimum, MIN_PROTOCOL_MINOR)
        selected_maximum = min(maximum, PROTOCOL_MINOR)
        if selected_minimum > selected_maximum:
            raise NegotiationError(
                "CAPABILITY_NEGOTIATION_FAILED", "protocol minor ranges do not overlap"
            )
        missing = [
            capability
            for capability in required
            if capability not in REQUIRED_CAPABILITIES
            and capability != ROUTER_CAPABILITY
        ]
        if missing:
            raise NegotiationError(
                "CAPABILITY_NEGOTIATION_FAILED", "a required capability is unavailable"
            )
        requested = set(required) | set(optional)
        selected = tuple(
            capability
            for capability in SUPPORTED_CAPABILITIES
            if capability in requested
            and (capability != ROUTER_CAPABILITY or selected_maximum >= 2)
        )
        if ROUTER_CAPABILITY in required and ROUTER_CAPABILITY not in selected:
            raise NegotiationError(
                "CAPABILITY_NEGOTIATION_FAILED",
                "concurrent router requires protocol minor 2.2",
            )
        self._protocol_minor = selected_maximum
        self._negotiated_capabilities = selected
        self._events_enabled = (
            selected_maximum >= 2 and ROUTER_CAPABILITY in selected
        )
        self._handshake = "complete"
        if (
            PROVIDER_SETTINGS_CAPABILITY in selected
            and self._provider_settings_boundary is not None
        ):
            getattr(self._provider_settings_boundary, "enable")()
        if TOOLS_CAPABILITY in selected:
            self._readiness.enable_tools()
        if PLUGINS_CAPABILITY in selected:
            self._readiness.enable_plugins()
        return {
            "capabilities": list(selected),
            "coreVersion": CORE_VERSION,
            "hostState": self._readiness.readiness(),
            "protocol": {
                "major": PROTOCOL_MAJOR,
                "minMinor": MIN_PROTOCOL_MINOR,
                "maxMinor": PROTOCOL_MINOR,
            },
            "negotiated": {
                "major": PROTOCOL_MAJOR,
                "minor": selected_maximum,
                "capabilities": list(selected),
            },
        }

    def events_enabled(self) -> bool:
        return self._events_enabled


def _negotiation_integer(mapping: Mapping[str, Any], key: str) -> int:
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise NegotiationError("INVALID_NEGOTIATION", f"{key} must be a non-negative integer")
    return value


def _capability_list(mapping: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = mapping.get(key)
    if not isinstance(value, list):
        raise NegotiationError("INVALID_NEGOTIATION", f"{key} must be an array")
    capabilities: list[str] = []
    for capability in value:
        if not isinstance(capability, str) or not capability or capability != capability.strip():
            raise NegotiationError("INVALID_NEGOTIATION", f"{key} contains an invalid capability")
        if capability in capabilities:
            raise NegotiationError("INVALID_NEGOTIATION", f"{key} contains a duplicate capability")
        capabilities.append(capability)
    return tuple(capabilities)


def run_host(
    input_stream: BinaryIO,
    output_stream: BinaryIO,
    config: HostConfig,
    *,
    chat_boundary_factory: Callable[[ControlDispatcher], object] | None = None,
) -> None:
    from app.config.character_packages import repair_character_packages
    from app.config.seed_characters import import_seed_characters

    from .character_settings import (
        CHARACTER_SETTINGS_REQUEST_NAMES,
        CharacterSettingsBoundary,
    )
    from .character_studio import (
        CHARACTER_STUDIO_REQUEST_NAMES,
        CharacterStudioBoundary,
    )
    from .composer_tools import COMPOSER_TOOL_REQUEST_NAMES, ComposerToolsBoundary
    from .history import HISTORY_REQUEST_NAMES, HistoryBoundary
    from .plugin_settings import PLUGIN_SETTINGS_REQUEST_NAMES, PluginSettingsBoundary
    from .provider_settings import ProviderSettingsBoundary, SETTINGS_REQUEST_NAMES
    from .storage_settings import STORAGE_SETTINGS_REQUEST_NAMES, StorageSettingsBoundary
    from .usage_statistics import UsageStatisticsBoundary
    from .theme_generation import THEME_REQUEST_NAMES, ThemeGenerationBoundary
    from .tool_settings import TOOL_SETTINGS_REQUEST_NAMES, ToolSettingsBoundary
    from .tts_boundary import TTSBoundary, TTS_REQUEST_NAMES
    from .asr_boundary import ASRBoundary, ASR_REQUEST_NAMES
    from .real_chat import RealChatBoundary
    from .router import ConcurrentHostRouter

    writer: ResponseWriter | None = None
    dispatcher: ControlDispatcher | None = None
    router: ConcurrentHostRouter | None = None
    provider_settings: ProviderSettingsBoundary | None = None
    theme_generation: ThemeGenerationBoundary | None = None
    primary_error: BaseException | None = None
    primary_traceback = None
    try:
        writer = ResponseWriter(output_stream)
        repair_character_packages(config.user_root)
        import_seed_characters(config.distribution_root, config.user_root)
        dispatcher = ControlDispatcher(config)
        asr_boundary = ASRBoundary(
            config.generation_id,
            user_root=config.user_root,
            plugin_application_provider=getattr(dispatcher, "published_plugin_application", lambda: None),
            character_presentation_provider=getattr(dispatcher, "published_character_presentation", lambda: None),
        )
        attach_asr = getattr(dispatcher, "attach_asr_boundary", None)
        if callable(attach_asr):
            attach_asr(asr_boundary)
        tts_boundary = TTSBoundary(
            config.generation_id,
            config.user_root,
            session_provider=getattr(dispatcher, "published_session", lambda: None),
            character_presentation_provider=getattr(
                dispatcher, "published_character_presentation", lambda: None
            ),
            plugin_application_provider=getattr(
                dispatcher, "published_plugin_application", lambda: None
            ),
        )
        chat_boundary = (
            chat_boundary_factory(dispatcher)
            if chat_boundary_factory is not None
            else RealChatBoundary(
                config.generation_id,
                config.user_root,
                session_provider=getattr(dispatcher, "published_session", lambda: None),
                plugin_application_provider=getattr(
                    dispatcher, "published_plugin_application", lambda: None
                ),
                segment_authorizer=tts_boundary.authorize_segment,
            )
        )
        attach_chat_boundary = getattr(dispatcher, "attach_chat_boundary", None)
        if callable(attach_chat_boundary):
            attach_chat_boundary(chat_boundary)
        attach_tts_boundary = getattr(dispatcher, "attach_tts_boundary", None)
        if callable(attach_tts_boundary):
            attach_tts_boundary(tts_boundary)
        provider_settings = ProviderSettingsBoundary(
            config.generation_id,
            config.user_root,
            plugin_application_provider=getattr(
                dispatcher, "published_plugin_application", lambda: None
            ),
            runtime_apply=lambda: chat_boundary.apply_runtime_update(
                getattr(dispatcher, "apply_provider_configuration", lambda: None),
            ),
        )
        tool_settings = ToolSettingsBoundary(
            config.generation_id,
            config.user_root,
            runtime_apply=lambda settings: chat_boundary.apply_runtime_update(
                lambda: getattr(
                    dispatcher, "apply_tool_runtime_settings", lambda _settings: None
                )(settings),
            ),
        )
        plugin_settings = PluginSettingsBoundary(
            config.generation_id,
            config.roots,
            application_provider=getattr(
                dispatcher, "published_plugin_application", lambda: None
            ),
            initialization_failed=getattr(dispatcher, "plugin_initialization_failed", lambda: False),
        )
        composer_tools = ComposerToolsBoundary(
            config.generation_id,
            application_provider=getattr(
                dispatcher, "published_plugin_application", lambda: None
            ),
        )
        character_settings = CharacterSettingsBoundary(
            config.generation_id,
            config.user_root,
            prepare_voice_update=getattr(dispatcher, "prepare_voice_resource_update", None),
            apply_current=getattr(dispatcher, "apply_character_configuration", None),
            prepare_switch=getattr(dispatcher, "prepare_character_switch", None),
            apply_switch=getattr(dispatcher, "switch_character_session", None),
            plugin_application_provider=getattr(dispatcher, "published_plugin_application", lambda: None),
        )
        theme_generation = ThemeGenerationBoundary(
            config.generation_id, config.user_root,
            application_provider=getattr(dispatcher, "published_plugin_application", lambda: None),
        )
        bind_visual_selector = getattr(dispatcher, "bind_visual_selector", None)
        if callable(bind_visual_selector):
            bind_visual_selector(character_settings.select_visual_resource)
        character_studio = CharacterStudioBoundary(
            config.generation_id,
            config.user_root,
            plugin_application_provider=getattr(dispatcher, "published_plugin_application", lambda: None),
            prepare_current=getattr(dispatcher, "prepare_character_publish", None),
            apply_current=getattr(dispatcher, "apply_character_configuration", None),
        )
        storage_settings = StorageSettingsBoundary(
            config.generation_id,
            config.user_root,
        )
        usage_statistics = UsageStatisticsBoundary(config.generation_id, config.user_root)
        history = HistoryBoundary(
            config.generation_id,
            config.user_root,
            character_provider=lambda: (dispatcher.published_character_presentation() or {}).get("characterId"),
            application_provider=getattr(dispatcher, "published_plugin_application", lambda: None),
        )
        attach_provider_boundary = getattr(
            dispatcher,
            "attach_provider_settings_boundary",
            None,
        )
        if callable(attach_provider_boundary):
            attach_provider_boundary(provider_settings)

        class RequestBoundary:
            def handle(self, request: dict[str, Any]) -> object:
                if request.get("name") in HOST_DESKTOP_REQUESTS:
                    if request.get("kind") != "request":
                        raise TransportFailure("INVALID_CONTROL", "host interaction accepts requests only")
                    try:
                        if not isinstance(request.get("payload"), Mapping):
                            raise ValueError("INVALID_REQUEST")
                        payload = dict(request["payload"])
                        if (request.get("generationId") != config.generation_id
                                or payload.pop("generationId", None) != config.generation_id):
                            raise ValueError("GENERATION_MISMATCH")
                        application = dispatcher.published_plugin_application()
                        if application is None:
                            raise ValueError("HOST_INTERACTION_UNAVAILABLE")
                        name = request["name"]
                        if name == "host.interaction.current":
                            if payload:
                                raise ValueError("INVALID_REQUEST")
                            result = application.chat.current()
                        elif name == "host.interaction.state":
                            result = application.chat.set_ui_state(payload)
                        elif name == "host.interaction.presented":
                            operation_id = payload.get("operationId")
                            if payload.get("status") in ("completed", "cancelled") and isinstance(operation_id, str) and operation_id:
                                tts_boundary.release_unstarted(operation_id)
                            result = application.chat.presentation_changed(payload)
                        elif name == "host.interaction.detach":
                            if payload:
                                raise ValueError("INVALID_REQUEST")
                            application.chat.invalidate_session()
                            tts_boundary.release_unstarted()
                            application.screen.invalidate_session()
                            application.visual_controls.invalidate_activity()
                            result = {"accepted": True}
                        elif name == "host.screen.result":
                            result = application.screen.complete(payload)
                        elif name == "host.visual.claim":
                            if set(payload) != {"requestId", "target"}:
                                raise ValueError("INVALID_REQUEST")
                            result = application.visual_controls.claim(payload.get("requestId"), payload.get("target"))
                        else:
                            result = application.visual_controls.complete(payload)
                        return response(request, generation_id=config.generation_id,
                            protocol_minor=PROTOCOL_MINOR,
                            payload=result if isinstance(result, Mapping) else {"accepted": True})
                    except Exception as error:
                        code = getattr(error, "code", str(error) if isinstance(error, ValueError) else "HOST_INTERACTION_FAILED")
                        if not isinstance(code, str) or len(code) > 80 or not code.replace("_", "").isalnum():
                            code = "HOST_INTERACTION_FAILED"
                        return response(request, generation_id=config.generation_id,
                            protocol_minor=PROTOCOL_MINOR,
                            error=error_payload(code, "宿主操作未完成。"))
                if request.get("name") == "visual.control.parse":
                    if request.get("kind") != "request":
                        raise TransportFailure("INVALID_CONTROL", "visual control accepts requests only")
                    if request.get("generationId") != config.generation_id:
                        return response(request, generation_id=config.generation_id,
                            protocol_minor=PROTOCOL_MINOR,
                            error=error_payload("GENERATION_MISMATCH", "request belongs to another generation"))
                    application = dispatcher.published_plugin_application()
                    parsed = application.visuals.resolve_control(request.get("payload")) if application is not None else None
                    return response(request, generation_id=config.generation_id,
                        protocol_minor=PROTOCOL_MINOR,
                        payload={"control": parsed.control if parsed is not None else None,
                            "reasonCode": parsed.reason_code if parsed is not None else "VISUAL_BINDING_EXPIRED"})
                if request.get("name") in ASR_REQUEST_NAMES:
                    return asr_boundary.handle(request)
                if request.get("name") == "chat.send":
                    start_send = getattr(chat_boundary, "start_send", None)
                    if callable(start_send):
                        return start_send(request)
                    return chat_boundary.handle_send(request)
                if request.get("name") in TOOL_SETTINGS_REQUEST_NAMES:
                    if TOOLS_CAPABILITY not in dispatcher._negotiated_capabilities:
                        return response(
                            request,
                            generation_id=config.generation_id,
                            protocol_minor=PROTOCOL_MINOR,
                            error=error_payload(
                                "CAPABILITY_NEGOTIATION_FAILED",
                                "Tools settings capability was not negotiated",
                            ),
                        )
                    return tool_settings.handle(request)
                if request.get("name") in PLUGIN_SETTINGS_REQUEST_NAMES:
                    if PLUGINS_CAPABILITY not in dispatcher._negotiated_capabilities:
                        return response(
                            request,
                            generation_id=config.generation_id,
                            protocol_minor=PROTOCOL_MINOR,
                            error=error_payload(
                                "CAPABILITY_NEGOTIATION_FAILED",
                                "Plugin settings capability was not negotiated",
                            ),
                        )
                    result = plugin_settings.handle(request)
                    # 失败后的回滚也可能重启插件，聊天需绑定恢复后的实例。
                    if request.get("name") in {
                        "plugins.settings.save", "plugins.enabled.set", "plugins.settings.action",
                        "plugins.install", "plugins.uninstall", "plugins.marketplace.install",
                    }:
                        try:
                            dispatcher.refresh_assistant_binding()
                        except Exception:
                            # 绑定失败已由会话层记录，保留原操作的失败原因。
                            if result.get("ok"):
                                raise
                    return result
                if request.get("name") in COMPOSER_TOOL_REQUEST_NAMES:
                    if PLUGINS_CAPABILITY not in dispatcher._negotiated_capabilities:
                        return response(
                            request,
                            generation_id=config.generation_id,
                            protocol_minor=PROTOCOL_MINOR,
                            error=error_payload(
                                "CAPABILITY_NEGOTIATION_FAILED",
                                "Plugin capability was not negotiated",
                            ),
                        )
                    return composer_tools.handle(request)
                if request.get("name") in TTS_REQUEST_NAMES:
                    if TTS_CAPABILITY not in dispatcher._negotiated_capabilities:
                        return response(
                            request,
                            generation_id=config.generation_id,
                            protocol_minor=PROTOCOL_MINOR,
                            error=error_payload(
                                "CAPABILITY_NEGOTIATION_FAILED",
                                "TTS capability was not negotiated",
                            ),
                        )
                    return tts_boundary.handle(request)
                if request.get("name") in CHARACTER_SETTINGS_REQUEST_NAMES:
                    return character_settings.handle(request)
                if request.get("name") in THEME_REQUEST_NAMES:
                    return theme_generation.handle(request)
                if request.get("name") in CHARACTER_STUDIO_REQUEST_NAMES:
                    return character_studio.handle(request)
                if request.get("name") in STORAGE_SETTINGS_REQUEST_NAMES:
                    return storage_settings.handle(request)
                if request.get("name") == "usage.statistics.get":
                    return usage_statistics.handle(request)
                if request.get("name") in HISTORY_REQUEST_NAMES:
                    return history.handle(request)
                return provider_settings.handle(request)

            def reserve_send(self, request: dict[str, Any]) -> None:
                if request.get("name") == "theme.generate":
                    theme_generation.reserve(request)
                if request.get("name") == "chat.send":
                    reserve = getattr(chat_boundary, "reserve_send", None)
                    if callable(reserve):
                        reserve(request)

            def abandon_send(self, request: dict[str, Any]) -> None:
                if request.get("name") == "theme.generate":
                    theme_generation.abandon(request)
                if request.get("name") == "chat.send":
                    abandon = getattr(chat_boundary, "abandon_send", None)
                    if callable(abandon):
                        abandon(request)

        request_boundary = RequestBoundary()
        router = ConcurrentHostRouter(
            input_stream,
            writer,
            dispatcher,
            fixture_handler=request_boundary.handle,
            fixture_reserve=request_boundary.reserve_send,
            fixture_abandon=request_boundary.abandon_send,
            fixture_names=frozenset(
                {
                    "chat.send",
                    "visual.control.parse",
                    *SETTINGS_REQUEST_NAMES,
                    *TOOL_SETTINGS_REQUEST_NAMES,
                    *PLUGIN_SETTINGS_REQUEST_NAMES,
                    *COMPOSER_TOOL_REQUEST_NAMES,
                    *TTS_REQUEST_NAMES,
                    *ASR_REQUEST_NAMES,
                    *HOST_DESKTOP_REQUESTS,
                    *CHARACTER_SETTINGS_REQUEST_NAMES,
                    *THEME_REQUEST_NAMES,
                    *CHARACTER_STUDIO_REQUEST_NAMES,
                    *STORAGE_SETTINGS_REQUEST_NAMES,
                    "usage.statistics.get",
                    *HISTORY_REQUEST_NAMES,
                }
            ),
            read_frame_fn=read_frame,
        )
        chat_boundary.set_event_publisher(router.publish_event)
        tts_boundary.set_event_publisher(router.publish_event)
        router.run()
    except BaseException as error:  # noqa: BLE001 - preserve process-boundary failure
        primary_error = error
        primary_traceback = error.__traceback__

    for owner in (theme_generation, router, dispatcher, writer):
        if owner is None:
            continue
        try:
            owner.close()
        except BaseException as error:  # noqa: BLE001 - deterministic cleanup aggregation
            if primary_error is None:
                primary_error = error
                primary_traceback = error.__traceback__
            else:
                primary_error.add_note(
                    f"Additional cleanup failure: {type(error).__name__}"
                )
    if primary_error is not None:
        raise primary_error.with_traceback(primary_traceback)
