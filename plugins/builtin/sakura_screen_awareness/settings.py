from dataclasses import dataclass


@dataclass(frozen=True)
class ScreenAwarenessSettings:
    enabled: bool = False
    screen_context_resolution: str = "fullscreen"

    windows: bool = False
    on_demand: bool = False
    terminal: str = ""

    def values(self):
        return {"windows": self.windows, "onDemand": self.on_demand, "terminal": self.terminal,
                "enabled": self.enabled,
                "resolution": self.screen_context_resolution}

    @classmethod
    def parse(cls, values):
        defaults = cls().values()
        settings = {key: values.get(key, value) for key, value in defaults.items()}
        if any(type(settings[k]) is not bool for k in ("enabled", "windows", "onDemand")):
            raise ValueError("SCREEN_AWARENESS_SETTINGS_INVALID")
        if not isinstance(settings["terminal"], str):
            raise ValueError("SCREEN_AWARENESS_SETTINGS_INVALID")
        if settings["resolution"] not in {"fullscreen", "720p", "1080p", "2160p"}:
            raise ValueError("SCREEN_AWARENESS_SETTINGS_INVALID")
        return cls(settings["enabled"], settings["resolution"],
                   settings["windows"], settings["onDemand"], settings["terminal"].strip())


def settings_descriptor():
    return {"sectionId": "screen_awareness", "title": "屏幕感知", "order": 50, "presentation": {"component": "form", "alignedUnits": True, "inlineDescriptions": True},
            "fields": [
                {"key": "windows", "label": "观察窗口和活动状态", "type": "boolean", "default": False,
                 "description": "允许模型读取应用名、可见窗口标题和前台切换。Windows 还记录电脑空闲变化。"},
                {"key": "onDemand", "label": "允许模型按需截图", "type": "boolean", "default": False,
                 "description": "允许发送鼠标所在屏幕，开启窗口观察后也可截取指定窗口。"},
                {"key": "terminal", "label": "授权终端日志", "type": "string", "default": "",
                 "description": "填写单个会话的 JSONL 绝对路径，将新增命令摘要和按需输出发送给模型。留空撤权。"},
                {"key": "enabled", "label": "屏幕记忆", "type": "boolean", "default": False,
                 "description": "每 3 秒截屏，每 10 秒将新截图发给视觉对话模型。事实和推测按角色保存在本机，会消耗模型额度。"},
                {"key": "resolution", "label": "截图分辨率", "tooltip": "发送前按比例缩小，不放大截图", "type": "select", "default": "fullscreen",
                 "options": [{"value": value, "label": label} for value, label in
                             (("fullscreen", "全屏分辨率"), ("720p", "720p"), ("1080p", "1080p"), ("2160p", "2160p"))]},
            ]}
