"""Negotiate fx's ACP options by ID: provider and speed also have category model."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio_coder.types import CoderError


def _values(options: list[dict[str, Any]]) -> list[str]:
    return [
        str(item["value"])
        for group in options
        for item in group.get("options", [group])
        if "value" in item
    ]


def setting_request(
    result: Mapping[str, Any], remote: str, category: str, want: str
) -> tuple[str, dict[str, Any]] | None:
    """Prefer the advertised option over legacy modes/models, including grouped selects."""
    options = result.get("configOptions") or []
    for option in options:
        if option.get("id") != category:
            continue
        values = _values(option.get("options") or [])
        if category == "model" and want not in values and f"clio_direct/{want}" in values:
            want = f"clio_direct/{want}"
        if option.get("currentValue") == want:
            return None
        if want not in values:
            raise CoderError(
                f"Engine does not offer {category} {want!r}", reason=f"{category}_unmapped"
            )
        return "session/set_config_option", {
            "sessionId": remote,
            "configId": option["id"],
            "value": want,
        }
    listing = result.get(f"{category}s")
    if listing is None:
        raise CoderError(
            f"Engine did not advertise {category} controls", reason=f"{category}_unmapped"
        )
    current = "currentModeId" if category == "mode" else "currentModelId"
    if listing.get(current) == want:
        return None
    if category == "mode" and not any(
        m.get("id") == want for m in listing.get("availableModes", [])
    ):
        raise CoderError("Engine does not offer its asking mode", reason="mode_unmapped")
    if category == "model" and not any(
        m.get("modelId") == want for m in listing.get("availableModels", [])
    ):
        raise CoderError(f"Engine does not offer model {want!r}", reason="model_unmapped")
    return f"session/set_{category}", {"sessionId": remote, f"{category}Id": want}
