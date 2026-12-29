"""Private reusable OAuth grants, separate from workspace source permissions."""

from __future__ import annotations

import hashlib
import hmac
import time

from clio_agent.gact.storage.models import SourceRecord

Entries = dict[str, dict[str, object]]
OAUTH_PROVIDERS = {"google_drive", "globus", "github", "ndp"}


def source_binding(record: SourceRecord) -> dict[str, object]:
    """Describe a source approval without putting credentials in its public record."""
    source = record.source
    return {
        "principal": record.principal,
        "clio_id": source.owner.clio_id,
        "host_id": source.owner.host_id,
        "provider": source.provider,
        "root": source.root,
        "mode": source.mode,
    }


def owned_by(
    entry: dict[str, object], principal: str, clio_id: str, host_id: str, provider: str
) -> bool:
    """Keep saved accounts inside the same user and CLIO host boundary."""
    return all(
        entry.get(key) == value
        for key, value in {
            "principal": principal,
            "clio_id": clio_id,
            "host_id": host_id,
            "provider": provider,
        }.items()
    )


def ndp_account_matches(entry: dict[str, object]) -> bool:
    """Keep a saved grant bound to the realm/client under which it was issued."""
    if entry.get("provider") != "ndp":
        return True
    from clio_agent.gact.storage.ndp_oauth import configuration

    tokens = entry.get("tokens")
    return (
        isinstance(tokens, dict)
        and (tokens.get("issuer"), tokens.get("client_id")) == configuration()
    )


def usable(entry: dict[str, object]) -> bool:
    """A current access token or refreshable grant counts as signed in."""
    tokens = entry.get("tokens")
    return bool(
        isinstance(tokens, dict)
        and tokens.get("access_token")
        and (
            tokens.get("non_expiring")
            or tokens.get("refresh_token")
            or float(tokens.get("expires_at", 0)) > time.time()
        )
        and not entry.get("invalid")
        and ndp_account_matches(entry)
    )


def migrate_accounts(entries: Entries) -> bool:
    """Promote old source logins without merging possibly different provider accounts."""
    changed = False
    for identifier, entry in list(entries.items()):
        if entry.get("kind") == "account" or entry.get("provider") not in OAUTH_PROVIDERS:
            continue
        tokens = entry.get("tokens")
        if not isinstance(tokens, dict):
            continue
        account_id = "account_" + hashlib.sha256(identifier.encode()).hexdigest()
        entries[account_id] = {
            **{
                key: entry.get(key)
                for key in ("principal", "clio_id", "host_id", "provider", "mode")
            },
            "kind": "account",
            "tokens": tokens,
            "saved_at": min(time.time(), float(tokens.get("expires_at", 0)) - 3600),
        }
        entry.pop("tokens")
        entry["account_id"] = account_id
        changed = True
    return changed


def account_for(entries: Entries, record: SourceRecord) -> tuple[str, dict[str, object]] | None:
    """Reuse a login, keeping an already chosen account and its granted access level."""
    source = record.source

    def compatible(entry: dict[str, object]) -> bool:
        return (
            entry.get("kind") == "account"
            and owned_by(
                entry, record.principal, source.owner.clio_id, source.owner.host_id, source.provider
            )
            and usable(entry)
            and ndp_account_matches(entry)
            and (
                source.provider != "google_drive"
                or record.linked_access == "read_only"
                or entry.get("mode") in {"working_copy", "write_enabled"}
            )
        )

    binding = entries.get(source.id, {})
    if binding.get("disconnected") or not record.connected or record.removed:
        return None
    account_id = binding.get("account_id")
    if isinstance(account_id, str):
        account = entries.get(account_id, {})
        if compatible(account):
            return account_id, account
        # Do not silently switch an established source to another provider account.
        return None
    candidates = [(key, value) for key, value in entries.items() if compatible(value)]

    def saved_at(pair: tuple[str, dict[str, object]]) -> float:
        value = pair[1].get("saved_at", 0)
        return float(value) if isinstance(value, (int, float)) else 0

    return max(candidates, key=saved_at, default=None)


def _effective_client_id(provider: str, tokens: dict[str, object]) -> str:
    raw = str(tokens.get("client_id") or "").strip()
    if raw:
        return raw
    if str(tokens.get("refresh_token") or "").strip():
        return "gdrive" if provider == "google_drive" else provider
    return ""


def _normalized_scopes(
    entry: dict[str, object], tokens: dict[str, object]
) -> tuple[tuple[str, ...], str]:
    raw_declared = entry.get("declared_scopes")
    declared = tuple(str(item) for item in raw_declared) if isinstance(raw_declared, list) else ()
    token_scope = str(tokens.get("scope") or "").strip()
    return declared, token_scope


def reusable_account_slot(
    entries: Entries,
    source_id: str,
    candidate_entry: dict[str, object],
) -> str | None:
    """Return the existing account slot bound solely to ``source_id`` when safe to update in place.

    Never deletes or prunes any preexisting account. Reuses ``source_id``'s own
    already-bound ``account_id`` only when no other source binding references it,
    owner/provider/client/issuer/mode/root/scopes all match, and either both
    grants carry the same non-empty ``username`` or (when identity is absent on
    both sides) the credential tokens are identical.
    """
    previous = entries.get(source_id)
    if not isinstance(previous, dict):
        return None
    previous_account_id = previous.get("account_id")
    if not isinstance(previous_account_id, str) or not previous_account_id:
        return None
    old_entry = entries.get(previous_account_id)
    if not isinstance(old_entry, dict) or old_entry.get("kind") != "account":
        return None

    for key, value in entries.items():
        if key == source_id or not isinstance(value, dict):
            continue
        if value.get("kind") == "account" or key.startswith("account_"):
            continue
        if value.get("account_id") == previous_account_id:
            return None

    principal = str(candidate_entry.get("principal") or "")
    clio_id = str(candidate_entry.get("clio_id") or "")
    host_id = str(candidate_entry.get("host_id") or "")
    provider = str(candidate_entry.get("provider") or "")
    if not provider or not owned_by(old_entry, principal, clio_id, host_id, provider):
        return None

    old_tokens = old_entry.get("tokens")
    new_tokens = candidate_entry.get("tokens")
    old_tok_dict = old_tokens if isinstance(old_tokens, dict) else {}
    new_tok_dict = new_tokens if isinstance(new_tokens, dict) else {}

    if _effective_client_id(provider, old_tok_dict) != _effective_client_id(provider, new_tok_dict):
        return None

    if provider == "ndp":
        if str(old_tok_dict.get("issuer") or "") != str(new_tok_dict.get("issuer") or ""):
            return None

    if str(old_entry.get("mode") or "") != str(candidate_entry.get("mode") or ""):
        return None

    if str(old_entry.get("root") or "") != str(candidate_entry.get("root") or ""):
        return None

    if _normalized_scopes(old_entry, old_tok_dict) != _normalized_scopes(
        candidate_entry, new_tok_dict
    ):
        return None

    old_user = str(old_tok_dict.get("username") or "").strip()
    new_user = str(new_tok_dict.get("username") or "").strip()
    if old_user or new_user:
        if old_user != new_user:
            return None
    else:
        old_access = str(old_tok_dict.get("access_token") or "").strip()
        new_access = str(new_tok_dict.get("access_token") or "").strip()
        old_refresh = str(old_tok_dict.get("refresh_token") or "").strip()
        new_refresh = str(new_tok_dict.get("refresh_token") or "").strip()
        if not old_access or not new_access:
            return None
        if not (
            hmac.compare_digest(old_access, new_access)
            and hmac.compare_digest(old_refresh, new_refresh)
        ):
            return None

    return previous_account_id
