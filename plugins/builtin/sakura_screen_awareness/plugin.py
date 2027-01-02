from __future__ import annotations

import threading
from time import monotonic

try:
    from .environment import Environment
    from .prompts import REFLECT, Observations, WorkingChanges, perception
    from .settings import ScreenAwarenessSettings, settings_descriptor
except ImportError:
    from environment import Environment
    from prompts import REFLECT, Observations, WorkingChanges, perception
    from settings import ScreenAwarenessSettings, settings_descriptor


class ScreenAwarenessRuntime:
    def __init__(self, screen, chat, config, memory, context, *, clock=monotonic, logger=None):
        self.screen, self.chat, self.config = screen, chat, config
        self.memory, self.context = memory, context
        self.clock, self.logger = clock, logger
        self.settings = ScreenAwarenessSettings.parse(config.get())
        self.environment = None
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.workers = []

    def start(self):
        for interval, action in ((3, self.capture), (10, self.process)):
            worker = threading.Thread(target=self._run, args=(interval, action),
                                      name=f"screen-{action.__name__}", daemon=True)
            self.workers.append(worker)
            worker.start()

    def _run(self, interval, action):
        deadline = self.clock() + interval
        while not self.stop.wait(max(0, deadline - self.clock())):
            settings = self.settings
            if settings.enabled:
                try:
                    state = self.chat.current()
                    if state["sessionId"] and state["characterId"]:
                        action([state["sessionId"], state["sessionEpoch"], state["characterId"]], settings)
                except Exception as error:
                    self._failure(action.__name__, error)
            deadline += interval
            now = self.clock()
            if deadline < now:
                deadline += ((now - deadline) // interval + 1) * interval

    def _failure(self, stage, error):
        if self.logger and not self.stop.is_set():
            self.logger.warning(f"屏幕记忆处理失败（{stage}）", fields={
                "event": f"screen.memory.{stage}_failed",
                "reason_code": getattr(error, "code", type(error).__name__),
            })

    def capture(self, session, settings):
        resource = self.screen.capture({"sessionId": session[0], "resolution": settings.screen_context_resolution})
        try:
            with self.lock:
                if self.settings is settings and not self.stop.is_set():
                    self.memory.collect(session, resource["resourceId"])
                    return
        except Exception:
            self.screen.release(resource["resourceId"])
            raise
        self.screen.release(resource["resourceId"])

    def process(self, session, settings):
        from sakura_model import ModelClient
        from sakura_structured_output import require_complete_response, response_format

        def check():
            if self.stop.is_set() or settings is not self.settings:
                raise RuntimeError("MEMORY_STOPPED")

        def complete(content):
            request = {"messages": [{"role": "user", "content": content}]}
            if stage == "perception":
                request["responseFormat"] = response_format("observations", Observations.model_json_schema())
            else:
                request["responseFormat"] = response_format("working_changes", WorkingChanges.model_json_schema())
            response = client.complete(request, cancel_checker=check,
                                       usage_category="vision" if stage == "perception" else "memory_curation")
            require_complete_response(response)
            text = response["message"]["content"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError("MEMORY_EMPTY_RESPONSE")
            return text.strip()

        check()
        batch = self.memory.drain(session)
        if not batch:
            return
        frames = batch["frames"]
        client = ModelClient(self.context, batch["model"], expected_identity=batch["binding"])
        stage = "perception"
        try:
            activities = Observations.model_validate_json(complete(perception(frames))).activities
            if not activities:
                return
            if any(not 1 <= item.frame <= len(frames) for item in activities):
                raise ValueError("MEMORY_FRAME_INVALID")
            facts = [(frames[item.frame - 1]["time"], item.content)
                     for item in sorted(activities, key=lambda item: item.frame)]
            with self.lock:
                check()
                self.memory.record(session, facts, batch["revision"])
            stage = "reflect"
            for at, fact in facts:
                check()
                working = self.memory.working(session)
                try:
                    reflection = complete(REFLECT.format(working=working or "（空）", processed_raw_working=f"[{at}] {fact}"))
                    changes = WorkingChanges.model_validate_json(reflection)
                    if changes.add or changes.delete or changes.update:
                        with self.lock:
                            check()
                            self.memory.apply_working(session, changes.model_dump(), batch["revision"])
                except Exception as error:
                    self._failure(stage, error)
        except Exception as error:
            self._failure(stage, error)
        finally:
            client.close()

    def load_settings(self):
        return ScreenAwarenessSettings.parse(self.config.get()).values()

    def save_settings(self, values):
        return {"applicationState": self.config.update(values)}

    def apply_settings(self, values):
        settings = ScreenAwarenessSettings.parse(values)
        with self.lock:
            if not settings.enabled:
                self.memory.reset()
            if settings != self.settings:
                self.settings = settings
        if self.environment:
            self.environment.configure(settings)
        return "applied"

    def close(self):
        self.stop.set()
        try:
            # Release a pending capture before waiting for the capture worker.
            self.screen.close()
        finally:
            for worker in self.workers:
                worker.join()


class ScreenAwarenessPlugin:
    def setup(self, context):
        from sakura_screen import ScreenClient

        host = context.get("sakura.host.screen")
        screen = ScreenClient(host)
        runtime = ScreenAwarenessRuntime(screen, context.get("sakura.host.chat"),
                                         context.config, context.get("sakura.host.memory"), context,
                                         logger=context.get("sakura.host.logging"))
        environment = Environment(context.get("sakura.host.chat"), screen, host, context.get("sakura.host.tools"))
        runtime.environment = environment
        environment.configure(ScreenAwarenessSettings.parse(context.config.get()))
        context.get("sakura.host.context").register(
            {"providerId": "recent_environment", "description": "近期环境观察", "order": 80, "enabled": True},
            environment.context)
        context.effect(environment.close)
        context.effect(runtime.close)
        context.config.on_change(runtime.apply_settings)
        context.get("sakura.host.settings").register(settings_descriptor(), load=runtime.load_settings, save=runtime.save_settings)
        context.get("sakura.host.settings").place("screen_awareness", page_id="host:interaction", order=50)
        environment.start()
        runtime.start()
