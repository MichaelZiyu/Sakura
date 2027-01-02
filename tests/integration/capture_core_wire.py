"""Emit offline Core error and Assistant model metrics for Rust wire acceptance."""

import io
import json
import sys
import tempfile
from contextlib import suppress
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "app/plugin_sdk"), str(ROOT / "plugins/builtin/sakura_assistant")]

from app.core_host.protocol import response
from app.core_host.response_writer import ResponseWriter, WriterError
from app.core_host.runtime_logging import TELEMETRY_BRIDGE_PREFIX, install_runtime_logging
from sakura_assistant.agent.trace import AgentTraceRecorder
from sakura_assistant.llm.api_client import AssistantModelClient, DialogueSettings, ApiRequestError
from sakura_model import ModelError
from tests.integration.assistant_logging import assistant_logging


class BrokenPipe(io.BytesIO):
    def write(self, data):
        raise BrokenPipeError("fixture transport failure")


def capture(destination: Path):
    stream = io.BytesIO()
    bridge = install_runtime_logging(stream)
    try:
        writer = ResponseWriter(BrokenPipe())
        try:
            writer.send(response({"id": "acceptance", "name": "system.health"}, generation_id="fixture"))
        except WriterError as error:
            assert isinstance(error.__cause__.__cause__, BrokenPipeError)
            bridge.emit_unhandled("CORE_HOST_TRANSPORT_ERROR", error)
        finally:
            with suppress(WriterError):
                writer.close()

        with tempfile.TemporaryDirectory() as trace, assistant_logging():
            recorder = AgentTraceRecorder(Path(trace))
            model = Mock()
            model.complete.side_effect = ModelError("MODEL_HTTP_FAILED", "PRIVATE_BODY",
                diagnostics={"httpStatus": 401, "faultDomain": "authentication",
                             "diagnostic": "PRIVATE_URL sk-PRIVATE_KEY_VALUE"})
            client = AssistantModelClient(DialogueSettings(model="PRIVATE_MODEL"),
                agent_trace_recorder=recorder, model_client=model)
            with recorder.operation("acceptance", finalize_external=True), suppress(ApiRequestError):
                client.complete_raw("PRIVATE_PROMPT", [{"role": "user", "content": "PRIVATE_CHAT_BODY"}])
            model.complete.assert_called_once()
    finally:
        bridge.close()
    rows = [
        json.loads(line.removeprefix(TELEMETRY_BRIDGE_PREFIX))
        for line in stream.getvalue().splitlines()
        if line.startswith(TELEMETRY_BRIDGE_PREFIX)
    ]
    error, metric = rows
    assert error["error"]["code"] == "CORE_HOST_TRANSPORT_ERROR"
    assert metric["modelCall"]["outcome"] == "failed"
    encoded = "".join(json.dumps(row) + "\n" for row in rows)
    assert "PRIVATE" not in encoded
    destination.write_text(encoded, encoding="utf-8")


if __name__ == "__main__":
    capture(Path(sys.argv[1]))
