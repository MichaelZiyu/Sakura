"""Codex SDK model service and model-page settings."""
from copy import deepcopy
from pathlib import Path
import threading

from sakura_cancellation import OperationCancelled
from sakura_model import ModelError
from sakura_model_provider import ModelProvider

if __package__:
    from .transport import execute
else:
    from transport import execute

SERVICE = "sakura.model.codex"
PROFILE = "local"
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")


def configuration(values, *, require_model=True):
    enabled = values.get("enabled", False)
    model = values.get("model", "")
    if not isinstance(enabled, bool) or not isinstance(model, str):
        raise ModelError("FIELD_INVALID", "Codex 设置格式无效。")
    model = model.strip()
    if enabled and require_model and not model:
        raise ModelError("FIELD_REQUIRED", "请填写或选择 Codex 模型 ID。")
    effort = values.get("effort", "")
    if effort != "" and effort not in EFFORTS:
        raise ModelError("FIELD_INVALID", "Codex 推理强度无效。")
    return {"enabled": enabled, "model": model, "effort": effort}


class Profiles:
    def __init__(self, context):
        self.context = context
        self.active = configuration(context.config.get())
        self.efforts = context.config.get().get("efforts", {})
        self.lock = threading.Lock()
        self.worker = None
        self.stop = threading.Event()
        self.status = {}
        self.verified = None

    def set_service(self, service):
        self.context.effect(self.close)

    def close(self):
        with self.lock:
            self.stop.set()
            worker = self.worker
        if worker:
            worker.join()

    def catalog(self):
        if not self.active["enabled"]:
            return []
        model = self.active["model"]
        return [{"profileId": PROFILE, "label": "Codex SDK",
                 "models": [{"modelId": model, "label": model, "supportsTools": True, "inputModalities": ["text", "image"]}]}]

    def describe(self, profile_id, model_id):
        if not self.active["enabled"] or profile_id != PROFILE or model_id != self.active["model"]:
            raise ModelError("MODEL_REFERENCE_INVALID", "请在模型页开启并配置 Codex SDK。")
        return {"contextWindowTokens": 32768, "contextWindowSource": "fallback",
                "inputModalities": ["text", "image"], "supportsTools": True}

    def resolve(self, profile_id, model_id):
        self.describe(profile_id, model_id)
        return {"model": model_id, "effort": self.active["effort"]}

    def resolve_probe(self, profile_id, values, require_model=False):
        return configuration({"enabled": True, "model": values.get("modelId", ""),
                              "effort": values.get("effort", "")}, require_model=require_model)

    def load(self):
        return {"connection": configuration(self.context.config.get()), "efforts": self.efforts,
                "probe": {}, "result": {}}

    def check_effort(self, draft):
        levels = self.efforts.get(draft["model"])
        if draft["effort"] and levels is not None and draft["effort"] not in levels:
            raise ModelError("FIELD_INVALID", "当前模型不支持该推理强度，请重新选择。")

    def save(self, values):
        draft = configuration(values["connection"])
        with self.lock:
            known = self.active["enabled"] and draft["model"] == self.active["model"]
            if draft["enabled"] and not known and draft != self.verified:
                raise ModelError("CODEX_TEST_REQUIRED", "请先测试当前 Codex 模型的连接。")
            if draft["enabled"]:
                self.check_effort(draft)
            draft["efforts"] = {draft["model"]: self.efforts[draft["model"]]} if draft["model"] in self.efforts else {}
        return {"applicationState": self.context.config.update(draft)}

    def probe(self, values):
        request = values["probe"]
        operation = request["operation"]
        if operation not in ("test_connection", "list_models", "login"):
            raise ModelError("INVALID_REQUEST")
        draft = configuration(values["connection"], require_model=operation == "test_connection")
        if not draft["enabled"]:
            raise ModelError("FIELD_REQUIRED", "请开启 Codex SDK。")
        with self.lock:
            if operation == "test_connection":
                self.check_effort(draft)
            if self.worker and self.worker.is_alive():
                raise ModelError("MODEL_PROBE_BUSY", "上一次测试仍在结束，请稍后重试。")
            self.status = {"id": request["id"], "state": "running"}
            self.stop.clear()
            if operation == "test_connection":
                self.verified = None
            self.worker = threading.Thread(target=self.run_probe, args=(draft, operation), daemon=True)
            self.worker.start()
        return self.poll(values)

    def run_probe(self, draft, operation):
        def check():
            if self.stop.is_set():
                raise OperationCancelled()

        try:
            result = execute(draft, {}, operation=operation, cancel_checker=check, progress=lambda event: None)
            check()
            with self.lock:
                if operation == "test_connection":
                    self.verified = draft
                else:
                    self.efforts = {model: [level for level in levels if level in EFFORTS]
                                    for model, levels in result.get("efforts", {}).items()}
                self.status.update(state="completed", models=result.get("models", []), efforts=self.efforts)
        except OperationCancelled:
            with self.lock:
                self.status.update(state="cancelled")
        except Exception as error:
            with self.lock:
                self.status.update(state="failed", message=str(error))

    def poll(self, values):
        with self.lock:
            return {"values": {"result": deepcopy(self.status)}}

    def cancel(self, values):
        with self.lock:
            if values["probe"]["id"] == self.status.get("id"):
                self.stop.set()
        return {}

    def register_settings(self):
        settings = self.context.get("sakura.host.settings")
        settings.register({
            "sectionId": "codex", "title": "Codex SDK", "order": 15,
            "presentation": {"component": "module",
                             "source": Path(__file__).with_name("settings.js").read_text(encoding="utf-8")},
            "fields": [{"key": "connection", "label": "连接", "type": "data", "default": {}},
                       {"key": "efforts", "label": "支持的推理强度", "type": "data", "default": {}, "readonly": True},
                       {"key": "probe", "label": "测试请求", "type": "data", "default": {}},
                       {"key": "result", "label": "测试结果", "type": "data", "default": {}, "readonly": True}],
            "actions": [{"actionId": "probe", "label": "测试连接"}, {"actionId": "poll", "label": "测试状态"},
                        {"actionId": "cancel", "label": "取消测试"}],
        }, load=self.load, save=self.save, actions={"probe": self.probe, "poll": self.poll, "cancel": self.cancel})
        settings.place("codex", page_id="host:model", order=15)


class CodexPlugin(ModelProvider):
    def setup(self, context):
        super().setup(context, profiles=Profiles(context), service_key=SERVICE, label="Codex SDK")

    def execute(self, settings, request, **kwargs):
        if kwargs.get("operation") not in ("generate", "test_connection", "list_models"):
            raise ModelError("INVALID_REQUEST")
        return execute(settings, request, **kwargs)
