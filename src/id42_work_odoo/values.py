"""Turn capability values into Odoo ``load`` rows and checked ``write`` payloads.

``load`` commits the new record and its ``ir.model.data`` external id in one
transaction, which is what makes create idempotent across a crash. Field types
come from ``fields_get`` so an integer is not sent as a many2one database id.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from id42_work_odoo.errors import OdooRequestError
from id42_work_odoo.markers import external_id
from id42_work_odoo.narrow import as_any_dict, as_dict, as_list, as_sequence

_SCALAR = frozenset(
    {
        "char",
        "text",
        "html",
        "selection",
        "date",
        "datetime",
        "integer",
        "boolean",
        "float",
        "monetary",
    }
)
_REJECTED_TYPES = frozenset({"binary", "reference", "many2one_reference", "properties", "json"})


@dataclass(frozen=True, slots=True)
class FieldInfo:
    """The slice of ``fields_get`` this connector needs."""

    name: str
    type: str
    relation: str | None = None


def parse_fields_get(payload: object) -> dict[str, FieldInfo]:
    """Parse an Odoo ``fields_get`` result. Raises when the payload is not a mapping."""

    mapping = as_any_dict(payload)
    if mapping is None:
        raise OdooRequestError("fields_get did not return field metadata")
    parsed: dict[str, FieldInfo] = {}
    for name, info in mapping.items():
        record = as_dict(info)
        if not isinstance(name, str) or record is None:
            continue
        field_type = record.get("type")
        if not isinstance(field_type, str):
            continue
        relation = record.get("relation")
        parsed[name] = FieldInfo(
            name=name,
            type=field_type,
            relation=relation if isinstance(relation, str) else None,
        )
    return parsed


def build_load_matrix(
    parent_name: str,
    values: Mapping[str, object],
    fields: Mapping[str, FieldInfo],
    child_fields: Mapping[str, Mapping[str, FieldInfo]],
) -> tuple[list[str], list[list[str]]]:
    """Return ``(columns, rows)`` for ``Model.load``.

    ``parent_name`` is the external-id local name (``op_<hex>``). One2many
    ``(0, 0, vals)`` commands become extra rows with their own external ids,
    so a repeated load updates those lines instead of inserting them again.
    """

    columns: list[str] = ["id"]
    first: list[str] = [external_id(parent_name)]
    child_plans: list[tuple[str, list[dict[str, object]]]] = []
    for name in sorted(values):
        info = _require_field(fields, name)
        value = values[name]
        if info.type == "one2many":
            commands = _create_commands(value, name)
            if not commands:
                continue
            relation = info.relation
            if relation is None or relation not in child_fields:
                raise OdooRequestError(f"field {name} has no comodel metadata")
            child_plans.append((name, [_command_values(item, name) for item in commands]))
            continue
        column, cell = _import_cell(name, info, value)
        columns.append(column)
        first.append(cell)
    if len(child_plans) > 1:
        raise OdooRequestError("only one one2many field can be created in a single call")
    rows = [first]
    for field_name, children in child_plans:
        info = fields[field_name]
        relation = info.relation or ""
        meta = child_fields[relation]
        child_columns, child_rows = _child_columns(parent_name, field_name, children, meta)
        rows = _merge_child(columns, rows, child_columns, child_rows)
        columns = columns + [column for column in child_columns if column not in columns]
    if len(rows) > 1:
        width = len(columns)
        padded: list[list[str]] = []
        for index, row in enumerate(rows):
            cells = [*row, *([""] * (width - len(row)))] if len(row) < width else list(row)
            if index > 0:
                cells[0] = ""
            padded.append(cells)
        rows = padded
    return columns, rows


def write_payload(
    values: Mapping[str, object], fields: Mapping[str, FieldInfo]
) -> dict[str, object]:
    """Return values safe to send to ``write``. Floats become IEEE numbers here only."""

    payload: dict[str, object] = {}
    for name, value in values.items():
        info = _require_field(fields, name)
        payload[name] = _write_value(name, info, value, fields)
    return payload


def _require_field(fields: Mapping[str, FieldInfo], name: str) -> FieldInfo:
    info = fields.get(name)
    if info is None:
        raise OdooRequestError(f"field {name} does not exist on the model")
    if info.type in _REJECTED_TYPES:
        raise OdooRequestError(f"field {name} has type {info.type}, which v0 does not write")
    return info


def _import_cell(name: str, info: FieldInfo, value: object) -> tuple[str, str]:  # noqa: PLR0911
    if info.type in {"float", "monetary"}:
        return name, _decimal_text(value, name)
    if info.type == "integer":
        return name, str(_integer(value, name))
    if info.type == "boolean":
        return name, "True" if _boolean(value, name) else "False"
    if info.type == "many2one":
        if value is None or value is False:
            return f"{name}/.id", ""
        return f"{name}/.id", str(_record_id(value, name))
    if info.type == "many2many":
        return f"{name}/.id", _id_list(value, name)
    if info.type in _SCALAR:
        return name, "" if value is None else _text(value, name)
    raise OdooRequestError(f"field {name} has type {info.type}, which v0 does not write")


def _write_value(  # noqa: PLR0911
    name: str,
    info: FieldInfo,
    value: object,
    fields: Mapping[str, FieldInfo],
) -> object:
    if info.type in {"float", "monetary"}:
        return float(_decimal(value, name))
    if info.type == "integer":
        return _integer(value, name)
    if info.type == "boolean":
        return _boolean(value, name)
    if info.type == "many2one":
        if value is None or value is False:
            return False
        return _record_id(value, name)
    if info.type == "many2many":
        return _write_relation(name, value, info, fields)
    if info.type == "one2many":
        return _write_relation(name, value, info, fields)
    if info.type in _SCALAR:
        if value is None:
            return False
        return _text(value, name)
    raise OdooRequestError(f"field {name} has type {info.type}, which v0 does not write")


def _write_relation(
    name: str,
    value: object,
    info: FieldInfo,
    fields: Mapping[str, FieldInfo],
) -> list[object]:
    del fields
    items = as_list(value)
    if items is not None and info.type == "many2many" and all(_is_int(item) for item in items):
        return [(6, 0, [_record_id(item, name) for item in items])]
    if items is None:
        raise OdooRequestError(f"field {name} must be a list of commands or ids")
    commands: list[object] = []
    for index, item in enumerate(items):
        commands.append(_normalize_command(item, f"{name}[{index}]"))
    return commands


def _normalize_command(item: object, path: str) -> tuple[object, ...]:
    sequence = as_sequence(item)
    if sequence is None or not sequence or not _is_int(sequence[0]):
        raise OdooRequestError(f"{path} is not an Odoo relational command")
    command = int(sequence[0]) if isinstance(sequence[0], int) else 0
    if command == 6 and len(sequence) == 3:
        ids = as_list(sequence[2])
        if ids is None:
            raise OdooRequestError(f"command 6 at {path} needs a list of ids")
        return (6, 0, [_record_id(value, path) for value in ids])
    if command == 4 and len(sequence) >= 2:
        return (4, _record_id(sequence[1], path))
    if command == 1 and len(sequence) == 3:
        nested = as_dict(sequence[2])
        if nested is None:
            raise OdooRequestError(f"command 1 at {path} needs a values object")
        updated = {key: _plain_update(key, val) for key, val in nested.items()}
        return (1, _record_id(sequence[1], path), updated)
    raise OdooRequestError(f"command {command} at {path} is not supported on write")


def _plain_update(key: str, value: object) -> object:
    if isinstance(value, float):
        raise OdooRequestError(f"float is not accepted at {key}")
    if isinstance(value, list):
        raise OdooRequestError(f"nested commands at {key} are not supported")
    if value is None:
        return False
    if isinstance(value, (str, int, bool)):
        return value
    raise OdooRequestError(f"value type {type(value).__name__} is not supported at {key}")


def _create_commands(value: object, name: str) -> list[object]:
    items = as_list(value)
    if items is None:
        raise OdooRequestError(f"field {name} must be a list of (0, 0, values) commands")
    for index, item in enumerate(items):
        sequence = as_sequence(item)
        if sequence is None or len(sequence) != 3 or sequence[0] != 0 or sequence[1] != 0:
            raise OdooRequestError(
                f"field {name}[{index}] only accepts command (0, 0, values) on create"
            )
        if as_dict(sequence[2]) is None:
            raise OdooRequestError(f"field {name}[{index}] values must be an object")
    return list(items)


def _command_values(item: object, name: str) -> dict[str, object]:
    sequence = as_sequence(item)
    values = as_dict(sequence[2]) if sequence is not None and len(sequence) == 3 else None
    if values is None:
        raise OdooRequestError(f"field {name} has a command that is not (0, 0, values)")
    return dict(values)


def _child_columns(
    parent_name: str,
    field_name: str,
    children: list[dict[str, object]],
    meta: Mapping[str, FieldInfo],
) -> tuple[list[str], list[list[str]]]:
    columns = [f"{field_name}/id"]
    for child in children:
        for key in child:
            column, _cell = _import_cell(key, _require_field(meta, key), child[key])
            qualified = f"{field_name}/{column}"
            if qualified not in columns:
                columns.append(qualified)
    rows: list[list[str]] = []
    for index, child in enumerate(children):
        row = [external_id(f"{parent_name}_l{index}")]
        for column in columns[1:]:
            key = _child_key(field_name, column)
            if key not in child:
                row.append("")
                continue
            _column, cell = _import_cell(key, _require_field(meta, key), child[key])
            row.append(cell)
        rows.append(row)
    return columns, rows


def _child_key(field_name: str, column: str) -> str:
    prefix = f"{field_name}/"
    rest = column[len(prefix) :]
    return rest.split("/", 1)[0]


def _merge_child(
    columns: list[str],
    rows: list[list[str]],
    child_columns: list[str],
    child_rows: list[list[str]],
) -> list[list[str]]:
    width = len(columns)
    merged: list[list[str]] = []
    for index, child in enumerate(child_rows):
        base = (list(rows[0]) if rows else [""] * width) if index == 0 else [""] * width
        # Child cells are appended by the caller via the column union. Keep them
        # on the row now; ``build_load_matrix`` aligns the width afterwards.
        merged.append(base + child)
    return merged


def _decimal_text(value: object, name: str) -> str:
    decimal = _decimal(value, name)
    return format(decimal, "f")


def _decimal(value: object, name: str) -> Decimal:
    if isinstance(value, bool):
        raise OdooRequestError(f"field {name} does not accept a boolean")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        try:
            return Decimal(value)
        except InvalidOperation as exc:
            raise OdooRequestError(f"field {name} is not a decimal string") from exc
    if isinstance(value, Decimal):
        return value
    raise OdooRequestError(f"field {name} must be a decimal string or an integer")


def _integer(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise OdooRequestError(f"field {name} must be an integer")
    return value


def _boolean(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise OdooRequestError(f"field {name} must be a boolean")
    return value


def _text(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise OdooRequestError(f"field {name} must be a string")
    return value


def _id_list(value: object, name: str) -> str:
    items = as_list(value)
    if items is None:
        raise OdooRequestError(f"field {name} must be a list of ids")
    return ",".join(str(_record_id(item, name)) for item in items)


def _record_id(value: object, name: str) -> int:
    number = _integer(value, name)
    if number < 1:
        raise OdooRequestError(f"field {name} must be a positive database id")
    return number


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
