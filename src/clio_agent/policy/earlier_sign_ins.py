"""The notice about sign-ins the rules for secrets no longer let CLIO use."""

from __future__ import annotations

import logging

from clio_agent.policy.sources import PolicyNotice, PolicyNoticeReason

logger = logging.getLogger(__name__)

_NEXT = {
    PolicyNoticeReason.earlier_sign_ins_need_store: (
        "CLIO moves them to the credential store of this computer once there is one, and cannot "
        "keep a sign-in until then."
    ),
    PolicyNoticeReason.earlier_sign_ins_need_unlock: (
        "Unlock the encrypted vault, or give it a passphrase, and CLIO moves them into it."
    ),
    PolicyNoticeReason.earlier_sign_ins_not_moved: (
        "CLIO could not move them, and its log says why. Sign in again, then delete the folders "
        "entries and named there."
    ),
}


def earlier_sign_ins_notices() -> tuple[PolicyNotice, ...]:
    """Say why a person is signed out after the rules for secrets changed."""
    from clio_agent.vault import get_vault  # noqa: PLC0415 - the vault reads the policy
    from clio_agent.vault.plain_file import left_behind  # noqa: PLC0415

    try:
        vault = get_vault()
        why = left_behind(vault)
    except Exception as exc:  # noqa: BLE001 - a vault that does not open has its own health row
        logger.debug("earlier_sign_ins_unknown error=%r", exc)
        return ()
    if why is None:
        return ()
    reason = PolicyNoticeReason(why.value)
    message = (
        f"Your earlier sign-ins are in plain files in {vault.directory}, which the rules for "
        f"secrets on this computer do not let CLIO use. {_NEXT[reason]}"
    )
    return (PolicyNotice(reason, message, str(vault.directory)),)


__all__ = ["earlier_sign_ins_notices"]
