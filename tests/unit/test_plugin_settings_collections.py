from __future__ import annotations

import pytest

from app.core_host.settings_host import SettingsHostService
from app.plugins.host_services import HostServiceError


@pytest.fixture
def settings():
    query_requests = []

    def invoke(_handle, shape, request):
        assert shape == "settings.collection.query"
        query_requests.append(request)
        return {"items": [], "nextCursor": None, "total": 0}

    service = SettingsHostService(invoke)
    service.call("register", [
        "fixture.plugin",
        {"sectionId": "data", "title": "Data", "fields": []},
        {"load": None, "save": None, "actions": {}},
    ])
    return service, query_requests


def test_replacing_section_drops_only_its_own_contributions():
    service = SettingsHostService(lambda *_: pytest.fail("stale callback"))

    def register_section(owner):
        return service.call("register", [
            owner, {"sectionId": "data", "title": "Data", "fields": []},
            {"load": None, "save": None, "actions": {}},
        ])["registrationId"]

    old = register_section("fixture.plugin")
    register_section("other.plugin")
    old_surface = service.register_surface("fixture.plugin", "data", "memory")
    service.register_surface("other.plugin", "data", "memory")
    old_collection = _register(service, {})

    assert service.call("unregister", [old]) == {"removed": True}
    register_section("fixture.plugin")
    section, = service.sections_for_plugin("fixture.plugin")
    assert section["surface"] is None
    assert section["collections"] == []
    assert service.sections_for_plugin("other.plugin")[0]["surface"] == "memory"
    surface = service.register_surface("fixture.plugin", "data", "memory")
    collection = _register(service, {})
    assert not service.unregister_surface(old_surface["registrationId"])
    assert not service.unregister_collection(old_collection["registrationId"])
    assert service.unregister_surface(surface["registrationId"])
    assert service.unregister_collection(collection["registrationId"])


def _register(service, extra):
    return service.register_collection(
        "fixture.plugin",
        "data",
        {
            "collectionId": "entries",
            "title": "Entries",
            "columns": [{"key": "content", "label": "Content", "type": "string"}],
            **extra,
        },
        {"query": "cb_" + "a" * 32, "create": None, "update": None, "delete": None},
    )


@pytest.mark.parametrize(("extra", "surface", "expected"), [
    ({}, None, "character"),
    ({"scope": "character"}, None, "character"),
    ({"scope": "global"}, None, "global"),
    ({"scope": "global"}, "memory", "global"),
], ids=["legacy-default", "explicit-character", "explicit-global", "global-on-memory-surface"])
def test_collection_scope_is_public_metadata_independent_of_surface(settings, extra, surface, expected):
    service, query_requests = settings
    if surface:
        service.register_surface("fixture.plugin", "data", surface)
    _register(service, extra)

    section, = service.sections_for_plugin("fixture.plugin")
    collection, = section["collections"]
    assert collection["scope"] == expected

    query = {"cursor": None, "limit": 25, "search": "", "filters": {}}
    assert service.collection("query", "fixture.plugin", "data", "entries", query)["items"] == []
    assert query_requests == [query]


@pytest.mark.parametrize("scope", [None, "session", []], ids=["null", "unknown", "non-string"])
def test_invalid_collection_scope_is_rejected_without_registration(settings, scope):
    service, _query_requests = settings
    with pytest.raises(HostServiceError, match="SETTINGS_DESCRIPTOR_INVALID"):
        _register(service, {"scope": scope})
    section, = service.sections_for_plugin("fixture.plugin")
    assert section["collections"] == []
