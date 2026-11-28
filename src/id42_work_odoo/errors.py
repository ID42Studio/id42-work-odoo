"""Errors raised by the Odoo connector.

Network failures that happen while a write may already have been accepted are not
these types: the provider raises :class:`id42_work.exceptions.UncertainOutcomeError`
so the SDK can reconcile them.
"""


class OdooError(Exception):
    """Base class for connector failures that did not leave an uncertain write."""


class OdooConfigError(OdooError):
    """Environment or credentials are missing or unusable."""


class OdooVersionError(OdooError):
    """The remote server is not Odoo 16, 17 or 18."""


class OdooRequestError(OdooError):
    """The capability parameters were rejected before any side effect was sent."""


class OdooRpcError(OdooError):
    """Odoo returned an application error. The call's transaction was not committed."""

    def __init__(self, message: str, *, fault_name: str | None = None) -> None:
        super().__init__(message)
        self.fault_name = fault_name


class OdooTransportError(OdooError):
    """The HTTP call did not finish as a normal Odoo response.

    ``completed`` is true when a full response arrived (for example an HTTP 4xx).
    It is false on timeout, connection loss or a body that is not a JSON-RPC
    envelope. A false ``completed`` on a write is treated as an uncertain outcome.
    """

    def __init__(self, message: str, *, completed: bool, status: int | None = None) -> None:
        super().__init__(message)
        self.completed = completed
        self.status = status
