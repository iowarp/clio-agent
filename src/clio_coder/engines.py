"""Engine-specific ACP options. Never infer a different provider from a failed launch."""

from __future__ import annotations

import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from clio_coder.types import CoderError


@dataclass(frozen=True)
class Engine:
    """The engine's native asking mode and authentication contract."""

    name: str
    ask_mode: str
    auth_mode: str
    commands: tuple[str, ...]


FX = Engine("fx", "ask", "proxy", ("fx",))
CLAUDE = Engine("claude-code", "default", "native", ("claude-agent-acp", "claude-code-acp"))


def claude_command() -> tuple[list[str], dict[str, str]]:
    """Resolve only an explicitly requested native adapter, with the CLI it uses."""
    cli = shutil.which("claude")
    if not cli:
        raise CoderError("Claude Code CLI is not installed", reason="claude_cli_not_found")
    for name in CLAUDE.commands:
        if adapter := shutil.which(name):
            return [adapter], {"CLAUDE_CODE_EXECUTABLE": cli}
    raise CoderError("Install claude-agent-acp or claude-code-acp", reason="claude_acp_not_found")


def _values(options: list[dict[str, Any]]) -> list[str]:
    return [
        str(item["value"])
        for group in options
        for item in group.get("options", [group])
        if "value" in item
    ]


def control_id(options: list[dict[str, Any]], category: str, engine: Engine) -> str:
    """Resolve a control by ID first. fx also categorizes provider and speed as model."""
    if engine == FX or any(o.get("id") == category for o in options):
        return category
    matches = [o["id"] for o in options if o.get("category") == category]
    return matches[0] if len(matches) == 1 else category


def setting_request(
    result: Mapping[str, Any], remote: str, category: str, want: str, *, engine: Engine
) -> tuple[str, dict[str, Any]] | None:
    """Prefer the advertised option over legacy modes/models, including grouped selects."""
    options = result.get("configOptions") or []
    control = control_id(options, category, engine)
    for option in options:
        if option.get("id") != control:
            continue
        values = _values(option.get("options") or [])
        if category == "model" and want not in values and f"clio_proxy/{want}" in values:
            want = f"clio_proxy/{want}"
        if option.get("currentValue") == want:
            return None
        if want not in values and not (category == "model" and engine.auth_mode == "native"):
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
