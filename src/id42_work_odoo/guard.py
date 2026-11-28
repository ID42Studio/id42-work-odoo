"""Parameter checks that run before a call is sent to Odoo.

Writes require a model allow-list. Reads require one too: an empty set denies
every model. Field allow-lists are optional per model. When a model has no field
allow-list, a read that omits ``fields`` returns only ``id`` and ``display_name``.
Credential field names are always rejected. There is no unlink capability, and
relational commands that delete rows are rejected so a retry cannot unlink.
"""

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass

from id42_work_odoo.errors import OdooRequestError
from id42_work_odoo.narrow import as_any_dict, as_dict, as_list, as_sequence

_MODEL_RE = re.compile(r"^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)*$")
_FIELD_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_DOMAIN_FIELD_RE = re.compile(r"^[a-z_][a-z0-9_.]*$")
_ORDER_RE = re.compile(
    r"^[a-z_][a-z0-9_.]*(?:\s+(?:asc|desc))?(?:\s*,\s*[a-z_][a-z0-9_.]*(?:\s+(?:asc|desc))?)*$",
    re.IGNORECASE,
)
_XMLID_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z_][a-z0-9_]*$")

# Models that would let a caller forge markers or change who can do what.
WRITE_DENYLIST = frozenset(
    {
        "ir.model.data",
        "ir.model.access",
        "ir.rule",
        "ir.module.module",
        "ir.config_parameter",
        "res.users",
        "res.groups",
    }
)

CREDENTIAL_FIELDS = frozenset(
    {
        "password",
        "password_crypt",
        "new_password",
        "api_key",
        "totp_secret",
        "oauth_access_token",
        "client_secret",
    }
)

_DOMAIN_OPERATORS = frozenset(
    {
        "=",
        "!=",
        "<>",
        "<",
        ">",
        "<=",
        ">=",
        "=?",
        "=like",
        "like",
        "not like",
        "ilike",
        "not ilike",
        "=ilike",
        "in",
        "not in",
        "child_of",
        "parent_of",
    }
)

_PREFIX = frozenset({"&", "|", "!"})
ABSOLUTE_MAX_LIMIT = 500
_MAX_DOMAIN_ITEMS = 200
_MAX_IN_ITEMS = 200
_MAX_OFFSET = 10_000
_MAX_FIELDS = 50
_MAX_WRITE_IDS = 20
_MAX_VALUE_KEYS = 100
_MAX_STRING = 100_000
_MAX_BODY = 16_000
_MAX_SUBJECT = 250
_MAX_PARTNERS = 50
_DEFAULT_SUBTYPE = "mail.mt_note"

# (2, id) unlink, (3, id) delete, (5,) clear. (0, 0, vals) creates a child and
# would duplicate it if a write is retried before its marker exists.
_UNLINK_COMMANDS = frozenset({2, 3, 5})
_NON_IDEMPOTENT_COMMANDS = frozenset({0})


@dataclass(frozen=True, slots=True)
class SearchRead:
    model: str
    domain: list[object]
    fields: list[str]
    limit: int
    offset: int
    order: str | None


@dataclass(frozen=True, slots=True)
class Read:
    model: str
    ids: list[int]
    fields: list[str]


@dataclass(frozen=True, slots=True)
class Create:
    model: str
    values: dict[str, object]


@dataclass(frozen=True, slots=True)
class Write:
    model: str
    ids: list[int]
    values: dict[str, object]


@dataclass(frozen=True, slots=True)
class Message:
    model: str
    res_id: int
    body: str
    subject: str | None
    subtype_xmlid: str
    partner_ids: list[int]


@dataclass(frozen=True, slots=True)
class AccessPolicy:
    """Host limits copied once at provider construction."""

    read_models: frozenset[str]
    write_models: frozenset[str]
    message_models: frozenset[str]
    read_fields: dict[str, frozenset[str]]
    max_limit: int
    default_limit: int

    @classmethod
    def build(
        cls,
        *,
        read_models: Collection[str],
        write_models: Collection[str],
        message_models: Collection[str] | None,
        read_fields: Mapping[str, Collection[str]] | None,
        max_limit: int,
        default_limit: int,
    ) -> "AccessPolicy":
        reads = _model_set(read_models)
        writes = _model_set(write_models)
        denied = writes & WRITE_DENYLIST
        if denied:
            names = ", ".join(sorted(denied))
            raise OdooRequestError(f"write allow-list cannot include {names}")
        messages = writes if message_models is None else _model_set(message_models)
        denied_messages = messages & WRITE_DENYLIST
        if denied_messages:
            names = ", ".join(sorted(denied_messages))
            raise OdooRequestError(f"message allow-list cannot include {names}")
        if isinstance(max_limit, bool) or max_limit < 1 or max_limit > ABSOLUTE_MAX_LIMIT:
            raise OdooRequestError(f"max_limit must be between 1 and {ABSOLUTE_MAX_LIMIT}")
        if isinstance(default_limit, bool):
            raise OdooRequestError("default_limit must be an integer")
        if default_limit < 1 or default_limit > max_limit:
            raise OdooRequestError("default_limit must be between 1 and max_limit")
        fields = _field_map(read_fields, reads)
        return cls(
            read_models=reads,
            write_models=writes,
            message_models=messages,
            read_fields=fields,
            max_limit=max_limit,
            default_limit=default_limit,
        )

    def search_read(self, params: Mapping[str, object]) -> SearchRead:
        model = _model_param(params, self.read_models, kind="read")
        domain = _domain(params.get("domain", []))
        fields = self._fields(model, params.get("fields"))
        limit = self._limit(params.get("limit"))
        offset = _offset(params.get("offset", 0))
        order = _order(params.get("order"))
        _reject_unknown_keys(params, {"model", "domain", "fields", "limit", "offset", "order"})
        return SearchRead(model, domain, fields, limit, offset, order)

    def read(self, params: Mapping[str, object]) -> Read:
        model = _model_param(params, self.read_models, kind="read")
        ids = _ids(params.get("ids"), self.max_limit, label="ids")
        fields = self._fields(model, params.get("fields"))
        _reject_unknown_keys(params, {"model", "ids", "fields"})
        return Read(model, ids, fields)

    def create(self, params: Mapping[str, object]) -> Create:
        model = _model_param(params, self.write_models, kind="write")
        values = _values(params.get("values"), allow_empty=True)
        _reject_unknown_keys(params, {"model", "values"})
        return Create(model, values)

    def write(self, params: Mapping[str, object]) -> Write:
        model = _model_param(params, self.write_models, kind="write")
        ids = _ids(params.get("ids"), _MAX_WRITE_IDS, label="ids")
        values = _values(params.get("values"), allow_empty=False)
        _reject_commands(values)
        _reject_unknown_keys(params, {"model", "ids", "values"})
        return Write(model, ids, values)

    def message(self, params: Mapping[str, object]) -> Message:
        model = _model_param(params, self.message_models, kind="message")
        res_id = _one_id(params.get("res_id"))
        body = _bounded_str(params.get("body"), "body", _MAX_BODY)
        subject_raw = params.get("subject")
        subject = (
            None if subject_raw is None else _bounded_str(subject_raw, "subject", _MAX_SUBJECT)
        )
        subtype = params.get("subtype_xmlid", _DEFAULT_SUBTYPE)
        if not isinstance(subtype, str) or _XMLID_RE.fullmatch(subtype) is None:
            raise OdooRequestError("subtype_xmlid must look like mail.mt_note")
        partner_ids = _partner_ids(params.get("partner_ids", []))
        _reject_unknown_keys(
            params, {"model", "res_id", "body", "subject", "subtype_xmlid", "partner_ids"}
        )
        return Message(model, res_id, body, subject, subtype, partner_ids)

    def _fields(self, model: str, raw: object) -> list[str]:
        allowed = self.read_fields.get(model)
        if raw is None:
            names = sorted(allowed | {"id"}) if allowed is not None else ["id", "display_name"]
            return _check_field_names(names)
        items = as_list(raw)
        if not items:
            raise OdooRequestError("fields must be a non-empty list of field names")
        names: list[str] = []
        for item in items:
            if not isinstance(item, str):
                raise OdooRequestError("fields must be strings")
            names.append(item)
        if len(names) > _MAX_FIELDS:
            raise OdooRequestError(f"at most {_MAX_FIELDS} fields can be read")
        checked = _check_field_names(names)
        if allowed is not None:
            extra = [name for name in checked if name != "id" and name not in allowed]
            if extra:
                raise OdooRequestError(f"fields not on the allow-list: {', '.join(extra)}")
        return checked

    def _limit(self, raw: object) -> int:
        if raw is None:
            return self.default_limit
        if not isinstance(raw, int) or isinstance(raw, bool):
            raise OdooRequestError("limit must be an integer")
        if raw < 1:
            raise OdooRequestError("limit must be at least 1 (0 would mean unlimited in Odoo)")
        if raw > self.max_limit:
            raise OdooRequestError(f"limit {raw} exceeds the cap of {self.max_limit}")
        return raw


def _model_set(models: Collection[object]) -> frozenset[str]:
    names: set[str] = set()
    for model in models:
        if not isinstance(model, str) or _MODEL_RE.fullmatch(model) is None:
            raise OdooRequestError(f"invalid model name: {model!r}")
        names.add(model)
    return frozenset(names)


def _field_map(
    read_fields: Mapping[str, Collection[str]] | None, reads: frozenset[str]
) -> dict[str, frozenset[str]]:
    if read_fields is None:
        return {}
    mapped: dict[str, frozenset[str]] = {}
    for model, fields in read_fields.items():
        if model not in reads:
            raise OdooRequestError(f"field allow-list names {model}, which is not a readable model")
        cleaned: set[str] = set()
        for field_name in fields:
            if _FIELD_RE.fullmatch(field_name) is None:
                raise OdooRequestError(f"invalid field name: {field_name!r}")
            if field_name in CREDENTIAL_FIELDS:
                raise OdooRequestError(f"field {field_name} cannot be allow-listed")
            cleaned.add(field_name)
        mapped[model] = frozenset(cleaned)
    return mapped


def _model_param(params: Mapping[str, object], allowed: frozenset[str], *, kind: str) -> str:
    model = params.get("model")
    if not isinstance(model, str) or _MODEL_RE.fullmatch(model) is None:
        raise OdooRequestError("model must be a technical model name")
    if model not in allowed:
        raise OdooRequestError(f"model {model} is not on the {kind} allow-list")
    return model


def _check_field_names(names: list[str]) -> list[str]:
    seen: set[str] = set()
    for name in names:
        if _FIELD_RE.fullmatch(name) is None:
            raise OdooRequestError(f"invalid field name: {name!r}")
        if name in CREDENTIAL_FIELDS:
            raise OdooRequestError(f"field {name} cannot be read or written")
        if name in seen:
            raise OdooRequestError(f"duplicate field {name}")
        seen.add(name)
    return names


def _domain(raw: object) -> list[object]:
    if raw is None:
        return []
    items = as_list(raw)
    if items is None:
        raise OdooRequestError("domain must be a list")
    if len(items) > _MAX_DOMAIN_ITEMS:
        raise OdooRequestError(f"domain has more than {_MAX_DOMAIN_ITEMS} items")
    normalized: list[object] = []
    for item in items:
        if isinstance(item, str):
            if item not in _PREFIX:
                raise OdooRequestError(f"invalid domain operator {item!r}")
            normalized.append(item)
            continue
        clause = as_sequence(item)
        if clause is None or len(clause) != 3:
            raise OdooRequestError("domain clauses must be [field, operator, value]")
        field_name, operator, value = clause
        if not isinstance(field_name, str) or _DOMAIN_FIELD_RE.fullmatch(field_name) is None:
            raise OdooRequestError(f"invalid domain field: {field_name!r}")
        if not isinstance(operator, str) or operator not in _DOMAIN_OPERATORS:
            raise OdooRequestError(f"domain operator {operator!r} is not allowed")
        normalized.append([field_name, operator, _domain_value(value)])
    return normalized


def _domain_value(value: object) -> object:
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        if isinstance(value, str) and len(value) > _MAX_STRING:
            raise OdooRequestError("domain value is too long")
        if isinstance(value, int) and not isinstance(value, bool) and not _safe_int(value):
            raise OdooRequestError("domain integer is out of range")
        return value
    if isinstance(value, float):
        raise OdooRequestError("domain values cannot be floats; use a decimal string")
    items = as_list(value)
    if items is not None:
        if len(items) > _MAX_IN_ITEMS:
            raise OdooRequestError(f"domain lists are capped at {_MAX_IN_ITEMS} items")
        return [_domain_value(item) for item in items]
    raise OdooRequestError(f"domain value type {type(value).__name__} is not allowed")


def _ids(raw: object, cap: int, *, label: str) -> list[int]:
    items = as_list(raw)
    if not items:
        raise OdooRequestError(f"{label} must be a non-empty list of integers")
    if len(items) > cap:
        raise OdooRequestError(f"at most {cap} {label} are accepted")
    ids: list[int] = []
    seen: set[int] = set()
    for item in items:
        number = _positive_int(item, label)
        if number in seen:
            raise OdooRequestError(f"duplicate id {number}")
        seen.add(number)
        ids.append(number)
    return ids


def _one_id(raw: object) -> int:
    return _positive_int(raw, "res_id")


def _partner_ids(raw: object) -> list[int]:
    if raw is None:
        return []
    items = as_list(raw)
    if items is None:
        raise OdooRequestError("partner_ids must be a list of integers")
    if len(items) > _MAX_PARTNERS:
        raise OdooRequestError(f"at most {_MAX_PARTNERS} partners can be notified")
    return _ids(items, _MAX_PARTNERS, label="partner_ids") if items else []


def _positive_int(raw: object, label: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise OdooRequestError(f"{label} must be an integer")
    if raw < 1 or not _safe_int(raw):
        raise OdooRequestError(f"{label} is out of range")
    return raw


def _safe_int(value: int) -> bool:
    return -(2**31) < value < 2**31


def _offset(raw: object) -> int:
    if raw is None:
        return 0
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise OdooRequestError("offset must be an integer")
    if raw < 0 or raw > _MAX_OFFSET:
        raise OdooRequestError(f"offset must be between 0 and {_MAX_OFFSET}")
    return raw


def _order(raw: object) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or len(raw) > 200 or _ORDER_RE.fullmatch(raw) is None:
        raise OdooRequestError("order must be a comma-separated list of field names")
    return raw


def _values(raw: object, *, allow_empty: bool) -> dict[str, object]:
    mapping = as_any_dict(raw)
    if mapping is None:
        raise OdooRequestError("values must be an object")
    if not mapping and not allow_empty:
        raise OdooRequestError("values must not be empty")
    if len(mapping) > _MAX_VALUE_KEYS:
        raise OdooRequestError(f"values has more than {_MAX_VALUE_KEYS} fields")
    cleaned: dict[str, object] = {}
    for key, value in mapping.items():
        if not isinstance(key, str) or _FIELD_RE.fullmatch(key) is None:
            raise OdooRequestError(f"invalid field name: {key!r}")
        if key in {"id", "display_name"} | CREDENTIAL_FIELDS:
            raise OdooRequestError(f"field {key} cannot be written")
        _reject_float(value, key)
        cleaned[key] = value
    return cleaned


def _reject_float(value: object, path: str) -> None:
    if isinstance(value, float):
        raise OdooRequestError(f"float is not accepted at {path}; pass a decimal string")
    if isinstance(value, str) and len(value) > _MAX_STRING:
        raise OdooRequestError(f"value at {path} is too long")
    mapping = as_any_dict(value)
    if mapping is not None:
        for key, item in mapping.items():
            if not isinstance(key, str):
                raise OdooRequestError(f"value at {path} has a non-string key")
            _reject_float(item, f"{path}.{key}")
        return
    sequence = as_sequence(value)
    if sequence is not None:
        for index, item in enumerate(sequence):
            _reject_float(item, f"{path}[{index}]")


def _reject_commands(values: Mapping[str, object]) -> None:
    for key, value in values.items():
        _reject_command_value(value, key)


def _reject_command_value(value: object, path: str) -> None:
    sequence = as_sequence(value)
    if sequence is None:
        return
    for index, item in enumerate(sequence):
        command = _command_head(item)
        if command is not None:
            if command in _UNLINK_COMMANDS:
                raise OdooRequestError(
                    f"unlink command {command} at {path}[{index}] is not available"
                )
            if command in _NON_IDEMPOTENT_COMMANDS:
                raise OdooRequestError(
                    f"command {command} at {path}[{index}] is not idempotent and is rejected"
                )
            nested = _command_update(item)
            if command == 1 and nested is not None:
                _reject_commands(nested)
            continue
        mapping = as_any_dict(item)
        if mapping is not None:
            string_keys = {key: val for key, val in mapping.items() if isinstance(key, str)}
            _reject_commands(string_keys)


def _command_head(item: object) -> int | None:
    sequence = as_sequence(item)
    if sequence is None or not sequence:
        return None
    head = sequence[0]
    if isinstance(head, bool) or not isinstance(head, int):
        return None
    return head


def _command_update(item: object) -> dict[str, object] | None:
    sequence = as_sequence(item)
    if sequence is None or len(sequence) != 3:
        return None
    return _string_dict(sequence[2])


def _string_dict(value: object) -> dict[str, object] | None:
    return as_dict(value)


def _bounded_str(raw: object, label: str, limit: int) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise OdooRequestError(f"{label} must be a non-empty string")
    if len(raw) > limit:
        raise OdooRequestError(f"{label} is longer than {limit} characters")
    return raw


def _reject_unknown_keys(params: Mapping[str, object], allowed: set[str]) -> None:
    extra = sorted(set(params) - allowed)
    if extra:
        raise OdooRequestError(f"unknown parameter: {', '.join(extra)}")
