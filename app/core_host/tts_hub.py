"""Core client for TTS Hub jobs, cancellation and provider failure translation."""

from __future__ import annotations

from typing import Any, Mapping

from app.plugins.runtime_v4 import CLOSE_TIMEOUT_SECONDS
from .protocol import error_payload


class TTSBoundaryError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        provider_error_code: str | None = None,
        diagnostics: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.provider_error_code = provider_error_code
        self.diagnostics = dict(diagnostics or {})

    def public_error(self) -> dict[str, Any]:
        payload = error_payload(self.code, self.message)
        payload["retryable"] = self.retryable
        return payload


class SynthesisJob:
    """Wait for a Hub synthesis job."""

    def __init__(self, application: object, request_id: str, provider_id: str) -> None:
        self._application = application
        self.request_id = request_id
        self.provider_id = provider_id

    @classmethod
    def begin(cls, application, request_id: str, character_id: str, text: str, *,
              tone: str, portrait: str, background: bool) -> SynthesisJob:
        try:
            result = getattr(application, "call_service")(
                "sakura.tts",
                "begin",
                {
                    "requestId": request_id,
                    "characterId": character_id,
                    "text": text,
                    "options": {
                        "tone": tone,
                        "portrait": portrait,
                        **({"background": True} if background else {}),
                    },
                },
            )
        except Exception as error:
            if getattr(error, "code", "") in {
                "SERVICE_MISSING",
                "GENERATION_INVALIDATED",
            }:
                raise TTSBoundaryError(
                    "TTS_SERVICE_UNAVAILABLE",
                    "TTS Hub is unavailable",
                    retryable=True,
                ) from error
            raise TTSBoundaryError(
                "TTS_SYNTHESIS_FAILED",
                "TTS Hub job could not start",
                retryable=True,
            ) from error
        if not isinstance(result, Mapping) or result.get("requestId") != request_id:
            raise TTSBoundaryError("TTS_SYNTHESIS_FAILED", "TTS Hub job result is invalid")
        if result.get("state") == "failed":
            raise_synthesis_error(result.get("errorCode"), result.get("diagnostics"))
        provider_id = result.get("providerId")
        if (
            result.get("state") != "running"
            or not isinstance(provider_id, str)
            or not provider_id
        ):
            raise TTSBoundaryError("TTS_SYNTHESIS_FAILED", "TTS Provider identity is invalid")
        return cls(application, request_id, provider_id)

    def result(self) -> Mapping[str, Any]:
        try:
            result = getattr(self._application, "call_service")(
                "sakura.tts",
                "wait",
                self.request_id,
            )
        except Exception as error:
            raise TTSBoundaryError(
                "TTS_SERVICE_UNAVAILABLE",
                "TTS Hub job is unavailable",
                retryable=True,
            ) from error
        if not isinstance(result, Mapping):
            raise TTSBoundaryError("TTS_SYNTHESIS_FAILED", "TTS Hub job result is invalid")
        state = result.get("state")
        if result.get("requestId") != self.request_id:
            raise TTSBoundaryError("TTS_SYNTHESIS_FAILED", "TTS Hub job identity changed")
        if state == "failed":
            raise_synthesis_error(result.get("errorCode"), result.get("diagnostics"))
        if result.get("providerId") != self.provider_id:
            raise TTSBoundaryError("TTS_SYNTHESIS_FAILED", "TTS Provider identity changed")
        if state == "cancelled":
            raise TTSBoundaryError(
                "TTS_SYNTHESIS_CANCELLED",
                "TTS synthesis was cancelled",
            )
        if state == "succeeded" and isinstance(result.get("artifact"), Mapping):
            return result
        raise TTSBoundaryError("TTS_SYNTHESIS_FAILED", "TTS Hub job result is invalid")

    def cancel(self) -> bool:
        return cancel_synthesis(self._application, self.request_id)


def cancel_synthesis(application: object, request_id: str) -> bool:
    try:
        result = getattr(application, "call_service")(
            "sakura.tts",
            "cancel",
            request_id,
            timeout=CLOSE_TIMEOUT_SECONDS,
        )
    except Exception:
        return False
    return bool(isinstance(result, Mapping) and result.get("accepted"))

def raise_synthesis_error(error_code: object, diagnostics: object = None) -> None:
    code = error_code if isinstance(error_code, str) else "TTS_SYNTHESIS_FAILED"
    diagnostics = {"cause_code": code, **(diagnostics if isinstance(diagnostics, Mapping) else {})}
    if code == "TTS_DISABLED":
        raise TTSBoundaryError("TTS_DISABLED", "角色语音已关闭")
    if code == "TTS_BACKGROUND_DEFERRED":
        raise TTSBoundaryError(code, "当前引擎暂不执行后台语音补齐。", retryable=True)
    if code in {
        "TTS_PROVIDER_NOT_SELECTED",
        "TTS_PROVIDER_UNAVAILABLE",
        "TTS_JOB_NOT_FOUND",
    }:
        raise TTSBoundaryError(
            "TTS_SERVICE_UNAVAILABLE",
            "configured TTS Provider is unavailable",
            retryable=True,
            provider_error_code=code,
            diagnostics=diagnostics,
        )
    if code in {"TTS_ARTIFACT_INVALID", "TTS_JOB_RESULT_INVALID"}:
        raise TTSBoundaryError(
            "AUDIO_RECORDING_INVALID",
            "TTS audio artifact is invalid",
            provider_error_code=code,
            diagnostics=diagnostics,
        )
    raise TTSBoundaryError(
        "TTS_SYNTHESIS_FAILED",
        str(diagnostics.get("diagnostic") or "语音合成失败。"),
        provider_error_code=code,
        diagnostics=diagnostics,
    )
