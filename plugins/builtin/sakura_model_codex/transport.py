"""One ephemeral Codex thread per Sakura model request."""
import asyncio
from contextlib import suppress
import json
import tempfile
from urllib.parse import urlparse
import webbrowser

from sakura_cancellation import OperationCancelled, await_cancellable
from sakura_model import ModelError
from sakura_provider_errors import sanitize_provider_diagnostic

OVERRIDES = (
    "features.shell_tool=false", "features.hooks=false", "features.multi_agent=false",
    "features.apps=false", "features.plugins=false", "features.js_repl=false",
    "features.skip_host_skill_discovery=true", "web_search='disabled'",
    "mcp_servers={}", "project_doc_max_bytes=0",
)


def prompt(request):
    if request.get("tools"):
        raise ModelError("MODEL_TOOLS_UNSUPPORTED", "Codex 对话不支持工具调用。")
    instructions = ["Respond as the assistant in the supplied conversation. Do not use tools."]
    messages = []
    for message in request["messages"]:
        content = message["content"]
        if isinstance(content, list) and all(part.get("type") == "text" for part in content):
            content = "".join(part["text"] for part in content)
        if not isinstance(content, str):
            raise ModelError("MODEL_INPUT_UNSUPPORTED", "Codex SDK 仅支持文本，请为视觉对话选择其他模型。")
        if message["role"] in ("system", "developer"):
            instructions.append(content)
        else:
            messages.append({"role": message["role"], "content": content})
    fmt = request.get("responseFormat") or {}
    schema = fmt.get("json_schema", {}).get("schema")
    if fmt.get("type") == "json_object":
        instructions.append("Return only a JSON object.")
    return "\n\n".join(instructions), json.dumps(messages, ensure_ascii=False), schema


async def login(client):
    handle = await client.login_chatgpt()
    try:
        url = urlparse(handle.auth_url)
        if url.scheme != "https" or url.hostname != "auth.openai.com" or not webbrowser.open(handle.auth_url):
            raise ModelError("CODEX_BROWSER_FAILED", "无法打开登录页，请在终端运行 codex login。")
        result = await handle.wait()
        if not result.success:
            raise ModelError("CODEX_LOGIN_FAILED", "登录未完成，请重试。")
    except (asyncio.CancelledError, Exception):
        with suppress(Exception):
            await asyncio.wait_for(handle.cancel(), 2)
        raise


async def exchange(client, model, request, operation, directory, effort=""):
    from openai_codex import ApprovalMode, Sandbox
    from openai_codex.types import ReasoningEffort

    if not (await client.account()).account:
        if operation != "login":
            raise ModelError("CODEX_LOGIN_REQUIRED", "请先点击「登录 ChatGPT」完成本机 Codex 授权。")
        await login(client)
    if operation in ("list_models", "login"):
        models = (await client.models()).data
        return {"models": [item.model for item in models],
                "efforts": {item.model: [option.reasoning_effort.value for option in item.supported_reasoning_efforts]
                            for item in models}}
    if operation == "test_connection":
        request = {"messages": [{"role": "user", "content": "Reply with only OK."}]}
    instructions, text, schema = prompt(request)
    thread = await client.thread_start(
        model=model, cwd=directory, ephemeral=True, base_instructions=instructions,
        sandbox=Sandbox.read_only, approval_mode=ApprovalMode.deny_all,
    )
    turn = await thread.turn(text, output_schema=schema, effort=ReasoningEffort(effort) if effort else None)
    try:
        result = await turn.run()
    except asyncio.CancelledError:
        with suppress(Exception):
            await asyncio.wait_for(turn.interrupt(), 2)
        raise
    reply = result.final_response
    if result.status.value != "completed" or not reply or not reply.strip():
        raise ModelError("MODEL_RESPONSE_INVALID", "Codex 未返回完整回复。")
    if operation == "test_connection" and reply.strip().upper() != "OK":
        raise ModelError("MODEL_RESPONSE_INVALID", "测试回复与预期的 OK 不符。")
    usage = result.usage.total.model_dump() if result.usage else {}
    if "reasoning_output_tokens" in usage:
        usage["reasoning_tokens"] = usage.pop("reasoning_output_tokens")
    return {"message": {"role": "assistant", "content": reply, "toolCalls": [], "providerData": {}},
            "finishReason": "stop", "usage": usage}


async def run(settings, request, operation, cancel_checker):
    from openai_codex import AsyncCodex, CodexConfig

    with tempfile.TemporaryDirectory(prefix="sakura-codex-") as directory:
        client = AsyncCodex(CodexConfig(cwd=directory, config_overrides=OVERRIDES))
        try:
            async with asyncio.timeout(120):
                return await await_cancellable(exchange(client, settings["model"], request, operation, directory,
                                                        settings.get("effort", "")),
                                               cancel_checker)
        finally:
            await client.close()


def execute(settings, request, *, cancel_checker, progress, operation="generate"):
    if operation not in ("generate", "test_connection", "list_models", "login"):
        raise ModelError("INVALID_REQUEST")
    cancel_checker()
    try:
        return asyncio.run(run(settings, request, operation, cancel_checker))
    except (OperationCancelled, ModelError):
        raise
    except TimeoutError:
        raise ModelError("MODEL_TIMEOUT", "Codex 请求超时，请检查网络后重试。") from None
    except ImportError as error:
        raise ModelError("CODEX_SDK_MISSING", f"请安装或修复 Codex SDK 插件依赖（{error.name}）。") from None
    except Exception as error:
        raise ModelError("CODEX_REQUEST_FAILED", sanitize_provider_diagnostic(str(error))) from None
