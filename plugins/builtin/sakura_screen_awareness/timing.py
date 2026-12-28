"""One session-local countdown, driven by chat facts and presentation events."""
import sys
import time

if sys.platform == "win32":
    import ctypes

    def awake_time():
        ticks = ctypes.c_uint64()
        if not ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(ticks)):
            raise ctypes.WinError()
        return ticks.value / 10_000_000
else:
    awake_time = time.monotonic


class TurnTimer:
    def __init__(self, clock, draw):
        self.clock = clock
        self.draw = draw
        self.identity = None
        self.reset()

    def reset(self):
        self.pending = self.expectation = self.operation = None
        self.started = None
        self.elapsed = 0
        self.checks = 0

    def observe(self, facts, events):
        now = self.clock()
        identity = (facts["sessionId"], facts.get("interactionRevision", 0))
        if self.identity != identity:
            self.identity = identity
            self.reset()
        for kind, event, at in events:
            op = event["operationId"]
            if kind == "ready":
                if (event["sessionId"], event["interactionRevision"]) != identity or self.operation == op:
                    continue
                self.reset()
                self.operation = op
                self.expectation = event.get("expectation")
                if event["hasSpeech"]:
                    self.pending = op
                else:
                    self.started = at
            elif op == self.pending:
                self.pending = None
                self.started = at
                if kind == "cancelled":
                    self.expectation = None
        if self.pending or not facts["idle"] or not identity[0]:
            if self.started is not None:
                self.elapsed += now - self.started
                self.started = None
        elif self.started is None:
            self.started = now

    def remaining(self, settings):
        if self.started is None:
            return float("inf")
        if self.expectation:
            target = self.expectation["duration"] / 60
        elif settings.autonomous:
            target = 60 * (settings.check_interval_minutes + (self.checks + 1) * settings.cooldown_minutes)
        else:
            return float("inf")
        return target - self.elapsed - (self.clock() - self.started)

    def consume(self, settings):
        if self.remaining(settings) > 0:
            return None
        if not self.expectation:
            self.checks += 1
            if self.draw() >= min(self.checks / 4, 1):
                return None
        now = self.clock()
        result = self.expectation, self.elapsed + now - self.started
        self.expectation = None
        self.elapsed = self.checks = 0
        self.started = now
        return result
