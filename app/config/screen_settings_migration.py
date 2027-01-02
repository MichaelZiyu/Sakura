"""One-time, non-destructive import of pre-plugin screen preferences."""

import json
import os
import secrets
from pathlib import Path

from app.config.settings_service import AppSettingsService
from app.storage.paths import StoragePaths


def migrate_legacy_screen_settings(user_root: Path) -> None:
    """Seed plugin config before its process starts; legacy YAML remains read-only."""
    target = StoragePaths(user_root).plugin_data_for("sakura.screen_awareness") / "config.json"
    try:
        existing = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
    except ValueError:
        # Leave the private file to PluginConfig: its failure belongs to this
        # optional plugin, not construction of Core and the management surface.
        return
    if not isinstance(existing, dict):
        return
    obsolete = {"checkIntervalMinutes", "cooldownMinutes", "batchLimit", "autonomous"}
    if obsolete.intersection(existing):
        existing = {k: v for k, v in existing.items() if k not in obsolete and k != "enabled"}
    keys = {"enabled", "resolution"}
    if keys.issubset(existing):
        return
    values = {**AppSettingsService(user_root).legacy_screen_preferences(), **existing}
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(".config-" + secrets.token_hex(8) + ".tmp")
    try:
        temporary.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, target)
    except BaseException as error:
        try:
            temporary.unlink(missing_ok=True)
        except OSError as cleanup_error:
            error.recovery_error = cleanup_error
        raise
