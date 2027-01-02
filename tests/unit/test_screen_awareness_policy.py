"""Deterministic cadence, batch ownership and recovery tests."""
from datetime import datetime
import json
from types import SimpleNamespace

import pytest
import sakura_model

from app.core_host.memory_host import MemoryHost
from app.storage.memory import MemorySystem
from app.storage.timeline import TimelineStore
from plugins.builtin.sakura_screen_awareness.plugin import ScreenAwarenessRuntime


@pytest.fixture
def loop(tmp_path, monkeypatch):
    monkeypatch.setattr("app.core_host.memory_host.caller_identity", lambda: ("sakura.screen_awareness", "scope"))
    db = TimelineStore(tmp_path / "timeline.db")
    db.initialize()
    current = dict(sessionId="session", characterId="a", sessionEpoch=1, idle=False)
    calls, logs, frames = [], [], []
    session = ["session", 1, "a"]
    def take(owner, session_id, ids):
        return [SimpleNamespace(captured_at=f"2026-02-01T00:00:{ids[0]:02d}+00:00",
                                data_url=f"data:image/png;base64,frame{ids[0]}")]
    memory = MemoryHost(db, SimpleNamespace(take_resources=take), current.copy,
                        lambda: ("vision", "binding"), lambda owner, callback: callback())
    class Client:
        def __init__(self, context, reference, expected_identity):
            assert (reference, expected_identity) == ("vision", "binding")

        def complete(self, request, cancel_checker, usage_category):
            cancel_checker()
            assert len(request["messages"]) == 1
            content = request["messages"][0]["content"]
            assert usage_category == ("vision" if isinstance(content, list) else "memory_curation")
            assert request["responseFormat"]["json_schema"]["strict"]
            calls.append(content)
            answer = state.answer(content)
            if isinstance(content, list):
                if isinstance(answer, str):
                    answer = [{"frame": len(content) // 2, "content": answer}]
                answer = json.dumps({"activities": answer})
            return {"message": {"content": answer}}

        def close(self):
            pass

    monkeypatch.setattr(sakura_model, "ModelClient", Client)
    screen = SimpleNamespace(capture=lambda request: {"resourceId": frames.pop(0)})
    runtime = ScreenAwarenessRuntime(screen, SimpleNamespace(current=current.copy),
        SimpleNamespace(get=lambda: {"enabled": True}), memory, None,
        logger=SimpleNamespace(warning=lambda message, fields: logs.append(fields)))
    state = SimpleNamespace(db=db, memory=memory, session=session, runtime=runtime, calls=calls,
        logs=logs, current=current, answer=lambda content: "编辑代码" if isinstance(content, list) else '{"add":[],"delete":[],"update":[]}')
    def capture(*seconds):
        frames.extend(seconds)
        for _ in seconds:
            runtime.capture(session, runtime.settings)
    state.capture = capture
    state.process = lambda: runtime.process(session, runtime.settings)
    return state


def test_screen_awareness_cadence(loop):
    runtime = loop.runtime
    schedule = {}
    def simulate(interval, action):
        now = [0]
        runtime.clock = lambda: now[0]
        def wait(delay):
            now[0] += delay
            return now[0] > 60
        runtime.stop = SimpleNamespace(wait=wait)
        runtime._run(interval, lambda *_: schedule.setdefault(action.__name__, []).append(now[0]))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("plugins.builtin.sakura_screen_awareness.plugin.threading.Thread",
                      lambda target, args, **kw: SimpleNamespace(start=lambda: simulate(*args)))
        runtime.start()
    assert schedule == {"capture": list(range(3, 61, 3)), "process": list(range(10, 61, 10))}


def test_screen_awareness_swap_reflect_restart_and_failure(loop):
    loop.process()
    assert not loop.calls
    loop.db.append_memory("a", "working", datetime.fromisoformat("2025-01-01T01:02:03+00:00"), "观看电影")
    loop.capture(9, 3, 6)
    assert len(loop.memory.inspect("a")["raw_working"]) == 3
    def during(content):
        if isinstance(content, list):
            loop.capture(12, 15, 18, 21)
            return "编辑代码"
        return json.dumps({"add": [{"content": "调试程序"}], "delete": [], "update": []})
    loop.answer = during
    loop.process()
    perception, reflect = loop.calls
    assert [p["dataUrl"].split("frame")[1] for p in perception[2::2]] == ["3", "6", "9"]
    assert "00:00:09" in perception[-2]["text"]
    assert reflect.index("观看电影") < reflect.index("## 最新观察") < reflect.index("编辑代码")
    assert "结合已有工作记忆作为背景" in reflect
    assert "自动将该条记忆的时间刷新为当前时间" in reflect and "填写 null，仅更新时间" in reflect
    assert len(loop.memory.inspect("a")["raw_working"]) == 4
    def fail(content):
        if isinstance(content, list):
            return "打开邮件"
        assert "编辑代码" not in content and "打开邮件" in content
        raise TimeoutError()
    loop.answer = fail
    loop.process()
    loop.process()
    assert len(loop.calls) == 4 and loop.logs[-1]["reason_code"] == "TimeoutError"
    restarted = TimelineStore(loop.db.path)
    restarted.initialize()
    snapshot = MemorySystem.load(restarted, "a", debug=True)
    assert not snapshot.raw_working
    assert [x.content for x in snapshot.working] == ["观看电影", "调试程序"]
    assert [x.content for x in snapshot.history.information] == ["编辑代码", "打开邮件"]
    assert [x.time.second for x in snapshot.history.information] == [9, 21]
    assert not MemorySystem.load(restarted, "b").working


def test_screen_awareness_switch_or_disable(loop):
    loop.capture(1)
    loop.current["sessionEpoch"] += 1
    with pytest.raises(ValueError, match="STALE"):
        loop.process()
    loop.runtime.apply_settings({"enabled": False})
    assert not loop.memory.inspect("a")["raw_working"]
    assert not loop.calls


def test_separate_activities_even_on_same_frame(loop):
    loop.capture(3, 6)
    def answer(content):
        if isinstance(content, list):
            return [{"frame": 2, "content": "观看视频"}, {"frame": 1, "content": "检查测试"},
                    {"frame": 2, "content": "音乐播放"}]
        latest = content.split("## 最新观察")[1]
        activity, = [s for s in ("检查测试", "观看视频", "音乐播放") if s in latest]
        return json.dumps({"add": [{"content": activity}], "update": [], "delete": []})
    loop.answer = answer
    loop.process()
    assert not loop.logs and len(loop.calls) == 4
    snapshot = MemorySystem.load(loop.db, "a")
    assert [m.time.second for m in snapshot.history.information] == [3, 6, 6]
    for items in (snapshot.history.information, snapshot.working):
        assert [m.content for m in items] == ["检查测试", "观看视频", "音乐播放"]


def test_bad_reflection_does_not_block_next_activity(loop):
    loop.capture(3)
    def answer(content):
        if isinstance(content, list):
            return [{"frame": 1, "content": "测试"}, {"frame": 1, "content": "视频"}]
        if "测试" in content:
            return '{"add":[],"delete":[99],"update":[]}'
        return '{"add":[{"content":"观看视频"}],"delete":[],"update":[]}'
    loop.answer = answer
    loop.process()
    assert len(loop.logs) == 1
    assert [r[3] for r in loop.db.read_memory("a")] == ["观看视频", "测试", "视频"]


def test_clear_memory_is_scoped_and_persistent(loop):
    from app.storage.timeline import NewTimelineEntry, TimelineKind
    now = datetime.now().astimezone()
    for key in ("a", "b"):
        loop.db.append(NewTimelineEntry(key, key, key, TimelineKind.HUMAN, "chat", now.isoformat(), {"text": key}))
        for kind in ("working", "information"):
            loop.db.append_memory(key, kind, now, kind)
    loop.capture(3)
    loop.memory.clear("b", "raw_working")
    assert loop.memory.inspect("a")["raw_working"]
    loop.memory.clear("a", "raw_working")
    loop.process()
    assert not loop.calls
    loop.memory.clear("a", "history")
    db = TimelineStore(loop.db.path)
    db.initialize()
    assert len(db.read_all("a")) == 1 and not db.read_conversation("a")
    assert [r[1] for r in db.read_memory("a")] == ["working"]
    assert len(db.read_conversation("b")) == 1 and len(db.read_memory("b")) == 2
    db.append(NewTimelineEntry("new", "new", "a", TimelineKind.HUMAN, "chat", now.isoformat(), {"text": "新消息"}))
    assert MemorySystem.load(db, "a").dialogue()["conversation"] == [{"role": "user", "content": "新消息"}]


def test_clear_working_discards_late_add(loop):
    loop.capture(3)
    def answer(content):
        if isinstance(content, list):
            return "打开编辑器"
        loop.memory.clear("a", "working")
        return '{"add":[{"content":"迟到"}],"delete":[],"update":[]}'
    loop.answer = answer
    loop.process()
    assert [r[1] for r in loop.db.read_memory("a")] == ["information"]


def test_screen_awareness_debug_paging_keeps_turn_images_and_raw_snapshot(loop):
    from app.storage.timeline import NewTimelineEntry, TimelineKind
    now = datetime.now().astimezone()
    for n in range(9):
        loop.db.append_memory("a", "working", now, str(n))
        loop.db.append(NewTimelineEntry(str(n), str(n), "a", TimelineKind.HUMAN,
                                        "chat", now.isoformat(), {"text": str(n)}))
    loop.db.append(NewTimelineEntry("image", "8", "a", TimelineKind.OBSERVATION, "manual_screen",
        now.isoformat(), {"text": "图片", "visual": {"imageCount": 1, "images": [
            {"id": "a" * 32, "mediaType": "image/png", "width": 10, "height": 5}]}}))
    first = loop.memory.inspect("a")
    assert first["more"] and len(first["working"]) == 9 and len(first["history.conversation"]) == 8
    loop.capture(3)
    second = loop.memory.inspect("a", first["memoryAfter"], first["conversationAfter"])
    assert not second["more"] and second["working"] == first["working"] and len(second["history.conversation"]) == 1
    assert second["history.conversation"][0]["text"] == "user  8\n[图片已缺失]"
    last = loop.memory.inspect("a", second["memoryAfter"], second["conversationAfter"])
    assert last["working"] == first["working"] and not last["history.conversation"]
    assert last["raw_working"] == second["raw_working"]


def test_screen_awareness_disable_during_inference_prevents_commit(loop):
    loop.capture(3)
    def disable(content):
        loop.runtime.apply_settings({"enabled": False})
        return "late"
    loop.answer = disable
    loop.process()
    assert not loop.db.read_memory("a")
    assert len(loop.calls) == 1


def test_screen_awareness_legacy_timestamp_does_not_block_dialogue(loop):
    from app.storage.timeline import TimelineEntry, TimelineKind
    entry = TimelineEntry(1, "old", "turn", "a", TimelineKind.HUMAN, "chat", "unknown", {"text": "旧消息"})
    snapshot = MemorySystem.from_records(loop.db, [], [entry], debug=True)
    assert snapshot.dialogue()["conversation"] == [{"role": "user", "content": "旧消息"}]
    assert snapshot.inspect()["history.conversation"][0]["time"] == ""


def test_working_mixed_changes_and_noop(loop):
    at = datetime.now().astimezone()
    for text in ("旧事项", "已过时", "保留"):
        loop.db.append_memory("a", "working", at, text)
    loop.capture(3)
    loop.answer = lambda content: "事实" if isinstance(content, list) else json.dumps({
        "add": [{"content": "新事项"}, {"content": "另一事项"}],
        "delete": [2], "update": [{"id": 1, "content": "新进展"}]})
    loop.process()
    assert f"1 [{at.isoformat()}] 旧事项" in loop.calls[1]
    rows = loop.db.read_memory("a", include_information=False)
    assert rows[0][0] == 3 and rows[1][0] == 1
    assert [row[3] for row in rows] == ["保留", "新进展", "新事项", "另一事项"]
    loop.capture(6)
    loop.answer = lambda content: "同样的事实" if isinstance(content, list) else '{"add":[],"delete":[],"update":[]}'
    loop.process()
    assert not loop.logs and loop.db.read_memory("a", include_information=False) == rows
    assert "已过时" not in loop.calls[-1] and "新进展" in loop.calls[-1]


@pytest.mark.parametrize("reply", [
    "无变化", '{"delete":[1]}',
    '{"add":[{"content":" "}],"delete":[1],"update":[]}',
    '{"add":[],"delete":[true],"update":[]}',
    '{"add":[],"delete":[1],"update":[{"id":1,"content":"冲突"}]}',
    '{"add":[],"delete":[1,2],"update":[]}',
    '{"add":[],"delete":[1],"update":[{"id":3,"content":"误改事实"}]}',
])
def test_invalid_working_changes_are_atomic(loop, reply):
    for character in ("a", "b"):
        loop.db.append_memory(character, "working", datetime.now().astimezone(), "原记忆")
    loop.capture(3)
    loop.answer = lambda content: "事实" if isinstance(content, list) else reply
    loop.process()
    assert loop.logs
    assert [row[3] for row in loop.db.read_memory("a")] == ["原记忆", "事实"]
    assert [row[3] for row in loop.db.read_memory("b")] == ["原记忆"]


def test_working_refresh_time_preserves_text_and_orders_all_views(loop):
    for n, text in enumerate(("甲", "乙", "丙")):
        at = datetime.fromisoformat(f"2025-01-01T00:00:0{n}+00:00")
        loop.db.append_memory("a", "working", at, text)
    loop.capture(3)
    loop.answer = lambda content: "继续甲，乙有进展" if isinstance(content, list) else json.dumps({
        "add": [], "delete": [], "update": [{"id": 2, "content": "乙新进展"}, {"id": 1, "content": None}]})
    loop.process()
    assert not loop.logs
    rows = loop.memory.inspect("a")["working"]
    assert [row["text"] for row in rows] == ["丙", "乙新进展", "甲"]
    assert at < datetime.fromisoformat(rows[1]["time"]) < datetime.fromisoformat(rows[2]["time"])
    assert [line.split()[0] for line in loop.memory.working(loop.session).splitlines()] == ["3", "2", "1"]
    restarted = TimelineStore(loop.db.path)
    restarted.initialize()
    text = MemorySystem.load(restarted, "a", include_information=False).dialogue()["working"]
    assert text.index("丙") < text.index("乙新进展") < text.index("甲")
