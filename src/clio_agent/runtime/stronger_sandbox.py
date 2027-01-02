"""What would give this Linux computer CLIO's stronger sandbox, where it has only Landlock.

Codex's fence can close a folder inside a workspace, and Landlock alone cannot. Codex may not be
installed, or the kernel lets no program make the user namespaces it needs. Three settings of
Linux can be in the way of those, each on some systems only, so they are read here and only the
ones that are in the way are named. Who shows it writes the sentences: :meth:`StrongerSandbox.facts`
has the name of the remedy, the settings and the command to run.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

INSTALL_COMMAND = "npm install -g @openai/codex"
#: Where the command keeps the settings, so that they hold after the computer restarts.
_KEPT_IN = "/etc/sysctl.d/90-clio-sandbox.conf"


class Stronger(StrEnum):
    """What gives this computer the stronger sandbox."""

    #: It is not installed.
    install = "install"
    #: The system lets no program make the user namespaces it needs.
    user_namespaces = "user_namespaces"
    #: It is installed and does not work here, for a reason of its own.
    unknown = "unknown"


class NamespaceSetting(StrEnum):
    """A setting of Linux that can keep programs from making user namespaces."""

    #: Debian's own, off in its older releases.
    unprivileged = "kernel.unprivileged_userns_clone"
    #: AppArmor's, on from Ubuntu 23.10.
    apparmor = "kernel.apparmor_restrict_unprivileged_userns"
    #: How many there may be. Some hardened systems and older Red Hat ones have 0.
    most = "user.max_user_namespaces"


#: The value that is in the way, and the one that is not.
_VALUES: Mapping[NamespaceSetting, tuple[str, str]] = {
    NamespaceSetting.unprivileged: ("0", "1"),
    NamespaceSetting.apparmor: ("1", "0"),
    NamespaceSetting.most: ("0", "15000"),
}


def settings_in_the_way() -> tuple[NamespaceSetting, ...]:
    """The settings of this computer that keep programs from making user namespaces.

    None may be: in a container, whoever runs it decides that.
    """
    return tuple(one for one in NamespaceSetting if _value(one) == _VALUES[one][0])


def _value(setting: NamespaceSetting) -> str:
    try:
        return Path("/proc/sys", *setting.value.split(".")).read_text(encoding="ascii").strip()
    except OSError:
        return ""  # this system has no such setting


def allow_command(settings: tuple[NamespaceSetting, ...]) -> str:
    """What an administrator runs so that none of ``settings`` is in the way; empty for none."""
    if not settings:
        return ""
    lines = "".join(f"{one.value}={_VALUES[one][1]}\\n" for one in settings)
    return f"printf '{lines}' | sudo tee {_KEPT_IN} && sudo sysctl -p {_KEPT_IN}"


@dataclass(frozen=True)
class StrongerSandbox:
    """The remedy for this computer."""

    how: Stronger
    settings: tuple[NamespaceSetting, ...] = ()

    @property
    def command(self) -> str:
        if self.how is Stronger.install:
            return INSTALL_COMMAND
        return allow_command(self.settings)

    def facts(self) -> dict[str, Any]:
        """The same for an app, which says it in the person's language."""
        return {
            "stronger": self.how.value,
            "stronger_settings": [one.value for one in self.settings],
            "stronger_command": self.command,
        }

    def told(self) -> str:
        """The same for the agent, as what the person can do; empty where nothing is known."""
        if self.how is Stronger.install:
            return f"install CLIO's stronger sandbox (`{self.command}`) and restart CLIO"
        if self.settings:
            return (
                "let programs make user namespaces on this computer, which CLIO's stronger "
                f"sandbox needs (as an administrator: `{self.command}`), and restart CLIO"
            )
        return ""


#: The facts where nothing stronger is missing.
NO_FACTS: Mapping[str, Any] = {"stronger": "", "stronger_settings": [], "stronger_command": ""}


def stronger_for(details: Mapping[str, Any]) -> StrongerSandbox:
    """What to do for Codex's fence, by why this computer has it not.

    Args:
        details: Those of the resolved sandbox.
    """
    from clio_agent.runtime.sandbox_codex_probe import (  # noqa: PLC0415 - heavy
        REASON_CODEX_LINUX_FENCE_UNAVAILABLE,
    )

    if details.get("codex_skip_reason") == REASON_CODEX_LINUX_FENCE_UNAVAILABLE:
        return StrongerSandbox(Stronger.user_namespaces, settings_in_the_way())
    installed = (details.get("codex") or {}).get("installed")
    return StrongerSandbox(Stronger.unknown if installed else Stronger.install)


__all__ = [
    "INSTALL_COMMAND",
    "NO_FACTS",
    "NamespaceSetting",
    "Stronger",
    "StrongerSandbox",
    "allow_command",
    "settings_in_the_way",
    "stronger_for",
]
