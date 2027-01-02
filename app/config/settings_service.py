from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from app.plugin_sdk.sakura_assistant_contract import RuntimeLoopSettings, normalize_runtime_loop_settings
from app.config.character_loader import CharacterRegistry
from app.config.yaml_config import load_yaml_mapping, save_yaml_mapping
from app.config.models import (
    DEFAULT_THEME_SETTINGS,
    DebugLogSettings,
    ThemeSettings,
    theme_colors_to_mapping,
    theme_from_mapping,
)
from app.storage.paths import StoragePaths


CHARACTERS_CONFIG_FILE = "characters.yaml"
SYSTEM_CONFIG_FILE = "system_config.yaml"
SYSTEM_CONFIG_VERSION = 1


@dataclass(frozen=True)
class StartupSettings:
    """启动行为配置。"""

    launch_at_login: bool = False


BUBBLE_AUTO_HIDE_DEFAULT_DELAY_SECONDS = 5


@dataclass(frozen=True)
class BubbleSettings:
    """对话气泡无操作自动隐藏配置。"""

    auto_hide_enabled: bool = True
    auto_hide_delay_seconds: int = BUBBLE_AUTO_HIDE_DEFAULT_DELAY_SECONDS


@dataclass(frozen=True)
class AppSettingsService:
    """读取和保存宿主共享 YAML 配置。"""

    base_dir: Path

    @property
    def config_dir(self) -> Path:
        return StoragePaths(self.base_dir).config_dir

    @property
    def characters_config_path(self) -> Path:
        return self.config_dir / CHARACTERS_CONFIG_FILE

    @property
    def system_config_path(self) -> Path:
        return self.config_dir / SYSTEM_CONFIG_FILE

    def load_runtime_loop_settings(self) -> RuntimeLoopSettings:
        tool_loop = self._system_section("tool_loop")
        defaults = RuntimeLoopSettings()
        return normalize_runtime_loop_settings(
            RuntimeLoopSettings(
                max_agent_steps_per_turn=_int_value(
                    tool_loop.get("max_agent_steps_per_turn"),
                    defaults.max_agent_steps_per_turn,
                ),
                max_tool_calls_per_step=_int_value(
                    tool_loop.get("max_tool_calls_per_step"),
                    defaults.max_tool_calls_per_step,
                ),
                max_tool_calls_per_turn=_int_value(
                    tool_loop.get("max_tool_calls_per_turn"),
                    defaults.max_tool_calls_per_turn,
                ),
            )
        )

    def load_debug_log_settings(self) -> DebugLogSettings:
        debug = self._system_section("debug")
        return DebugLogSettings(
            enabled=_bool_value(debug.get("enabled"), True),
            body_enabled=_bool_value(debug.get("body_enabled"), False),
            file_enabled=_bool_value(debug.get("file_enabled"), True),
            profile=_log_level_value(debug.get("profile"), "info"),
            stage_debug_overlay=_bool_value(debug.get("stage_debug_overlay"), False),
            stage_collision_mask=_bool_value(debug.get("stage_collision_mask"), True),
        )

    def load_startup_settings(self) -> StartupSettings:
        startup = self._system_section("startup")
        return StartupSettings(
            launch_at_login=_bool_value(startup.get("launch_at_login"), False),
        )

    def load_theme_settings(self) -> ThemeSettings:
        ui = self._system_section("ui")
        saved = theme_from_mapping(ui.get("theme"))
        return replace(
            DEFAULT_THEME_SETTINGS,
            ai_enabled=saved.ai_enabled,
            visual_effect_mode=saved.visual_effect_mode,
        )

    def load_character_theme_overrides(self) -> dict[str, ThemeSettings]:
        ui = self._system_section("ui")
        raw = ui.get("character_theme_overrides")
        if not isinstance(raw, dict):
            return {}
        overrides: dict[str, ThemeSettings] = {}
        for character_id, value in raw.items():
            key = str(character_id).strip()
            if not key or not isinstance(value, dict):
                continue
            theme = theme_from_mapping(value).normalized()
            overrides[key] = ThemeSettings(**theme_colors_to_mapping(theme))
        return overrides

    def legacy_screen_preferences(self) -> dict[str, object]:
        """Read the old YAML once when seeding the screen plugin's own configuration."""
        legacy = self._system_section("screen_awareness")

        resolution = str(legacy.get("screen_context_resolution", "")).strip().lower()
        return {
            "enabled": False,
            "resolution": resolution if resolution in {"720p", "1080p", "2160p"} else "fullscreen",
        }

    def load_bubble_settings(self) -> BubbleSettings:
        ui = self._system_section("ui")
        return BubbleSettings(
            auto_hide_enabled=_bool_value(ui.get("bubble_auto_hide_enabled"), True),
            auto_hide_delay_seconds=_int_value(
                ui.get("bubble_auto_hide_delay_seconds"),
                BUBBLE_AUTO_HIDE_DEFAULT_DELAY_SECONDS,
            ),
        )

    def load_audio_input_device(self) -> str:
        value = self._system_section("audio_input").get("device_id", "")
        return value if isinstance(value, str) else ""

    def load_current_character_id(
        self,
        character_registry: CharacterRegistry,
    ) -> str | None:
        data = load_yaml_mapping(self.characters_config_path)
        configured = str(data.get("current_character_id", "")).strip()
        if configured in character_registry.profiles:
            return configured
        return None

    def save_current_character_id(
        self,
        character_registry: CharacterRegistry,
        character_id: str,
    ) -> None:
        self.save_character_selection(character_registry, character_id, {})

    def load_visual_selections(self) -> dict[str, str]:
        return _visual_selections(load_yaml_mapping(self.characters_config_path))

    def load_seed_import_exclusions(self) -> set[str]:
        return _seed_import_exclusions(load_yaml_mapping(self.characters_config_path))

    def selected_visual_resource(self, profile):
        resource_id = self.load_visual_selections().get(profile.id, profile.default_visual_id)
        return next((item for item in profile.visual_resources if item.id == resource_id), profile.current_visual_resource)

    def save_character_selection(self, character_registry, character_id: str, visual_selections: dict[str, str | None]) -> None:
        character_registry.get(character_id)
        data = load_yaml_mapping(self.characters_config_path)
        data["current_character_id"] = character_id
        selections = _visual_selections(data)
        for target, resource_id in visual_selections.items():
            profile = character_registry.get(target)
            if resource_id is None:
                selections.pop(target, None)
            elif any(item.id == resource_id for item in profile.visual_resources):
                selections[target] = resource_id
            else:
                raise ValueError("VISUAL_RESOURCE_NOT_FOUND")
        if selections:
            data["visual_selections"] = selections
        else:
            data.pop("visual_selections", None)
        save_yaml_mapping(self.characters_config_path, data)

    def forget_character(
        self,
        character_registry: CharacterRegistry,
        removed_id: str,
        next_character_id: str | None,
    ) -> None:
        data = load_yaml_mapping(self.characters_config_path)
        data["seed_import_exclusions"] = sorted(_seed_import_exclusions(data) | {removed_id})
        if next_character_id:
            character_registry.get(next_character_id)
            data["current_character_id"] = next_character_id
        else:
            configured = str(data.get("current_character_id", "")).strip()
            if configured == removed_id or configured not in character_registry.profiles:
                data.pop("current_character_id", None)
        selections = _visual_selections(data)
        selections.pop(removed_id, None)
        for key in [item for item in selections if item not in character_registry.profiles]:
            selections.pop(key, None)
        if selections:
            data["visual_selections"] = selections
        else:
            data.pop("visual_selections", None)
        save_yaml_mapping(self.characters_config_path, data)

    def _system_section(self, name: str) -> dict[str, Any]:
        return _mapping(self._system_document().get(name))

    def _system_document(self) -> dict[str, Any]:
        if not self.system_config_path.exists():
            return {"config_version": SYSTEM_CONFIG_VERSION}
        data = load_yaml_mapping(self.system_config_path)
        version = data.get("config_version")
        if isinstance(version, bool) or not isinstance(version, int) or version != SYSTEM_CONFIG_VERSION:
            raise ValueError("系统配置版本不受支持。")
        return data


def _visual_selections(data: dict[str, Any]) -> dict[str, str]:
    raw = data.get("visual_selections", {})
    return {key: value for key, value in raw.items() if isinstance(key, str) and isinstance(value, str)} if isinstance(raw, dict) else {}


def _seed_import_exclusions(data: dict[str, Any]) -> set[str]:
    raw = data.get("seed_import_exclusions", [])
    return {value for value in raw if isinstance(value, str) and value} if isinstance(raw, list) else set()


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _int_value(value: Any, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _bool_value(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return default


def _log_level_value(value: Any, default: str) -> str:
    """验证并规范化当前日志级别值。"""
    raw = str(value or default).strip().lower()
    if raw in {"error", "warn", "info", "debug", "trace"}:
        return raw
    return default
