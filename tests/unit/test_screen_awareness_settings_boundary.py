import json
from types import SimpleNamespace

import pytest

from app.config.screen_settings_migration import migrate_legacy_screen_settings
from app.storage.paths import StoragePaths
from plugins.builtin.sakura_screen_awareness.settings import ScreenAwarenessSettings
from plugins.builtin.sakura_screen_awareness.plugin import ScreenAwarenessRuntime


def test_partial_save_keeps_disabled_screen_capture_and_other_preferences():
    values = {"enabled": False, "resolution": "720p"}
    config = SimpleNamespace(get=lambda: dict(values), update=lambda patch: values.update(patch) or "applied")
    runtime = ScreenAwarenessRuntime(None, None, config, None, None)
    assert runtime.save_settings({"windows": True}) == {"applicationState": "applied"}
    assert runtime.load_settings() == ScreenAwarenessSettings(windows=True, screen_context_resolution="720p").values()


@pytest.mark.parametrize("legacy", ["enabled: false", "screen_context_enabled: false"])
def test_legacy_disabled_configuration_is_imported_without_rewriting_yaml(tmp_path, legacy):
    config = tmp_path / "config/system_config.yaml"
    config.parent.mkdir()
    original = f"config_version: 1\nscreen_awareness:\n  {legacy}\n  check_interval_minutes: 7\n  screen_context_resolution: 720p\n"
    config.write_text(original, encoding="utf-8")
    migrate_legacy_screen_settings(tmp_path)
    target = StoragePaths(tmp_path).plugin_data_for("sakura.screen_awareness") / "config.json"
    values = json.loads(target.read_text(encoding="utf-8"))
    assert ScreenAwarenessSettings.parse(values) == ScreenAwarenessSettings(screen_context_resolution="720p")
    values["enabled"] = True
    target.write_text(json.dumps(values), encoding="utf-8")
    migrate_legacy_screen_settings(tmp_path)
    assert json.loads(target.read_text(encoding="utf-8"))["enabled"] is True
    assert config.read_text(encoding="utf-8") == original


def test_migration_bounds_legacy_values_and_preserves_partial_plugin_config(tmp_path):
    config = tmp_path / "config/system_config.yaml"
    config.parent.mkdir()
    config.write_text(
        "config_version: 1\nscreen_awareness:\n  check_interval_minutes: -1\n"
        "  cooldown_minutes: 999\n  screen_context_batch_limit: 99\n"
        "  screen_context_resolution: ' 1080P '\n", encoding="utf-8",
    )
    target = StoragePaths(tmp_path).plugin_data_for("sakura.screen_awareness") / "config.json"
    target.parent.mkdir(parents=True)
    target.write_text('{"enabled": false, "custom": 42}', encoding="utf-8")
    migrate_legacy_screen_settings(tmp_path)
    assert json.loads(target.read_text(encoding="utf-8")) == {
        "enabled": False, "custom": 42, "resolution": "1080p",
    }


def test_screen_awareness_upgrade_requires_opt_in_and_keeps_shared_settings(tmp_path):
    target = StoragePaths(tmp_path).plugin_data_for("sakura.screen_awareness") / "config.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({"enabled": True, "autonomous": True, "checkIntervalMinutes": 20,
                                  "batchLimit": 6, "onDemand": True, "resolution": "720p"}), encoding="utf8")
    migrate_legacy_screen_settings(tmp_path)
    assert json.loads(target.read_text(encoding="utf8")) == {
        "enabled": False, "onDemand": True, "resolution": "720p",
    }
