"""In-memory stand-in for the external API calls the provider makes."""

import re
from collections.abc import Callable, Mapping
from typing import cast

from id42_work_odoo.errors import OdooRpcError, OdooTransportError

_Check = Callable[[Mapping[str, object]], bool]


class FakeOdoo:
    """Enough of Odoo 18 for connector tests. No network."""

    def __init__(self, *, major: int = 18, enterprise: bool = False) -> None:
        self.major = major
        self.enterprise = enterprise
        self.authenticated = False
        self.calls: list[tuple[str, str, list[object], dict[str, object]]] = []
        self.records: dict[str, dict[int, dict[str, object]]] = {}
        self.messages: dict[int, dict[str, object]] = {}
        self.markers: list[dict[str, object]] = []
        self.schemas: dict[str, dict[str, dict[str, str]]] = {
            "res.partner": {
                "name": {"type": "char"},
                "active": {"type": "boolean"},
                "parent_id": {"type": "many2one", "relation": "res.partner"},
                "color": {"type": "integer"},
                "credit": {"type": "monetary"},
                "category_id": {"type": "many2many", "relation": "res.partner.category"},
                "comment": {"type": "text"},
                "child_ids": {"type": "one2many", "relation": "res.partner"},
            },
            "res.partner.category": {"name": {"type": "char"}},
        }
        self._next = 1
        self.fail: tuple[str, BaseException] | None = None
        self.reply: tuple[str, object] | None = None
        self.uid = 7

    async def version(self) -> Mapping[str, object]:
        edition = "+e" if self.enterprise else ""
        info: list[object] = [self.major, 0, 0, "final", 0]
        if self.enterprise:
            info.append("e")
        else:
            info.append("")
        return {
            "server_version": f"{self.major}.0{edition}",
            "server_version_info": info,
        }

    async def authenticate(self) -> int:
        self.authenticated = True
        return self.uid

    async def execute_kw(
        self,
        model: str,
        method: str,
        args: list[object] | tuple[object, ...] | object,
        kwargs: Mapping[str, object] | None = None,
    ) -> object:
        arg_list = list(args) if isinstance(args, (list, tuple)) else [args]
        kw = dict(kwargs or {})
        self.calls.append((model, method, arg_list, kw))
        if self.fail is not None and self.fail[0] == method:
            error = self.fail[1]
            self.fail = None
            raise error
        if self.reply is not None and self.reply[0] == method:
            value = self.reply[1]
            self.reply = None
            return value
        handler = {
            "fields_get": self._fields_get,
            "search_read": self._search_read,
            "read": self._read,
            "load": self._load,
            "write": self._write,
            "create": self._create,
            "message_post": self._message_post,
        }.get(method)
        if handler is None:
            raise OdooRpcError(f"fake has no method {method}")
        return handler(model, arg_list, kw)

    def _fields_get(self, model: str, args: list[object], kwargs: dict[str, object]) -> object:
        del args, kwargs
        schema = self.schemas.get(model)
        if schema is None:
            raise OdooRpcError(f"unknown model {model}")
        return schema

    def _search_read(self, model: str, args: list[object], kwargs: dict[str, object]) -> object:
        domain = args[0] if args else []
        if not isinstance(domain, list):
            domain = []
        limit = kwargs.get("limit", 80)
        offset = kwargs.get("offset", 0)
        if not isinstance(limit, int):
            limit = 80
        if not isinstance(offset, int):
            offset = 0
        rows = [row for row in self._source(model) if _matches(row, domain)]
        rows = rows[offset : offset + limit]
        fields = kwargs.get("fields")
        if isinstance(fields, list):
            names = [name for name in fields if isinstance(name, str)]
            return [{name: row.get(name) for name in names} for row in rows]
        return rows

    def _read(self, model: str, args: list[object], kwargs: dict[str, object]) -> object:
        ids = args[0] if args else []
        if not isinstance(ids, list):
            return []
        source = {row["id"]: row for row in self._source(model) if "id" in row}
        fields = kwargs.get("fields")
        found: list[object] = []
        for record_id in ids:
            row = source.get(record_id)
            if not isinstance(row, dict):
                continue
            if isinstance(fields, list):
                found.append({name: row.get(name) for name in fields if isinstance(name, str)})
            else:
                found.append(dict(row))
        return found

    def _load(self, model: str, args: list[object], kwargs: dict[str, object]) -> object:
        columns = args[0]
        data = args[1]
        if not isinstance(columns, list) or not isinstance(data, list):
            raise OdooRpcError("load expects columns and rows")
        context = kwargs.get("context")
        noupdate = isinstance(context, dict) and bool(context.get("noupdate"))
        id_at = columns.index("id")
        created: list[int] = []
        for row in data:
            if not isinstance(row, list):
                continue
            external = row[id_at] if id_at < len(row) else ""
            if not isinstance(external, str) or "." not in external:
                continue
            module, name = external.split(".", 1)
            existing = self._marker(module, name)
            if existing is not None:
                created.append(cast("int", existing["res_id"]))
                continue
            record_id = self._allocate()
            stored: dict[str, object] = {"id": record_id}
            for column, cell in zip(columns, row, strict=False):
                if not isinstance(column, str) or column == "id" or "/" in column or cell == "":
                    continue
                stored[column] = cell
            self.records.setdefault(model, {})[record_id] = stored
            self.markers.append(
                {
                    "id": self._allocate(),
                    "module": module,
                    "name": name,
                    "model": model,
                    "res_id": record_id,
                    "noupdate": noupdate,
                }
            )
            created.append(record_id)
        return {"ids": created, "messages": [], "nextrow": 0}

    def _write(self, model: str, args: list[object], kwargs: dict[str, object]) -> object:
        del kwargs
        ids, values = args
        if not isinstance(ids, list) or not isinstance(values, dict):
            raise OdooRpcError("write expects ids and values")
        for record_id in ids:
            if not isinstance(record_id, int):
                continue
            row = self.records.setdefault(model, {}).get(record_id)
            if row is None:
                raise OdooRpcError(f"{model} {record_id} does not exist")
            row.update(values)
        return True

    def _create(self, model: str, args: list[object], kwargs: dict[str, object]) -> object:
        del kwargs
        rows = args[0]
        if model != "ir.model.data" or not isinstance(rows, list) or not rows:
            raise OdooRpcError(f"fake create is only implemented for markers, not {model}")
        values = rows[0]
        if not isinstance(values, dict):
            raise OdooRpcError("create values must be an object")
        module = str(values.get("module"))
        name = str(values.get("name"))
        if self._marker(module, name) is not None:
            raise OdooRpcError("external id already exists")
        marker = dict(values)
        marker["id"] = self._allocate()
        self.markers.append(marker)
        return marker["id"]

    def _message_post(self, model: str, args: list[object], kwargs: dict[str, object]) -> object:
        ids = args[0]
        if not isinstance(ids, list) or not ids:
            raise OdooRpcError("message_post needs a record id")
        message_id = self._allocate()
        self.messages[message_id] = {
            "id": message_id,
            "model": model,
            "res_id": ids[0],
            "body": kwargs.get("body", ""),
            "message_id": kwargs.get("message_id"),
            "subject": kwargs.get("subject"),
        }
        return message_id

    def _source(self, model: str) -> list[dict[str, object]]:
        if model == "ir.model.data":
            return self.markers
        if model == "mail.message":
            return list(self.messages.values())
        return list(self.records.get(model, {}).values())

    def _marker(self, module: str, name: str) -> dict[str, object] | None:
        for row in self.markers:
            if row.get("module") == module and row.get("name") == name:
                return row
        return None

    def _allocate(self) -> int:
        value = self._next
        self._next += 1
        return value


def _matches(row: Mapping[str, object], domain: object) -> bool:
    if not isinstance(domain, list) or not domain:
        return True
    stack: list[_Check] = []
    for token in reversed(domain):
        if token == "&":
            left, right = stack.pop(), stack.pop()
            stack.append(lambda rec, left=left, right=right: bool(left(rec) and right(rec)))
        elif token == "|":
            left, right = stack.pop(), stack.pop()
            stack.append(lambda rec, left=left, right=right: bool(left(rec) or right(rec)))
        elif token == "!":
            inner = stack.pop()
            stack.append(lambda rec, inner=inner: not bool(inner(rec)))
        elif isinstance(token, (list, tuple)) and len(token) == 3:
            field, operator, value = token
            stack.append(
                lambda rec, field=field, operator=operator, value=value: _compare(
                    rec.get(str(field)), operator, value
                )
            )
        else:
            raise OdooTransportError(f"fake cannot evaluate domain token {token!r}", completed=True)
    return all(predicate(row) for predicate in stack)


def _compare(actual: object, operator: object, expected: object) -> bool:
    if operator == "=":
        return actual == expected
    if operator == "!=":
        return actual != expected
    if operator == "in":
        return isinstance(expected, list) and actual in expected
    if (
        operator in {"like", "ilike", "not like", "not ilike"}
        and isinstance(actual, str)
        and isinstance(expected, str)
    ):
        ignore = "ilike" in str(operator)
        found = (expected.lower() in actual.lower()) if ignore else (expected in actual)
        return not found if str(operator).startswith("not") else found
    if operator in {"=like", "=ilike"} and isinstance(actual, str) and isinstance(expected, str):
        flags = re.DOTALL
        if operator == "=ilike":
            flags |= re.IGNORECASE
        return re.search(_like_pattern(expected), actual, flags) is not None
    return False


def _like_pattern(pattern: str) -> str:
    parts: list[str] = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "\\" and index + 1 < len(pattern):
            parts.append(re.escape(pattern[index + 1]))
            index += 2
            continue
        if char == "%":
            parts.append(".*")
        elif char == "_":
            parts.append(".")
        else:
            parts.append(re.escape(char))
        index += 1
    return "^" + "".join(parts) + "$"
