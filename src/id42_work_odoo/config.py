"""Credential loading. The API key is never part of ``repr`` or a URL."""

import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlparse

from id42_work_odoo.errors import OdooConfigError

_KEY_FILE_MODE_MASK = stat.S_IRWXG | stat.S_IRWXO
_MAX_KEY_LENGTH = 4096


@dataclass(frozen=True, slots=True)
class OdooConfig:
    """Connection settings for one Odoo database.

    Authenticate with an API key used as the external-API password (Odoo 14+).
    The key comes from ``ODOO_API_KEY`` or, when that is unset, from the file
    ``ODOO_API_KEY_FILE``. On POSIX the file must be readable only by its owner.
    """

    url: str
    database: str
    user: str
    api_key: str = field(repr=False)
    protocol: str = "jsonrpc"
    timeout_s: float = 30.0

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "OdooConfig":
        """Build a config from ``environ`` (the process environment by default)."""

        env = os.environ if environ is None else environ
        url = _required(env, "ODOO_URL")
        database = _required(env, "ODOO_DB")
        user = _required(env, "ODOO_USER")
        protocol = env.get("ODOO_PROTOCOL", "jsonrpc").strip().lower() or "jsonrpc"
        timeout = _timeout(env.get("ODOO_TIMEOUT"))
        return cls(
            url=_normalize_url(url),
            database=database,
            user=user,
            api_key=_api_key(env),
            protocol=_protocol(protocol),
            timeout_s=timeout,
        )


def _required(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise OdooConfigError(f"{name} is required")
    if len(value) > 2048:
        raise OdooConfigError(f"{name} is too long")
    return value


def _protocol(value: str) -> str:
    if value not in {"jsonrpc", "xmlrpc"}:
        raise OdooConfigError("ODOO_PROTOCOL must be jsonrpc or xmlrpc")
    return value


def _timeout(raw: str | None) -> float:
    if raw is None or raw.strip() == "":
        return 30.0
    try:
        timeout = float(raw)
    except ValueError as exc:
        raise OdooConfigError("ODOO_TIMEOUT must be a number of seconds") from exc
    if timeout < 1 or timeout > 300:
        raise OdooConfigError("ODOO_TIMEOUT must be between 1 and 300 seconds")
    return timeout


def _normalize_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise OdooConfigError("ODOO_URL must be an http or https URL")
    if parsed.username or parsed.password:
        raise OdooConfigError("ODOO_URL must not embed credentials")
    if parsed.query or parsed.fragment:
        raise OdooConfigError("ODOO_URL must not include a query or fragment")
    path = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def _api_key(env: Mapping[str, str]) -> str:
    inline = env.get("ODOO_API_KEY")
    if inline is not None and inline.strip() != "":
        return _clean_key(inline)
    path = env.get("ODOO_API_KEY_FILE", "").strip()
    if not path:
        raise OdooConfigError("ODOO_API_KEY or ODOO_API_KEY_FILE is required")
    return _read_key_file(path)


def _clean_key(raw: str) -> str:
    key = raw.strip()
    if not key or "\n" in key or "\r" in key:
        raise OdooConfigError("the API key is empty or spans multiple lines")
    if len(key) > _MAX_KEY_LENGTH:
        raise OdooConfigError("the API key is too long")
    return key


def _read_key_file(path: str) -> str:
    try:
        info = os.stat(path)
    except OSError as exc:
        raise OdooConfigError(f"cannot read the API key file: {exc.strerror}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise OdooConfigError("the API key file must be a regular file")
    if os.name == "posix" and info.st_mode & _KEY_FILE_MODE_MASK:
        raise OdooConfigError("the API key file must be readable only by its owner (mode 0600)")
    try:
        with open(path, encoding="utf-8") as handle:
            return _clean_key(handle.read())
    except OdooConfigError:
        raise
    except OSError as exc:
        raise OdooConfigError(f"cannot read the API key file: {exc.strerror}") from exc
