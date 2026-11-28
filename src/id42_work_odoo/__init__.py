"""Odoo connector for ID42 Work."""

from importlib.metadata import PackageNotFoundError, version

from id42_work_odoo.capabilities import (
    CREATE,
    MESSAGE_POST,
    READ,
    READ_CAPABILITIES,
    RECOMMENDED_AUTONOMY,
    SEARCH_READ,
    WRITE,
    WRITE_CAPABILITIES,
    recommended_autonomy,
)
from id42_work_odoo.config import OdooConfig
from id42_work_odoo.errors import (
    OdooConfigError,
    OdooError,
    OdooRequestError,
    OdooRpcError,
    OdooTransportError,
    OdooVersionError,
)
from id42_work_odoo.markers import MARKER_MODULE
from id42_work_odoo.provider import OdooProvider
from id42_work_odoo.transport import JsonRpcTransport, XmlRpcTransport, build_transport

try:
    __version__ = version("id42-work-odoo")
except PackageNotFoundError:  # pragma: no cover - source tree without an install
    __version__ = "0.1.0"

__all__ = [
    "CREATE",
    "MARKER_MODULE",
    "MESSAGE_POST",
    "READ",
    "READ_CAPABILITIES",
    "RECOMMENDED_AUTONOMY",
    "SEARCH_READ",
    "WRITE",
    "WRITE_CAPABILITIES",
    "JsonRpcTransport",
    "OdooConfig",
    "OdooConfigError",
    "OdooError",
    "OdooProvider",
    "OdooRequestError",
    "OdooRpcError",
    "OdooTransportError",
    "OdooVersionError",
    "XmlRpcTransport",
    "build_transport",
    "recommended_autonomy",
]
