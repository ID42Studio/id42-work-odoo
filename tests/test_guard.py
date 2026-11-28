"""Allow-lists, domains and the unlink ban."""

import pytest

from id42_work_odoo.errors import OdooRequestError
from id42_work_odoo.guard import WRITE_DENYLIST, AccessPolicy


def _policy(**overrides: object) -> AccessPolicy:
    raw = {
        "read_models": ["res.partner"],
        "write_models": ["res.partner"],
        "message_models": None,
        "read_fields": {"res.partner": ["name", "email"]},
        "max_limit": 20,
        "default_limit": 10,
    }
    raw.update(overrides)
    return AccessPolicy.build(**raw)  # type: ignore[arg-type]


def test_reads_default_to_the_field_allow_list() -> None:
    request = _policy().search_read({"model": "res.partner"})
    assert request.fields == ["email", "id", "name"]
    assert request.limit == 10
    assert request.domain == []


def test_requested_fields_must_be_allow_listed() -> None:
    with pytest.raises(OdooRequestError, match="allow-list"):
        _policy().read({"model": "res.partner", "ids": [1], "fields": ["vat"]})


def test_credential_fields_are_rejected() -> None:
    with pytest.raises(OdooRequestError, match="password"):
        _policy(read_fields=None).read({"model": "res.partner", "ids": [1], "fields": ["password"]})


def test_limit_zero_and_over_cap_are_rejected() -> None:
    policy = _policy()
    with pytest.raises(OdooRequestError, match="unlimited"):
        policy.search_read({"model": "res.partner", "limit": 0})
    with pytest.raises(OdooRequestError, match="cap"):
        policy.search_read({"model": "res.partner", "limit": 21})


def test_unknown_model_is_rejected() -> None:
    with pytest.raises(OdooRequestError, match="allow-list"):
        _policy().search_read({"model": "account.move"})


def test_domain_and_order_are_checked() -> None:
    request = _policy().search_read(
        {
            "model": "res.partner",
            "domain": [["name", "ilike", "acme"], ["id", "in", [1, 2]]],
            "order": "name desc",
            "offset": 5,
        }
    )
    assert request.offset == 5
    assert request.order == "name desc"
    with pytest.raises(OdooRequestError, match="operator"):
        _policy().search_read({"model": "res.partner", "domain": [["name", "eval", "1"]]})
    with pytest.raises(OdooRequestError, match="order"):
        _policy().search_read({"model": "res.partner", "order": "name; drop"})
    with pytest.raises(OdooRequestError, match="float"):
        _policy().search_read({"model": "res.partner", "domain": [["credit", "=", 1.5]]})


def test_write_rejects_unlink_and_insert_commands() -> None:
    policy = _policy()
    with pytest.raises(OdooRequestError, match="unlink"):
        policy.write({"model": "res.partner", "ids": [1], "values": {"child_ids": [[2, 9]]}})
    with pytest.raises(OdooRequestError, match="not idempotent"):
        policy.write(
            {"model": "res.partner", "ids": [1], "values": {"child_ids": [[0, 0, {"name": "A"}]]}}
        )


def test_write_requires_values_and_a_positive_id() -> None:
    with pytest.raises(OdooRequestError, match="empty"):
        _policy().write({"model": "res.partner", "ids": [1], "values": {}})
    with pytest.raises(OdooRequestError, match="res_id"):
        _policy().message({"model": "res.partner", "res_id": 0, "body": "hi"})


def test_message_defaults_to_an_internal_note() -> None:
    request = _policy().message({"model": "res.partner", "res_id": 3, "body": "hello"})
    assert request.subtype_xmlid == "mail.mt_note"
    with pytest.raises(OdooRequestError, match="subtype"):
        _policy().message(
            {"model": "res.partner", "res_id": 3, "body": "hello", "subtype_xmlid": "not xml"}
        )


def test_denylisted_models_cannot_be_written() -> None:
    for model in sorted(WRITE_DENYLIST):
        with pytest.raises(OdooRequestError, match=model):
            _policy(write_models=[model])


def test_field_allow_list_must_name_a_readable_model() -> None:
    with pytest.raises(OdooRequestError, match="not a readable"):
        _policy(read_fields={"account.move": ["name"]})


def test_absolute_limit_cap() -> None:
    with pytest.raises(OdooRequestError, match="max_limit"):
        _policy(max_limit=501, default_limit=10)
