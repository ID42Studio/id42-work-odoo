"""JSON-RPC and XML-RPC clients for Odoo's external API.

The API key is sent as the password, which is how Odoo 14+ accepts API keys on
``/jsonrpc`` and ``/xmlrpc/2``. Redirects are refused so the key cannot be
forwarded to another host. The key is stripped from exception text.
"""

import asyncio
import http.client
import json
import urllib.error
import urllib.request
import xmlrpc.client
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol
from urllib.parse import urlparse

from id42_work_odoo.config import OdooConfig
from id42_work_odoo.errors import OdooRpcError, OdooTransportError, OdooVersionError
from id42_work_odoo.narrow import as_any_dict, as_dict, as_sequence

USER_AGENT = "id42-work-odoo/0.1.0"
_MAX_RESPONSE_BYTES = 8_000_000


class _ResponseBody(Protocol):
    """A readable HTTP body that can be used as a context manager."""

    def read(self, amount: int = ..., /) -> bytes: ...

    def __enter__(self) -> "_ResponseBody": ...

    def __exit__(self, *exc: object) -> None: ...


class Opener(Protocol):
    """The slice of ``urllib.request.OpenerDirector`` the JSON-RPC client uses."""

    def open(self, request: urllib.request.Request, timeout: float = ...) -> _ResponseBody: ...


class OdooTransport(Protocol):
    """Minimal external-API client used by the provider."""

    async def version(self) -> Mapping[str, object]: ...

    async def authenticate(self) -> int: ...

    async def execute_kw(
        self,
        model: str,
        method: str,
        args: Sequence[object],
        kwargs: Mapping[str, object] | None = None,
    ) -> object: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Reject redirects instead of replaying the API key to another host."""

    def redirect_request(  # noqa: PLR0917
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> urllib.request.Request | None:
        del req, fp, msg, headers
        raise OdooTransportError(
            f"refusing redirect ({code}) from the Odoo endpoint",
            completed=True,
            status=code,
        )


def build_transport(config: OdooConfig) -> OdooTransport:
    """Return the JSON-RPC client, or XML-RPC when ``config.protocol`` says so."""

    if config.protocol == "xmlrpc":
        return XmlRpcTransport(config)
    return JsonRpcTransport(config)


class JsonRpcTransport:
    """Odoo ``/jsonrpc`` (``common`` and ``object`` services)."""

    def __init__(self, config: OdooConfig, *, opener: Opener | None = None) -> None:
        self._config = config
        self._endpoint = f"{config.url}/jsonrpc"
        self._opener = opener if opener is not None else urllib.request.build_opener(_NoRedirect())
        self._uid: int | None = None
        self._next_id = 1

    async def version(self) -> Mapping[str, object]:
        result = await asyncio.to_thread(self._call, "common", "version", [])
        payload = as_dict(result)
        if payload is None:
            raise OdooTransportError("version did not return an object", completed=True)
        return payload

    async def authenticate(self) -> int:
        result = await asyncio.to_thread(
            self._call,
            "common",
            "authenticate",
            [self._config.database, self._config.user, self._config.api_key, {}],
        )
        if isinstance(result, bool) or not isinstance(result, int) or result <= 0:
            raise OdooRpcError("Odoo authentication failed")
        self._uid = result
        return result

    async def execute_kw(
        self,
        model: str,
        method: str,
        args: Sequence[object],
        kwargs: Mapping[str, object] | None = None,
    ) -> object:
        if self._uid is None:
            await self.authenticate()
        uid = self._uid
        if uid is None:  # pragma: no cover
            raise OdooRpcError("Odoo authentication failed")
        return await asyncio.to_thread(
            self._call,
            "object",
            "execute_kw",
            [
                self._config.database,
                uid,
                self._config.api_key,
                model,
                method,
                list(args),
                dict(kwargs or {}),
            ],
        )

    def _call(self, service: str, method: str, args: list[object]) -> object:
        self._next_id += 1
        payload = {
            "jsonrpc": "2.0",
            "method": "call",
            "params": {"service": service, "method": method, "args": args},
            "id": self._next_id,
        }
        body = json.dumps(_jsonable(payload), allow_nan=False, separators=(",", ":")).encode(
            "utf-8"
        )
        request = urllib.request.Request(  # noqa: S310
            self._endpoint,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            },
            method="POST",
        )
        try:
            response = self._opener.open(request, timeout=self._config.timeout_s)
        except OdooTransportError:
            raise
        except TimeoutError as exc:
            raise OdooTransportError("timed out calling Odoo", completed=False) from exc
        except urllib.error.HTTPError as exc:
            detail = _safe(self._config.api_key, str(exc.reason))
            completed = exc.code < 500
            raise OdooTransportError(
                f"Odoo HTTP {exc.code}" + (f": {detail}" if detail else ""),
                completed=completed,
                status=exc.code,
            ) from exc
        except urllib.error.URLError as exc:
            reason = _safe(self._config.api_key, str(exc.reason))
            raise OdooTransportError(f"cannot reach Odoo: {reason}", completed=False) from exc
        try:
            with response:
                raw = _read_limited(_response_read(response))
        except OdooTransportError:
            raise
        return _parse_jsonrpc(raw, self._config.api_key)


class XmlRpcTransport:
    """Odoo ``/xmlrpc/2/common`` and ``/xmlrpc/2/object``."""

    def __init__(
        self,
        config: OdooConfig,
        *,
        proxy_factory: Callable[[str], object] | None = None,
    ) -> None:
        self._config = config
        self._proxy_factory = proxy_factory if proxy_factory is not None else _proxy_for(config)
        self._uid: int | None = None

    async def version(self) -> Mapping[str, object]:
        result = await asyncio.to_thread(self._common, "version")
        payload = as_dict(result)
        if payload is None:
            raise OdooTransportError("version did not return an object", completed=True)
        return payload

    async def authenticate(self) -> int:
        result = await asyncio.to_thread(
            self._common,
            "authenticate",
            self._config.database,
            self._config.user,
            self._config.api_key,
            {},
        )
        if isinstance(result, bool) or not isinstance(result, int) or result <= 0:
            raise OdooRpcError("Odoo authentication failed")
        self._uid = result
        return result

    async def execute_kw(
        self,
        model: str,
        method: str,
        args: Sequence[object],
        kwargs: Mapping[str, object] | None = None,
    ) -> object:
        if self._uid is None:
            await self.authenticate()
        uid = self._uid
        if uid is None:  # pragma: no cover
            raise OdooRpcError("Odoo authentication failed")
        return await asyncio.to_thread(
            self._object,
            "execute_kw",
            self._config.database,
            uid,
            self._config.api_key,
            model,
            method,
            list(args),
            dict(kwargs or {}),
        )

    def _common(self, method: str, *args: object) -> object:
        proxy = self._proxy_factory(f"{self._config.url}/xmlrpc/2/common")
        return _xml_call(proxy, method, args, self._config.api_key)

    def _object(self, method: str, *args: object) -> object:
        proxy = self._proxy_factory(f"{self._config.url}/xmlrpc/2/object")
        return _xml_call(proxy, method, args, self._config.api_key)


def describe_version(payload: Mapping[str, object]) -> str:
    """Return ``"<major>.0 community|enterprise"`` or raise when unsupported."""

    major = _major(payload)
    if major not in {16, 17, 18}:
        raise OdooVersionError(
            f"Odoo {major} is not supported; this connector targets 16, 17 and 18"
        )
    edition = "enterprise" if _is_enterprise(payload) else "community"
    return f"{major}.0 {edition}"


def _major(payload: Mapping[str, object]) -> int:
    info = as_sequence(payload.get("server_version_info"))
    major = info[0] if info else None
    if isinstance(major, int) and not isinstance(major, bool):
        return major
    raw = payload.get("server_version")
    if isinstance(raw, str) and raw.split(".", 1)[0].isdigit():
        return int(raw.split(".", 1)[0])
    raise OdooVersionError("Odoo did not report a server version")


def _is_enterprise(payload: Mapping[str, object]) -> bool:
    raw = payload.get("server_version")
    if isinstance(raw, str) and "+e" in raw:
        return True
    info = as_sequence(payload.get("server_version_info"))
    return info is not None and "e" in info


def _server_proxy(url: str, timeout: float) -> xmlrpc.client.ServerProxy:
    secure = urlparse(url).scheme == "https"
    transport = _timeout_transport(timeout, secure=secure)
    return xmlrpc.client.ServerProxy(url, allow_none=True, transport=transport)


def _proxy_for(config: OdooConfig) -> Callable[[str], object]:
    timeout = config.timeout_s

    def factory(url: str) -> object:
        return _server_proxy(url, timeout)

    return factory


class _PlainTimeout(xmlrpc.client.Transport):
    def __init__(self, timeout: float) -> None:
        super().__init__()
        self._timeout = timeout

    def make_connection(self, host: Any) -> http.client.HTTPConnection:  # noqa: ANN401
        connection = super().make_connection(host)
        connection.timeout = self._timeout
        return connection


class _SecureTimeout(xmlrpc.client.SafeTransport):
    def __init__(self, timeout: float) -> None:
        super().__init__()
        self._timeout = timeout

    def make_connection(self, host: Any) -> http.client.HTTPSConnection:  # noqa: ANN401
        connection = super().make_connection(host)
        connection.timeout = self._timeout
        return connection


def _timeout_transport(timeout: float, *, secure: bool) -> xmlrpc.client.Transport:
    if secure:
        return _SecureTimeout(timeout)
    return _PlainTimeout(timeout)


def _xml_call(proxy: object, method: str, args: tuple[object, ...], api_key: str) -> object:
    function = getattr(proxy, method, None)
    if not callable(function):
        raise OdooTransportError(f"XML-RPC proxy has no method {method}", completed=False)
    try:
        return function(*args)
    except xmlrpc.client.Fault as exc:
        raise OdooRpcError(_safe(api_key, exc.faultString)) from exc
    except xmlrpc.client.ProtocolError as exc:
        raise OdooTransportError(
            f"Odoo HTTP {exc.errcode}",
            completed=exc.errcode < 500,
            status=exc.errcode,
        ) from exc
    except TimeoutError as exc:
        raise OdooTransportError("timed out calling Odoo", completed=False) from exc
    except OSError as exc:
        raise OdooTransportError(
            f"cannot reach Odoo: {_safe(api_key, str(exc))}", completed=False
        ) from exc


def _parse_jsonrpc(raw: bytes, api_key: str) -> object:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OdooTransportError("Odoo returned a body that is not JSON", completed=False) from exc
    body = as_dict(payload)
    if body is None:
        raise OdooTransportError(
            "Odoo returned a body that is not a JSON-RPC object", completed=False
        )
    if body.get("error"):
        message, fault_name = _rpc_error_message(body["error"])
        raise OdooRpcError(_safe(api_key, message), fault_name=fault_name)
    if "result" not in body:
        raise OdooTransportError("Odoo returned JSON without a result", completed=False)
    return body["result"]


def _rpc_error_message(error: object) -> tuple[str, str | None]:
    record = as_dict(error)
    if record is None:
        return "Odoo rejected the call", None
    data = as_dict(record.get("data"))
    fault_name = None
    message = record.get("message")
    if data is not None:
        name = data.get("name")
        if isinstance(name, str):
            fault_name = name
        detail = data.get("message")
        if isinstance(detail, str) and detail:
            message = detail
    text = message if isinstance(message, str) and message else "Odoo rejected the call"
    return text, fault_name


def _read_limited(chunks: bytes) -> bytes:
    if len(chunks) > _MAX_RESPONSE_BYTES:
        raise OdooTransportError("Odoo response exceeds 8MB", completed=False)
    return chunks


def _response_read(response: object) -> bytes:
    reader = getattr(response, "read", None)
    if not callable(reader):
        raise OdooTransportError("Odoo response is not readable", completed=False)
    data = reader(_MAX_RESPONSE_BYTES + 1)
    if not isinstance(data, bytes):
        raise OdooTransportError("Odoo response is not bytes", completed=False)
    return data


def _jsonable(value: object) -> object:
    """Convert tuples from relational commands into JSON lists."""

    sequence = as_sequence(value)
    if sequence is not None:
        return [_jsonable(item) for item in sequence]
    mapping = as_any_dict(value)
    if mapping is not None:
        encoded: dict[str, object] = {}
        for key, item in mapping.items():
            encoded[str(key)] = _jsonable(item)
        return encoded
    return value


def _safe(api_key: str, text: str) -> str:
    if api_key and api_key in text:
        return text.replace(api_key, "[redacted]")
    return text
