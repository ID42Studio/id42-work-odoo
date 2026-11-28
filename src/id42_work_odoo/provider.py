"""Odoo ``CapabilityProvider`` for ID42 Work.

Reads (``odoo.record.search_read``, ``odoo.record.read``) are not side-effecting.
Creates, writes and chatter posts are. The host should grant the writes only at
``SUPERVISED`` autonomy. This class enforces allow-lists, field caps and the
absence of unlink; it does not replace Odoo's access rights or record rules.
"""

import asyncio
import logging
import re
from collections.abc import Collection, Mapping, Sequence
from typing import cast
from uuid import UUID

from id42_work.exceptions import UncertainOutcomeError
from id42_work.policy.capabilities import CapabilityCall, CapabilitySpec
from id42_work.reconciliation.models import ReconciliationProbe, ReconciliationVerdict
from pydantic import JsonValue

from id42_work_odoo.capabilities import (
    CREATE,
    MESSAGE_POST,
    READ,
    SEARCH_READ,
    WRITE,
    capability_specs,
)
from id42_work_odoo.config import OdooConfig
from id42_work_odoo.errors import (
    OdooConfigError,
    OdooRequestError,
    OdooRpcError,
    OdooTransportError,
    OdooVersionError,
)
from id42_work_odoo.guard import AccessPolicy
from id42_work_odoo.markers import (
    MARKER_MODULE,
    body_token,
    is_message_marker,
    marker_index,
    message_header,
    message_marker_name,
    operation_result,
    record_like_pattern,
    record_marker_names,
)
from id42_work_odoo.narrow import as_any_dict, as_dict, as_list
from id42_work_odoo.transport import OdooTransport, build_transport, describe_version
from id42_work_odoo.values import FieldInfo, build_load_matrix, parse_fields_get, write_payload

_logger = logging.getLogger(__name__)

_LANG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_@.-]{0,31}$")
_UNKNOWN = object()


class OdooProvider:
    """Governed access to one Odoo database over its external API.

    ``read_models`` and ``write_models`` are allow-lists. An empty write list
    denies every create and write. ``read_fields`` optionally restricts the
    fields of a readable model. ``message_models`` defaults to ``write_models``.

    Pass ``transport`` only in tests. Production code lets the provider build
    a JSON-RPC client (or XML-RPC when ``config.protocol`` is ``xmlrpc``).
    """

    def __init__(
        self,
        config: OdooConfig,
        *,
        read_models: Collection[str],
        write_models: Collection[str],
        read_fields: Mapping[str, Collection[str]] | None = None,
        message_models: Collection[str] | None = None,
        max_limit: int = 80,
        default_limit: int = 80,
        allowed_company_ids: Collection[int] | None = None,
        lang: str | None = None,
        transport: OdooTransport | None = None,
    ) -> None:
        self._config = config
        self._access = AccessPolicy.build(
            read_models=read_models,
            write_models=write_models,
            message_models=message_models,
            read_fields=read_fields,
            max_limit=max_limit,
            default_limit=default_limit,
        )
        self._companies = _companies(allowed_company_ids)
        self._lang = _language(lang)
        self._transport = transport if transport is not None else build_transport(config)
        self._version: str | None = None
        self._fields_cache: dict[str, dict[str, FieldInfo]] = {}
        self._session = asyncio.Lock()

    def capabilities(self) -> list[CapabilitySpec]:
        """The five v0 capabilities. There is no unlink capability."""

        return capability_specs()

    async def connect(self) -> str:
        """Authenticate and return ``"<major>.0 community|enterprise"``.

        Versions other than 16, 17 and 18 are rejected before the API key is sent.
        """

        async with self._session:
            if self._version is not None:
                return self._version
            described = describe_version(await self._transport.version())
            await self._transport.authenticate()
            self._version = described
            _logger.info("connected to Odoo %s", described)
            return described

    async def invoke(
        self, capability: str, params: Mapping[str, object], call: CapabilityCall
    ) -> JsonValue:
        """Run one capability. Forwards ``call.operation_id`` on writes."""

        if capability == SEARCH_READ:
            return await self._search_read(params)
        if capability == READ:
            return await self._read(params)
        if capability == CREATE:
            return await self._create(params, call)
        if capability == WRITE:
            return await self._write(params, call)
        if capability == MESSAGE_POST:
            return await self._message(params, call)
        raise OdooRequestError(f"unknown capability {capability}")

    async def reconcile(self, call: CapabilityCall) -> ReconciliationProbe:
        """Look up ``call.operation_id`` without performing the effect again."""

        await self.connect()
        try:
            found = await self._applied(call.operation_id, messages=True)
        except (OdooTransportError, OdooRpcError, OdooConfigError, OdooVersionError):
            raise
        if found is _UNKNOWN:
            return ReconciliationProbe(verdict=ReconciliationVerdict.UNKNOWN)
        if found is None:
            return ReconciliationProbe(verdict=ReconciliationVerdict.NOT_APPLIED)
        return ReconciliationProbe(
            verdict=ReconciliationVerdict.APPLIED,
            result=cast("JsonValue", found),
        )

    async def _search_read(self, params: Mapping[str, object]) -> JsonValue:
        request = self._access.search_read(params)
        kwargs: dict[str, object] = {
            "fields": request.fields,
            "limit": request.limit,
            "offset": request.offset,
        }
        if request.order is not None:
            kwargs["order"] = request.order
        raw = await self._execute(request.model, "search_read", [request.domain], kwargs)
        rows = as_list(raw)
        if rows is None:
            raise OdooRpcError("search_read did not return a list")
        if len(rows) > request.limit:
            raise OdooRpcError("search_read returned more rows than the requested limit")
        return {"model": request.model, "records": [_json_object(row) for row in rows]}

    async def _read(self, params: Mapping[str, object]) -> JsonValue:
        request = self._access.read(params)
        raw = await self._execute(request.model, "read", [request.ids], {"fields": request.fields})
        rows = as_list(raw)
        if rows is None:
            raise OdooRpcError("read did not return a list")
        return {"model": request.model, "records": [_json_object(row) for row in rows]}

    async def _create(self, params: Mapping[str, object], call: CapabilityCall) -> JsonValue:
        request = self._access.create(params)
        fields = await self._field_map(request.model)
        children = await self._child_fields(request.values, fields)
        names = record_marker_names(call.operation_id, 1)
        replay = await self._replay(call.operation_id, messages=False)
        if replay is not None:
            return replay
        columns, rows = build_load_matrix(names[0], request.values, fields, children)
        context = self._context()
        context["noupdate"] = True
        try:
            raw = await self._execute(request.model, "load", [columns, rows], {"context": context})
        except OdooTransportError as exc:
            if not exc.completed:
                raise UncertainOutcomeError(
                    f"create on {request.model} did not finish; "
                    f"reconcile operation {call.operation_id}"
                ) from exc
            raise
        record_id = _load_record_id(raw)
        return cast(
            "JsonValue",
            operation_result(model=request.model, ids=[record_id], operation_id=call.operation_id),
        )

    async def _write(self, params: Mapping[str, object], call: CapabilityCall) -> JsonValue:
        request = self._access.write(params)
        fields = await self._field_map(request.model)
        payload = write_payload(request.values, fields)
        replay = await self._replay(call.operation_id, messages=False)
        if replay is not None:
            return replay
        try:
            await self._execute(request.model, "write", [request.ids, payload], {})
        except OdooTransportError as exc:
            if not exc.completed:
                raise UncertainOutcomeError(
                    f"write on {request.model} did not finish; "
                    f"reconcile operation {call.operation_id}"
                ) from exc
            raise
        try:
            await self._stamp_records(request.model, request.ids, call.operation_id)
        except (OdooTransportError, OdooRpcError) as exc:
            again = await self._replay(call.operation_id, messages=False)
            if again is not None:
                return again
            raise UncertainOutcomeError(
                f"write on {request.model} was sent but operation {call.operation_id} "
                "has no external id yet"
            ) from exc
        result = operation_result(
            model=request.model,
            ids=list(request.ids),
            operation_id=call.operation_id,
        )
        return cast("JsonValue", result)

    async def _message(self, params: Mapping[str, object], call: CapabilityCall) -> JsonValue:
        request = self._access.message(params)
        replay = await self._replay(call.operation_id, messages=True)
        if replay is not None:
            return replay
        kwargs: dict[str, object] = {
            "body": f"{request.body.rstrip()}\n\n{body_token(call.operation_id)}",
            "message_type": "comment",
            "subtype_xmlid": request.subtype_xmlid,
            "message_id": message_header(call.operation_id),
        }
        if request.subject is not None:
            kwargs["subject"] = request.subject
        if request.partner_ids:
            kwargs["partner_ids"] = request.partner_ids
        try:
            raw = await self._execute(request.model, "message_post", [[request.res_id]], kwargs)
        except OdooTransportError as exc:
            if not exc.completed:
                raise UncertainOutcomeError(
                    f"message_post on {request.model} did not finish; "
                    f"reconcile operation {call.operation_id}"
                ) from exc
            raise
        message_id = _as_record_id(raw, "message_post")
        try:
            await self._stamp(message_marker_name(call.operation_id), "mail.message", message_id)
        except (OdooTransportError, OdooRpcError) as exc:
            _logger.warning(
                "chatter post %s landed on mail.message but its external id was not written (%s)",
                call.operation_id,
                type(exc).__name__,
            )
        return cast(
            "JsonValue",
            operation_result(
                model=request.model,
                ids=[request.res_id],
                operation_id=call.operation_id,
                message_ids=[message_id],
            ),
        )

    async def _replay(self, operation_id: UUID, *, messages: bool) -> JsonValue | None:
        found = await self._applied(operation_id, messages=messages)
        if found is _UNKNOWN:
            raise OdooRpcError(f"operation {operation_id} is marked but cannot be read back")
        if isinstance(found, dict):
            return cast("JsonValue", found)
        return None

    async def _applied(
        self, operation_id: UUID, *, messages: bool
    ) -> dict[str, JsonValue] | object | None:
        rows = await self._marker_rows(operation_id)
        message_rows = [row for row in rows if is_message_marker(operation_id, row.name)]
        if message_rows:
            return await self._message_from_row(message_rows[0], operation_id)
        if rows:
            return _records_result(rows, operation_id)
        if not messages:
            return None
        posted = await self._find_posted_message(operation_id)
        if posted is not None:
            return posted
        return None

    async def _marker_rows(self, operation_id: UUID) -> list["_Marker"]:
        domain: list[object] = [
            ["module", "=", MARKER_MODULE],
            "|",
            ["name", "=like", record_like_pattern(operation_id)],
            ["name", "=", message_marker_name(operation_id)],
        ]
        raw = await self._execute(
            "ir.model.data",
            "search_read",
            [domain],
            {"fields": ["name", "model", "res_id"], "limit": 50},
        )
        found = as_list(raw)
        if found is None:
            raise OdooRpcError("external-id search did not return a list")
        rows: list[_Marker] = []
        for item in found:
            parsed = _marker(item)
            if parsed is not None:
                rows.append(parsed)
        return rows

    async def _message_from_row(self, row: "_Marker", operation_id: UUID) -> dict[str, JsonValue]:
        if row.model != "mail.message":
            return operation_result(model=row.model, ids=[row.res_id], operation_id=operation_id)
        record = await self._read_message(row.res_id)
        if record is None:
            return operation_result(
                model="mail.message",
                ids=[],
                operation_id=operation_id,
                message_ids=[row.res_id],
            )
        parent_model, parent_id = record
        return operation_result(
            model=parent_model,
            ids=[parent_id] if parent_id else [],
            operation_id=operation_id,
            message_ids=[row.res_id],
        )

    async def _find_posted_message(self, operation_id: UUID) -> dict[str, JsonValue] | None:
        by_header = await self._search_message([["message_id", "=", message_header(operation_id)]])
        if by_header is not None:
            return _posted_result(by_header, operation_id)
        token = body_token(operation_id)
        by_body = await self._search_message([["body", "=ilike", f"%{token}%"]])
        if by_body is not None:
            return _posted_result(by_body, operation_id)
        return None

    async def _search_message(self, domain: list[object]) -> dict[str, JsonValue] | None:
        raw = await self._execute(
            "mail.message",
            "search_read",
            [domain],
            {"fields": ["id", "model", "res_id"], "limit": 1, "order": "id"},
        )
        rows = as_list(raw)
        if not rows:
            return None
        return _json_object(rows[0])

    async def _read_message(self, message_id: int) -> tuple[str, int] | None:
        raw = await self._execute(
            "mail.message",
            "read",
            [[message_id]],
            {"fields": ["model", "res_id"]},
        )
        rows = as_list(raw)
        record = as_dict(rows[0]) if rows else None
        if record is None:
            return None
        model = record.get("model")
        res_id = record.get("res_id")
        if not isinstance(model, str):
            return None
        if isinstance(res_id, bool) or not isinstance(res_id, int):
            return (model, 0)
        return (model, res_id)

    async def _stamp_records(self, model: str, ids: Sequence[int], operation_id: UUID) -> None:
        for name, res_id in zip(record_marker_names(operation_id, len(ids)), ids, strict=True):
            await self._stamp(name, model, res_id)

    async def _stamp(self, name: str, model: str, res_id: int) -> None:
        await self._execute(
            "ir.model.data",
            "create",
            [
                [
                    {
                        "module": MARKER_MODULE,
                        "name": name,
                        "model": model,
                        "res_id": res_id,
                        "noupdate": True,
                    }
                ]
            ],
            {},
        )

    async def _field_map(self, model: str) -> dict[str, FieldInfo]:
        cached = self._fields_cache.get(model)
        if cached is not None:
            return cached
        raw = await self._execute(model, "fields_get", [], {"attributes": ["type", "relation"]})
        parsed = parse_fields_get(raw)
        self._fields_cache[model] = parsed
        return parsed

    async def _child_fields(
        self, values: Mapping[str, object], fields: Mapping[str, FieldInfo]
    ) -> dict[str, dict[str, FieldInfo]]:
        relations: set[str] = set()
        for name, value in values.items():
            info = fields.get(name)
            if info is None or info.type != "one2many" or not isinstance(value, list) or not value:
                continue
            if info.relation:
                relations.add(info.relation)
        return {relation: await self._field_map(relation) for relation in sorted(relations)}

    async def _execute(
        self,
        model: str,
        method: str,
        args: list[object],
        kwargs: dict[str, object],
    ) -> object:
        await self.connect()
        merged = dict(kwargs)
        context = merged.get("context")
        base = self._context()
        supplied = as_dict(context)
        if supplied is not None:
            base.update(supplied)
        if base:
            merged["context"] = base
        elif "context" in merged and not base:
            merged.pop("context", None)
        return await self._transport.execute_kw(model, method, args, merged)

    def _context(self) -> dict[str, object]:
        context: dict[str, object] = {}
        if self._companies:
            context["allowed_company_ids"] = list(self._companies)
        if self._lang is not None:
            context["lang"] = self._lang
        return context


class _Marker:
    def __init__(self, name: str, model: str, res_id: int) -> None:
        self.name = name
        self.model = model
        self.res_id = res_id


def _companies(raw: Collection[object] | None) -> tuple[int, ...]:
    if raw is None:
        return ()
    companies: list[int] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, int) or item < 1:
            raise OdooRequestError("allowed_company_ids must be positive integers")
        companies.append(item)
    return tuple(companies)


def _language(lang: str | None) -> str | None:
    if lang is None:
        return None
    if _LANG_RE.fullmatch(lang) is None:
        raise OdooRequestError("lang must be a short language code such as pt_BR")
    return lang


def _load_record_id(raw: object) -> int:
    payload = as_dict(raw)
    if payload is None:
        raise OdooRpcError("load did not return a result object")
    problems: list[str] = []
    for message in as_list(payload.get("messages")) or []:
        record = as_dict(message)
        if record is not None and record.get("type") == "error":
            text = record.get("message")
            problems.append(text if isinstance(text, str) else "import error")
    ids = as_list(payload.get("ids"))
    if problems or not ids:
        detail = "; ".join(problems) or "load did not create a record"
        raise OdooRpcError(detail)
    return _as_record_id(ids[0], "load")


def _as_record_id(raw: object, label: str) -> int:
    wrapped = as_list(raw)
    if wrapped is not None and len(wrapped) == 1:
        raw = wrapped[0]
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise OdooRpcError(f"{label} did not return a record id")
    return raw


def _marker(item: object) -> _Marker | None:
    record = as_dict(item)
    if record is None:
        return None
    name = record.get("name")
    model = record.get("model")
    res_id = record.get("res_id")
    if not isinstance(name, str) or not isinstance(model, str):
        return None
    if isinstance(res_id, bool) or not isinstance(res_id, int) or res_id < 1:
        return None
    return _Marker(name, model, res_id)


def _records_result(rows: list[_Marker], operation_id: UUID) -> dict[str, JsonValue] | object:
    indexed: list[tuple[int, _Marker]] = []
    for row in rows:
        index = marker_index(operation_id, row.name)
        if index is not None:
            indexed.append((index, row))
    if not indexed:
        return _UNKNOWN
    indexed.sort(key=lambda item: item[0])
    model = indexed[0][1].model
    if any(row.model != model for _, row in indexed):
        return _UNKNOWN
    return operation_result(
        model=model,
        ids=[row.res_id for _, row in indexed],
        operation_id=operation_id,
    )


def _posted_result(record: Mapping[str, JsonValue], operation_id: UUID) -> dict[str, JsonValue]:
    model = record.get("model")
    res_id = record.get("res_id")
    message_id = record.get("id")
    parent = model if isinstance(model, str) else "mail.message"
    parent_id = res_id if isinstance(res_id, int) and not isinstance(res_id, bool) else 0
    posted = isinstance(message_id, int) and not isinstance(message_id, bool)
    messages = [message_id] if posted else []
    message_ids = [item for item in messages if isinstance(item, int)]
    return operation_result(
        model=parent,
        ids=[parent_id] if parent_id else [],
        operation_id=operation_id,
        message_ids=message_ids,
    )


def _json_object(value: object) -> dict[str, JsonValue]:
    record = as_any_dict(value)
    if record is None:
        raise OdooRpcError("Odoo returned a row that is not an object")
    parsed: dict[str, JsonValue] = {}
    for key, item in record.items():
        if not isinstance(key, str):
            raise OdooRpcError("Odoo returned a row with a non-string field name")
        parsed[key] = _json_value(item, key)
    return parsed


def _json_value(value: object, path: str) -> JsonValue:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if value != value or value in {float("inf"), float("-inf")}:  # noqa: PLR0124
            raise OdooRpcError(f"non-finite number in field {path}")
        return value
    items = as_list(value)
    if items is not None:
        return [_json_value(item, path) for item in items]
    if as_any_dict(value) is not None:
        return _json_object(value)
    raise OdooRpcError(f"field {path} came back as {type(value).__name__}, which is not JSON")
