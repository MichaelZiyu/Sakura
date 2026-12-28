import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.builtin.sakura_model_codex import plugin, transport
from sakura_cancellation import OperationCancelled
from sakura_model import ModelError


def profiles(saved=None):
    config = Mock()
    config.get.return_value = saved or {}
    config.update.return_value = "restart_required"
    return plugin.Profiles(SimpleNamespace(config=config))


def test_codex_requires_successful_generation_for_exact_draft(monkeypatch):
    service = profiles()
    assert service.catalog() == []
    draft = {"connection": {"enabled": True, "model": " example "},
             "probe": {"operation": "list_models", "id": "first"}}
    monkeypatch.setattr(plugin, "execute", lambda *args, **kwargs: {"models": ["example"]})
    service.probe(draft)
    service.worker.join(2)
    assert service.poll({})["values"]["result"]["models"] == ["example"]
    with pytest.raises(ModelError, match="测试"):
        service.save(draft)
    draft["probe"].update(operation="test_connection", id="next")
    service.probe(draft)
    service.worker.join(2)
    assert service.poll({})["values"]["result"]["state"] == "completed"
    with pytest.raises(ModelError, match="测试"):
        service.save({"connection": {"enabled": True, "model": "another"}})
    service.save(draft)
    service.context.config.update.assert_called_once_with({"enabled": True, "model": "example",
                                                          "effort": "", "efforts": {}})
    assert service.catalog() == []
    active = profiles({"enabled": True, "model": "example"})
    assert active.catalog()[0]["models"][0]["supportsTools"] is True
    assert active.resolve("local", "example") == {"model": "example", "effort": ""}
    with pytest.raises(ModelError):
        active.resolve("local", "other")
    with pytest.raises(ModelError):
        active.save({"connection": {"enabled": True, "model": " "}})
    active.save({"connection": {"enabled": False, "model": "example"}})


def test_effort_persists_for_existing_model_without_another_probe():
    saved = {"enabled": True, "model": "luna", "efforts": {"luna": ["low", "medium"]}}
    service = profiles(saved)
    draft = {"connection": {"enabled": True, "model": "luna", "effort": "low"}}
    service.save(draft)
    persisted = service.context.config.update.call_args.args[0]
    assert persisted == dict(saved, effort="low")
    assert profiles(persisted).resolve("local", "luna")["effort"] == "low"
    assert service.resolve("local", "luna")["effort"] == ""
    for invalid in ("max", "invalid"):
        with pytest.raises(ModelError, match="推理强度"):
            service.save({"connection": dict(draft["connection"], effort=invalid)})


def test_codex_effort_catalog_and_probe(monkeypatch):
    service = profiles()
    execute = Mock(return_value={"models": ["first"], "efforts": {"first": ["medium", "high"]}})
    monkeypatch.setattr(plugin, "execute", execute)
    values = {"connection": {"enabled": True, "model": "first", "effort": "high"},
              "probe": {"operation": "list_models", "id": "list"}}
    service.probe(values)
    service.worker.join(2)
    assert service.poll({})["values"]["result"]["efforts"] == {"first": ["medium", "high"]}
    values["probe"] = {"operation": "test_connection", "id": "test"}
    service.probe(values)
    service.worker.join(2)
    assert execute.call_args.args[0]["effort"] == "high"
    service.save(values)
    assert service.context.config.update.call_args.args[0]["efforts"] == {"first": ["medium", "high"]}


def test_codex_cancel_stops_worker_and_does_not_verify(monkeypatch):
    service = profiles()
    draft = {"connection": {"enabled": True, "model": "example"},
             "probe": {"operation": "test_connection", "id": "one"}}

    def wait(*args, cancel_checker, **kwargs):
        assert service.stop.wait(2)
        cancel_checker()

    monkeypatch.setattr(plugin, "execute", wait)
    service.probe(draft)
    service.cancel({"probe": {"id": "old"}})
    assert not service.stop.is_set()
    service.cancel(draft)
    service.close()
    assert service.poll({})["values"]["result"]["state"] == "cancelled"
    with pytest.raises(ModelError):
        service.save(draft)


def test_codex_translates_roles_history_schema_and_images():
    instructions, text, schema, images = transport.prompt({
        "messages": [{"role": "system", "content": "角色设定"},
                     {"role": "assistant", "content": "上一轮"},
                     {"role": "user", "content": [{"type": "text", "text": "你好"}]}],
        "responseFormat": {"type": "json_schema", "json_schema": {"schema": {"type": "object"}}},
    })
    assert "角色设定" in instructions and "角色设定" not in text
    assert text.index("上一轮") < text.index("你好")
    assert schema == {"type": "object"}
    with pytest.raises(ModelError, match="文本"):
        transport.prompt({"messages": [{"role": "user", "content": [{"type": "image_url"}]}]})
    assert not images
    request = {"tools": [{"name": "example"}], "messages": [{"role": "user", "content": [
        {"type": "image", "dataUrl": "data:image/png;base64,AAAA"}]}]}
    _, text, schema, images = transport.prompt(request)
    assert images == ["data:image/png;base64,AAAA"] and "base64" not in text
    assert schema["properties"]["tool"]["enum"] == ["", "example"]
    with pytest.raises(ModelError, match="工具"):
        transport.decode('{"tool":"unknown","arguments":"{}"}', request)
    with pytest.raises(OperationCancelled):
        transport.execute({}, {}, cancel_checker=Mock(side_effect=OperationCancelled), progress=Mock())


def test_codex_login_only_opens_official_browser_page(monkeypatch):
    from unittest.mock import AsyncMock
    handle = SimpleNamespace(auth_url="https://auth.openai.com/authorize",
                             wait=AsyncMock(return_value=SimpleNamespace(success=True)), cancel=AsyncMock())
    client = SimpleNamespace(login_chatgpt=AsyncMock(return_value=handle))
    browser = Mock(return_value=True)
    monkeypatch.setattr(transport.webbrowser, "open", browser)
    asyncio.run(transport.login(client))
    browser.assert_called_once_with(handle.auth_url)
    handle.auth_url = "https://example.com"
    with pytest.raises(ModelError):
        asyncio.run(transport.login(client))
    assert browser.call_count == 1
    handle.cancel.assert_awaited_once()

@pytest.mark.parametrize("mode", ["image", "tools"])
def test_codex_live(mode, monkeypatch):
    import base64
    import io
    import json
    import os
    import uuid
    from pathlib import Path
    model = os.getenv("SAKURA_TEST_CODEX_MODEL")
    if not model:
        pytest.skip("explicit live Codex opt-in required")
    monkeypatch.syspath_prepend(str(Path("plugins/dependencies/sakura.model.codex").resolve()))

    def generate(request):
        return transport.execute({"model": model}, request, cancel_checker=lambda: None, progress=None)["message"]

    if mode == "image":
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (256, 256), "blue").save(buf, "PNG")
        response = generate({"messages": [{"role": "user", "content": [
            {"type": "text", "text": "Name the color in English lowercase."},
            {"type": "image", "dataUrl": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()}]}],
            "responseFormat": {"type": "json_schema", "json_schema": {"schema": {
                "type": "object", "properties": {"color": {"type": "string"}},
                "required": ["color"], "additionalProperties": False}}}})
        assert json.loads(response["content"]) == {"color": "blue"}
        return
    from app.plugin_sdk.sakura_tools import Tool, ToolRegistry
    secret = uuid.uuid4().hex
    registry = ToolRegistry([Tool("read_sample", "Get the sample value", handler=lambda _: secret)])
    request = {"messages": [{"role": "user", "content": "Call read_sample then reply only with its exact value."}],
               "tools": [t["function"] for t in registry.describe_openai_tools()]}
    response = generate(request)
    call, = response["toolCalls"]
    result = registry.execute(call["name"], json.loads(call["arguments"]))
    assert result.success
    request["messages"].extend([response, {"role": "tool", "toolCallId": call["id"], "content": result.content}])
    assert generate(request)["content"].strip() == secret
