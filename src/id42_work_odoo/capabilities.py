"""Capability names exposed by the connector.

Reads are not side-effecting, so a work may run them at ``AUTONOMOUS``. Creates,
writes and chatter posts are side-effecting. Grant those only on work whose
autonomy is ``SUPERVISED`` (or an explicit ACTION approval) so a person confirms
the call. The connector does not set autonomy: the host policy does. Odoo access
rights and record rules still apply on top.
"""

from typing import cast

from id42_work.policy.capabilities import CapabilitySpec
from pydantic import JsonValue

SEARCH_READ = "odoo.record.search_read"
READ = "odoo.record.read"
CREATE = "odoo.record.create"
WRITE = "odoo.record.write"
MESSAGE_POST = "odoo.message.post"

READ_CAPABILITIES = frozenset({SEARCH_READ, READ})
WRITE_CAPABILITIES = frozenset({CREATE, WRITE, MESSAGE_POST})

RECOMMENDED_AUTONOMY: dict[str, str] = {
    SEARCH_READ: "AUTONOMOUS",
    READ: "AUTONOMOUS",
    CREATE: "SUPERVISED",
    WRITE: "SUPERVISED",
    MESSAGE_POST: "SUPERVISED",
}


def recommended_autonomy(capability: str) -> str:
    """Return ``AUTONOMOUS`` or ``SUPERVISED`` for a connector capability.

    Raises ``KeyError`` when ``capability`` is not one of the v0 names.
    """

    return RECOMMENDED_AUTONOMY[capability]


def _object_schema(properties: dict[str, object], required: list[str]) -> dict[str, JsonValue]:
    schema: dict[str, object] = {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }
    return cast("dict[str, JsonValue]", schema)


def capability_specs() -> list[CapabilitySpec]:
    """Specs registered by :class:`~id42_work_odoo.provider.OdooProvider`."""

    domain = {
        "type": "array",
        "description": "Odoo domain: clauses [field, operator, value] and &, |, !.",
    }
    fields = {"type": "array", "items": {"type": "string"}}
    model = {"type": "string", "description": "Technical model name, for example res.partner."}
    values = {
        "type": "object",
        "description": "Field values. Floats are rejected; use decimal strings.",
    }
    return [
        CapabilitySpec(
            name=SEARCH_READ,
            side_effecting=False,
            description=(
                "Search and read records the allow-list permits. "
                "Recommended autonomy: AUTONOMOUS. Does not create, write or unlink."
            ),
            params_schema=_object_schema(
                {
                    "model": model,
                    "domain": domain,
                    "fields": fields,
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "order": {"type": "string"},
                },
                ["model"],
            ),
        ),
        CapabilitySpec(
            name=READ,
            side_effecting=False,
            description=(
                "Read records by id. Recommended autonomy: AUTONOMOUS. "
                "Field allow-lists and the id cap apply."
            ),
            params_schema=_object_schema(
                {
                    "model": model,
                    "ids": {"type": "array", "items": {"type": "integer"}},
                    "fields": fields,
                },
                ["model", "ids"],
            ),
        ),
        CapabilitySpec(
            name=CREATE,
            side_effecting=True,
            description=(
                "Create one record on an allow-listed model. Recommended autonomy: SUPERVISED. "
                "The operation id is stored as an external id in the same transaction. No unlink."
            ),
            params_schema=_object_schema({"model": model, "values": values}, ["model", "values"]),
        ),
        CapabilitySpec(
            name=WRITE,
            side_effecting=True,
            description=(
                "Write fields on existing records. Recommended autonomy: SUPERVISED. "
                "Unlink commands are rejected. The operation id is stored as an external id."
            ),
            params_schema=_object_schema(
                {
                    "model": model,
                    "ids": {"type": "array", "items": {"type": "integer"}},
                    "values": values,
                },
                ["model", "ids", "values"],
            ),
        ),
        CapabilitySpec(
            name=MESSAGE_POST,
            side_effecting=True,
            description=(
                "Post a plain-text note on a record's chatter. Recommended autonomy: SUPERVISED. "
                "The operation id is stored on the mail.message and as an external id."
            ),
            params_schema=_object_schema(
                {
                    "model": model,
                    "res_id": {"type": "integer"},
                    "body": {"type": "string"},
                    "subject": {"type": "string"},
                    "subtype_xmlid": {"type": "string"},
                    "partner_ids": {"type": "array", "items": {"type": "integer"}},
                },
                ["model", "res_id", "body"],
            ),
        ),
    ]
