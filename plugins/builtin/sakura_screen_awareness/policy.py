"""Plugin-owned screen sampling policy.

The runtime owns the batch and rejects late captures. Sampling cannot start a turn.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from time import monotonic

try:
    from .settings import ScreenAwarenessSettings
except ImportError:
    from settings import ScreenAwarenessSettings


class ScreenAwarenessPolicy:
    def __init__(
        self, settings: ScreenAwarenessSettings, *, clock: Callable[[], float] = monotonic,
    ) -> None:
        self._clock = clock
        self._settings = settings.normalized()
        self._session = ""
        self.reset()

    def reset(self, settings: ScreenAwarenessSettings | None = None) -> None:
        if settings is not None:
            self._settings = settings.normalized()
        self._last_activity = self._last_capture = self._clock()
        self._clear_pending = True

    def step(self, facts: Mapping[str, object]) -> dict[str, object]:
        timestamp = self._clock()
        session_changed = facts["sessionId"] != self._session
        if session_changed or facts.get("reset"):
            self._session = facts["sessionId"]
            self.reset()
        if self._clear_pending:
            self._clear_pending = False
            return {"action": "clear", "sessionChanged": session_changed}
        if facts["activity"]:
            self._last_activity = timestamp
        settings = self._settings
        if not settings.allows_screen_context():
            return {"action": "none"}
        if not facts["idle"]:
            return {"action": "none"}
        interval = settings.check_interval_minutes * 60
        if min(
            timestamp - self._last_activity, timestamp - self._last_capture,
        ) >= interval:
            self._last_capture = timestamp
            return {
                "action": "capture",
                "resolution": settings.screen_context_resolution,
                "batchLimit": settings.screen_context_batch_limit,
            }
        return {"action": "none"}
