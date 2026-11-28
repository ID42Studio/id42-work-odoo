"""External-id names derived from an operation id."""

from uuid import UUID

from id42_work_odoo.markers import (
    MARKER_MODULE,
    body_token,
    external_id,
    marker_index,
    message_header,
    message_marker_name,
    record_like_pattern,
    record_marker_names,
)

OP = UUID("550e8400-e29b-41d4-a716-446655440000")
HEX = "550e8400e29b41d4a716446655440000"


def test_names_round_trip_through_the_like_pattern() -> None:
    assert record_marker_names(OP, 1) == [f"op_{HEX}"]
    assert record_marker_names(OP, 2) == [f"op_{HEX}_0", f"op_{HEX}_1"]
    assert marker_index(OP, f"op_{HEX}") == 0
    assert marker_index(OP, f"op_{HEX}_1") == 1
    assert marker_index(OP, f"op_{HEX}_extra") is None
    pattern = record_like_pattern(OP)
    assert pattern == f"op\\_{HEX}%"
    assert message_marker_name(OP) == f"msg_{HEX}"
    assert external_id(f"op_{HEX}").startswith(f"{MARKER_MODULE}.")
    assert body_token(OP) == f"id42-work:op:{OP}"
    assert message_header(OP) == f"<id42-work.{OP}@id42.work>"
