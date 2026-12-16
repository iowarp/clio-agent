"""What GitHub Copilot support on this agent is, read now rather than remembered.

An install job records what one Install click did: ``True`` only when that click
added the SDK or staged the runtime. Support that was already there therefore read
as "not installed", and a job that finished before ``copilot login`` kept asking
for a sign-in forever. :func:`support_status` reads the current facts instead: the
SDK, the staged runtime it pins, the runtime a client starts on and why, and the
host's ``copilot login``.
"""

from __future__ import annotations

import importlib.util
from typing import Any

from clio_agent.providers.copilot import host_login, runtime

#: The runtime reason after the SDK refused a newer installed ``copilot``.
PROTOCOL_FALLBACK = "copilot_installed_protocol_mismatch"


def _runtime_sentence(selection: Any) -> str:
    client = selection.client
    if selection.reason == PROTOCOL_FALLBACK and selection.installed is not None:
        return (
            f"It runs the staged runtime {client.version}, because the installed "
            f"copilot {selection.installed.version} speaks a protocol CLIO's Copilot "
            "support does not."
        )
    if client.source == "installed":
        return f"It runs the installed copilot {client.version}."
    return f"It runs the staged runtime {client.version}."


def _sdk_installed() -> bool:
    return importlib.util.find_spec("copilot") is not None


def support_status() -> dict[str, Any]:
    """The current Copilot support facts and the one summary a person reads."""
    sdk = _sdk_installed()
    staged = runtime.staged_runtime_path() if sdk else None
    selection = runtime.copilot_client() if sdk else None
    client = selection.client if selection is not None else None
    try:
        host_login.host_token()
        signed_in, login, sign_in_problem = True, host_login.host_user(), ""
    except host_login.HostLoginError as exc:
        signed_in, login, sign_in_problem = False, "", str(exc).rstrip(".")

    installed = client is not None
    if not installed:
        summary = "GitHub Copilot support is not installed. Install it from Settings > Providers."
    else:
        summary = "GitHub Copilot support is installed. " + _runtime_sentence(selection)
    if signed_in:
        summary += f" Signed in to GitHub{f' as {login}' if login else ''}."
    else:
        summary += f" Sign in to GitHub to use Copilot: {sign_in_problem}."
    return {
        "installed": installed,
        "summary": summary,
        "sdk_installed": sdk,
        "staged_runtime": (
            {"path": staged, "version": runtime.pinned_runtime_version()} if staged else None
        ),
        "runtime": (
            {"path": client.path, "version": client.version, "source": client.source}
            if client is not None
            else None
        ),
        "runtime_reason": selection.reason if selection is not None else "copilot_sdk_missing",
        "protocol_fallback": selection is not None and selection.reason == PROTOCOL_FALLBACK,
        "signed_in": signed_in,
        "login": login,
        "sign_in_problem": sign_in_problem,
    }


__all__ = ["PROTOCOL_FALLBACK", "support_status"]
