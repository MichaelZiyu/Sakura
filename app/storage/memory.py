"""角色记忆。对话由已提交的 Timeline 与原图投影，避免重复写入。"""
import base64
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .history_images import HistoryImages
from .timeline import TimelineKind


@dataclass
class Memory:
    time: datetime
    content: Any


@dataclass
class History:
    conversation: list[Memory] = field(default_factory=list)
    information: list[Memory] = field(default_factory=list)


@dataclass
class MemorySystem:
    working: list[Memory] = field(default_factory=list)
    raw_working: list[Memory] = field(default_factory=list)
    history: History = field(default_factory=History)

    @classmethod
    def load(cls, store, character_id, *, debug=False, include_information=True):
        records = store.read_memory(character_id, include_information=include_information)
        return cls.from_records(store, records, store.read_conversation(character_id), debug=debug)

    @classmethod
    def from_records(cls, store, records, entries, *, debug):
        result = cls()
        for _, kind, time, text in records:
            if kind in ("working", "information"):
                target = result.working if kind == "working" else result.history.information
                target.append(Memory(datetime.fromisoformat(time), text))
        images = HistoryImages(store.path)
        attachments = {}
        for entry in entries:
            if entry.kind == TimelineKind.OBSERVATION and entry.origin == "manual_screen":
                attachments.setdefault(entry.turn_id, []).extend(entry.payload.get("visual", {}).get("images", []))
        for entry in entries:
            if entry.kind == TimelineKind.HUMAN:
                text = entry.payload["text"]
                refs = attachments.get(entry.turn_id, [])
                content = text
                if refs:
                    parts = [{"type": "text", "text": text}] if text else []
                    for ref in refs:
                        path = images.path(ref)
                        if debug or not path.is_file():
                            label = "[图片]" if path.is_file() else "[图片已缺失]"
                            parts.append({"type": "text", "text": label})
                        else:
                            data = base64.b64encode(path.read_bytes()).decode("ascii")
                            url = f"data:{ref['mediaType']};base64,{data}"
                            parts.append({"type": "image_url", "image_url": {"url": url}})
                    content = parts
                message = {"role": "user", "content": content}
            elif entry.kind == TimelineKind.ASSISTANT:
                text = "\n".join(seg["text"] for seg in entry.payload["segments"] if seg["text"])
                if not text:
                    continue
                message = {"role": "assistant", "content": text}
            else:
                continue
            try:
                created = datetime.fromisoformat(entry.created_at)
            except ValueError:
                # Legacy Timeline entries may have an unreadable timestamp. Keep the message.
                created = datetime.min
            result.history.conversation.append(Memory(created, message))
        return result

    def dialogue(self):
        return {"working": timed_text(self.working),
                "conversation": [item.content for item in self.history.conversation]}

    def inspect(self):
        def row(item):
            content = item.content
            if isinstance(content, dict):
                value = content["content"]
                text = value if isinstance(value, str) else "\n".join(p.get("text", "[图片]") for p in value)
                content = f"{content['role']}  {text}"
            return {"time": item.time.isoformat() if item.time != datetime.min else "", "text": content}

        return {"working": list(map(row, self.working)),
                "raw_working": [{"time": item.time.isoformat(), "text": "[图片]"} for item in self.raw_working],
                "history.information": list(map(row, self.history.information)),
                "history.conversation": list(map(row, self.history.conversation))}


def timed_text(items):
    return "\n".join(f"[{item.time.isoformat(timespec='microseconds')}] {item.content}" for item in items)
