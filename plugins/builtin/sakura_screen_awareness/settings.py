from dataclasses import dataclass


@dataclass(frozen=True)
class ScreenAwarenessSettings:
    enabled: bool = True
    check_interval_minutes: int = 20
    cooldown_minutes: int = 10
    screen_context_batch_limit: int = 6
    screen_context_resolution: str = "fullscreen"

    autonomous: bool = True
    windows: bool = False
    on_demand: bool = False
    terminal: str = ""

    def normalized(self):
        return self

    def allows_screen_context(self):
        return self.enabled

    def values(self):
        return {"windows": self.windows, "onDemand": self.on_demand, "terminal": self.terminal,
                "autonomous": self.autonomous, "enabled": self.enabled, "checkIntervalMinutes": self.check_interval_minutes,
                "cooldownMinutes": self.cooldown_minutes, "batchLimit": self.screen_context_batch_limit,
                "resolution": self.screen_context_resolution}

    @classmethod
    def parse(cls, values):
        defaults = cls().values()
        settings = {key: values.get(key, value) for key, value in defaults.items()}
        if any(type(settings[k]) is not bool for k in ("enabled", "autonomous", "windows", "onDemand")):
            raise ValueError("SCREEN_AWARENESS_SETTINGS_INVALID")
        if not isinstance(settings["terminal"], str):
            raise ValueError("SCREEN_AWARENESS_SETTINGS_INVALID")
        for key, maximum in (("checkIntervalMinutes", 120), ("cooldownMinutes", 120), ("batchLimit", 20)):
            if type(settings[key]) is not int or not 1 <= settings[key] <= maximum:
                raise ValueError("SCREEN_AWARENESS_SETTINGS_INVALID")
        if settings["resolution"] not in {"fullscreen", "720p", "1080p", "2160p"}:
            raise ValueError("SCREEN_AWARENESS_SETTINGS_INVALID")
        return cls(settings["enabled"], settings["checkIntervalMinutes"], settings["cooldownMinutes"],
                   settings["batchLimit"], settings["resolution"], settings["autonomous"],
                   settings["windows"], settings["onDemand"], settings["terminal"].strip())


def settings_descriptor():
    return {"sectionId": "screen_awareness", "title": "主动屏幕感知", "order": 50, "presentation": {"component": "form", "alignedUnits": True, "inlineDescriptions": True},
            "fields": [
                {"key": "windows", "label": "观察窗口和活动状态", "type": "boolean", "default": False,
                 "description": "允许模型读取应用名、可见窗口标题和前台切换。Windows 还记录电脑空闲变化。"},
                {"key": "onDemand", "label": "允许模型按需截图", "type": "boolean", "default": False,
                 "description": "允许发送鼠标所在屏幕，开启窗口观察后也可截取指定窗口。"},
                {"key": "terminal", "label": "授权终端日志", "type": "string", "default": "",
                 "description": "填写单个会话的 JSONL 绝对路径，将新增命令摘要和按需输出发送给模型。留空撤权。"},
                {"key": "autonomous", "label": "空闲自主活动", "type": "boolean", "default": True,
                 "description": "空闲时逐渐提高自主活动概率。关闭后仍可等待用户回应。"},
                {"key": "enabled", "label": "定时截图", "type": "boolean", "default": True,
                 "description": "在等待到期或自主活动时附带近期截图，图片将发送给模型。"},
                {"key": "cooldownMinutes", "label": "自主活动判定间隔", "unit": "分钟", "type": "integer", "default": 10, "minimum": 1, "maximum": 120,
                 "description": "空闲超过截图间隔后，每隔此时长判定一次。",
                 "enabledWhen": {"field": "autonomous", "equals": "true"}},
                {"key": "checkIntervalMinutes", "label": "截图间隔", "unit": "分钟", "type": "integer", "default": 20, "minimum": 1, "maximum": 120,
                 "description": "空闲判定前的等待时间，也是两次定时截图的最短间隔。"},
                {"key": "batchLimit", "label": "截图上限", "unit": "张", "type": "integer", "default": 6, "minimum": 1, "maximum": 20,
                 "description": "角色单次查看的截图数量上限。超出时保留最新截图，无需攒满。",
                 "enabledWhen": {"field": "enabled", "equals": "true"}},
                {"key": "resolution", "label": "截图分辨率", "tooltip": "发送前按比例缩小，不放大截图", "type": "select", "default": "fullscreen",
                 "options": [{"value": value, "label": label} for value, label in
                             (("fullscreen", "全屏分辨率"), ("720p", "720p"), ("1080p", "1080p"), ("2160p", "2160p"))]},
            ]}
