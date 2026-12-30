"""``unattended_trust``: what becomes of a question of trust when nobody is there
(:class:`~clio.settings.UnattendedTrust`). ``result.unattended_answers`` lists what was
accepted and refused."""

from __future__ import annotations

from typing import Any

from clio.names import named
from clio.run_settings import Run, _session
from clio.settings import SettingValue, UnattendedTrust

SETTINGS = {"unattended_trust": "what may be trusted with nobody there (UnattendedTrust)"}
SESSION_KEYS = ("trust.unattended",)


def check(name: str, value: Any) -> UnattendedTrust:
    return named(name, value, UnattendedTrust)


def session_fields(given: dict[str, Any]) -> dict[str, Any]:
    value = given.get("unattended_trust")
    return _session.block({"trust.unattended": str(value)}) if value else {}


def server_values(run: Run) -> dict[str, Any]:
    return {"unattended_trust": _session.effective(run, "trust.unattended")}


def banner(settings: dict[str, SettingValue]) -> list[tuple[str, str, str]]:
    row = settings.get("unattended_trust")
    if row is None or not row.value:
        return []
    says = {
        UnattendedTrust.accept: "accepted with nobody there, and recorded",
        UnattendedTrust.refuse: "refused with nobody there",
        UnattendedTrust.ask: "waits for a person",
    }
    return [("trust", says[row.value], row.source)]


def show(name: str, value: UnattendedTrust) -> str:
    return str(value)
