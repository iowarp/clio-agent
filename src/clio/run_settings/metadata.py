"""``metadata``: the script's own keys, kept with the session."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

SETTINGS = {"metadata": "free metadata kept with the session"}


def check(name: str, value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping) or not all(isinstance(key, str) for key in value):
        raise TypeError(f"{name} takes a dict with text keys; got {value!r}")
    return dict(value)


def session_fields(given: dict[str, Any]) -> dict[str, Any]:
    return {"metadata": given["metadata"]} if given.get("metadata") else {}
