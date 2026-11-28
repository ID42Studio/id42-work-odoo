"""Import rows and write payloads."""

from id42_work_odoo.markers import external_id
from id42_work_odoo.values import FieldInfo, build_load_matrix, parse_fields_get, write_payload

PARTNER = {
    "name": FieldInfo("name", "char"),
    "active": FieldInfo("active", "boolean"),
    "parent_id": FieldInfo("parent_id", "many2one", "res.partner"),
    "color": FieldInfo("color", "integer"),
    "credit": FieldInfo("credit", "monetary"),
    "category_id": FieldInfo("category_id", "many2many", "res.partner.category"),
    "child_ids": FieldInfo("child_ids", "one2many", "res.partner"),
}
CHILD = {"res.partner": {"name": FieldInfo("name", "char")}}


def test_load_matrix_uses_database_ids_and_child_external_ids() -> None:
    columns, rows = build_load_matrix(
        "op_abc",
        {
            "name": "Acme",
            "active": True,
            "parent_id": 4,
            "color": 0,
            "credit": "10.50",
            "category_id": [8, 9],
            "child_ids": [[0, 0, {"name": "A"}], [0, 0, {"name": "B"}]],
        },
        PARTNER,
        CHILD,
    )
    assert columns == [
        "id",
        "active",
        "category_id/.id",
        "color",
        "credit",
        "name",
        "parent_id/.id",
        "child_ids/id",
        "child_ids/name",
    ]
    assert rows[0][0] == external_id("op_abc")
    assert rows[0][columns.index("name")] == "Acme"
    assert rows[0][columns.index("parent_id/.id")] == "4"
    assert rows[0][columns.index("color")] == "0"
    assert rows[0][columns.index("credit")] == "10.50"
    assert rows[0][columns.index("category_id/.id")] == "8,9"
    assert rows[0][columns.index("active")] == "True"
    assert rows[1][0] == ""
    assert rows[1][columns.index("child_ids/name")] == "B"
    assert rows[0][columns.index("child_ids/id")] == external_id("op_abc_l0")
    assert rows[1][columns.index("child_ids/id")] == external_id("op_abc_l1")


def test_write_payload_converts_decimals_and_many2many_ids() -> None:
    payload = write_payload(
        {"name": "Acme", "credit": "10.50", "category_id": [8], "parent_id": None},
        PARTNER,
    )
    assert payload["name"] == "Acme"
    assert payload["credit"] == 10.5
    assert payload["category_id"] == [(6, 0, [8])]
    assert payload["parent_id"] is False


def test_parse_fields_get_skips_malformed_entries() -> None:
    parsed = parse_fields_get({"name": {"type": "char"}, "bad": "nope", 1: {}})
    assert set(parsed) == {"name"}
    assert parsed["name"].type == "char"
