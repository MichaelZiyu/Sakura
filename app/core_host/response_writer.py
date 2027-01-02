"""Serialize Core replies and events through one bounded output queue."""

from __future__ import annotations

import queue
import threading
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, BinaryIO

from .protocol import write_frame


_WRITER_STOP = object()
WRITER_QUEUE_LIMIT = 32
_WRITER_OPERATION_TIMEOUT_SECONDS = 3.0


class WriterError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass
class _WriteRequest:
    message: dict[str, Any] = field(repr=False)
    completed: threading.Event = field(default_factory=threading.Event, repr=False)
    error: BaseException | None = field(default=None, repr=False)


class ResponseWriter:
    """The only owner allowed to write protocol bytes to stdout."""

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream
        self._queue: queue.Queue[_WriteRequest | object] = queue.Queue(
            maxsize=WRITER_QUEUE_LIMIT
        )
        self._error: BaseException | None = None
        self._closed = False
        self._thread = threading.Thread(
            target=self._run,
            name="sakura-core-host-writer",
        )
        self._thread.start()

    def send(self, message: dict[str, Any], *, wait: bool = True) -> None:
        deadline = monotonic() + _WRITER_OPERATION_TIMEOUT_SECONDS
        if self._closed:
            raise WriterError("WRITER_QUEUE_CLOSED", "writer queue is closed")
        if self._error is not None:
            raise WriterError("TRANSPORT_WRITE_FAILED", "writer failed") from self._error
        request = _WriteRequest(message)
        try:
            self._queue.put(
                request,
                timeout=max(0.0, deadline - monotonic()),
            )
        except queue.Full as error:
            raise WriterError("WRITER_QUEUE_CLOSED", "writer queue is unavailable") from error
        if not wait:
            return
        if not request.completed.wait(timeout=max(0.0, deadline - monotonic())):
            raise WriterError(
                "TRANSPORT_WRITE_FAILED",
                "writer did not acknowledge the response before deadline",
            )
        if request.error is not None:
            raise WriterError("TRANSPORT_WRITE_FAILED", "writer failed") from request.error

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self._queue.put(_WRITER_STOP, timeout=3)
            except queue.Full as error:
                raise WriterError("WRITER_QUEUE_CLOSED", "writer queue is unavailable") from error
        self._thread.join(timeout=3)
        if self._thread.is_alive():
            raise WriterError("TRANSPORT_WRITE_FAILED", "writer did not stop before deadline")
        if self._error is not None:
            raise WriterError("TRANSPORT_WRITE_FAILED", "writer failed") from self._error

    def _run(self) -> None:
        try:
            while True:
                item = self._queue.get()
                try:
                    if item is _WRITER_STOP:
                        return
                    assert isinstance(item, _WriteRequest)
                    try:
                        write_frame(self._stream, item.message)
                    except BaseException as error:  # noqa: BLE001 - transferred to owner thread
                        self._error = error
                        item.error = error
                        raise
                    finally:
                        item.completed.set()
                finally:
                    self._queue.task_done()
        except BaseException as error:  # noqa: BLE001 - transferred to owner thread
            self._error = error
