"""Shared numeric character and Assistant fixture for integration and browser tests."""

import json
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock

import yaml

from app.config.character_resources import CharacterVisualResource
from app.core_host.plugin_application import PluginApplicationHost
from app.plugin_sdk.sakura_tools import ToolRegistry
from app.storage.runtime_roots import RuntimeRoots

_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/visual_numeric"
NUMERIC_PLUGIN = (_FIXTURE / "plugin.py").read_text(encoding="utf-8")


@contextmanager
def numeric_application(tmp_path: Path, plugin_code: str = NUMERIC_PLUGIN, *, manifest_extra=None):
    distribution, user = tmp_path / "distribution", tmp_path / "user"
    plugin = distribution / "plugins/builtin/numeric"
    plugin.mkdir(parents=True)
    (plugin / "plugin.py").write_text(plugin_code, encoding="utf-8")
    (plugin / "renderer.js").write_text((_FIXTURE / "frontend/renderer.js").read_text(encoding="utf-8"), encoding="utf-8")
    (plugin / "editor.js").write_text((_FIXTURE / "frontend/editor.js").read_text(encoding="utf-8"), encoding="utf-8")
    (plugin / "plugin.yaml").write_text(yaml.safe_dump({
        "api": 4, "id": "fixture.numeric", "entry": "plugin:Plugin",
        "provides": ["fixture.numeric.control"], "requires": ["sakura.host.character"],
        "visuals": [{"type": "fixture.numeric@1", "service": "fixture.numeric.control", "contract": 1, "renderer": "renderer.js", "editor": "editor.js"}],
        **(manifest_extra or {}),
    }), encoding="utf-8")
    package = user / "characters/character"
    model = package / "numeric"
    model.mkdir(parents=True)
    (model / "resource.json").write_text('{"maxAngle": 20}', encoding="utf-8")
    (package / "card.md").write_text("角色人设", encoding="utf-8")
    (package / "character.json").write_text(json.dumps({
        "id": "character", "display_name": "角色", "card": "card.md",
        "visuals": {"resources": [{"id": "numeric-1", "type": "fixture.numeric@1", "root": "numeric", "entry": "resource.json"}], "default": "numeric-1"},
    }), encoding="utf-8")
    roots = RuntimeRoots(distribution, user)
    application = PluginApplicationHost(roots, "visual-test-generation", ToolRegistry())
    application.start()
    resource = CharacterVisualResource("numeric-1", "fixture.numeric@1", "numeric", "resource.json")
    try:
        yield application, package, resource
    finally:
        application.close()


def numeric_control(resource, payload):
    return {"version": 1, "resourceId": resource.id, "payload": payload}


def numeric_assistant(binding, resource, payload):
    from sakura_assistant.agent.runtime import AgentRuntime
    from sakura_assistant.llm.api_client import AssistantModelClient, ChatCompletionTurn, DialogueSettings
    from sakura_assistant.llm.chat_reply import parse_chat_reply

    raw = json.dumps({"segments": [{"ja": "こんにちは", "zh": "你好", "tone": "中性", "control": numeric_control(resource, payload)}]})
    client = MagicMock(spec=AssistantModelClient)
    client.settings = DialogueSettings(model="model")
    client.complete_with_tools.return_value = ChatCompletionTurn(content=raw, tool_calls=[], message={"role": "assistant", "content": raw})
    client.chat.return_value = parse_chat_reply(raw)
    client.resolve_dialogue_params.return_value = (0.8, {})
    runtime = AgentRuntime(client, "测试角色", character_id="character")
    runtime.set_visual_binding(binding)
    return runtime
