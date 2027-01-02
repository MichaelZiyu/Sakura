"""Initialize, publish and retire a Core generation and its character session."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any, Callable

from app.plugin_sdk.sakura_cancellation import OperationCancelled
from app.plugins.runtime_v4 import CLOSE_TIMEOUT_SECONDS
from app.storage.runtime_roots import RuntimeRoots

from .character_snapshot import character_matches, project_presentation, project_summary
from .protocol import CAPABILITIES

if TYPE_CHECKING:
    from app.plugin_sdk.sakura_tools import ToolRegistry


@dataclass(frozen=True)
class HostConfig:
    roots: RuntimeRoots
    generation_id: str
    generation_number: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.roots, RuntimeRoots):
            raise TypeError("roots must be RuntimeRoots")
        if not self.generation_id.strip():
            raise ValueError("generation_id must not be empty")
        if (
            isinstance(self.generation_number, bool)
            or not isinstance(self.generation_number, int)
            or self.generation_number < 1
        ):
            raise ValueError("generation_number must be a positive integer")

    @property
    def distribution_root(self) -> Path:
        return self.roots.distribution_root

    @property
    def user_root(self) -> Path:
        return self.roots.user_root


class InitializeError(ValueError):
    pass


class InitializationShutdownTimeout(TimeoutError):
    code = "SHUTDOWN_DURING_INITIALIZE"


def create_assistant_initializer(
    roots: RuntimeRoots, tool_registry: ToolRegistry,
) -> object:
    from .assistant_adapter import AssistantAdapter

    return AssistantAdapter(roots)


class ReadinessController:
    """Owns one background Assistant initialization for one generation."""

    def __init__(
        self,
        config: HostConfig,
        *,
        initializer_factory: Callable[
            [RuntimeRoots, ToolRegistry], object
        ] = create_assistant_initializer,
    ) -> None:
        self._config = config
        self._initializer_factory = initializer_factory
        from .lifecycle_history import LifecycleHistory
        self._lifecycle_history = LifecycleHistory(config.user_root, config.generation_number)
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._worker: threading.Thread | None = None
        self._closed = False
        self._switching_character = False
        self._close_called = False
        self._readiness = "transport_ready"
        self._revision = 0
        self._component: dict[str, object] | None = None
        self._current_character_summary: dict[str, object] | None = None
        self._current_character_presentation: dict[str, object] | None = None
        self._session: object | None = None
        self._initializer: object | None = None
        self._initializer_close_claimed = False
        self._initializer_close_thread: threading.Thread | None = None
        self._background_close_error: BaseException | None = None
        self._tools_enabled = False
        # The production Assistant is a plugin even when a client does not
        # negotiate the optional plugin-management UI capability. Injected
        # initializers may remain self-contained for boundary tests.
        self._plugins_enabled = initializer_factory is create_assistant_initializer
        self._session_published_callback: Callable[[], None] | None = None
        self._starting_plugin_application: object | None = None
        self._plugin_application: object | None = None
        self._chat_boundary: object | None = None
        self._tts_boundary: object | None = None
        self._visual_selector = None

    def set_session_published_callback(self, callback: Callable[[], None]) -> None:
        call_now = False
        with self._lock:
            self._session_published_callback = callback
            call_now = self._session is not None and self._readiness in {"ready", "degraded"}
            application = self._plugin_application
            loaded = getattr(application, "wait_until_loaded", None)
            if call_now and callable(loaded):
                call_now = loaded(timeout=0)
        if call_now:
            callback()

    def bind_chat_boundary(self, boundary: object) -> None:
        with self._lock:
            self._chat_boundary = boundary
            application = self._plugin_application
        if application is not None:
            getattr(application, "bind_chat_boundary")(boundary)

    def bind_tts_boundary(self, boundary: object) -> None:
        with self._lock:
            self._tts_boundary = boundary
            application = self._plugin_application
        if application is not None:
            getattr(application, "bind_tts_boundary")(boundary)

    def bind_visual_selector(self, callback) -> None:
        with self._lock:
            self._visual_selector = callback
            application = self._plugin_application
        if application is not None:
            application.bind_visual_selector(callback)

    def enable_tools(self) -> None:
        with self._lock:
            if self._worker is not None:
                raise RuntimeError("tools capability must be selected before initialization")
            self._tools_enabled = True


    def enable_plugins(self) -> None:
        with self._lock:
            if self._worker is not None:
                raise RuntimeError("plugin capability must be selected before initialization")
            self._plugins_enabled = True

    def begin(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, Mapping) or payload:
            raise InitializeError("initialize payload must be an empty mapping")
        with self._lock:
            if self._closed:
                raise InitializeError("Core Host is shutting down")
            if self._worker is not None:
                return {
                    "accepted": True,
                    "alreadyStarted": True,
                    "readiness": self._readiness,
                }
            self._readiness = "initializing"
            self._component = {
                "state": "initializing",
                "code": "INITIALIZING",
                "retryable": False,
            }
            self._revision = 1
            self._worker = threading.Thread(
                target=self._initialize,
                name="sakura-core-host-initialize",
            )
            self._worker.start()
            return {
                "accepted": True,
                "alreadyStarted": False,
                "readiness": "initializing",
            }

    def readiness(self) -> str:
        with self._lock:
            return self._readiness

    def published_session(self) -> object | None:
        """Return the generation's fully initialized Assistant session, if any."""
        with self._lock:
            if self._closed or self._readiness not in {"ready", "degraded"}:
                return None
            return self._session

    def record_normal_shutdown(self) -> None:
        with self._lock:
            character_id = getattr(getattr(self._session, "character", None), "id", None)
            if character_id is None and self._current_character_presentation is not None:
                character_id = self._current_character_presentation["characterId"]
        self._lifecycle_history.finish(character_id)

    def published_character_presentation(self) -> dict[str, object] | None:
        """Return the generation-frozen character even when chat still needs setup."""

        self._refresh_visual_presentation()
        with self._lock:
            if self._closed:
                return None
            return deepcopy(self._current_character_presentation)

    def published_plugin_application(self) -> object | None:
        """Return the generation-scoped plugin owner, independent of Assistant readiness."""

        with self._lock:
            if self._closed:
                return None
            return self._plugin_application


    def refresh_assistant_binding(self) -> None:
        """Publish a replacement at the plugin operation, never inside a send."""
        from app.plugins.runtime_v4 import PluginRuntimeError

        with self._lock:
            if self._closed or self._readiness == "initializing":
                return
            application = self._plugin_application
            session = self._session
        if application is None:
            return
        try:
            current = application.service_identity("sakura.assistant")
        except PluginRuntimeError as error:
            if error.code != "SERVICE_MISSING":
                raise
            current = None
        previous = session.assistant.identity if session is not None else None
        model_changed = False
        for slot, identity in getattr(session, "model_bindings", {}).items():
            try:
                model_changed = model_changed or application.service_identity(session.model_slots[slot]["serviceKey"]) != identity
            except PluginRuntimeError:
                model_changed = True
        if current != previous or model_changed:
            self.apply_provider_configuration()

    def _notify_chat_state(self) -> None:
        # State readers call published_session(); never invoke them while the
        # publication lock is held or before the new Session is visible.
        with self._lock:
            application = self._plugin_application
        notify = getattr(getattr(application, "chat", None), "notify_state", None)
        if callable(notify):
            notify()

    def apply_provider_configuration(self) -> None:
        """Apply Provider settings or replace/retire only the Assistant Session."""
        with self._lock:
            if self._closed:
                raise OperationCancelled()
            if self._worker is None:
                # No runtime has been created yet.  The eventual initialize
                # pass will read the newly persisted configuration directly.
                return
            session = self._session
            initializer = self._initializer
            plugin_application = self._plugin_application
        if initializer is None:
            raise RuntimeError("ASSISTANT_INITIALIZER_UNAVAILABLE")
        result = getattr(initializer, "initialize")(self._cancel)
        if result.state == "failed":
            self._reject_provider_configuration(result, session, plugin_application)
        candidate = None
        try:
            summary = project_summary(result.current_character_summary)
            presentation = self._project_presentation(result.current_character_presentation)
            prepare = getattr(plugin_application, "prepare_character", None)
            if callable(prepare) and (result.session is not None or presentation is not None):
                from app.config.character_loader import CharacterRegistry
                character = (result.session.character if result.session is not None else
                    CharacterRegistry(self._config.user_root).get(presentation["characterId"]))
                candidate = prepare(character, strict=True)
                presentation = self._project_presentation(candidate.presentation)
            self._validate_character_projection(summary, presentation)
            with self._lock:
                if self._closed or self._session is not session:
                    raise OperationCancelled()
                if plugin_application is not None:
                    if result.session is not None:
                        if candidate is not None:
                            plugin_application.bind_session(result.session, prepared_character=candidate)
                        else:
                            plugin_application.bind_session(result.session)
                    elif candidate is not None:
                        plugin_application.publish_character(candidate)
                        plugin_application.retire_session()
                    elif session is not None:
                        plugin_application.unbind_session()
                self._readiness = result.state
                self._component = {"state": result.state, "code": result.code, "message": result.message, "retryable": result.retryable}
                self._current_character_summary = summary
                self._current_character_presentation = presentation
                self._session = result.session
                self._revision += 1
                callback = self._session_published_callback if result.session is not None else None
                loaded = getattr(plugin_application, "wait_until_loaded", None)
                if callback is not None and callable(loaded) and not loaded(timeout=0):
                    callback = None
        except BaseException as error:
            if candidate is not None:
                candidate.close()
            if isinstance(error, OperationCancelled):
                raise
            from .assistant_adapter import ReadinessResult, report_assistant_failure
            report_assistant_failure(error, stage="session_bind", code="SESSION_BIND_FAILED")
            failed = ReadinessResult("failed", "SESSION_BIND_FAILED", "Assistant 会话未能完成绑定。", False, None)
            self._reject_provider_configuration(failed, session, plugin_application)
        self._notify_chat_state()
        if callback is not None:
            try:
                callback()
            except Exception:
                # Optional warmup cannot turn an already-published save into failure.
                pass

    def _reject_provider_configuration(self, result, session, application):
        """Keep the last usable Session; never retain a revoked provider scope."""
        valid = session is not None
        identity = getattr(getattr(session, "assistant", None), "identity", None)
        if valid and application is not None and identity is not None:
            from app.plugins.runtime_v4 import PluginRuntimeError
            try:
                valid = application.service_identity("sakura.assistant") == identity
            except PluginRuntimeError:
                valid = False
            for slot, model_identity in getattr(session, "model_bindings", {}).items():
                try:
                    valid = valid and application.service_identity(session.model_slots[slot]["serviceKey"]) == model_identity
                except PluginRuntimeError:
                    valid = False
        with self._lock:
            if self._closed or self._session is not session:
                raise OperationCancelled()
            if not valid:
                self._session = None
                self._readiness = result.state
                self._component = {"state": result.state, "code": result.code, "message": result.message, "retryable": result.retryable}
                self._current_character_summary = None
                self._revision += 1
        if not valid and application is not None and session is not None:
            application.unbind_session()
            self._notify_chat_state()
        raise RuntimeError(result.code)

    @staticmethod
    def _validate_character_projection(summary, presentation):
        if not character_matches(summary, presentation):
            raise RuntimeError("CHARACTER_PRESENTATION_NOT_READY")

    def _bind_initialized_result(self, initializer: object, application: object | None, result: Any) -> Any:
        """Publish a Session only after its application binding succeeds."""
        if result.session is None:
            return result
        try:
            if application is not None:
                getattr(application, "bind_session")(result.session)
            if self._cancel.is_set():
                raise OperationCancelled()
            return result
        except Exception as error:
            if application is not None:
                try:
                    getattr(application, "unbind_session")()
                except Exception as cleanup_error:
                    error.add_note(f"Session unbind failed: {type(cleanup_error).__name__}")
            retire = getattr(initializer, "retire_session", None)
            if callable(retire):
                retire()
            if isinstance(error, OperationCancelled):
                raise
            from .assistant_adapter import ReadinessResult, report_assistant_failure

            report_assistant_failure(error, stage="session_bind", code="SESSION_BIND_FAILED")

            return ReadinessResult(
                state="failed",
                code="SESSION_BIND_FAILED",
                message="Assistant 会话未能完成绑定。",
                retryable=False,
                current_character_summary=None,
                current_character_presentation=result.current_character_presentation,
            )

    def switch_character_session(self) -> None:
        with self._lock:
            if self._closed or self._switching_character or self._readiness == "initializing":
                raise RuntimeError("CHARACTER_SWITCH_NOT_READY")
            self._switching_character = True
        try:
            self.apply_provider_configuration()
        finally:
            with self._lock:
                self._switching_character = False

    def apply_character_configuration(self) -> None:
        from dataclasses import replace
        from app.config.character_loader import CharacterRegistry, load_character_system_prompt
        from app.config.settings_service import AppSettingsService
        from app.core_host.assistant_adapter import project_current_character_summary
        from app.core_host.character_presentation import project_character_presentation

        registry = CharacterRegistry(self._config.user_root)
        character_id = AppSettingsService(self._config.user_root).load_current_character_id(registry)
        if not character_id:
            return
        character = registry.get(character_id)
        with self._lock:
            if self._closed:
                raise OperationCancelled()
            session = self._session
            application = self._plugin_application
        if session is not None:
            if session.character.id != character_id:
                raise ValueError("CHARACTER_SESSION_MISMATCH")
            replacement = replace(session, character=character, system_prompt=load_character_system_prompt(character))
        else:
            replacement = None
        summary = project_current_character_summary(character) if session is not None else None
        prepare = getattr(application, "prepare_character", None)
        candidate = prepare(character, strict=True) if callable(prepare) else None
        try:
            presentation = self._project_presentation(
                candidate.presentation if candidate is not None else project_character_presentation(character))
            self._validate_character_projection(summary, presentation)
            with self._lock:
                if self._closed or self._session is not session:
                    raise OperationCancelled()
                if candidate is not None:
                    if replacement is not None:
                        application.bind_session(replacement, prepared_character=candidate)
                    else:
                        application.publish_character(candidate)
                self._session = replacement
                self._current_character_summary = summary
                self._current_character_presentation = presentation
                self._revision += 1
        except BaseException:
            if candidate is not None:
                candidate.close()
            raise
        self._notify_chat_state()

    def apply_tool_runtime_settings(self, settings: object) -> None:
        with self._lock:
            session = self._session
        if session is not None:
            session.loop_settings = settings

    def snapshot(self) -> dict[str, Any]:
        self._refresh_visual_presentation()
        with self._lock:
            components = {}
            if self._component is not None:
                components["assistant"] = dict(self._component)
            return {
                "schemaVersion": 1,
                "generationId": self._config.generation_id,
                "generationNumber": self._config.generation_number,
                "revision": self._revision,
                "readiness": self._readiness,
                "components": components,
                "capabilities": list(CAPABILITIES),
                "currentCharacterSummary": deepcopy(
                    self._current_character_summary
                ),
                "characterPresentation": deepcopy(
                    self._current_character_presentation
                ),
                "activeInteractionSummary": None,
                "coreConfigRevision": 0,
            }

    def minimal_snapshot(self, chat_boundary: object | None) -> dict[str, Any]:
        self._refresh_visual_presentation()
        with self._lock:
            readiness = self._readiness
            revision = self._revision
            components = {"assistant": dict(self._component)} if self._component else {}
            summary = deepcopy(self._current_character_summary)
            presentation = deepcopy(
                self._current_character_presentation
            )
        if chat_boundary is None:
            return {
                "generationId": self._config.generation_id,
                "revision": revision,
                "readiness": readiness,
                "components": components,
                "currentCharacterSummary": summary,
                "characterPresentation": presentation,
                "activeInteractionSummary": None,
            }
        snapshot = getattr(chat_boundary, "snapshot_fields")(
            readiness,
            summary,
            base_revision=revision,
        )
        snapshot["characterPresentation"] = presentation
        snapshot["components"] = components
        return snapshot

    def close(self) -> None:
        with self._lock:
            if self._close_called:
                return
            self._close_called = True
            self._closed = True
            self._cancel.set()
            self._session = None
            worker = self._worker
            initializer = self._claim_initializer_close_locked()
            plugin_application = self._plugin_application
            self._plugin_application = None
            starting_application = self._starting_plugin_application
            self._starting_plugin_application = None
        if initializer is not None:
            self._start_initializer_close(initializer)
        # Plugin startup can be waiting on its process. Stop that owned process
        # before joining the initializer which is waiting for startup to finish.
        self._close_application_resources([plugin_application, starting_application])
        deadline = monotonic() + CLOSE_TIMEOUT_SECONDS
        if worker is not None:
            worker.join(timeout=max(0.0, deadline - monotonic()))
        with self._lock:
            close_thread = self._initializer_close_thread
        if close_thread is not None:
            close_thread.join(timeout=max(0.0, deadline - monotonic()))
        with self._lock:
            background_error = self._background_close_error
            self._background_close_error = None
        primary_error: BaseException | None = background_error
        primary_traceback = (
            background_error.__traceback__ if background_error is not None else None
        )
        if (worker is not None and worker.is_alive()) or (
            close_thread is not None and close_thread.is_alive()
        ):
            timeout_error = InitializationShutdownTimeout(
                "Assistant cleanup did not stop before shutdown deadline",
            )
            if primary_error is None:
                primary_error = timeout_error
                primary_traceback = timeout_error.__traceback__
            else:
                self._add_cleanup_note(primary_error, timeout_error)
        if primary_error is not None:
            raise primary_error.with_traceback(primary_traceback)

    def _close_application_resources(self, resources: list[object | None]) -> None:
        for resource in reversed(resources):
            if resource is None:
                continue
            try:
                getattr(resource, "close")()
            except BaseException as error:  # noqa: BLE001 - preserve shutdown failure
                with self._lock:
                    if self._background_close_error is None:
                        self._background_close_error = error
                    else:
                        self._add_cleanup_note(self._background_close_error, error)


    def _initialize(self) -> None:
        initializer: object | None = None
        plugin_application: object | None = None
        session_callback: Callable[[], None] | None = None
        unpublished_resources: list[object | None] = []
        presentation = None
        stage = "plugin_application"
        try:
            with self._lock:
                tools_enabled = self._tools_enabled
                plugins_enabled = self._plugins_enabled
            if tools_enabled:
                from app.core_host.tools import create_runtime_v2_tool_registry

                application_tools = create_runtime_v2_tool_registry()
            else:
                from app.plugin_sdk.sakura_tools import ToolRegistry

                application_tools = ToolRegistry([])
            if plugins_enabled:
                from app.core_host.plugin_application import PluginApplicationHost

                plugin_application = PluginApplicationHost(
                    self._config.roots,
                    self._config.generation_id,
                    application_tools,
                )
                unpublished_resources.append(plugin_application)
                with self._lock:
                    chat_boundary = self._chat_boundary
                    tts_boundary = self._tts_boundary
                    visual_selector = self._visual_selector
                if chat_boundary is not None:
                    plugin_application.bind_chat_boundary(chat_boundary)
                if tts_boundary is not None:
                    plugin_application.bind_tts_boundary(tts_boundary)
                if visual_selector is not None:
                    plugin_application.bind_visual_selector(visual_selector)
                with self._lock:
                    if self._closed:
                        return
                    self._starting_plugin_application = plugin_application
                    unpublished_resources.clear()
                try:
                    presentation = self._project_presentation(
                        plugin_application.start_character_presentation()
                    )
                except BaseException:
                    with self._lock:
                        if self._starting_plugin_application is plugin_application:
                            self._starting_plugin_application = None
                            unpublished_resources.append(plugin_application)
                    raise
            with self._lock:
                application_closed = self._closed
                if not application_closed:
                    self._plugin_application = plugin_application
                    self._starting_plugin_application = None
                    self._current_character_presentation = presentation
                    self._revision += 1
                    unpublished_resources.clear()
            if application_closed:
                return

            if presentation is not None:
                self._lifecycle_history.start(str(presentation["characterId"]))

            stage = "assistant_plugin"
            if plugin_application is not None:
                plugin_application.start_assistant()
            with self._lock:
                if self._closed:
                    return

            stage = "assistant_initializer"
            initializer = self._initializer_factory(
                self._config.roots, application_tools,
            )
            with self._lock:
                self._initializer = initializer
                close_now = self._closed
                claimed = self._claim_initializer_close_locked() if close_now else None
            if claimed is not None:
                self._start_initializer_close(claimed)
                return

            bind_application = getattr(initializer, "bind_application", None)
            if callable(bind_application):
                bind_application(plugin_application)
            initialize = getattr(initializer, "initialize")
            result = initialize(self._cancel)
            result = self._bind_initialized_result(initializer, plugin_application, result)
            summary = project_summary(result.current_character_summary)
            presentation = self._project_presentation(result.current_character_presentation) or presentation
            project = getattr(plugin_application, "visual_presentation", None)
            if callable(project):
                presentation = self._project_presentation(project()) or presentation
            character_id = getattr(getattr(result.session, "character", None), "id", None)
            if character_id and not self._cancel.is_set():
                self._lifecycle_history.start(character_id)
            with self._lock:
                if self._closed:
                    claimed = self._claim_initializer_close_locked()
                else:
                    self._readiness = result.state
                    self._component = {
                        "state": result.state,
                        "code": result.code,
                        "message": result.message,
                        "retryable": result.retryable,
                    }
                    self._current_character_summary = summary
                    self._current_character_presentation = presentation
                    self._session = result.session
                    self._revision += 1
                    claimed = None
            if claimed is not None:
                self._start_initializer_close(claimed)
        except BaseException as error:  # noqa: BLE001 - publish a stable, sanitized readiness
            with self._lock:
                if self._closed:
                    claimed = self._claim_initializer_close_locked()
                else:
                    from .assistant_adapter import report_assistant_failure

                    report_assistant_failure(error, stage=stage, code="ASSISTANT_INITIALIZATION_FAILED")
                    self._readiness = "failed"
                    self._component = {
                        "state": "failed",
                        "code": "ASSISTANT_INITIALIZATION_FAILED",
                        "retryable": False,
                    }
                    self._current_character_summary = None
                    self._session = None
                    self._revision += 1
                    claimed = None
            if claimed is not None:
                self._start_initializer_close(claimed)

        finally:
            # Finish optional startup on the same owned worker, after publishing
            # visual and chat readiness. Its failures cannot revoke either.
            self._notify_chat_state()
            with self._lock:
                finish_plugins = not self._closed and self._plugin_application is plugin_application and plugin_application is not None
            if finish_plugins:
                try:
                    plugin_application.start()
                except BaseException:
                    # The application records its original startup failure.
                    # Already-published Assistant/visual state remains usable.
                    pass
            with self._lock:
                session_callback = (
                    self._session_published_callback
                    if not self._closed and self._session is not None and self._readiness in {"ready", "degraded"}
                    else None
                )
            if session_callback is not None:
                try:
                    # This worker already published chat readiness. Optional TTS
                    # services must finish registering before startup warmup.
                    session_callback()
                except Exception:
                    # TTS warmup is optional and must not alter Core readiness.
                    pass
            # The controller owns starting/published applications; only resources
            # never claimed by it or returned after failed startup remain here.
            self._close_application_resources(unpublished_resources)

    def _claim_initializer_close_locked(self) -> object | None:
        if self._initializer is None or self._initializer_close_claimed:
            return None
        self._initializer_close_claimed = True
        return self._initializer

    def _start_initializer_close(self, initializer: object) -> None:
        def close_owned_initializer() -> None:
            try:
                self._close_initializer(initializer)
            except BaseException as error:  # noqa: BLE001 - transferred to lifecycle owner
                with self._lock:
                    if self._background_close_error is None:
                        self._background_close_error = error
                    else:
                        self._add_cleanup_note(self._background_close_error, error)

        close_thread = threading.Thread(
            target=close_owned_initializer,
            name="sakura-core-host-initializer-close",
            daemon=True,
        )
        with self._lock:
            self._initializer_close_thread = close_thread
        close_thread.start()

    @staticmethod
    def _close_initializer(initializer: object) -> None:
        close = getattr(initializer, "close", None)
        if callable(close):
            close()

    def _project_presentation(self, presentation: object) -> dict[str, object] | None:
        return project_presentation(presentation, self._config.generation_id)

    def _refresh_visual_presentation(self) -> None:
        with self._lock:
            application = self._plugin_application
            revision = self._revision
            if self._closed or self._switching_character:
                return
        project = getattr(application, "visual_presentation", None)
        if not callable(project):
            return
        value = project()
        if value is None:
            return
        projected = self._project_presentation(value)
        with self._lock:
            # A provider call may span a character switch. Never combine the
            # previous Session summary with the next character's visual (or
            # publish a late result over an already committed new Session).
            if self._closed or self._switching_character or revision != self._revision:
                return
            summary = self._current_character_summary
            if not character_matches(summary, projected):
                return
            if application is self._plugin_application and projected != self._current_character_presentation:
                self._current_character_presentation = projected
                self._revision += 1

    @staticmethod
    def _add_cleanup_note(primary: BaseException, additional: BaseException) -> None:
        primary.add_note(f"Additional cleanup failure: {type(additional).__name__}")
