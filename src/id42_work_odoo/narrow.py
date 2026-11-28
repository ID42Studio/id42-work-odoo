"""Cast JSON containers so strict checking sees ``object`` elements."""

from collections.abc import Sequence
from typing import cast


def as_list(value: object) -> list[object] | None:
    """Return ``value`` when it is a list, with elements typed as ``object``."""

    if isinstance(value, list):
        return cast("list[object]", value)
    return None


def as_sequence(value: object) -> Sequence[object] | None:
    """Return ``value`` when it is a list or tuple."""

    if isinstance(value, list):
        return cast("list[object]", value)
    if isinstance(value, tuple):
        return cast("tuple[object, ...]", value)
    return None


def as_dict(value: object) -> dict[str, object] | None:
    """Return ``value`` when it is a dict whose keys are strings."""

    if isinstance(value, dict):
        raw = cast("dict[object, object]", value)
        if all(isinstance(key, str) for key in raw):
            return cast("dict[str, object]", value)
    return None


def as_any_dict(value: object) -> dict[object, object] | None:
    """Return ``value`` when it is a dict, including non-string keys."""

    if isinstance(value, dict):
        return cast("dict[object, object]", value)
    return None
