import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.core_host.chat_host import ChatHost
from app.core_host.real_chat import RealChatBoundary, RealChatRejection
from app.core_host.screen_host import ScreenHost, ScreenHostError
from app.plugins.host_services import HOST_CALLER, HOST_CALLER_SCOPE
from app.plugin_sdk.sakura_assistant_contract import ChatReply, ChatSegment
from app.storage.timeline import TimelineStore, TimelineKind


@contextmanager
def caller(owner="plugin-a", scope="scope-a"):
    first, second = HOST_CALLER.set(owner), HOST_CALLER_SCOPE.set(scope)
    try:
        yield
    finally:
        HOST_CALLER_SCOPE.reset(second)
        HOST_CALLER.reset(first)


def observation():
    return SimpleNamespace(data_url="data:image/jpeg;base64,AA==", width=1, height=1,
                           captured_at="2026-09-19T00:00:00Z", screen_name="test")


def test_capture_ownership_and_late_scope_result_is_released():
    entered = threading.Event()
    requests, reads, errors = [], [], []
    def emit(name, payload):
        requests.append((name, payload))
        entered.set()
    screen = ScreenHost("generation", session_provider=lambda: "session", emit_callback=emit,
                        resource_consumer=lambda resource, **kw: reads.append(resource) or observation())
    def capture():
        with caller():
            try:
                screen.capture({"operationId": "capture-1", "sessionId": "session", "resolution": "720p"})
            except ScreenHostError as error:
                errors.append(error.code)
    worker = threading.Thread(target=capture)
    worker.start()
    assert entered.wait(3)
    screen.revoke_scope("plugin-a")
    worker.join(3)
    assert not worker.is_alive()
    assert errors == ["SCREEN_CAPTURE_CANCELLED"]
    assert screen.complete({**requests[0][1], "resource": {"token": "late"}}) == {"accepted": False}
    assert reads == [{"token": "late"}]
    assert not screen._resources


def captured_screen(session_provider=lambda: "session"):
    screen = None
    def emit(name, payload):
        screen.complete({**payload, "resource": {}})
    screen = ScreenHost("generation", session_provider=session_provider, emit_callback=emit,
                        resource_consumer=lambda *a, **kw: observation())
    return screen


def test_capture_failure_keeps_native_diagnostic_and_stable_code():
    def emit(name, payload):
        screen.complete({**payload, "error": {"code": "SCREEN_CAPTURE_FAILED",
                         "diagnostic": "CreateWindow: win32=5 C:\\runtime api_key=private-key"}})
    screen = ScreenHost("generation", session_provider=lambda: "session", emit_callback=emit)
    with caller(), pytest.raises(ScreenHostError) as caught:
        screen.capture({"operationId": "capture-failure", "sessionId": "session", "resolution": "720p"})
    assert caught.value.code == "SCREEN_CAPTURE_FAILED"
    assert "CreateWindow: win32=5 C:\\runtime" in str(caught.value)
    assert "private-key" not in str(caught.value)


def test_resource_handles_are_scoped_and_consumed_once():
    screen = captured_screen()
    with caller():
        image = screen.capture({"operationId": "capture-1", "sessionId": "session", "resolution": "720p"})
    with caller(scope="replacement"):
        with pytest.raises(ScreenHostError, match="UNAUTHORIZED"):
            screen.release(image["resourceId"])
    with pytest.raises(ScreenHostError, match="UNAUTHORIZED"):
        screen.take_resources(("plugin-b", "scope-b"), "session", [image["resourceId"]])
    assert len(screen.take_resources(("plugin-a", "scope-a"), "session", [image["resourceId"]])) == 1
    with pytest.raises(ScreenHostError, match="UNAUTHORIZED"):
        screen.take_resources(("plugin-a", "scope-a"), "session", [image["resourceId"]])


class Session(SimpleNamespace):
    visual_binding = None
    def descriptor(self):
        return {"character": {"id": self.character.id}}


class Assistant:
    def __init__(self):
        self.entered, self.release_gate = threading.Event(), threading.Event()
        self.requests = []
    def run_turn(self, request, cancel_checker):
        self.requests.append(request)
        self.entered.set()
        assert self.release_gate.wait(3)
        cancel_checker()
        return SimpleNamespace(reply=ChatReply(segments=[ChatSegment(text="reply", tone="neutral", portrait="neutral")]), actions=[], visual_observation=None)
    def commit_result(self, callback):
        return callback()
    def release(self, *args, **kwargs):
        pass


@pytest.mark.parametrize("notification", [None, {"kind": "update", "text": "测试更新"}])
def test_plugin_turn_uses_real_chat_admission_timeline_and_output(tmp_path, notification):
    assistant = Assistant()
    session = Session(character=SimpleNamespace(id="character", display_name="测试角色"), assistant=assistant)
    timeline = TimelineStore(tmp_path / "timeline.sqlite3")
    timeline.initialize()
    boundary = RealChatBoundary("generation", tmp_path, session_provider=lambda: session, timeline_store=timeline)
    screen = captured_screen(lambda: boundary.current_host_state()["sessionId"])
    events, terminal = [], threading.Event()
    def emit(name, payload):
        events.append((name, payload))
        if name != "host.chat.started":
            terminal.set()
    host = ChatHost(boundary_provider=lambda: boundary, screen_host=screen, emit_callback=emit)
    session_id = host.current()["sessionId"]
    host.set_ui_state({"sessionId": session_id, "idle": True, "activityRevision": 1})
    with caller():
        accepted = host.submit({"sessionId": session_id, "message": "plugin input", "resources": [],
                                **({"notification": notification} if notification else {})})
        assert accepted["accepted"]
        assert assistant.entered.wait(3)
        assert host.submit({"sessionId": session_id, "message": "second", "resources": []}) == {"accepted": False, "reasonCode": "CHAT_BUSY"}
    with caller(owner="plugin-b"):
        with pytest.raises(RealChatRejection, match="UNAUTHORIZED"):
            host.cancel(accepted["operationId"])
    assistant.release_gate.set()
    assert terminal.wait(3)
    assert [event[0] for event in events] == ["host.chat.started", "host.chat.completed"]
    assert events[0][1]["sourcePluginId"] == "plugin-a"
    assert events[0][1]["sessionId"] == session_id
    entries, _ = timeline.read_recent("character", 10)
    assert [entry.kind for entry in entries] == [TimelineKind.OBSERVATION, TimelineKind.ASSISTANT]
    assert entries[0].origin == "host"
    assert entries[0].payload["sourcePluginId"] == "plugin-a"
    assert entries[0].payload["sourcePluginName"] == "plugin-a"
    if notification:
        assert entries[0].payload["notificationKind"] == "update"
        assert entries[0].payload["text"] == notification["text"]
    else:
        assert "notificationKind" not in entries[0].payload
    assert "plugin input" not in str(entries[0].payload)
    assert assistant.requests[0]["message"] == "plugin input"
    assert assistant.requests[0]["event"] is None


def test_idle_preference_commit_checks_local_activity_without_reentering_boundary():
    state = {"sessionId": "session", "characterId": "character", "characterName": "测试角色", "idle": True, "interactionRevision": 0}
    read = [lambda: dict(state)]
    host = ChatHost(boundary_provider=lambda: SimpleNamespace(current_host_state=lambda: read[0]()),
                    screen_host=None, emit_callback=lambda *_: None)
    host.set_ui_state({"sessionId": "session", "idle": True, "activityRevision": 1})
    expected = host.current()
    writes = []
    host.commit_idle(expected, lambda: writes.append("initial"))
    host.set_ui_state({"sessionId": "session", "idle": True, "activityRevision": 2})
    with pytest.raises(RealChatRejection, match="CHAT_BUSY"):
        host.commit_idle(expected, lambda: writes.append("stale"))
    expected = host.current()
    # RealChat has reserved an idle update and its reader must not be reentered.
    read[0] = lambda: pytest.fail("idle commit cannot read or acquire the chat boundary")
    host.commit_idle(expected, lambda: writes.append("current"))
    # Session invalidation publishes state after the guarded commit has finished.
    read[0] = lambda: dict(state)
    host.invalidate_session()
    with pytest.raises(RealChatRejection, match="CHAT_BUSY"):
        host.commit_idle(expected, lambda: writes.append("detached"))
    assert writes == ["initial", "current"]


def test_scope_revocation_cancels_active_plugin_turn_without_late_output(tmp_path):
    assistant = Assistant()
    session = Session(character=SimpleNamespace(id="character", display_name="测试角色"), assistant=assistant)
    timeline = TimelineStore(tmp_path / "timeline.sqlite3")
    timeline.initialize()
    boundary = RealChatBoundary("generation", tmp_path, session_provider=lambda: session, timeline_store=timeline)
    screen = captured_screen(lambda: boundary.current_host_state()["sessionId"])
    events = []
    host = ChatHost(boundary_provider=lambda: boundary, screen_host=screen,
                    emit_callback=lambda name, payload: events.append(name))
    session_id = host.current()["sessionId"]
    host.set_ui_state({"sessionId": session_id, "idle": True, "activityRevision": 0})
    with caller():
        assert host.submit({"sessionId": session_id, "message": "proactive", "resources": []})["accepted"]
    assert assistant.entered.wait(3)
    host.revoke_scope("plugin-a")
    assistant.release_gate.set()
    boundary.close()
    assert events == ["host.chat.started", "host.chat.cancelled"]
    assert all(entry.kind is not TimelineKind.ASSISTANT for entry in timeline.read_all("character"))


def test_capture_session_invalidation_does_not_wait_for_boundary_reader():
    entered, finish, invalidated = threading.Event(), threading.Event(), threading.Event()
    errors, emitted = [], []
    def session():
        entered.set()
        assert finish.wait(3)
        return "session"
    screen = ScreenHost("generation", session_provider=session, emit_callback=lambda *args: emitted.append(args))
    def capture():
        with caller():
            try:
                screen.capture({"operationId": "capture-1", "sessionId": "session", "resolution": "720p"})
            except ScreenHostError as error:
                errors.append(error.code)
    worker = threading.Thread(target=capture)
    worker.start()
    assert entered.wait(3)
    def invalidate():
        screen.invalidate_session()
        invalidated.set()
    invalidator = threading.Thread(target=invalidate)
    invalidator.start()
    try:
        assert invalidated.wait(1), "host lock must not be held by the session reader"
    finally:
        finish.set()
        worker.join(3)
        invalidator.join(3)
    assert errors == ["SCREEN_SESSION_STALE"] and emitted == []


def test_scope_revocation_during_admission_abandons_reservation(tmp_path):
    entered, finish = threading.Event(), threading.Event()
    session = Session(character=SimpleNamespace(id="character", display_name="测试角色"), assistant=Assistant())
    boundary = RealChatBoundary("generation", tmp_path, session_provider=lambda: session, timeline_store=object())
    original = boundary.reserve_plugin_message
    def reserve(*args, **kwargs):
        entered.set()
        assert finish.wait(3)
        return original(*args, **kwargs)
    boundary.reserve_plugin_message = reserve
    screen = captured_screen(lambda: boundary.current_host_state()["sessionId"])
    host = ChatHost(boundary_provider=lambda: boundary, screen_host=screen, emit_callback=lambda *args: None)
    session_id = host.current()["sessionId"]
    host.set_ui_state({"sessionId": session_id, "idle": True, "activityRevision": 0})
    results = []
    def submit():
        with caller():
            results.append(host.submit({"sessionId": session_id, "message": "test", "resources": []}))
    worker = threading.Thread(target=submit)
    worker.start()
    assert entered.wait(3)
    host.revoke_scope("plugin-a")
    finish.set()
    worker.join(3)
    assert not worker.is_alive()
    assert results == [{"accepted": False, "reasonCode": "CHAT_ADMISSION_EXPIRED"}]
    assert boundary.current_host_state()["idle"]


@pytest.mark.parametrize("notification", [None, {}, {"kind": "unknown", "text": "notice"},
                                          {"kind": "update", "text": " "},
                                          {"kind": "update", "text": "x" * (64 * 1024 + 1)}])
def test_invalid_notification_is_rejected_before_admission(notification):
    host = ChatHost(boundary_provider=lambda: pytest.fail("invalid input reached admission"),
                    screen_host=None, emit_callback=lambda *_: None)
    with caller(), pytest.raises(RealChatRejection, match="INVALID_CHAT_PAYLOAD"):
        host.submit({"sessionId": "session", "message": "input", "resources": [], "notification": notification})


def test_terminal_and_window_observations_are_scoped_and_read_only(tmp_path):
    from plugins.builtin.sakura_screen_awareness.environment import Environment
    from plugins.builtin.sakura_screen_awareness.settings import ScreenAwarenessSettings
    handlers, now = {}, [1700000000]

    def register(descriptor, callback):
        name = descriptor["name"]
        handlers[name] = callback
        return lambda: handlers.pop(name)

    state = {"sessionId": "first", "characterId": "a"}
    active = {"id": 1, "pid": 2, "active": True, "app": "editor", "title": "old"}
    host = SimpleNamespace(windows=lambda _: {"windows": [active.copy()]})
    env = Environment(SimpleNamespace(current=state.copy), None, host, SimpleNamespace(register=register),
                      clock=lambda: now[0])
    path = tmp_path / "terminal.jsonl"
    path.write_text('{"summary":"before grant"}\n')
    env.configure(ScreenAwarenessSettings(windows=True, terminal=str(path)))
    env.sample("first")
    active.update(title="new", active=False)
    with path.open("a") as stream:
        stream.write('{"summary":"failed","output":"compile detail"}\n')
    env.sample("first")
    assert "capture_screen" not in handlers
    summaries = str(env.context({"character_id": "a"}))
    assert "failed" in summaries and "new" in summaries
    assert "before grant" not in summaries and "compile detail" not in summaries
    read = handlers["read_terminal_output"]
    assert read({})["output"] == "compile detail"
    now[0] += 7200
    assert read({})["isError"] and not env.context({"character_id": "a"})
    state.update(sessionId="second", characterId="b")
    env.sample("second")
    assert read({})["isError"] and not env.context({"character_id": "a"})
    env.configure(ScreenAwarenessSettings())
    assert not handlers and read({})["isError"]


def test_observation_revocation_during_capture_releases_resource():
    from plugins.builtin.sakura_screen_awareness.environment import Environment
    from plugins.builtin.sakura_screen_awareness.settings import ScreenAwarenessSettings
    released = []

    def capture(request):
        assert request["window"] == [1, 2]
        env.configure(ScreenAwarenessSettings())
        return {"resourceId": "old"}

    env = Environment(SimpleNamespace(current=lambda: {"sessionId": "a"}),
        SimpleNamespace(capture=capture, release=released.append), None,
        SimpleNamespace(register=lambda *_: lambda: None))
    settings = ScreenAwarenessSettings(windows=True, on_demand=True)
    env.configure(settings)
    assert env.read("capture_window", {"id": 1, "pid": 2}, settings)["isError"]
    assert released == ["old"]


def test_capture_window_target_and_one_shot_artifact():
    def emit(_name, payload):
        assert payload["window"] == [12, 34]
        screen.complete({**payload, "resource": {}})

    screen = ScreenHost("generation", session_provider=lambda: "session", emit_callback=emit,
                        resource_consumer=lambda *a, **kw: observation(),
                        export_image=lambda owner, data: (owner, data))
    with caller():
        image = screen.capture({"operationId": "one", "sessionId": "session", "resolution": "720p", "window": [12, 34]})
    with caller(scope="wrong"), pytest.raises(ScreenHostError, match="UNAUTHORIZED"):
        screen.take_image("session", image["resourceId"])
    with caller():
        assert screen.take_image("session", image["resourceId"]) == ("plugin-a", bytes(1))
        with pytest.raises(ScreenHostError, match="UNAUTHORIZED"):
            screen.take_image("session", image["resourceId"])


def test_same_time_input_revision_wins_even_if_user_turn_already_finished():
    state = {"sessionId": "session", "characterId": "a", "characterName": "A", "idle": True, "interactionRevision": 2}
    host = ChatHost(boundary_provider=lambda: SimpleNamespace(current_host_state=state.copy),
                    screen_host=None, emit_callback=lambda *_: None)
    host.set_ui_state({"sessionId": "session", "idle": True, "activityRevision": 1})
    with caller():
        assert host.submit({"sessionId": "session", "message": "old", "resources": [], "interactionRevision": 1}) == {
            "accepted": False, "reasonCode": "CHAT_ADMISSION_EXPIRED"}
