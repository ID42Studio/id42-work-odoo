"""Provider behaviour against the in-memory Odoo."""

from uuid import uuid4

import pytest
from id42_work.exceptions import UncertainOutcomeError
from id42_work.policy.capabilities import CapabilityCall
from id42_work.reconciliation.models import ReconciliationVerdict
from tests.fake_odoo import FakeOdoo

from id42_work_odoo import (
    CREATE,
    MESSAGE_POST,
    READ,
    SEARCH_READ,
    WRITE,
    OdooConfig,
    OdooProvider,
    recommended_autonomy,
)
from id42_work_odoo.errors import (
    OdooRequestError,
    OdooRpcError,
    OdooTransportError,
    OdooVersionError,
)
from id42_work_odoo.markers import MARKER_MODULE, body_token


def _config() -> OdooConfig:
    return OdooConfig(
        url="https://odoo.example.com",
        database="acme",
        user="id42@example.com",
        api_key="super-secret",
    )


def _provider(fake: FakeOdoo | None = None, **overrides: object) -> tuple[OdooProvider, FakeOdoo]:
    transport = fake or FakeOdoo()
    raw = {
        "read_models": ["res.partner"],
        "write_models": ["res.partner"],
        "read_fields": {"res.partner": ["name", "email"]},
        "transport": transport,
    }
    raw.update(overrides)
    provider = OdooProvider(_config(), **raw)  # type: ignore[arg-type]
    return provider, transport


def _call() -> CapabilityCall:
    execution_id = uuid4()
    return CapabilityCall(
        execution_id=execution_id,
        action_id="act1",
        operation_id=uuid4(),
        actor_id="user:ada",
    )


def test_capabilities_match_the_recommended_autonomy() -> None:
    provider, _fake = _provider()
    specs = {spec.name: spec for spec in provider.capabilities()}
    assert recommended_autonomy(SEARCH_READ) == "AUTONOMOUS"
    assert recommended_autonomy(READ) == "AUTONOMOUS"
    assert specs[SEARCH_READ].side_effecting is False
    assert specs[READ].side_effecting is False
    assert specs[CREATE].side_effecting is True
    assert specs[WRITE].side_effecting is True
    assert specs[MESSAGE_POST].side_effecting is True
    assert recommended_autonomy(CREATE) == "SUPERVISED"
    assert "unlink" not in specs


async def test_search_read_and_read_honor_limits() -> None:
    provider, fake = _provider()
    fake.records["res.partner"] = {
        1: {"id": 1, "name": "Acme", "email": "a@acme.test"},
        2: {"id": 2, "name": "Other", "email": "o@acme.test"},
    }
    found = await provider.invoke(
        SEARCH_READ,
        {"model": "res.partner", "domain": [["name", "=", "Acme"]], "limit": 5},
        _call(),
    )
    assert found == {
        "model": "res.partner",
        "records": [{"email": "a@acme.test", "id": 1, "name": "Acme"}],
    }
    one = await provider.invoke(READ, {"model": "res.partner", "ids": [2]}, _call())
    assert one == {
        "model": "res.partner",
        "records": [{"email": "o@acme.test", "id": 2, "name": "Other"}],
    }


async def test_create_is_idempotent_and_stamps_noupdate() -> None:
    provider, fake = _provider()
    call = _call()
    params = {"model": "res.partner", "values": {"name": "Acme", "credit": "12.00"}}
    # credit is monetary; fields_get must know it. The fake schema includes credit.
    first = await provider.invoke(CREATE, params, call)
    second = await provider.invoke(CREATE, params, call)
    assert first == second
    assert isinstance(first, dict)
    assert first["ids"] == [1]
    loads = [call for call in fake.calls if call[1] == "load"]
    assert len(loads) == 1
    context = loads[0][3]["context"]
    assert isinstance(context, dict)
    assert context["noupdate"] is True
    assert fake.markers[0]["module"] == MARKER_MODULE
    assert fake.markers[0]["noupdate"] is True
    probe = await provider.reconcile(call)
    assert probe.verdict is ReconciliationVerdict.APPLIED
    assert probe.result == first


async def test_write_of_several_records_reconciles_in_order() -> None:
    provider, fake = _provider()
    fake.records["res.partner"] = {
        4: {"id": 4, "name": "A"},
        5: {"id": 5, "name": "B"},
    }
    call = _call()
    result = await provider.invoke(
        WRITE,
        {"model": "res.partner", "ids": [4, 5], "values": {"name": "Renamed"}},
        call,
    )
    assert result == {
        "model": "res.partner",
        "ids": [4, 5],
        "operation_id": str(call.operation_id),
        "message_ids": [],
    }
    assert fake.records["res.partner"][4]["name"] == "Renamed"
    await provider.invoke(
        WRITE,
        {"model": "res.partner", "ids": [4, 5], "values": {"name": "Again"}},
        call,
    )
    assert fake.records["res.partner"][4]["name"] == "Renamed"
    probe = await provider.reconcile(call)
    assert probe.verdict is ReconciliationVerdict.APPLIED
    assert probe.result == result


async def test_message_post_is_not_repeated_when_the_external_id_is_missing() -> None:
    provider, fake = _provider()
    fake.records["res.partner"] = {3: {"id": 3, "name": "Acme"}}
    call = _call()
    params = {"model": "res.partner", "res_id": 3, "body": "Noted"}
    first = await provider.invoke(MESSAGE_POST, params, call)
    assert isinstance(first, dict)
    message_ids = first["message_ids"]
    assert isinstance(message_ids, list)
    assert len(message_ids) == 1
    message_id = message_ids[0]
    assert isinstance(message_id, int)
    assert body_token(call.operation_id) in str(fake.messages[message_id]["body"])
    fake.markers.clear()
    second = await provider.invoke(MESSAGE_POST, params, call)
    assert second == first
    assert len(fake.messages) == 1
    probe = await provider.reconcile(call)
    assert probe.verdict is ReconciliationVerdict.APPLIED
    assert probe.result == first


async def test_reconcile_reports_not_applied_when_nothing_was_stored() -> None:
    provider, _fake = _provider()
    probe = await provider.reconcile(_call())
    assert probe.verdict is ReconciliationVerdict.NOT_APPLIED
    assert probe.result is None


async def test_disallowed_model_and_unlink_never_call_odoo() -> None:
    provider, fake = _provider()
    with pytest.raises(OdooRequestError):
        await provider.invoke(SEARCH_READ, {"model": "account.move"}, _call())
    with pytest.raises(OdooRequestError, match="unlink"):
        await provider.invoke(
            WRITE,
            {"model": "res.partner", "ids": [1], "values": {"child_ids": [[2, 9]]}},
            _call(),
        )
    assert fake.calls == []


async def test_incomplete_write_is_uncertain_and_a_read_is_not() -> None:
    provider, fake = _provider()
    fake.records["res.partner"] = {1: {"id": 1, "name": "Acme"}}
    fake.fail = ("write", OdooTransportError("timed out", completed=False))
    with pytest.raises(UncertainOutcomeError):
        await provider.invoke(
            WRITE, {"model": "res.partner", "ids": [1], "values": {"name": "X"}}, _call()
        )
    fake.fail = ("search_read", OdooTransportError("timed out", completed=False))
    with pytest.raises(OdooTransportError):
        await provider.invoke(SEARCH_READ, {"model": "res.partner"}, _call())


async def test_a_completed_odoo_error_is_not_uncertain() -> None:
    provider, fake = _provider()
    fake.records["res.partner"] = {1: {"id": 1, "name": "Acme"}}
    fake.fail = ("write", OdooRpcError("validation failed"))
    with pytest.raises(OdooRpcError, match="validation"):
        await provider.invoke(
            WRITE, {"model": "res.partner", "ids": [1], "values": {"name": "X"}}, _call()
        )


async def test_unsupported_versions_are_rejected_before_authentication() -> None:
    fake = FakeOdoo(major=15)
    provider, _transport = _provider(fake)
    with pytest.raises(OdooVersionError, match="15"):
        await provider.connect()
    assert fake.authenticated is False
    enterprise = FakeOdoo(major=18, enterprise=True)
    provider, _transport = _provider(enterprise)
    assert await provider.connect() == "18.0 enterprise"
    community = FakeOdoo(major=16)
    provider, _transport = _provider(community)
    assert await provider.connect() == "16.0 community"


async def test_company_and_language_are_sent_as_context() -> None:
    provider, fake = _provider(allowed_company_ids=[1], lang="pt_BR")
    fake.records["res.partner"] = {1: {"id": 1, "name": "Acme"}}
    await provider.invoke(READ, {"model": "res.partner", "ids": [1]}, _call())
    context = fake.calls[-1][3]["context"]
    assert context == {"allowed_company_ids": [1], "lang": "pt_BR"}


def test_bad_company_and_language_are_rejected() -> None:
    with pytest.raises(OdooRequestError):
        _provider(allowed_company_ids=[0])
    with pytest.raises(OdooRequestError):
        _provider(lang="not a language!!")
