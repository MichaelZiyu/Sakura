import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.core_host.chat_host import ChatHost
from app.core.runtime_log import log_message, register_external_sink, unregister_external_sink
from app.core_host.real_chat import RealChatBoundary, RealChatRejection
from app.core_host.screen_host import ScreenHost, ScreenHostError
from app.plugins.host_services import HOST_CALLER, HOST_CALLER_SCOPE
from app.plugin_sdk.sakura_assistant_contract import ChatReply, ChatSegment
from app.storage.timeline import TimelineStore, TimelineKind
from plugins.builtin.sakura_screen_awareness.plugin import ScreenAwarenessRuntime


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


def test_plugin_disabled_settings_and_close_stop_capture():
    now, captured = [0.0], []
    config = SimpleNamespace(get=lambda: {"enabled": False, "checkIntervalMinutes": 1})
    runtime = ScreenAwarenessRuntime(SimpleNamespace(capture=lambda value: captured.append(value)),
        SimpleNamespace(current=lambda: {"sessionId": "session", "idle": True, "activityRevision": 0}), config, draw=lambda: 0, clock=lambda: now[0])
    runtime.tick()
    now[0] = 1000
    runtime.tick()
    runtime.close()
    runtime.tick()
    assert captured == []


def test_plugin_settings_change_during_capture_discards_late_image():
    now = [0.0]
    entered, finish = threading.Event(), threading.Event()
    released, sent = [], []
    def capture(request):
        entered.set()
        assert finish.wait(3)
        return {"resourceId": "late-image"}
    runtime = ScreenAwarenessRuntime(SimpleNamespace(capture=capture, release=released.append),
        SimpleNamespace(current=lambda: {"sessionId": "session", "idle": True, "activityRevision": 0}, submit=sent.append),
        SimpleNamespace(get=lambda: {"checkIntervalMinutes": 1}), draw=lambda: 0, clock=lambda: now[0])
    runtime.tick()
    now[0] = 60
    worker = threading.Thread(target=runtime.tick)
    worker.start()
    assert entered.wait(3)
    runtime.apply_settings({"enabled": False})
    finish.set()
    worker.join(3)
    assert not worker.is_alive()
    assert released == ["late-image"] and sent == []


@pytest.mark.parametrize("disable_during_submit", [False, True])
def test_plugin_disabling_settings_cancels_accepted_and_inflight_submission(disable_during_submit):
    now, cancelled = [0.0], []
    entered, finish = threading.Event(), threading.Event()
    def submit(request):
        assert "空闲 120 秒" in request["message"]
        assert request["resources"]
        entered.set()
        assert finish.wait(3)
        return {"accepted": True, "operationId": "plugin-operation"}
    runtime = ScreenAwarenessRuntime(
        SimpleNamespace(capture=lambda _: {"resourceId": "image", "capturedAt": "2026-10-05T00:00:00Z"}, release=lambda _: None),
        SimpleNamespace(current=lambda: {"sessionId": "session", "idle": True, "activityRevision": 0},
                        submit=submit, cancel=lambda operation: cancelled.append(operation)),
        SimpleNamespace(get=lambda: {"checkIntervalMinutes": 1, "cooldownMinutes": 1}), draw=lambda: 0, clock=lambda: now[0])
    runtime.tick()
    now[0] = 60
    runtime.tick()
    now[0] = 120
    worker = threading.Thread(target=runtime.tick)
    worker.start()
    assert entered.wait(3)
    if disable_during_submit:
        runtime.apply_settings({"enabled": False})
    finish.set()
    worker.join(3)
    assert not worker.is_alive()
    if not disable_during_submit:
        runtime.apply_settings({"enabled": False})
    assert cancelled == ["plugin-operation"]
    runtime.close()


def test_manual_interaction_clears_plugin_batch_even_when_cancelled_without_history(tmp_path):
    session = Session(character=SimpleNamespace(id="character", display_name="测试角色"), assistant=Assistant())
    boundary = RealChatBoundary("generation", tmp_path, session_provider=lambda: session)
    now, released, sent = [0.0], [], []
    runtime = ScreenAwarenessRuntime(
        SimpleNamespace(capture=lambda _: {"resourceId": "old-image", "capturedAt": "2026-10-05T00:00:00Z"}, release=released.append),
        SimpleNamespace(current=lambda: {**boundary.current_host_state(), "activityRevision": 0}, submit=sent.append),
        SimpleNamespace(get=lambda: {"checkIntervalMinutes": 1, "cooldownMinutes": 1}), draw=lambda: 0, clock=lambda: now[0])
    runtime.tick()
    now[0] = 60
    runtime.tick()
    assert released == []
    assert boundary.current_host_state()["interactionRevision"] == 0
    boundary.reserve_send({"id": "manual-operation", "generationId": "generation", "generationCredential": "credential",
                           "kind": "request", "name": "chat.send",
                           "payload": {"operationId": "manual-operation", "message": "manual input"}})
    boundary.abandon_host_message("manual-operation")
    assert boundary.current_host_state()["interactionRevision"] == 1
    now[0] = 120
    runtime.tick()
    assert released == ["old-image"]
    assert sent == []
    runtime.close()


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


@pytest.fixture
def awareness_logs():
    now, records, captured, released, submitted = [0.0], [], [], [], []
    facts = {"sessionId": "session-a", "characterId": "role-a", "characterName": "角色甲",
             "idle": True, "activityRevision": 0, "interactionRevision": 0}

    def capture(_request):
        resource = {"resourceId": f"private-image-{len(captured) + 1}",
                    "capturedAt": f"2026-10-05T00:{int(now[0] // 60):02}:00Z"}
        captured.append(resource)
        return resource

    def submit(request):
        submitted.append(request)
        return {"accepted": True, "operationId": "observation-operation"}

    def sink(record):
        records.append(record)
        return True

    logger = SimpleNamespace(
        debug=lambda message, fields=None: log_message("debug", message, fields=fields,
                                                       component="plugin", plugin_id="sakura.screen_awareness"),
        info=lambda message, fields=None: log_message("info", message, fields=fields,
                                                     component="plugin", plugin_id="sakura.screen_awareness"),
        warning=lambda message, fields=None: log_message("warning", message, fields=fields,
                                                        component="plugin", plugin_id="sakura.screen_awareness"),
    )
    screen = SimpleNamespace(capture=capture, release=released.append)
    chat = SimpleNamespace(current=lambda: dict(facts), submit=submit, cancel=lambda _: {"accepted": False})
    runtime = ScreenAwarenessRuntime(screen, chat,
        SimpleNamespace(get=lambda: {"checkIntervalMinutes": 1, "cooldownMinutes": 2, "batchLimit": 3}),
        draw=lambda: 0, clock=lambda: now[0], logger=logger)
    register_external_sink(sink)
    try:
        runtime.tick()
        yield SimpleNamespace(runtime=runtime, now=now, facts=facts, records=records, screen=screen, chat=chat,
                              captured=captured, released=released, submitted=submitted)
    finally:
        runtime.close()
        unregister_external_sink(sink)


def test_screen_awareness_logs_retained_count_without_polling_noise(awareness_logs):
    run = awareness_logs
    for timestamp in (10, 60, 70, 120, 130, 180):
        run.now[0] = timestamp
        run.runtime.tick()
    assert [record.attributes["event"] for record in run.records] == ["screen.awareness.captured"] * 3
    assert [record.attributes["screen_count"] for record in run.records] == [1, 2, 3]
    assert all(record.attributes["screen_limit"] == 3 for record in run.records)
    assert all(record.severity == "debug" for record in run.records)
    for count, record in enumerate(run.records, 1):
        assert "角色甲" in record.message and f"{count}/3" in record.message
    assert run.submitted[0]["resources"] == [item["resourceId"] for item in run.captured]
    assert "private-image" not in str(run.records)


def test_screen_awareness_logs_replacement_and_can_send_before_full(awareness_logs):
    run = awareness_logs
    run.runtime.apply_settings({"checkIntervalMinutes": 1, "cooldownMinutes": 4, "batchLimit": 3})
    run.runtime.tick()
    for timestamp in (60, 120, 180, 240, 300):
        run.now[0] = timestamp
        run.runtime.tick()
    assert [record.attributes["screen_count"] for record in run.records] == [1, 2, 3, 3, 3]
    assert all(record.attributes.get("screen_note") for record in run.records[3:])
    assert run.records[-2].attributes["screen_captured_at"] != run.records[-1].attributes["screen_captured_at"]
    assert run.submitted[0]["resources"] == [item["resourceId"] for item in run.captured[-3:]]

    run.runtime.apply_settings({"checkIntervalMinutes": 2, "cooldownMinutes": 1, "batchLimit": 3})
    run.runtime.tick()
    run.now[0] = 420
    run.runtime.tick()
    run.now[0] = 480
    run.runtime.tick()
    assert len(run.submitted[-1]["resources"]) == 1
    assert run.records[-1].attributes["screen_count"] == 1


@pytest.mark.parametrize("reason", ["CHAT_BUSY", "CHAT_SESSION_STALE", "CHAT_ADMISSION_EXPIRED"])
def test_screen_awareness_logs_rejected_submission_and_clears_batch(awareness_logs, reason):
    run = awareness_logs
    run.chat.submit = lambda _: {"accepted": False, "reasonCode": reason}
    for timestamp in (60, 120, 180):
        run.now[0] = timestamp
        run.runtime.tick()
    rejected = run.records[-1]
    assert rejected.attributes["event"] == "screen.awareness.skipped"
    assert rejected.attributes["reason_code"] == reason and rejected.severity == "info"
    assert rejected.attributes["screen_count"] == 3
    assert len(run.released) == 3
    run.runtime.tick()
    assert run.records[-1] is rejected


@pytest.mark.parametrize("change", ["session", "interaction", "settings", "disabled"])
def test_screen_awareness_logs_why_a_collected_batch_is_cleared(awareness_logs, change):
    run = awareness_logs
    run.now[0] = 60
    run.runtime.tick()
    if change == "session":
        run.facts.update(sessionId="session-b", characterId="role-b", characterName="角色乙")
    elif change == "interaction":
        run.facts["interactionRevision"] += 1
    else:
        run.runtime.apply_settings({"enabled": change != "disabled", "checkIntervalMinutes": 1})
    run.runtime.tick()
    assert len(run.records) == 2
    assert run.records[-1].attributes["screen_cleared_count"] == 1
    assert run.records[-1].attributes["event"] == ("screen.awareness.disabled" if change == "disabled" else "screen.awareness.cleared")
    assert run.released == [run.captured[0]["resourceId"]]
    if change == "session":
        run.now[0] = 120
        run.runtime.tick()
        assert "角色乙" in run.records[-1].message and "1/3" in run.records[-1].message


def test_screen_awareness_late_capture_never_logs_success(awareness_logs):
    run = awareness_logs
    entered, resume = threading.Event(), threading.Event()
    capture = run.screen.capture

    def delayed_capture(request):
        entered.set()
        assert resume.wait(3)
        return capture(request)

    run.screen.capture = delayed_capture
    run.now[0] = 60
    worker = threading.Thread(target=run.runtime.tick)
    worker.start()
    try:
        assert entered.wait(3)
        run.runtime.apply_settings({"enabled": False})
    finally:
        resume.set()
        worker.join(3)
    assert not worker.is_alive()
    assert [record.attributes["event"] for record in run.records] == ["screen.awareness.disabled"]
    assert run.released == [run.captured[0]["resourceId"]]


@pytest.mark.parametrize("stage", ["capture", "submit"])
def test_screen_awareness_failure_preserves_diagnostic_without_success(awareness_logs, stage):
    run = awareness_logs

    def fail(_request):
        raise OSError("permission denied api_key=private-screen-secret")

    if stage == "capture":
        run.screen.capture = fail
    else:
        run.chat.submit = fail
    for timestamp in (60,) if stage == "capture" else (60, 120, 180):
        run.now[0] = timestamp
        run.runtime.tick()
    failure = run.records[-1]
    assert failure.attributes["event"] == f"screen.awareness.{stage}_failed"
    assert failure.severity == "warning"
    assert "permission denied" in failure.attributes["diagnostic"]
    assert "private-screen-secret" not in str(run.records)
    assert "角色甲" in failure.message
    assert run.released == [item["resourceId"] for item in run.captured]


@pytest.mark.parametrize("notification", [None, {}, {"kind": "unknown", "text": "notice"},
                                          {"kind": "update", "text": " "},
                                          {"kind": "update", "text": "x" * (64 * 1024 + 1)}])
def test_invalid_notification_is_rejected_before_admission(notification):
    host = ChatHost(boundary_provider=lambda: pytest.fail("invalid input reached admission"),
                    screen_host=None, emit_callback=lambda *_: None)
    with caller(), pytest.raises(RealChatRejection, match="INVALID_CHAT_PAYLOAD"):
        host.submit({"sessionId": "session", "message": "input", "resources": [], "notification": notification})


def test_turn_clock_consumes_once_and_ignores_old_callbacks():
    now, sent = [0.0], []
    facts = dict(sessionId="A", interactionRevision=1, activityRevision=0, idle=False)

    def submit(request):
        sent.append(request)
        return {"accepted": True, "operationId": "next"}

    runtime = ScreenAwarenessRuntime(None, SimpleNamespace(current=facts.copy, submit=submit, cancel=lambda _: None),
        SimpleNamespace(get=lambda: {"enabled": False}), clock=lambda: now[0], draw=lambda: 0)
    ready = {**facts, "operationId": "a", "hasSpeech": True,
             "expectation": {"duration": 300, "description": "等回答"}}
    runtime.notify("ready", ready)
    runtime.tick()
    facts["idle"] = True
    now[0] = 20
    runtime.tick()
    assert not sent
    runtime.notify("completed", ready)
    runtime.tick()
    now[0] = 23
    runtime.notify("completed", ready)
    runtime.tick()
    assert not sent
    now[0] = 25
    runtime.tick()
    runtime.notify("ready", ready)
    runtime.notify("completed", ready)
    runtime.tick()
    assert len(sent) == 1
    assert all(word in sent[0]["message"] for word in ["300 Tick", "5 秒", "等回答", "没有收到外部输入"])
    facts["interactionRevision"] += 1
    renewal = {**ready, **facts, "operationId": "b", "hasSpeech": False,
               "expectation": {"duration": 600, "description": "再次等待"}}
    runtime.notify("ready", renewal)
    runtime.tick()
    now[0] = 34
    runtime.tick()
    assert len(sent) == 1
    now[0] = 35
    runtime.tick()
    assert len(sent) == 2 and "再次等待" in sent[1]["message"]
    runtime.close()


@pytest.mark.parametrize("interrupt", ["reply", "same_time", "switch", "cancel"])
def test_time_notification_revocation(interrupt):
    from plugins.builtin.sakura_screen_awareness.timing import TurnTimer
    from plugins.builtin.sakura_screen_awareness.settings import ScreenAwarenessSettings
    now = [0]
    clock = TurnTimer(lambda: now[0], lambda: 0)
    facts = dict(sessionId="A", interactionRevision=1, idle=True)
    ready = {**facts, "operationId": "a", "hasSpeech": True,
             "expectation": {"duration": 300, "description": "等回答"}}
    clock.observe(facts, [("ready", ready, 0), ("cancelled" if interrupt == "cancel" else "completed", ready, 0)])
    now[0] = 5 if interrupt == "same_time" else 3
    if interrupt in ("reply", "same_time"):
        facts.update(interactionRevision=2, idle=False)
    if interrupt == "switch":
        facts.update(sessionId="B")
    clock.observe(facts, [("completed", ready, now[0])])
    now[0] = 6
    assert clock.consume(ScreenAwarenessSettings()) is None


def test_autonomy_pauses_while_busy_and_restarts_after_silence():
    from plugins.builtin.sakura_screen_awareness.timing import TurnTimer
    from plugins.builtin.sakura_screen_awareness.settings import ScreenAwarenessSettings
    now = [0]
    settings = ScreenAwarenessSettings(check_interval_minutes=1, cooldown_minutes=1)
    clock = TurnTimer(lambda: now[0], lambda: .4)
    facts = dict(sessionId="A", idle=True)
    clock.observe(facts, [])
    now[0] = 120
    assert clock.consume(settings) is None
    clock.observe(dict(facts, idle=False), [])
    now[0] += 600
    clock.observe(facts, [])
    now[0] += 60
    assert clock.consume(settings) == (None, 180)
    assert clock.remaining(settings) == 120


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


def test_detach_clears_wait_even_if_the_same_role_returns():
    now, sent = [0], []
    facts = dict(sessionId="A", interactionRevision=1, sessionEpoch=0, activityRevision=1, idle=True)
    runtime = ScreenAwarenessRuntime(None, SimpleNamespace(current=facts.copy, submit=sent.append),
        SimpleNamespace(get=lambda: {"enabled": False}), clock=lambda: now[0])
    runtime.notify("ready", dict(facts, operationId="a", hasSpeech=False,
                                expectation={"duration": 300, "description": "等回答"}))
    runtime.tick()
    facts["sessionEpoch"] += 1
    now[0] = 5
    runtime.tick()
    now[0] = 10
    runtime.tick()
    assert sent == []
    runtime.close()


def test_same_time_input_revision_wins_even_if_user_turn_already_finished():
    state = {"sessionId": "session", "characterId": "a", "characterName": "A", "idle": True, "interactionRevision": 2}
    host = ChatHost(boundary_provider=lambda: SimpleNamespace(current_host_state=state.copy),
                    screen_host=None, emit_callback=lambda *_: None)
    host.set_ui_state({"sessionId": "session", "idle": True, "activityRevision": 1})
    with caller():
        assert host.submit({"sessionId": "session", "message": "old", "resources": [], "interactionRevision": 1}) == {
            "accepted": False, "reasonCode": "CHAT_ADMISSION_EXPIRED"}


def test_sleep_does_not_consume_the_remaining_wait():
    from plugins.builtin.sakura_screen_awareness.timing import TurnTimer
    from plugins.builtin.sakura_screen_awareness.settings import ScreenAwarenessSettings
    awake = [0]
    timer = TurnTimer(lambda: awake[0], lambda: 0)
    facts = dict(sessionId="a", interactionRevision=1, idle=True)
    event = dict(facts, operationId="first", hasSpeech=False, expectation={"description": "wait", "duration": 300})
    timer.observe(facts, [("ready", event, 0)])
    awake[0] = 3
    # Sleep advances wall time only. Repeated checks at resume see the same awake clock.
    for _ in range(3):
        timer.observe(facts, [])
        assert timer.remaining(ScreenAwarenessSettings()) == 2
    awake[0] = 5
    assert timer.consume(ScreenAwarenessSettings()) == (event["expectation"], 5)
    assert timer.consume(ScreenAwarenessSettings()) is None
