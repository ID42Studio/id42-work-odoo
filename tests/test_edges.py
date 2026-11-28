"""Branches the happy-path tests do not reach: validation, transport faults, replay."""

import asyncio
import json
from decimal import Decimal
from typing import cast
from uuid import uuid4
from xmlrpc.client import ProtocolError

import pytest
from id42_work.exceptions import UncertainOutcomeError
from id42_work.policy.capabilities import CapabilityCall
from id42_work.reconciliation.models import ReconciliationVerdict
from tests.fake_odoo import FakeOdoo

from id42_work_odoo import CREATE, MESSAGE_POST, SEARCH_READ, WRITE, OdooConfig, OdooProvider
from id42_work_odoo.errors import (
    OdooRequestError,
    OdooRpcError,
    OdooTransportError,
    OdooVersionError,
)
from id42_work_odoo.guard import AccessPolicy
from id42_work_odoo.markers import MARKER_MODULE, body_token, operation_hex, record_marker_names
from id42_work_odoo.narrow import as_dict, as_sequence
from id42_work_odoo.transport import (
    JsonRpcTransport,
    Opener,
    XmlRpcTransport,
    _jsonable,
    _timeout_transport,
    describe_version,
)
from id42_work_odoo.values import (
    FieldInfo,
    _command_values,
    build_load_matrix,
    parse_fields_get,
    write_payload,
)


def _policy(**overrides: object) -> AccessPolicy:
    raw: dict[str, object] = {
        "read_models": ["res.partner"],
        "write_models": ["res.partner"],
        "message_models": None,
        "read_fields": {"res.partner": ["name"]},
        "max_limit": 80,
        "default_limit": 80,
    }
    raw.update(overrides)
    return AccessPolicy.build(**raw)  # type: ignore[arg-type]


def _config(**overrides: object) -> OdooConfig:
    raw: dict[str, object] = {
        "url": "https://odoo.example.com",
        "database": "acme",
        "user": "id42@example.com",
        "api_key": "super-secret",
    }
    raw.update(overrides)
    return OdooConfig(**raw)  # type: ignore[arg-type]


def _provider(fake: FakeOdoo | None = None, **overrides: object) -> tuple[OdooProvider, FakeOdoo]:
    transport = fake or FakeOdoo()
    raw: dict[str, object] = {
        "read_models": ["res.partner"],
        "write_models": ["res.partner"],
        "read_fields": {"res.partner": ["name", "email"]},
        "transport": transport,
    }
    raw.update(overrides)
    return OdooProvider(_config(), **raw), transport  # type: ignore[arg-type]


def _call() -> CapabilityCall:
    return CapabilityCall(
        execution_id=uuid4(),
        action_id="act",
        operation_id=uuid4(),
        actor_id="user:ada",
    )


def test_allow_lists_reject_bad_names_and_limits() -> None:
    with pytest.raises(OdooRequestError, match="invalid model"):
        _policy(read_models=["Not A Model"])
    with pytest.raises(OdooRequestError, match="message allow-list"):
        _policy(message_models=["ir.model.data"])
    with pytest.raises(OdooRequestError, match="max_limit"):
        _policy(max_limit=True)
    with pytest.raises(OdooRequestError, match="default_limit"):
        _policy(default_limit=True)
    with pytest.raises(OdooRequestError, match="default_limit"):
        _policy(default_limit=0)
    with pytest.raises(OdooRequestError, match="field allow-list"):
        _policy(read_fields={"account.move": ["name"]})
    with pytest.raises(OdooRequestError, match="invalid field"):
        _policy(read_fields={"res.partner": ["Name"]})
    with pytest.raises(OdooRequestError, match="cannot be allow-listed"):
        _policy(read_fields={"res.partner": ["password"]})


def test_reads_reject_bad_fields_domains_and_pages() -> None:
    policy = _policy()
    with pytest.raises(OdooRequestError, match="non-empty"):
        policy.read({"model": "res.partner", "ids": [1], "fields": []})
    with pytest.raises(OdooRequestError, match="strings"):
        policy.read({"model": "res.partner", "ids": [1], "fields": [1]})
    with pytest.raises(OdooRequestError, match="at most"):
        policy.read({"model": "res.partner", "ids": [1], "fields": [f"f{i}" for i in range(51)]})
    with pytest.raises(OdooRequestError, match="duplicate"):
        policy.read({"model": "res.partner", "ids": [1], "fields": ["name", "name"]})
    with pytest.raises(OdooRequestError, match="invalid field"):
        policy.read({"model": "res.partner", "ids": [1], "fields": ["Bad"]})
    open_policy = _policy(read_fields=None)
    assert open_policy.read({"model": "res.partner", "ids": [1]}).fields == ["id", "display_name"]
    with pytest.raises(OdooRequestError, match="limit"):
        policy.search_read({"model": "res.partner", "limit": "5"})
    with pytest.raises(OdooRequestError, match="domain"):
        policy.search_read({"model": "res.partner", "domain": "name"})
    with pytest.raises(OdooRequestError, match="domain"):
        policy.search_read({"model": "res.partner", "domain": ["?"]})
    with pytest.raises(OdooRequestError, match="domain clauses"):
        policy.search_read({"model": "res.partner", "domain": [["name"]]})
    with pytest.raises(OdooRequestError, match="domain field"):
        policy.search_read({"model": "res.partner", "domain": [["Name", "=", "A"]]})
    with pytest.raises(OdooRequestError, match="operator"):
        policy.search_read({"model": "res.partner", "domain": [["name", "sql", "A"]]})
    with pytest.raises(OdooRequestError, match="too long"):
        policy.search_read({"model": "res.partner", "domain": [["name", "=", "x" * 100_001]]})
    with pytest.raises(OdooRequestError, match="out of range"):
        policy.search_read({"model": "res.partner", "domain": [["id", "=", 2**40]]})
    with pytest.raises(OdooRequestError, match="floats"):
        policy.search_read({"model": "res.partner", "domain": [["credit", "=", 1.5]]})
    with pytest.raises(OdooRequestError, match="capped"):
        policy.search_read({"model": "res.partner", "domain": [["id", "in", list(range(201))]]})
    with pytest.raises(OdooRequestError, match="not allowed"):
        policy.search_read({"model": "res.partner", "domain": [["name", "=", {"a": 1}]]})
    with pytest.raises(OdooRequestError, match="more than"):
        policy.search_read({"model": "res.partner", "domain": [["name", "=", "A"]] * 201})
    assert policy.search_read({"model": "res.partner", "domain": None, "offset": None}).offset == 0
    with pytest.raises(OdooRequestError, match="offset"):
        policy.search_read({"model": "res.partner", "offset": "0"})
    with pytest.raises(OdooRequestError, match="offset"):
        policy.search_read({"model": "res.partner", "offset": -1})
    with pytest.raises(OdooRequestError, match="order"):
        policy.search_read({"model": "res.partner", "order": "name;drop"})
    with pytest.raises(OdooRequestError, match="ids"):
        policy.read({"model": "res.partner", "ids": []})
    with pytest.raises(OdooRequestError, match="at most"):
        policy.read({"model": "res.partner", "ids": list(range(1, 82))})
    with pytest.raises(OdooRequestError, match="duplicate"):
        policy.read({"model": "res.partner", "ids": [1, 1]})
    with pytest.raises(OdooRequestError, match="integer"):
        policy.read({"model": "res.partner", "ids": [True]})
    with pytest.raises(OdooRequestError, match="model"):
        policy.read({"model": 1, "ids": [1]})


def test_writes_and_messages_reject_unsafe_values() -> None:
    policy = _policy()
    with pytest.raises(OdooRequestError, match="object"):
        policy.create({"model": "res.partner", "values": []})
    with pytest.raises(OdooRequestError, match="empty"):
        policy.write({"model": "res.partner", "ids": [1], "values": {}})
    with pytest.raises(OdooRequestError, match="invalid field"):
        policy.create({"model": "res.partner", "values": {"Bad": "x"}})
    with pytest.raises(OdooRequestError, match="cannot be written"):
        policy.create({"model": "res.partner", "values": {"id": 1}})
    with pytest.raises(OdooRequestError, match="float"):
        policy.create({"model": "res.partner", "values": {"credit": 1.5}})
    with pytest.raises(OdooRequestError, match="too long"):
        policy.create({"model": "res.partner", "values": {"name": "x" * 100_001}})
    with pytest.raises(OdooRequestError, match="non-string key"):
        policy.create({"model": "res.partner", "values": {"name": {1: "x"}}})
    with pytest.raises(OdooRequestError, match="float"):
        policy.create({"model": "res.partner", "values": {"name": ["ok", 1.2]}})
    with pytest.raises(OdooRequestError, match="not idempotent"):
        policy.write({"model": "res.partner", "ids": [1], "values": {"child_ids": [[0, 0, {}]]}})
    with pytest.raises(OdooRequestError, match="unlink"):
        policy.write(
            {
                "model": "res.partner",
                "ids": [1],
                "values": {"child_ids": [[1, 4, {"child_ids": [[2, 9]]}]]},
            }
        )
    nested = policy.write(
        {"model": "res.partner", "ids": [1], "values": {"child_ids": [[1, 4, {"name": "ok"}]]}}
    )
    assert nested.values["child_ids"] == [[1, 4, {"name": "ok"}]]
    with pytest.raises(OdooRequestError, match="unknown parameter"):
        policy.create({"model": "res.partner", "values": {"name": "A"}, "extra": 1})
    with pytest.raises(OdooRequestError, match="body"):
        policy.message({"model": "res.partner", "res_id": 1, "body": "  "})
    with pytest.raises(OdooRequestError, match="subtype"):
        policy.message({"model": "res.partner", "res_id": 1, "body": "Hi", "subtype_xmlid": "nope"})
    with pytest.raises(OdooRequestError, match="partner_ids"):
        policy.message({"model": "res.partner", "res_id": 1, "body": "Hi", "partner_ids": "1"})
    with pytest.raises(OdooRequestError, match="partners"):
        policy.message(
            {"model": "res.partner", "res_id": 1, "body": "Hi", "partner_ids": list(range(1, 52))}
        )
    note = policy.message(
        {"model": "res.partner", "res_id": 1, "body": "Hi", "partner_ids": [], "subject": "S"}
    )
    assert note.partner_ids == []
    assert note.subject == "S"
    with pytest.raises(OdooRequestError, match="more than"):
        policy.create({"model": "res.partner", "values": {f"f{i}": "a" for i in range(101)}})


def test_marker_names_reject_an_empty_operation() -> None:
    with pytest.raises(ValueError, match="at least one"):
        record_marker_names(uuid4(), 0)


def test_narrow_accepts_tuples_and_rejects_non_string_keys() -> None:
    assert as_sequence(("a", 1)) == ("a", 1)
    assert as_dict({1: "x"}) is None
    assert _jsonable(("a", {"b": ("c",)})) == ["a", {"b": ["c"]}]


def test_load_and_write_cover_field_types() -> None:
    fields = {
        "name": FieldInfo("name", "char"),
        "active": FieldInfo("active", "boolean"),
        "color": FieldInfo("color", "integer"),
        "credit": FieldInfo("credit", "monetary"),
        "parent_id": FieldInfo("parent_id", "many2one", "res.partner"),
        "category_id": FieldInfo("category_id", "many2many", "res.partner.category"),
        "child_ids": FieldInfo("child_ids", "one2many", "res.partner"),
        "image": FieldInfo("image", "binary"),
        "ref": FieldInfo("ref", "reference"),
    }
    columns, rows = build_load_matrix(
        "op_parent",
        {
            "name": "Acme",
            "active": False,
            "color": 3,
            "credit": "1.50",
            "parent_id": None,
            "category_id": [2, 4],
            "child_ids": [[0, 0, {"name": "Branch", "color": 1}], [0, 0, {"name": "Other"}]],
        },
        fields,
        {"res.partner": fields},
    )
    assert "child_ids/id" in columns
    assert rows[0][0].endswith("op_parent")
    assert rows[1][0] == ""
    skipped, _rows = build_load_matrix("op_parent", {"child_ids": []}, fields, {})
    assert skipped == ["id"]
    with pytest.raises(OdooRequestError, match="comodel"):
        build_load_matrix("op_parent", {"child_ids": [[0, 0, {"name": "A"}]]}, fields, {})
    with pytest.raises(OdooRequestError, match="only one one2many"):
        build_load_matrix(
            "op_parent",
            {
                "child_ids": [[0, 0, {"name": "A"}]],
                "other_ids": [[0, 0, {"name": "B"}]],
            },
            {**fields, "other_ids": FieldInfo("other_ids", "one2many", "res.partner")},
            {"res.partner": fields},
        )
    with pytest.raises(OdooRequestError, match="does not exist"):
        build_load_matrix("op_parent", {"missing": "x"}, fields, {})
    with pytest.raises(OdooRequestError, match="binary"):
        build_load_matrix("op_parent", {"image": "abc"}, fields, {})
    with pytest.raises(OdooRequestError, match="does not write"):
        write_payload({"ref": "res.partner,1"}, fields)
    payload = write_payload(
        {
            "name": "Acme",
            "active": True,
            "color": 2,
            "credit": "10.5",
            "parent_id": False,
            "category_id": [[6, 0, [1]], [4, 2]],
            "child_ids": [[1, 9, {"name": "Branch", "active": None}]],
        },
        fields,
    )
    assert payload["parent_id"] is False
    commands = payload["category_id"]
    assert isinstance(commands, list)
    assert commands[0] == (6, 0, [1])
    with pytest.raises(OdooRequestError, match="decimal"):
        write_payload({"credit": "nope"}, fields)
    with pytest.raises(OdooRequestError, match="integer"):
        write_payload({"color": "1"}, fields)
    with pytest.raises(OdooRequestError, match="boolean"):
        write_payload({"active": "yes"}, fields)
    with pytest.raises(OdooRequestError, match="string"):
        write_payload({"name": 1}, fields)
    with pytest.raises(OdooRequestError, match="positive"):
        write_payload({"parent_id": 0}, fields)
    with pytest.raises(OdooRequestError, match="list of ids"):
        build_load_matrix("op_parent", {"category_id": "1"}, fields, {})
    with pytest.raises(OdooRequestError, match="commands"):
        write_payload({"category_id": "1"}, fields)
    with pytest.raises(OdooRequestError, match="not supported"):
        write_payload({"category_id": [[7, 1]]}, fields)
    with pytest.raises(OdooRequestError, match="needs a list"):
        write_payload({"category_id": [[6, 0, "1"]]}, fields)
    with pytest.raises(OdooRequestError, match="values object"):
        write_payload({"child_ids": [[1, 9, []]]}, fields)
    with pytest.raises(OdooRequestError, match="float"):
        write_payload({"child_ids": [[1, 9, {"credit": 1.2}]]}, fields)
    with pytest.raises(OdooRequestError, match="nested"):
        write_payload({"child_ids": [[1, 9, {"category_id": [1]}]]}, fields)
    with pytest.raises(OdooRequestError, match="not supported"):
        write_payload({"child_ids": [[1, 9, {"name": object()}]]}, fields)
    with pytest.raises(OdooRequestError, match="only accepts command"):
        build_load_matrix("op_parent", {"child_ids": [[1, 0, {"name": "A"}]]}, fields, {})
    with pytest.raises(OdooRequestError, match="object"):
        build_load_matrix("op_parent", {"child_ids": [[0, 0, "A"]]}, fields, {})
    with pytest.raises(OdooRequestError, match="list"):
        build_load_matrix("op_parent", {"child_ids": "nope"}, fields, {})
    with pytest.raises(OdooRequestError, match="metadata"):
        parse_fields_get(["nope"])
    assert parse_fields_get({"name": {"type": 1}, "gone": {"type": "char", "relation": 1}}) == {
        "gone": FieldInfo("gone", "char", None)
    }
    with pytest.raises(OdooRequestError, match="does not write"):
        build_load_matrix("op_parent", {"name": "A"}, {"name": FieldInfo("name", "foo")}, {})
    with pytest.raises(OdooRequestError, match="does not write"):
        write_payload({"name": "A"}, {"name": FieldInfo("name", "foo")})
    with pytest.raises(OdooRequestError, match="not"):
        _command_values("nope", "child_ids")
    assert write_payload({"name": None, "credit": 2}, fields)["name"] is False
    assert write_payload({"credit": Decimal("1.25")}, fields)["credit"] == 1.25
    with pytest.raises(OdooRequestError, match="boolean"):
        write_payload({"credit": True}, fields)
    with pytest.raises(OdooRequestError, match="decimal"):
        write_payload({"credit": object()}, fields)
    with pytest.raises(OdooRequestError, match="command"):
        write_payload({"category_id": [[True]]}, fields)


def test_describe_version_reads_the_version_string_and_rejects_noise() -> None:
    assert describe_version({"server_version": "16.0"}) == "16.0 community"
    with pytest.raises(OdooVersionError, match="report"):
        describe_version({"server_version": "final"})


def test_jsonable_and_timeout_transports() -> None:
    plain = _timeout_transport(2.5, secure=False)
    secure = _timeout_transport(2.5, secure=True)
    plain_connection = plain.make_connection("127.0.0.1")
    secure_connection = secure.make_connection("127.0.0.1")
    assert plain_connection.timeout == 2.5
    assert secure_connection.timeout == 2.5
    plain_connection.close()
    secure_connection.close()


def test_jsonrpc_faults_and_xmlrpc_proxy_errors() -> None:
    def respond(request: object) -> object:
        del request
        return _Body(b"not-json")

    transport = _client(respond)

    async def bad_json() -> None:
        with pytest.raises(OdooTransportError, match="not JSON"):
            await transport.version()

    asyncio.run(bad_json())

    def array(request: object) -> object:
        del request
        return _Body(b"[1]")

    async def not_object() -> None:
        client = _client(array)
        with pytest.raises(OdooTransportError, match="object"):
            await client.version()

    asyncio.run(not_object())

    def no_result(request: object) -> object:
        del request
        return _Body(b'{"jsonrpc":"2.0","id":1}')

    async def missing_result() -> None:
        client = _client(no_result)
        with pytest.raises(OdooTransportError, match="result"):
            await client.version()

    asyncio.run(missing_result())

    def huge(request: object) -> object:
        del request
        return _Body(b"x" * 8_000_001)

    async def too_big() -> None:
        client = _client(huge)
        with pytest.raises(OdooTransportError, match="8MB"):
            await client.version()

    asyncio.run(too_big())

    class NoRead:
        def __enter__(self) -> "NoRead":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    def unreadable(request: object) -> object:
        del request
        return NoRead()

    async def no_body() -> None:
        client = _client(unreadable)
        with pytest.raises(OdooTransportError, match="readable"):
            await client.version()

    asyncio.run(no_body())

    class TextBody:
        def read(self, amount: int = -1) -> str:
            del amount
            return "text"

        def __enter__(self) -> "TextBody":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    async def not_bytes() -> None:
        client = _client(lambda request: TextBody())
        with pytest.raises(OdooTransportError, match="bytes"):
            await client.version()

    asyncio.run(not_bytes())

    def denied(request: object) -> object:
        del request
        payload = {"jsonrpc": "2.0", "id": 1, "error": "no"}
        return _Body(json.dumps(payload).encode())

    async def string_error() -> None:
        client = _client(denied)
        with pytest.raises(OdooRpcError, match="rejected"):
            await client.version()

    asyncio.run(string_error())

    def auth_false(request: object) -> object:
        raw = getattr(request, "data", b"")
        body = json.loads(cast("bytes", raw))
        method = body["params"]["method"]
        result: object = {
            "server_version": "18.0",
            "server_version_info": [18, 0, 0, "final", 0, ""],
        }
        if method == "authenticate":
            result = False
        return _Body(json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}).encode())

    async def auth_fails() -> None:
        client = _client(auth_false)
        with pytest.raises(OdooRpcError, match="authentication"):
            await client.execute_kw("res.partner", "search", [[]], {})

    asyncio.run(auth_fails())

    class Proxy:
        def __init__(self, outcome: object) -> None:
            self.outcome = outcome

        def version(self) -> object:
            if isinstance(self.outcome, Exception):
                raise self.outcome
            return self.outcome

        def authenticate(self, *args: object) -> object:
            del args
            return False

    def factory(url: str) -> Proxy:
        if url.endswith("/object"):
            return Proxy(False)
        return Proxy(["nope"] if "version-list" in url else {"server_version": "18.0"})

    xml = XmlRpcTransport(_config(protocol="xmlrpc"), proxy_factory=factory)

    async def xml_version_and_auth() -> None:
        with pytest.raises(OdooTransportError, match="object"):
            await XmlRpcTransport(
                _config(url="https://odoo.example.com/version-list", protocol="xmlrpc"),
                proxy_factory=factory,
            ).version()
        assert (await xml.version())["server_version"] == "18.0"
        with pytest.raises(OdooRpcError, match="authentication"):
            await xml.authenticate()

    asyncio.run(xml_version_and_auth())

    class Broken:
        def version(self) -> object:
            raise TimeoutError("slow")

        def authenticate(self, *args: object) -> object:
            del args
            raise OSError("super-secret down")

    broken = XmlRpcTransport(
        _config(protocol="xmlrpc"),
        proxy_factory=lambda url: Broken(),
    )

    async def xml_transport_errors() -> None:
        with pytest.raises(OdooTransportError, match="timed out"):
            await broken.version()
        with pytest.raises(OdooTransportError, match="redacted") as raised:
            await broken.authenticate()
        assert "super-secret" not in str(raised.value)

    asyncio.run(xml_transport_errors())

    class NoMethods:
        pass

    async def missing_method() -> None:
        client = XmlRpcTransport(_config(protocol="xmlrpc"), proxy_factory=lambda url: NoMethods())
        with pytest.raises(OdooTransportError, match="no method"):
            await client.version()

    asyncio.run(missing_method())


class _Body:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self, amount: int = -1) -> bytes:
        del amount
        return self._payload

    def __enter__(self) -> "_Body":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _Opener:
    def __init__(self, handler) -> None:
        self.handler = handler

    def open(self, request: object, timeout: float | None = None) -> object:
        del timeout
        return self.handler(request)


def _client(handler: object) -> JsonRpcTransport:
    return JsonRpcTransport(_config(), opener=cast("Opener", _Opener(handler)))


async def test_provider_replays_faults_and_child_creates() -> None:
    provider, fake = _provider()
    with pytest.raises(OdooRequestError, match="unknown capability"):
        await provider.invoke("odoo.nope", {}, _call())
    await provider.connect()
    assert await provider.connect() == "18.0 community"
    fake.records["res.partner"] = {1: {"id": 1, "name": "Acme", "email": "a@acme.test"}}
    ordered = await provider.invoke(
        SEARCH_READ, {"model": "res.partner", "order": "name desc", "fields": ["name"]}, _call()
    )
    assert isinstance(ordered, dict)
    fake.reply = ("search_read", "nope")
    with pytest.raises(OdooRpcError, match="list"):
        await provider.invoke(SEARCH_READ, {"model": "res.partner"}, _call())
    fake.reply = ("search_read", [{"id": 1}, {"id": 2}])
    with pytest.raises(OdooRpcError, match="more rows"):
        await provider.invoke(SEARCH_READ, {"model": "res.partner", "limit": 1}, _call())
    fake.reply = ("read", {"id": 1})
    with pytest.raises(OdooRpcError, match="list"):
        await provider.invoke("odoo.record.read", {"model": "res.partner", "ids": [1]}, _call())

    created = await provider.invoke(
        CREATE,
        {
            "model": "res.partner",
            "values": {
                "name": "Parent",
                "child_ids": [[0, 0, {"name": "Child"}]],
            },
        },
        _call(),
    )
    assert isinstance(created, dict)
    assert created["ids"]

    failing, fake = _provider()
    fake.fail = ("load", OdooTransportError("timed out", completed=False))
    with pytest.raises(UncertainOutcomeError):
        await failing.invoke(CREATE, {"model": "res.partner", "values": {"name": "A"}}, _call())
    fake.fail = ("load", OdooTransportError("bad request", completed=True, status=400))
    with pytest.raises(OdooTransportError):
        await failing.invoke(CREATE, {"model": "res.partner", "values": {"name": "A"}}, _call())
    fake.reply = ("load", {"ids": [], "messages": [{"type": "error", "message": "duplicate"}]})
    with pytest.raises(OdooRpcError, match="duplicate"):
        await failing.invoke(CREATE, {"model": "res.partner", "values": {"name": "A"}}, _call())

    writer, fake = _provider()
    fake.records["res.partner"] = {1: {"id": 1, "name": "Acme"}}
    fake.fail = ("create", OdooRpcError("cannot stamp"))
    with pytest.raises(UncertainOutcomeError, match="external id"):
        await writer.invoke(
            WRITE, {"model": "res.partner", "ids": [1], "values": {"name": "X"}}, _call()
        )
    fake.fail = ("write", OdooTransportError("bad", completed=True, status=400))
    with pytest.raises(OdooTransportError):
        await writer.invoke(
            WRITE, {"model": "res.partner", "ids": [1], "values": {"name": "Y"}}, _call()
        )

    poster, fake = _provider()
    fake.records["res.partner"] = {3: {"id": 3, "name": "Acme"}}
    posted = await poster.invoke(
        MESSAGE_POST,
        {
            "model": "res.partner",
            "res_id": 3,
            "body": "Hi",
            "subject": "Note",
            "partner_ids": [8],
        },
        _call(),
    )
    assert isinstance(posted, dict)
    assert posted["message_ids"]
    again, fake = _provider()
    fake.records["res.partner"] = {3: {"id": 3, "name": "Acme"}}
    fake.fail = ("message_post", OdooTransportError("timed out", completed=False))
    with pytest.raises(UncertainOutcomeError):
        await again.invoke(
            MESSAGE_POST, {"model": "res.partner", "res_id": 3, "body": "Hi"}, _call()
        )
    call = _call()
    fake.fail = ("create", OdooRpcError("stamp"))
    stored = await again.invoke(
        MESSAGE_POST, {"model": "res.partner", "res_id": 3, "body": "Hi"}, call
    )
    assert isinstance(stored, dict)
    assert stored["message_ids"]

    lookup, fake = _provider()
    fake.fail = ("search_read", OdooTransportError("down", completed=False))
    with pytest.raises(OdooTransportError):
        await lookup.reconcile(_call())

    mixed, fake = _provider()
    call = _call()
    hex_id = operation_hex(call.operation_id)
    fake.markers.extend(
        [
            {
                "name": f"op_{hex_id}_0",
                "model": "res.partner",
                "res_id": 1,
                "module": MARKER_MODULE,
            },
            {
                "name": f"op_{hex_id}_1",
                "model": "res.users",
                "res_id": 2,
                "module": MARKER_MODULE,
            },
            {"name": "other", "model": "res.partner", "res_id": 3, "module": MARKER_MODULE},
            {
                "name": f"op_{hex_id}_2",
                "model": "res.partner",
                "res_id": 0,
                "module": MARKER_MODULE,
            },
        ]
    )
    probe = await mixed.reconcile(call)
    assert probe.verdict is ReconciliationVerdict.UNKNOWN
    with pytest.raises(OdooRpcError, match="cannot be read back"):
        await mixed.invoke(CREATE, {"model": "res.partner", "values": {"name": "A"}}, call)

    message, fake = _provider()
    call = _call()
    fake.markers.append(
        {
            "name": f"msg_{operation_hex(call.operation_id)}",
            "model": "mail.message",
            "res_id": 9,
            "module": MARKER_MODULE,
        }
    )
    fake.messages[9] = {"id": 9, "model": "res.partner", "res_id": 3}
    probe = await message.reconcile(call)
    assert probe.verdict is ReconciliationVerdict.APPLIED
    assert isinstance(probe.result, dict)
    assert probe.result["message_ids"] == [9]

    odd, fake = _provider()
    call = _call()
    fake.reply = ("search_read", "nope")
    with pytest.raises(OdooRpcError, match="external-id"):
        await odd.reconcile(call)
    fake.reply = ("read", [{"model": False, "res_id": True}])
    fake.markers.append(
        {
            "name": f"msg_{operation_hex(call.operation_id)}",
            "model": "mail.message",
            "res_id": 4,
            "module": MARKER_MODULE,
        }
    )
    probe = await odd.reconcile(call)
    assert probe.verdict is ReconciliationVerdict.APPLIED

    numbers, fake = _provider(
        read_fields={"res.partner": ["name", "email", "score", "tags", "child"]}
    )
    fake.records["res.partner"] = {1: {"id": 1, "name": "Acme", "score": float("inf")}}
    with pytest.raises(OdooRpcError, match="non-finite"):
        await numbers.invoke(
            "odoo.record.read",
            {"model": "res.partner", "ids": [1], "fields": ["name", "score"]},
            _call(),
        )
    fake.reply = ("read", [{1: "x"}])
    with pytest.raises(OdooRpcError, match="non-string"):
        await numbers.invoke("odoo.record.read", {"model": "res.partner", "ids": [1]}, _call())
    fake.reply = ("read", [{"name": "Acme", "score": 1.5, "tags": ["a"], "child": {"id": 1}}])
    rich = await numbers.invoke(
        "odoo.record.read",
        {"model": "res.partner", "ids": [1], "fields": ["name", "score", "tags", "child"]},
        _call(),
    )
    assert isinstance(rich, dict)
    fake.reply = ("read", ["nope"])
    with pytest.raises(OdooRpcError, match="not an object"):
        await numbers.invoke("odoo.record.read", {"model": "res.partner", "ids": [1]}, _call())
    fake.reply = ("read", [{"name": object()}])
    with pytest.raises(OdooRpcError, match="not JSON"):
        await numbers.invoke(
            "odoo.record.read",
            {"model": "res.partner", "ids": [1], "fields": ["name"]},
            _call(),
        )


def test_more_parameter_edges() -> None:
    policy = _policy()
    assert policy.read({"model": "res.partner", "ids": [1], "fields": ["id", "name"]}).fields == [
        "id",
        "name",
    ]
    open_policy = _policy(read_fields=None)
    assert open_policy.read({"model": "res.partner", "ids": [1], "fields": ["name"]}).fields == [
        "name"
    ]
    domain = policy.search_read(
        {"model": "res.partner", "domain": ["&", ["name", "=", "A"], ["name", "!=", "B"]]}
    )
    assert domain.domain[0] == "&"
    noted = policy.message({"model": "res.partner", "res_id": 1, "body": "Hi", "partner_ids": None})
    assert noted.partner_ids == []
    accepted = policy.write(
        {
            "model": "res.partner",
            "ids": [1],
            "values": {"child_ids": [[4, 1], [1, 4, "x"], "nope", [True], {"name": "ok"}]},
        }
    )
    assert accepted.ids == [1]
    with pytest.raises(OdooRequestError, match="unlink"):
        policy.write(
            {
                "model": "res.partner",
                "ids": [1],
                "values": {"child_ids": [{"child_ids": [[5]]}]},
            }
        )
    with pytest.raises(OdooRequestError, match="longer"):
        policy.message({"model": "res.partner", "res_id": 1, "body": "x" * 16_001})


def test_version_timeout_and_protocol_error() -> None:
    def listed(request: object) -> object:
        del request
        body = {"jsonrpc": "2.0", "id": 1, "result": [1]}
        return _Body(json.dumps(body).encode())

    async def not_an_object() -> None:
        client = _client(listed)
        with pytest.raises(OdooTransportError, match="object"):
            await client.version()

    asyncio.run(not_an_object())

    def slow(request: object) -> object:
        del request
        raise TimeoutError("slow")

    async def times_out() -> None:
        client = _client(slow)
        with pytest.raises(OdooTransportError, match="timed out"):
            await client.version()

    asyncio.run(times_out())

    def no_data(request: object) -> object:
        del request
        payload = {"jsonrpc": "2.0", "id": 1, "error": {"message": "nope"}}
        return _Body(json.dumps(payload).encode())

    async def without_data() -> None:
        client = _client(no_data)
        with pytest.raises(OdooRpcError, match="nope"):
            await client.version()

    asyncio.run(without_data())

    def bare_error(request: object) -> object:
        del request
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {"message": "", "data": {"name": 1, "message": ""}},
        }
        return _Body(json.dumps(payload).encode())

    async def unnamed() -> None:
        client = _client(bare_error)
        with pytest.raises(OdooRpcError, match="rejected"):
            await client.version()

    asyncio.run(unnamed())

    class Proxy:
        def version(self) -> object:
            raise ProtocolError("https://odoo.example.com", 404, "missing", {})

    async def protocol() -> None:
        client = XmlRpcTransport(_config(protocol="xmlrpc"), proxy_factory=lambda url: Proxy())
        with pytest.raises(OdooTransportError, match="404") as raised:
            await client.version()
        assert raised.value.completed is True

    asyncio.run(protocol())


async def test_replay_windows_and_odd_payloads() -> None:
    writer, fake = _provider()
    fake.records["res.partner"] = {1: {"id": 1, "name": "Acme"}}
    call = _call()
    seen = {"search": 0}

    async def execute(
        model: str, method: str, args: list[object], kwargs: dict[str, object] | None = None
    ) -> object:
        if method == "search_read" and model == "ir.model.data":
            seen["search"] += 1
            if seen["search"] == 2:
                return [
                    {
                        "name": f"op_{operation_hex(call.operation_id)}",
                        "model": "res.partner",
                        "res_id": 1,
                    }
                ]
        if method == "create":
            raise OdooRpcError("cannot stamp")
        return await FakeOdoo.execute_kw(fake, model, method, args, kwargs)

    fake.execute_kw = execute  # type: ignore[method-assign]
    stamped = await writer.invoke(
        WRITE, {"model": "res.partner", "ids": [1], "values": {"name": "X"}}, call
    )
    assert isinstance(stamped, dict)
    assert stamped["ids"] == [1]

    poster, fake = _provider()
    fake.records["res.partner"] = {3: {"id": 3, "name": "Acme"}}
    fake.fail = ("message_post", OdooTransportError("bad", completed=True, status=400))
    with pytest.raises(OdooTransportError):
        await poster.invoke(
            MESSAGE_POST, {"model": "res.partner", "res_id": 3, "body": "Hi"}, _call()
        )

    odd, fake = _provider()
    call = _call()
    fake.markers.append(
        {
            "name": f"op_{operation_hex(call.operation_id)}_extra",
            "model": "res.partner",
            "res_id": 1,
            "module": MARKER_MODULE,
        }
    )
    probe = await odd.reconcile(call)
    assert probe.verdict is ReconciliationVerdict.UNKNOWN
    fake.reply = (
        "search_read",
        ["nope", {"name": 1, "model": 2, "res_id": 1}],
    )
    assert (await odd.reconcile(_call())).verdict is ReconciliationVerdict.NOT_APPLIED

    renamed, fake = _provider()
    call = _call()
    fake.markers.append(
        {
            "name": f"msg_{operation_hex(call.operation_id)}",
            "model": "res.partner",
            "res_id": 6,
            "module": MARKER_MODULE,
        }
    )
    probe = await renamed.reconcile(call)
    assert isinstance(probe.result, dict)
    assert probe.result["model"] == "res.partner"

    empty, fake = _provider()
    call = _call()
    fake.messages[2] = {
        "id": 2,
        "model": "res.partner",
        "res_id": 3,
        "body": f"hello {operation_hex(call.operation_id)}",
        "message_id": "<someone-else@example.com>",
    }
    fake.messages[2]["body"] = f"hello {body_token(call.operation_id)}"
    probe = await empty.reconcile(call)
    assert probe.verdict is ReconciliationVerdict.APPLIED

    missing, fake = _provider()
    call = _call()
    fake.markers.append(
        {
            "name": f"msg_{operation_hex(call.operation_id)}",
            "model": "mail.message",
            "res_id": 8,
            "module": MARKER_MODULE,
        }
    )
    fake.reply = ("read", [])
    probe = await missing.reconcile(call)
    assert isinstance(probe.result, dict)
    assert probe.result["ids"] == []

    flagged, fake = _provider()
    call = _call()
    fake.markers.append(
        {
            "name": f"msg_{operation_hex(call.operation_id)}",
            "model": "mail.message",
            "res_id": 8,
            "module": MARKER_MODULE,
        }
    )
    fake.reply = ("read", [{"model": "res.partner", "res_id": True}])
    probe = await flagged.reconcile(call)
    assert isinstance(probe.result, dict)
    assert probe.result["ids"] == []

    bare, fake = _provider()
    fake.schemas["res.partner"]["line_ids"] = {"type": "one2many"}
    with pytest.raises(OdooRequestError, match="comodel"):
        await bare.invoke(
            CREATE,
            {"model": "res.partner", "values": {"line_ids": [[0, 0, {"name": "A"}]]}},
            _call(),
        )

    direct, fake = _provider()
    await direct._execute("res.partner", "search_read", [[]], {"context": {}})
    assert fake.calls[-1][3] == {}

    broken, fake = _provider()
    fake.reply = ("load", ["nope"])
    with pytest.raises(OdooRpcError, match="result object"):
        await broken.invoke(CREATE, {"model": "res.partner", "values": {"name": "A"}}, _call())
    fake.reply = (
        "load",
        {"ids": [], "messages": ["nope", {"type": "warning"}, {"type": "error", "message": 1}]},
    )
    with pytest.raises(OdooRpcError, match="import error"):
        await broken.invoke(CREATE, {"model": "res.partner", "values": {"name": "A"}}, _call())
    fake.reply = ("message_post", [5])
    fake.records["res.partner"] = {3: {"id": 3, "name": "Acme"}}
    posted = await broken.invoke(
        MESSAGE_POST, {"model": "res.partner", "res_id": 3, "body": "Hi"}, _call()
    )
    assert isinstance(posted, dict)
    assert posted["message_ids"] == [5]
    fake.reply = ("message_post", 0)
    with pytest.raises(OdooRpcError, match="record id"):
        await broken.invoke(
            MESSAGE_POST, {"model": "res.partner", "res_id": 3, "body": "Hi"}, _call()
        )
