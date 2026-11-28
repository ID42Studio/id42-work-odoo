"""JSON-RPC and XML-RPC transports, including a loopback server."""

import asyncio
import json
import threading
import urllib.error
import urllib.request
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast
from xmlrpc.client import Fault, dumps, loads

import pytest

from id42_work_odoo.config import OdooConfig
from id42_work_odoo.errors import OdooRpcError, OdooTransportError, OdooVersionError
from id42_work_odoo.transport import (
    JsonRpcTransport,
    XmlRpcTransport,
    build_transport,
    describe_version,
)


def _config(url: str = "https://odoo.example.com", **overrides: object) -> OdooConfig:
    raw: dict[str, object] = {
        "url": url,
        "database": "acme",
        "user": "id42@example.com",
        "api_key": "super-secret",
    }
    raw.update(overrides)
    return OdooConfig(**raw)  # type: ignore[arg-type]


class _Response:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self, amount: int = -1) -> bytes:
        if amount < 0 or amount >= len(self._payload):
            data, self._payload = self._payload, b""
            return data
        data, self._payload = self._payload[:amount], self._payload[amount:]
        return data

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _Opener:
    def __init__(self, handler) -> None:
        self.requests: list[object] = []
        self.handler = handler

    def open(self, request: object, timeout: float | None = None) -> _Response:
        del timeout
        self.requests.append(request)
        return self.handler(request)


def test_describe_version_accepts_16_through_18() -> None:
    community = {"server_version": "17.0", "server_version_info": [17, 0, 0, "final", 0, ""]}
    assert describe_version(community) == ("17.0 community")
    assert describe_version({"server_version": "18.0+e.20241101"}) == "18.0 enterprise"
    with pytest.raises(OdooVersionError, match="19"):
        describe_version({"server_version_info": [19, 0, 0, "final", 0, ""]})
    with pytest.raises(OdooVersionError, match="report"):
        describe_version({})


def test_jsonrpc_posts_the_key_in_the_body_and_redacts_errors() -> None:
    def handler(request: object) -> _Response:
        data = request.data if isinstance(request, urllib.request.Request) else b""
        body = json.loads(cast("bytes", data))
        method = body["params"]["method"]
        if method == "version":
            result = {"server_version": "18.0", "server_version_info": [18, 0, 0, "final", 0, ""]}
        elif method == "authenticate":
            assert body["params"]["args"][2] == "super-secret"
            result = 5
        else:
            assert body["params"]["args"][2] == "super-secret"
            result = [{"id": 1}]
        return _Response(json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}).encode())

    transport = JsonRpcTransport(_config(), opener=_Opener(handler))
    assert build_transport(_config()).__class__ is JsonRpcTransport

    async def run() -> None:
        version = await transport.version()
        assert version["server_version"] == "18.0"
        assert await transport.authenticate() == 5
        assert await transport.execute_kw("res.partner", "search", [[]], {}) == [{"id": 1}]

    asyncio.run(run())


def test_jsonrpc_application_errors_are_completed_and_secrets_are_removed() -> None:
    def fail(request: object) -> _Response:
        del request
        raise urllib.error.URLError("down super-secret")

    transport = JsonRpcTransport(_config(), opener=_Opener(fail))

    async def run() -> None:
        with pytest.raises(OdooTransportError, match="redacted") as raised:
            await transport.version()
        assert "super-secret" not in str(raised.value)
        assert raised.value.completed is False

    asyncio.run(run())


def test_jsonrpc_error_object_becomes_an_rpc_error() -> None:
    def handler(request: object) -> _Response:
        del request
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {
                "message": "Odoo Server Error",
                "data": {"name": "odoo.exceptions.AccessError", "message": "Access Denied"},
            },
        }
        return _Response(json.dumps(payload).encode())

    transport = JsonRpcTransport(_config(), opener=_Opener(handler))

    async def run() -> None:
        with pytest.raises(OdooRpcError, match="Access Denied") as raised:
            await transport.version()
        assert raised.value.fault_name == "odoo.exceptions.AccessError"

    asyncio.run(run())


def test_http_500_is_an_incomplete_transport_error() -> None:
    def fail(request: object) -> _Response:
        del request
        raise urllib.error.HTTPError(
            "https://odoo.example.com", 500, "boom", hdrs=Message(), fp=None
        )

    transport = JsonRpcTransport(_config(), opener=_Opener(fail))

    async def run() -> None:
        with pytest.raises(OdooTransportError, match="500") as raised:
            await transport.version()
        assert raised.value.completed is False
        assert raised.value.status == 500

    asyncio.run(run())


def test_jsonrpc_refuses_redirects() -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.send_response(302)
            self.send_header("Location", "https://evil.example/steal")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            del format, args

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        transport = JsonRpcTransport(_config(f"http://127.0.0.1:{port}"))

        async def run() -> None:
            with pytest.raises(OdooTransportError, match="redirect"):
                await transport.version()

        asyncio.run(run())
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


class _XmlHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        params, method = loads(self.rfile.read(length))
        if method == "version":
            result = {"server_version": "16.0", "server_version_info": [16, 0, 0, "final", 0, ""]}
            body = dumps((result,), methodresponse=True, allow_none=True)
        elif method == "authenticate":
            assert params[2] == "super-secret"
            body = dumps((9,), methodresponse=True, allow_none=True)
        elif method == "execute_kw":
            body = dumps((True,), methodresponse=True, allow_none=True)
        else:
            body = dumps(Fault(1, "no such method"), methodresponse=True, allow_none=True)
        encoded = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/xml")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


def test_xmlrpc_round_trip() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _XmlHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        transport = cast(
            "XmlRpcTransport",
            build_transport(_config(f"http://127.0.0.1:{port}", protocol="xmlrpc")),
        )

        async def run() -> None:
            version = await transport.version()
            assert version["server_version"] == "16.0"
            assert await transport.authenticate() == 9
            written = await transport.execute_kw("res.partner", "write", [[1], {"name": "A"}], {})
            assert written is True

        asyncio.run(run())
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_xmlrpc_fault_and_missing_method() -> None:
    class Proxy:
        def __init__(self, fault: bool) -> None:
            self.fault = fault

        def authenticate(self, *args: object) -> int:
            del args
            return 3

        def version(self) -> dict[str, object]:
            return {"server_version": "18.0", "server_version_info": [18, 0, 0, "final", 0, ""]}

        def execute_kw(self, *args: object) -> object:
            del args
            if self.fault:
                raise Fault(2, "nope super-secret")
            return 1

    def factory(url: str) -> Proxy:
        return Proxy(fault="object" in url)

    transport = XmlRpcTransport(_config(protocol="xmlrpc"), proxy_factory=factory)

    async def run() -> None:
        assert (await transport.version())["server_version"] == "18.0"
        with pytest.raises(OdooRpcError, match="redacted") as raised:
            await transport.execute_kw("res.partner", "write", [[1], {}], {})
        assert "super-secret" not in str(raised.value)

    asyncio.run(run())
