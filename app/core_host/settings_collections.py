"""Collection descriptors, callback bindings and paginated data validation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from app.plugins.host_services import HostServiceError

from .plugin_host_contract import bounded_identifier, mapping, optional_callback_handle
from .settings_fields import (
    json_compatible,
    settings_field,
    settings_options,
    settings_value_valid,
)


@dataclass(frozen=True)
class SettingsCollection:
    collection_id: str
    title: str
    description: str
    scope: str
    columns: tuple[dict[str, Any], ...]
    fields: tuple[dict[str, Any], ...]
    filters: tuple[dict[str, Any], ...]
    searchable: bool
    page_size: int
    delete_confirmation: str
    query_handle: str
    create_handle: str | None
    update_handle: str | None
    delete_handle: str | None


def settings_collection(value: object) -> dict[str, Any]:
    raw = mapping(value, "SETTINGS_DESCRIPTOR_INVALID")
    allowed = {
        "collectionId",
        "title",
        "description",
        "scope",
        "columns",
        "fields",
        "filters",
        "searchable",
        "pageSize",
        "deleteConfirmation",
    }
    if any(key not in allowed for key in raw):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    collection_id = bounded_identifier(
        raw.get("collectionId"),
        "SETTINGS_DESCRIPTOR_INVALID",
        64,
    )
    title = raw.get("title")
    description = raw.get("description", "")
    # Collection v0 originally treated every collection as character-owned.
    # Keep that default for already installed plugins; global data opts in.
    scope = raw.get("scope", "character")
    searchable = raw.get("searchable", False)
    page_size = raw.get("pageSize", 25)
    delete_confirmation = raw.get("deleteConfirmation", "")
    raw_columns = raw.get("columns", [])
    raw_fields = raw.get("fields", [])
    raw_filters = raw.get("filters", [])
    if (
        not isinstance(title, str)
        or not title

        or not isinstance(description, str)
        or not isinstance(scope, str)
        or scope not in {"global", "character"}
        or not isinstance(searchable, bool)
        or not isinstance(page_size, int)
        or isinstance(page_size, bool)
        or not 1 <= page_size <= 100
        or not isinstance(delete_confirmation, str)

        or not isinstance(raw_columns, list)
        or not 1 <= len(raw_columns) <= 12
        or not isinstance(raw_fields, list)

        or not isinstance(raw_filters, list)

    ):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    columns = tuple(_collection_column(item) for item in raw_columns)
    fields = tuple(
        settings_field(
            item,
            allow_required_without_default=True,
            allow_display_types=False,
        )
        for item in raw_fields
    )
    filters = tuple(_collection_filter(item) for item in raw_filters)
    for items, key in ((columns, "key"), (fields, "key"), (filters, "key")):
        if len({item[key] for item in items}) != len(items):
            raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    visible_keys = {item["key"] for item in columns}
    if any(item["key"] not in visible_keys for item in filters):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    return {
        "collectionId": collection_id,
        "title": title,
        "description": description,
        "scope": scope,
        "columns": columns,
        "fields": fields,
        "filters": filters,
        "searchable": searchable,
        "pageSize": page_size,
        "deleteConfirmation": delete_confirmation,
    }


def _collection_column(value: object) -> dict[str, Any]:
    raw = mapping(value, "SETTINGS_DESCRIPTOR_INVALID")
    if any(key not in {"key", "label", "type", "maxLength", "format"} for key in raw):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    key = bounded_identifier(raw.get("key"), "SETTINGS_DESCRIPTOR_INVALID", 64)
    label = raw.get("label")
    kind = raw.get("type")
    max_length = raw.get("maxLength")
    if (
        not isinstance(label, str)
        or not label

        or kind not in {"string", "number", "boolean", "datetime"}
        or (
            max_length is not None
            and (
                kind != "string"
                or not isinstance(max_length, int)
                or isinstance(max_length, bool)
                or not 1 <= max_length <= 16_384
            )
        )
    ):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    if "format" in raw and (raw["format"] != "percent" or kind != "number"):
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    return {"key": key, "label": label, "type": kind, "maxLength": max_length,
            **({"format": raw["format"]} if "format" in raw else {})}


def _collection_filter(value: object) -> dict[str, Any]:
    raw = mapping(value, "SETTINGS_DESCRIPTOR_INVALID")
    if set(raw) != {"key", "label", "options"}:
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    key = bounded_identifier(raw.get("key"), "SETTINGS_DESCRIPTOR_INVALID", 64)
    label = raw.get("label")
    if not isinstance(label, str) or not label:
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    options = settings_options(raw.get("options"))
    if not options:
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    return {"key": key, "label": label, "options": options}


def collection_with_handles(
    descriptor: Mapping[str, Any],
    raw_handles: object,
) -> SettingsCollection:
    handles = mapping(raw_handles, "SETTINGS_CALLBACK_INVALID")
    if set(handles) != {"query", "create", "update", "delete"}:
        raise HostServiceError("SETTINGS_CALLBACK_INVALID")
    query_handle = optional_callback_handle(handles.get("query"))
    if query_handle is None:
        raise HostServiceError("SETTINGS_CALLBACK_INVALID")
    create_handle = optional_callback_handle(handles.get("create"))
    update_handle = optional_callback_handle(handles.get("update"))
    delete_handle = optional_callback_handle(handles.get("delete"))
    if delete_handle is not None and not descriptor["deleteConfirmation"]:
        raise HostServiceError("SETTINGS_DESCRIPTOR_INVALID")
    return SettingsCollection(
        collection_id=str(descriptor["collectionId"]),
        title=str(descriptor["title"]),
        description=str(descriptor["description"]),
        scope=str(descriptor["scope"]),
        columns=tuple(descriptor["columns"]),
        fields=tuple(descriptor["fields"]),
        filters=tuple(descriptor["filters"]),
        searchable=bool(descriptor["searchable"]),
        page_size=int(descriptor["pageSize"]),
        delete_confirmation=str(descriptor["deleteConfirmation"]),
        query_handle=query_handle,
        create_handle=create_handle,
        update_handle=update_handle,
        delete_handle=delete_handle,
    )


def public_collection(collection: SettingsCollection) -> dict[str, Any]:
    return {
        "collectionId": collection.collection_id,
        "title": collection.title,
        "description": collection.description,
        "scope": collection.scope,
        "columns": [dict(item) for item in collection.columns],
        "fields": [dict(item) for item in collection.fields],
        "filters": [dict(item) for item in collection.filters],
        "searchable": collection.searchable,
        "pageSize": collection.page_size,
        "canCreate": collection.create_handle is not None,
        "canUpdate": collection.update_handle is not None,
        "canDelete": collection.delete_handle is not None,
        "deleteConfirmation": collection.delete_confirmation,
    }


def collection_query_request(
    collection: SettingsCollection,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    if set(payload) != {"cursor", "limit", "search", "filters"}:
        raise HostServiceError("SETTINGS_COLLECTION_QUERY_INVALID")
    cursor = payload.get("cursor")
    limit = payload.get("limit")
    search = payload.get("search")
    filters = mapping(payload.get("filters"), "SETTINGS_COLLECTION_QUERY_INVALID")
    if (
        (cursor is not None and (not isinstance(cursor, str)))
        or not isinstance(limit, int)
        or isinstance(limit, bool)
        or not 1 <= limit <= 100
        or not isinstance(search, str)

        or (search and not collection.searchable)
        or len(filters) > len(collection.filters)
    ):
        raise HostServiceError("SETTINGS_COLLECTION_QUERY_INVALID")
    by_key = {item["key"]: item for item in collection.filters}
    if any(
        key not in by_key
        or value not in {option["value"] for option in by_key[key]["options"]}
        for key, value in filters.items()
    ):
        raise HostServiceError("SETTINGS_COLLECTION_QUERY_INVALID")
    return {
        "cursor": cursor,
        "limit": limit,
        "search": search,
        "filters": dict(filters),
    }


def collection_query_result(
    collection: SettingsCollection,
    value: object,
    limit: int,
) -> dict[str, Any]:
    raw = mapping(value, "SETTINGS_COLLECTION_RESULT_INVALID")
    if set(raw) != {"items", "nextCursor", "total"}:
        raise HostServiceError("SETTINGS_COLLECTION_RESULT_INVALID")
    items = raw.get("items")
    next_cursor = raw.get("nextCursor")
    total = raw.get("total")
    if (
        not isinstance(items, list)
        or len(items) > limit
        or (next_cursor is not None and (not isinstance(next_cursor, str) or len(next_cursor) > 256))
        or (total is not None and (not isinstance(total, int) or isinstance(total, bool) or total < 0))
    ):
        raise HostServiceError("SETTINGS_COLLECTION_RESULT_INVALID")
    result = {
        "items": [collection_item(collection, item) for item in items],
        "nextCursor": next_cursor,
        "total": total,
    }
    if not json_compatible(result):
        raise HostServiceError("SETTINGS_COLLECTION_RESULT_INVALID")
    return result


def collection_item(
    collection: SettingsCollection,
    value: object,
) -> dict[str, Any]:
    raw = mapping(value, "SETTINGS_COLLECTION_RESULT_INVALID")
    if set(raw) != {"itemId", "values"}:
        raise HostServiceError("SETTINGS_COLLECTION_RESULT_INVALID")
    item_id = collection_item_id(raw.get("itemId"))
    values = mapping(raw.get("values"), "SETTINGS_COLLECTION_RESULT_INVALID")
    allowed = {
        **{item["key"]: ("column", item) for item in collection.columns},
        **{item["key"]: ("field", item) for item in collection.fields},
    }
    if any(key not in allowed for key in values):
        raise HostServiceError("SETTINGS_COLLECTION_RESULT_INVALID")
    projected: dict[str, Any] = {}
    for key, item in values.items():
        source, spec = allowed[key]
        if spec["type"] == "string" and isinstance(item, str):
            # Collection reads can contain records older than the current editor limit.
            valid = True
        elif source == "field":
            valid = settings_value_valid(spec, item)
        else:
            valid = _collection_cell_valid(spec, item)
        if not valid:
            raise HostServiceError("SETTINGS_COLLECTION_RESULT_INVALID")
        projected[key] = item
    result = {"itemId": item_id, "values": projected}
    if not json_compatible(result):
        raise HostServiceError("SETTINGS_COLLECTION_RESULT_INVALID")
    return result


def _collection_cell_valid(spec: Mapping[str, Any], value: object) -> bool:
    if value is None:
        return True
    kind = spec.get("type")
    if kind in {"string", "datetime"}:
        maximum = spec.get("maxLength") if kind == "string" else None
        if not isinstance(maximum, int):
            maximum = 4096
        return isinstance(value, str) and len(value) <= maximum
    if kind == "boolean":
        return isinstance(value, bool)
    return (
        kind == "number"
        and isinstance(value, (int, float))
        and not isinstance(value, bool)
    )


def collection_item_id(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise HostServiceError("SETTINGS_COLLECTION_ITEM_INVALID")
    return value
