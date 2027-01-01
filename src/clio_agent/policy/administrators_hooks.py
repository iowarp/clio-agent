"""Which ``hooks.json`` is the administrator's: the one owner of the answer.

An administrator's hooks run last, always, and with ``hooks.allow_managed_only`` alone. So on a
computer with a policy of the operating system only that policy names their file
(``hooks.managed_config`` among its locked or default keys), and a person's own setting or
``CLIO_HOOKS_MANAGED_CONFIG`` is ignored and named. Without such a policy the setting works as
any other, for a server somebody set up by hand or to try a file.
"""

from __future__ import annotations

import os
from pathlib import Path

from clio_agent.policy.sources import PolicyNotice, PolicyNoticeReason, changeable_by_this_person

KEY = "hooks.managed_config"
VARIABLE = "CLIO_HOOKS_MANAGED_CONFIG"


def administrators_hooks() -> tuple[Path | None, tuple[PolicyNotice, ...]]:
    """The administrator's hooks file, and what a person should know about it."""
    from clio_agent import conf  # noqa: PLC0415 - conf reads the policy's locks
    from clio_agent.policy.loader import active_policy  # noqa: PLC0415

    policy = active_policy()
    if not policy.from_system:
        return _path(conf.resolve(KEY, env=VARIABLE, default="", cast=conf.as_str)), ()
    envelope = policy.envelope
    named = ""
    if envelope is not None:
        named = str(envelope.locked.get(KEY) or envelope.defaults.get(KEY) or "")
    file = _path(named)
    notices = []
    own = conf.store().user_value(KEY)
    for setting, value in (
        (KEY, "" if own is conf.UNSET else str(own or "")),
        (VARIABLE, os.environ.get(VARIABLE, "")),
    ):
        if (theirs := _path(value)) is not None and theirs != file:
            message = (
                f"{setting} names {value.strip()}. It was ignored, because on this computer only "
                "the managed policy names the administrator's hooks file."
            )
            notices.append(PolicyNotice(PolicyNoticeReason.setting_ignored, message, value.strip()))
    if file is not None and changeable_by_this_person(file):
        message = (
            f"The administrator's hooks file {file} can be changed by the person running CLIO, so "
            "it does not hold them to anything. Let only an administrator write the file and its "
            "folder."
        )
        notices.append(PolicyNotice(PolicyNoticeReason.policy_changeable, message, str(file)))
    return file, tuple(notices)


def _path(text: str) -> Path | None:
    return Path(text.strip()).expanduser() if text.strip() else None


__all__ = ["KEY", "VARIABLE", "administrators_hooks"]
