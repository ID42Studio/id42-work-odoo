"""External ids that let ``reconcile`` find a write without a custom Odoo module.

Odoo already stores stable names in ``ir.model.data`` (the base module, present on
every Community and Enterprise database from 16 through 18). A write records one
row whose complete id is ``__id42_work__.op_<32 hex chars>`` (or ``msg_<hex>`` for
a chatter post). The hex is :meth:`uuid.UUID.hex` of the SDK ``operation_id``.

``__id42_work__`` is not an installable module name, so a later module upgrade
cannot sweep these rows. ``noupdate`` is still set. The row points at the record
that was created or written (``model`` and ``res_id``). Chatter posts point at
the ``mail.message`` and also store the same operation id on that message, in
the same database transaction as the post.

See ``docs/operation-markers.md``.
"""

from uuid import UUID

from pydantic import JsonValue

MARKER_MODULE = "__id42_work__"
"""``ir.model.data.module``. Not an installable addon name."""

RECORD_PREFIX = "op_"
MESSAGE_PREFIX = "msg_"
BODY_MARKER_PREFIX = "id42-work:op:"


def operation_hex(operation_id: UUID) -> str:
    """32 lowercase hex characters, safe inside an external id (no hyphens)."""

    return operation_id.hex


def record_marker_names(operation_id: UUID, count: int) -> list[str]:
    """External-id local names for ``count`` records touched by one operation.

    One record uses ``op_<hex>``. Several records use ``op_<hex>_0``, ``op_<hex>_1``,
    and so on, so a prefix search can collect them from the operation id alone.
    """

    if count < 1:
        msg = "a marker requires at least one record"
        raise ValueError(msg)
    hex_id = operation_hex(operation_id)
    if count == 1:
        return [f"{RECORD_PREFIX}{hex_id}"]
    return [f"{RECORD_PREFIX}{hex_id}_{index}" for index in range(count)]


def message_marker_name(operation_id: UUID) -> str:
    """External-id local name for the ``mail.message`` created by one post."""

    return f"{MESSAGE_PREFIX}{operation_hex(operation_id)}"


def record_like_pattern(operation_id: UUID) -> str:
    """SQL ``LIKE`` pattern (Odoo ``=like``) matching every record marker of one operation.

    Underscore is escaped because it is a single-character wildcard. The hex
    itself contains neither ``_`` nor ``%``.
    """

    # RECORD_PREFIX already ends with "_", and "_" is a LIKE wildcard.
    return f"op\\_{operation_hex(operation_id)}%"


def message_header(operation_id: UUID) -> str:
    """``mail.message.message_id`` value written in the same transaction as the post."""

    return f"<id42-work.{operation_id}@id42.work>"


def body_token(operation_id: UUID) -> str:
    """Visible chatter token. Plain text, so Odoo's HTML escape leaves it searchable."""

    return f"{BODY_MARKER_PREFIX}{operation_id}"


def external_id(name: str) -> str:
    """Complete external id ``module.name`` passed to ``load``."""

    return f"{MARKER_MODULE}.{name}"


def marker_index(operation_id: UUID, name: str) -> int | None:
    """Index of a record marker name, or ``None`` when ``name`` is not one of them."""

    hex_id = operation_hex(operation_id)
    exact = f"{RECORD_PREFIX}{hex_id}"
    if name == exact:
        return 0
    prefix = f"{exact}_"
    if name.startswith(prefix) and name[len(prefix) :].isdigit():
        return int(name[len(prefix) :])
    return None


def is_message_marker(operation_id: UUID, name: str) -> bool:
    """Whether ``name`` is the chatter marker for ``operation_id``."""

    return name == message_marker_name(operation_id)


def operation_result(
    *,
    model: str,
    ids: list[int],
    operation_id: UUID,
    message_ids: list[int] | None = None,
) -> dict[str, JsonValue]:
    """JSON result shared by invoke and reconcile for one applied write."""

    id_values: list[JsonValue] = list(ids)
    message_values: list[JsonValue] = list(message_ids or [])
    return {
        "model": model,
        "ids": id_values,
        "operation_id": str(operation_id),
        "message_ids": message_values,
    }
