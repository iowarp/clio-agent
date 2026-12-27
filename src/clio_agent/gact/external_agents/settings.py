"""Shared parsing and validation for ACP ``configOptions`` and A2A agent settings.

Both ACP Session Config Options (``configOptions``, ``session/set_config_option``,
``config_option_update``) and A2A's ``urn:iowarp:clio:agent-settings:v1``
(``settings/list``, ``settings/set``, ``settings/updated``) normalize into
:class:`ExternalAgentSetting` and :class:`ExternalAgentSettingsState`.

Invariants:
- Flat ``select`` options and grouped ``select`` options are both preserved.
- ``boolean`` settings carry real Python ``bool`` values (never coerced to strings).
- Updates perform full-list replacement of ``settings`` (never merging stale rows).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from clio_agent.gact.external_agents.types import (
    ExternalAgentError,
    ExternalAgentProtocol,
    ExternalAgentSetting,
    ExternalAgentSettingGroup,
    ExternalAgentSettingOption,
    ExternalAgentSettingsState,
    as_mapping,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_option(raw: Any) -> ExternalAgentSettingOption | None:
    item = as_mapping(raw)
    value = item.get("value")
    if not isinstance(value, str) or not value:
        return None
    name = str(item.get("name") or value).strip() or value
    description = str(item.get("description") or "").strip()
    return ExternalAgentSettingOption(value=value, name=name, description=description)


def _parse_select_options(
    raw_options: Any,
) -> tuple[tuple[ExternalAgentSettingOption, ...], tuple[ExternalAgentSettingGroup, ...]]:
    if not isinstance(raw_options, Sequence) or isinstance(raw_options, (str, bytes)):
        return (), ()
    flat: list[ExternalAgentSettingOption] = []
    groups: list[ExternalAgentSettingGroup] = []
    for entry in raw_options:
        item = as_mapping(entry)
        if not item:
            continue
        if "group" in item and isinstance(item.get("options"), Sequence):
            group_id = str(item.get("group") or "").strip()
            group_name = str(item.get("name") or group_id).strip() or group_id
            members = tuple(
                opt for opt in (_parse_option(o) for o in item.get("options") or ()) if opt
            )
            if group_id and members:
                groups.append(
                    ExternalAgentSettingGroup(group=group_id, name=group_name, options=members)
                )
        else:
            opt = _parse_option(item)
            if opt is not None:
                flat.append(opt)
    if groups:
        return (), tuple(groups)
    return tuple(flat), ()


def parse_setting(raw: Any) -> ExternalAgentSetting | None:
    """Parse one ACP ``SessionConfigOption`` or A2A setting item."""
    item = as_mapping(raw)
    setting_id = str(item.get("id") or "").strip()
    if not setting_id:
        return None
    name = str(item.get("name") or setting_id).strip() or setting_id
    description = str(item.get("description") or "").strip()
    category = str(item.get("category") or "").strip()
    raw_type = str(item.get("type") or "").strip().lower()
    current = item.get("currentValue", item.get("current_value"))

    if raw_type == "boolean" or (not raw_type and isinstance(current, bool)):
        if not isinstance(current, bool):
            return None
        return ExternalAgentSetting(
            id=setting_id,
            name=name,
            type="boolean",
            current_value=current,
            description=description,
            category=category,
        )

    if raw_type in ("", "select"):
        options, groups = _parse_select_options(item.get("options"))
        if not isinstance(current, str):
            if options:
                current = options[0].value
            elif groups and groups[0].options:
                current = groups[0].options[0].value
            else:
                return None
        return ExternalAgentSetting(
            id=setting_id,
            name=name,
            type="select",
            current_value=current,
            description=description,
            category=category,
            options=options,
            groups=groups,
        )
    return None


def parse_settings_list(raw: Any) -> tuple[ExternalAgentSetting, ...]:
    """Parse a full ``configOptions`` / ``settings`` array into normalized records."""
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ()
    out: list[ExternalAgentSetting] = []
    seen: set[str] = set()
    for item in raw:
        parsed = parse_setting(item)
        if parsed is None or parsed.id in seen:
            continue
        seen.add(parsed.id)
        out.append(parsed)
    return tuple(out)


def replace_settings_state(
    *,
    protocol: ExternalAgentProtocol,
    agent_id: str,
    session_id: str,
    raw_options: Any,
    agent_card: dict[str, Any] | None = None,
    editable: bool = True,
    extension_uri: str = "",
) -> ExternalAgentSettingsState:
    """Create a fresh settings snapshot via full-list replacement."""
    return ExternalAgentSettingsState(
        protocol=protocol,
        agent_id=agent_id,
        session_id=session_id,
        settings=parse_settings_list(raw_options),
        agent_card=agent_card,
        editable=editable,
        extension_uri=extension_uri,
        updated_at=_now_iso(),
    )


def validate_setting_value(
    state: ExternalAgentSettingsState, config_id: str, value: Any
) -> tuple[ExternalAgentSetting, str | bool]:
    """Validate ``value`` against the current setting definition before sending."""
    setting = next((item for item in state.settings if item.id == config_id), None)
    if setting is None:
        raise ExternalAgentError(
            f"Unknown setting {config_id!r} for agent {state.agent_id!r}",
            reason="setting_not_found",
            config_id=config_id,
        )
    if setting.type == "boolean":
        if not isinstance(value, bool):
            raise ExternalAgentError(
                f"Setting {config_id!r} expects a boolean value",
                reason="invalid_setting_value",
                config_id=config_id,
            )
        return setting, value
    if not isinstance(value, str) or not value:
        raise ExternalAgentError(
            f"Setting {config_id!r} expects a non-empty option value",
            reason="invalid_setting_value",
            config_id=config_id,
        )
    allowed = {opt.value for opt in setting.options} | {
        opt.value for group in setting.groups for opt in group.options
    }
    if allowed and value not in allowed:
        raise ExternalAgentError(
            f"Value {value!r} is not an offered option for setting {config_id!r}",
            reason="invalid_setting_value",
            config_id=config_id,
            allowed=sorted(allowed),
        )
    return setting, value


def parse_agent_card_summary(card: Mapping[str, Any]) -> dict[str, Any]:
    """Extract the read-only Agent Card summary always shown for A2A agents."""
    raw_skills = card.get("skills")
    skills: list[dict[str, Any]] = []
    if isinstance(raw_skills, Sequence) and not isinstance(raw_skills, (str, bytes)):
        for entry in raw_skills:
            row = as_mapping(entry)
            if not row:
                continue
            skill_id = str(row.get("id") or row.get("name") or "").strip()
            if not skill_id:
                continue
            skills.append(
                {
                    "id": skill_id,
                    "name": str(row.get("name") or skill_id).strip(),
                    "description": str(row.get("description") or "").strip(),
                    "tags": [str(t) for t in row.get("tags") or () if str(t).strip()],
                }
            )
    caps = as_mapping(card.get("capabilities"))
    extensions: list[dict[str, Any]] = []
    raw_exts = caps.get("extensions")
    if isinstance(raw_exts, Sequence) and not isinstance(raw_exts, (str, bytes)):
        for entry in raw_exts:
            row = as_mapping(entry)
            uri = str(row.get("uri") or "").strip()
            if uri:
                extensions.append(
                    {
                        "uri": uri,
                        "description": str(row.get("description") or "").strip(),
                        "required": bool(row.get("required")),
                    }
                )
    return {
        "name": str(card.get("name") or "").strip(),
        "description": str(card.get("description") or "").strip(),
        "version": str(card.get("version") or "").strip(),
        "url": str(card.get("url") or "").strip(),
        "skills": skills,
        "capabilities": {
            "streaming": bool(caps.get("streaming")),
            "pushNotifications": bool(caps.get("pushNotifications")),
            "stateTransitionHistory": bool(caps.get("stateTransitionHistory")),
            "extensions": extensions,
        },
    }
