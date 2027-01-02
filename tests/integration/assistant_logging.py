"""Run Assistant diagnostics through the SDK queue and Core logging service."""

from contextlib import contextmanager
from unittest.mock import patch
import threading
from types import SimpleNamespace
from functools import partial

from sakura_assistant import diagnostics
from app.core_host.plugin_host_services import _LoggingHostService
from app.plugins.host_services import HOST_CALLER
from app.plugins.sakura_plugin_sdk import _LoggingProxy


@contextmanager
def assistant_logging():
    host = _LoggingHostService()
    delivered = threading.Event()

    def emit(severity, message, *, fields):
        token = HOST_CALLER.set("sakura.assistant.default")
        try:
            return host.call("emit", [[{"severity": severity, "message": message, "fields": fields}], 0])
        finally:
            HOST_CALLER.reset(token)

    def remote_call(service, method, args):
        assert service == "sakura.host.logging"
        token = HOST_CALLER.set("sakura.assistant.default")
        try:
            result = host.call(method, args)
            delivered.set()
            return result
        finally:
            HOST_CALLER.reset(token)

    logger = _LoggingProxy(SimpleNamespace(in_process=False, _logging_closed=False, _remote_call=remote_call))
    # Wait for delivery before a test closes Core's bridge.
    def model_call(candidate):
        delivered.clear()
        accepted = logger.model_call(candidate)
        assert delivered.wait(3), "the SDK metric did not reach Core"
        return accepted

    adapter = SimpleNamespace(model_call=model_call,
        **{severity: partial(emit, severity) for severity in ("debug", "info", "warning", "error")})
    try:
        with patch.object(diagnostics, "_logger", adapter):
            yield
    finally:
        logger.close()
