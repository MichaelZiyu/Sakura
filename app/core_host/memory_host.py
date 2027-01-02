"""屏幕插件按当前会话交接截图，持久化文本归属采集时的角色。"""
from datetime import datetime
from threading import Lock

from app.plugins.host_services import caller_identity
from app.storage.timeline import TimelineKind
from app.storage.memory import Memory, MemorySystem


class MemoryHost:
    def __init__(self, timeline, screen, current, models, commit_scope):
        self.timeline = timeline
        self.screen = screen
        self.current = current
        self.models = models
        self.commit_scope = commit_scope
        self.lock = Lock()
        self.memory = MemorySystem()
        self.session = None
        self.revisions = {"working": 0, "information": 0}

    def clear(self, character_id, target):
        with self.lock:
            active = self.session and self.session[2] == character_id
            if target == "raw_working":
                if active:
                    self.memory.raw_working.clear()
                return
            self.timeline.clear_memory(character_id, target)
            if active and target != "history.conversation":
                kind = "working" if target == "working" else "information"
                self.revisions[kind] += 1

    def _owner(self):
        owner = caller_identity()
        if owner[0] != "sakura.screen_awareness":
            raise PermissionError("MEMORY_OWNER_INVALID")
        return owner

    def _check(self, session):
        state = self.current()
        if not session or session != [state["sessionId"], state["sessionEpoch"], state["characterId"]]:
            raise ValueError("MEMORY_SESSION_STALE")

    def invalidate_session(self):
        with self.lock:
            self.session = None
            self.memory.raw_working.clear()

    def revoke_scope(self, plugin_id):
        if plugin_id == "sakura.screen_awareness":
            self.invalidate_session()

    def reset(self):
        self._owner()
        self.invalidate_session()

    def collect(self, session, resource_id):
        owner = self._owner()
        self._check(session)
        image, = self.screen.take_resources(owner, session[0], [resource_id])
        item = Memory(datetime.fromisoformat(image.captured_at), image.data_url)
        def append():
            with self.lock:
                if session != self.session:
                    self.memory.raw_working.clear()
                    self.session = session
                self.memory.raw_working.append(item)
        self.commit_scope(owner, append)

    def drain(self, session):
        self._owner()
        self._check(session)
        with self.lock:
            if session != self.session or not self.memory.raw_working:
                return None
            batch, self.memory.raw_working = self.memory.raw_working, []
            revision = self.revisions.copy()
        batch.sort(key=lambda item: item.time)
        model, binding = self.models()
        return {"model": model, "binding": binding, "revision": revision,
                "frames": [{"time": item.time.isoformat(), "image": item.content} for item in batch]}

    def _commit_batch(self, session, kind, revision, write):
        owner = self._owner()
        self._check(session)

        def commit():
            with self.lock:
                if session == self.session and revision[kind] == self.revisions[kind]:
                    write()
        self.commit_scope(owner, commit)

    def record(self, session, facts, revision):
        def write():
            items = [(datetime.fromisoformat(at), text) for at, text in facts]
            if any(not isinstance(text, str) or not text.strip() for _, text in items):
                raise ValueError("MEMORY_INVALID")
            self.timeline.append_memories(session[2], "information", items)
        self._commit_batch(session, "information", revision, write)

    def working(self, session):
        self._owner()
        self._check(session)
        records = self.timeline.read_memory(session[2], include_information=False)
        return "\n".join(f"{seq} [{at}] {text}" for seq, _, at, text in records)

    def apply_working(self, session, changes, revision):
        self._commit_batch(session, "working", revision, lambda: self.timeline.apply_working(session[2], changes))

    def inspect(self, character_id, memory_after=0, conversation_after=0):
        # Only facts and conversation are append-only.
        limit = 8
        records = self.timeline.read_memory(character_id, after=memory_after, limit=limit, include_working=False)
        working = self.timeline.read_memory(character_id, include_information=False)
        entries = self.timeline.read_conversation(character_id, after=conversation_after, limit=limit)
        messages = [e.seq for e in entries if e.kind != TimelineKind.OBSERVATION]
        snapshot = MemorySystem.from_records(self.timeline, records + working, entries, debug=True)
        with self.lock:
            if self.session and self.session[2] == character_id:
                snapshot.raw_working = self.memory.raw_working.copy()
        return {
            **snapshot.inspect(),
            "memoryAfter": records[-1][0] if records else memory_after,
            "conversationAfter": messages[-1] if messages else conversation_after,
            "more": len(records) == limit or len(messages) == limit,
        }
