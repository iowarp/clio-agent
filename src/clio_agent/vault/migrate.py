"""One-time idempotent migration from legacy CLIO secret stores into the token vault."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_schemas.vault import (
    ApiKey,
    Bearer,
    Credential,
    KeyPair,
    Password,
    Renewal,
    SignedInOrigin,
    Upkeep,
)
from filelock import FileLock

from .catalog import format_utc_iso
from .mcp import (
    mcp_account_key,
    mcp_credential,
    mcp_meta_key,
    mcp_secret_index_key,
    mcp_secret_item_key,
)
from .paths_internal import atomic_write_text, default_home_vault_dir, default_user_config_dir
from .store.encrypted_file import EncryptedFileStore
from .store.os_keyring import OSKeyringStore

if TYPE_CHECKING:
    from .vault import Vault

logger = logging.getLogger(__name__)

__all__ = [
    "LEGACY_CODEX_CLIENT_ID",
    "STORAGE_BINDINGS_FILE",
    "VAULT_MIGRATION_RECEIPT",
    "MigrationReport",
    "migrate_to_vault",
]

VAULT_MIGRATION_RECEIPT = "vault_migration_receipt.json"
STORAGE_BINDINGS_FILE = "storage_bindings.json"
LEGACY_CODEX_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
_S3_KEYS_PREFIX = "s3-keys:"
_MCP_TOKENS_SCHEMA = "clio-agent.mcp-oauth-tokens.v1"
_MCP_TOKENS_FILE = "mcp_oauth_tokens.json"
_ALCF_AUTH_CLIENT_ID = "58fdd3bc-e1c3-4ce5-80ea-8d6b87cfb944"
_ALCF_GATEWAY_RESOURCE = "681c10cc-f684-4540-bcd7-0b4df3bc26ef"
_DEFAULT_STORAGE_OAUTH: dict[str, tuple[str, str, str | None]] = {
    "globus": (
        "https://auth.globus.org/v2/oauth2/token",
        "ca844cdc-ddb1-4332-bb66-69f9479d99b5",
        None,
    ),
    "github": (
        "https://github.com/login/oauth/access_token",
        "Iv23lieBkZ0yxGbLAIyE",
        None,
    ),
    "gdrive": (
        "https://oauth2.googleapis.com/token",
        "209468117785-4uplk9getqe898gbvms8g0qiae62rmoo.apps.googleusercontent.com",
        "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",
    ),
}


def _storage_envelope_credential(
    prov: str,
    account: str,
    parsed: dict[str, Any],
    *,
    now: datetime,
) -> Credential | None:
    """Convert a ``StorageAuth`` account-entry envelope (``{"tokens": {...}, ...}``) to ``Credential``."""
    tokens = parsed.get("tokens")
    if not isinstance(tokens, dict):
        return None
    tok = str(tokens.get("access_token") or tokens.get("token") or "").strip()
    if not tok:
        return None
    rt = str(tokens.get("refresh_token") or "").strip()
    default_endpoint, default_client_id, default_secret = _DEFAULT_STORAGE_OAUTH.get(
        prov, ("", "", None)
    )
    endpoint = str(tokens.get("token_endpoint") or parsed.get("token_endpoint") or "").strip()
    if not endpoint and tokens.get("issuer"):
        endpoint = f"{str(tokens['issuer']).rstrip('/')}/protocol/openid-connect/token"
    if not endpoint:
        endpoint = default_endpoint
    client_id = str(tokens.get("client_id") or parsed.get("client_id") or default_client_id).strip()
    client_secret: str | None = (
        str(tokens["client_secret"])
        if tokens.get("client_secret")
        else (str(parsed["client_secret"]) if parsed.get("client_secret") else default_secret)
    )
    kind = "oauth"
    if prov == "github":
        kind = "github_app" if rt else "pat"
    renewal = (
        Renewal(
            refresh_token=rt,
            token_endpoint=endpoint,
            client_id=client_id or prov,
            client_secret=client_secret,
            single_use=(prov in {"github", "box", "ndp", "onedrive"}),
            refresh_ends_old_secret=(prov == "github"),
            renew_margin_s=900 if prov in {"globus", "github"} else 300,
            renewer=(
                "globus_oauth"
                if prov == "globus"
                else "github_app_oauth"
                if prov == "github"
                else "oauth_refresh"
            ),
        )
        if rt and endpoint
        else None
    )
    exp = None if tokens.get("non_expiring") else _parse_timestamp(tokens.get("expires_at"))
    scopes_raw = parsed.get("declared_scopes") or parsed.get("scopes") or []
    scopes = [str(s) for s in scopes_raw] if isinstance(scopes_raw, list) else []
    extra: dict[str, str] = {
        "storage_entry_json": json.dumps(parsed, separators=(",", ":"), sort_keys=True),
    }
    if tokens.get("username"):
        extra["username"] = str(tokens["username"])
    if tokens.get("id_token"):
        extra["id_token"] = str(tokens["id_token"])
    metadata: dict[str, str] = {
        "storage_entry_key": account,
        "principal": str(parsed.get("principal") or ""),
        "clio_id": str(parsed.get("clio_id") or ""),
        "host_id": str(parsed.get("host_id") or ""),
        "root": str(parsed.get("root") or ""),
        "mode": str(parsed.get("mode") or ""),
        "invalid": "true" if parsed.get("invalid") else "false",
    }
    return Credential(
        id=f"{prov}/{account}",
        provider=prov,
        kind=kind,
        account=account,
        secret=Bearer(token=tok, extra=extra),
        renewal=renewal,
        upkeep=Upkeep.ITSELF if renewal is not None else Upkeep.NOTHING,
        expires_at=exp,
        origin=SignedInOrigin(),
        rejected_at=now if parsed.get("invalid") else None,
        updated_at=now,
        scopes=scopes,
        metadata=metadata,
    )


@dataclass
class MigrationReport:
    """Summary of one-time migration into the token vault."""

    already_migrated: bool = False
    migrated_credentials: list[str] = field(default_factory=list)
    migrated_named_secrets: list[str] = field(default_factory=list)
    retired_codex_keys: list[str] = field(default_factory=list)
    preserved_storage_bindings: list[str] = field(default_factory=list)
    skipped_keys: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "already_migrated": self.already_migrated,
            "migrated_credentials": list(self.migrated_credentials),
            "migrated_named_secrets": list(self.migrated_named_secrets),
            "retired_codex_keys": list(self.retired_codex_keys),
            "preserved_storage_bindings": list(self.preserved_storage_bindings),
            "skipped_keys": list(self.skipped_keys),
            "errors": list(self.errors),
        }


def _parse_timestamp(value: Any) -> datetime | None:
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(float(value), tz=UTC)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.isdigit():
            return datetime.fromtimestamp(float(int(text)), tz=UTC)
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
        except ValueError:
            return None
    return None


def _is_legacy_codex_payload(data: dict[str, Any]) -> bool:
    client_id = str(data.get("client_id") or "").strip()
    if client_id == LEGACY_CODEX_CLIENT_ID:
        return True
    for field_name in ("token_endpoint", "issuer", "api_base", "base_url", "backend_url"):
        val = str(data.get(field_name) or "").lower()
        if "chatgpt.com" in val:
            return True
    # Legacy Codex CLI tokens without ChatGPT plan issued_client_id / resource.invoke scope
    if not data.get("issued_client_id") and "resource.invoke" not in str(data.get("scope") or ""):
        return True
    return False


def _load_json_dict(text: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _convert_scope_entry(
    scope_key: str,
    raw_value: str,
    *,
    now: datetime,
) -> tuple[list[Credential], list[str], dict[str, Any] | None, bool]:
    """Convert one legacy scope key/value into vault credentials, codex retirements, or bindings.

    Returns ``(credentials, retired_keys, storage_binding_record, store_as_named_secret)``.
    """
    if scope_key.startswith("provider-key/"):
        provider = scope_key.split("/", 1)[1].strip().lower()
        if not provider or not raw_value.strip():
            return [], [], None, False
        key_val = raw_value.strip()
        parsed = _load_json_dict(raw_value)
        if parsed and isinstance(parsed.get("api_key"), str) and parsed["api_key"].strip():
            key_val = parsed["api_key"].strip()
        cred = Credential(
            id=f"{provider}/default",
            provider=provider,
            kind="api_key",
            account="default",
            secret=ApiKey(key=key_val),
            upkeep=Upkeep.NOTHING,
            origin=SignedInOrigin(),
            updated_at=now,
        )
        return [cred], [], None, False

    if scope_key.startswith("provider-oauth/codex/"):
        parsed = _load_json_dict(raw_value) or {}
        if _is_legacy_codex_payload(parsed):
            return [], [scope_key], None, False
        access_token = str(parsed.get("access_token") or "").strip()
        if not access_token:
            return [], [scope_key], None, False
        account = (
            str(parsed.get("account") or parsed.get("email") or "default").strip() or "default"
        )
        refresh_token = str(parsed.get("refresh_token") or "").strip()
        client_id = str(parsed.get("issued_client_id") or parsed.get("client_id") or "").strip()
        renewal = (
            Renewal(
                refresh_token=refresh_token,
                token_endpoint=str(
                    parsed.get("token_endpoint")
                    or "https://auth.openai.com/api/accounts/oauth/token"
                ),
                client_id=client_id or "dynamic_agent_client",
                single_use=True,
                renew_margin_s=600,
                renewer="codex_oauth",
            )
            if refresh_token
            else None
        )
        extra = {}
        if isinstance(parsed.get("id_token"), str) and parsed["id_token"].strip():
            extra["id_token"] = parsed["id_token"].strip()
        cred = Credential(
            id=f"codex/{account}",
            provider="codex",
            kind="chatgpt_plan",
            account=account,
            secret=Bearer(token=access_token, extra=extra),
            renewal=renewal,
            upkeep=Upkeep.ITSELF if renewal is not None else Upkeep.NOTHING,
            expires_at=_parse_timestamp(parsed.get("expires_at")),
            origin=SignedInOrigin(),
            updated_at=now,
            metadata={"issued_client_id": client_id} if client_id else {},
        )
        return [cred], [], None, False

    if scope_key.startswith("provider-oauth/argonne/"):
        parsed = _load_json_dict(raw_value) or {}
        rs_map = (
            parsed.get("by_resource_server")
            if isinstance(parsed.get("by_resource_server"), dict)
            else parsed
        )
        target_item: dict[str, Any] = {}
        resource: str | None = None
        if isinstance(rs_map, dict) and not parsed.get("access_token"):
            cand = rs_map.get(_ALCF_GATEWAY_RESOURCE)
            if isinstance(cand, dict) and cand.get("access_token"):
                target_item = cand
                resource = _ALCF_GATEWAY_RESOURCE
            else:
                for rs_key, rs_val in rs_map.items():
                    if isinstance(rs_val, dict) and rs_val.get("access_token"):
                        target_item = rs_val
                        resource = str(rs_key)
                        break
        source_dict = target_item if target_item else parsed
        access_token = str(source_dict.get("access_token") or ("" if parsed else raw_value)).strip()
        if not access_token:
            return [], [], None, False
        account = scope_key.split("/", 2)[2].strip() if scope_key.count("/") >= 2 else "default"
        account = account or "default"
        refresh_token = str(source_dict.get("refresh_token") or "").strip()
        created = _parse_timestamp(source_dict.get("created_at") or parsed.get("created_at")) or now
        renewal = (
            Renewal(
                refresh_token=refresh_token,
                token_endpoint=str(
                    source_dict.get("token_endpoint")
                    or parsed.get("token_endpoint")
                    or "https://auth.globus.org/v2/oauth2/token"
                ),
                client_id=str(
                    source_dict.get("client_id") or parsed.get("client_id") or _ALCF_AUTH_CLIENT_ID
                ),
                client_secret=(
                    str(source_dict["client_secret"])
                    if source_dict.get("client_secret")
                    else (str(parsed["client_secret"]) if parsed.get("client_secret") else None)
                ),
                single_use=False,
                renew_margin_s=7200,
                renewer="globus_oauth",
            )
            if refresh_token
            else None
        )
        cred = Credential(
            id=f"argonne/{account}",
            provider="argonne",
            kind="globus_oauth",
            account=account,
            resource=resource,
            secret=Bearer(token=access_token),
            renewal=renewal,
            upkeep=Upkeep.ITSELF if renewal is not None else Upkeep.NOTHING,
            expires_at=_parse_timestamp(
                source_dict.get("expires_at_seconds") or source_dict.get("expires_at")
            ),
            renew_until=created + timedelta(days=30),
            origin=SignedInOrigin(),
            updated_at=now,
        )
        return [cred], [], None, False

    if scope_key.startswith("storage-binding/"):
        parsed = _load_json_dict(raw_value)
        if parsed is not None:
            return [], [], {scope_key: parsed}, False
        return [], [], {scope_key: {"raw": raw_value}}, False

    if scope_key.startswith("storage-oauth/globus/"):
        parsed = _load_json_dict(raw_value) or {}
        account = scope_key.split("/", 2)[2].strip() or "default"
        envelope_cred = _storage_envelope_credential("globus", account, parsed, now=now)
        if envelope_cred is not None:
            return [envelope_cred], [], None, False
        by_rs = parsed.get("by_resource_server") or parsed.get("tokens")
        creds: list[Credential] = []
        if isinstance(by_rs, dict):
            for rs, item in by_rs.items():
                if not isinstance(item, dict):
                    continue
                tok = str(item.get("access_token") or "").strip()
                if not tok:
                    continue
                rt = str(item.get("refresh_token") or "").strip()
                renewal = (
                    Renewal(
                        refresh_token=rt,
                        token_endpoint=str(
                            item.get("token_endpoint")
                            or parsed.get("token_endpoint")
                            or "https://auth.globus.org/v2/oauth2/token"
                        ),
                        client_id=str(
                            item.get("client_id")
                            or parsed.get("client_id")
                            or _DEFAULT_STORAGE_OAUTH["globus"][1]
                        ),
                        single_use=False,
                        renew_margin_s=900,
                        renewer="globus_oauth",
                    )
                    if rt
                    else None
                )
                creds.append(
                    Credential(
                        id=f"globus/{account}/{rs}",
                        provider="globus",
                        kind="oauth",
                        account=account,
                        resource=str(rs),
                        secret=Bearer(token=tok),
                        renewal=renewal,
                        upkeep=Upkeep.ITSELF if renewal is not None else Upkeep.NOTHING,
                        expires_at=_parse_timestamp(
                            item.get("expires_at_seconds") or item.get("expires_at")
                        ),
                        origin=SignedInOrigin(),
                        updated_at=now,
                    )
                )
            if creds:
                return creds, [], None, False
        tok = str(parsed.get("access_token") or "").strip()
        if tok:
            rt = str(parsed.get("refresh_token") or "").strip()
            renewal = (
                Renewal(
                    refresh_token=rt,
                    token_endpoint=str(
                        parsed.get("token_endpoint") or "https://auth.globus.org/v2/oauth2/token"
                    ),
                    client_id=str(parsed.get("client_id") or _DEFAULT_STORAGE_OAUTH["globus"][1]),
                    single_use=False,
                    renew_margin_s=900,
                    renewer="globus_oauth",
                )
                if rt
                else None
            )
            return (
                [
                    Credential(
                        id=f"globus/{account}",
                        provider="globus",
                        kind="oauth",
                        account=account,
                        secret=Bearer(token=tok),
                        renewal=renewal,
                        upkeep=Upkeep.ITSELF if renewal is not None else Upkeep.NOTHING,
                        expires_at=_parse_timestamp(parsed.get("expires_at")),
                        origin=SignedInOrigin(),
                        updated_at=now,
                    )
                ],
                [],
                None,
                False,
            )
        return [], [], None, False

    if scope_key.startswith("storage-oauth/"):
        parts = scope_key.split("/", 2)
        if len(parts) < 3:
            return [], [], None, True
        raw_prov = parts[1].strip().lower()
        prov = "gdrive" if raw_prov == "google_drive" else raw_prov
        account = parts[2].strip() or "default"
        parsed = _load_json_dict(raw_value) or {}
        envelope_cred = _storage_envelope_credential(prov, account, parsed, now=now)
        if envelope_cred is not None:
            return [envelope_cred], [], None, False

        if prov == "s3" and parsed.get("access_key_id") and parsed.get("secret_access_key"):
            cred = Credential(
                id=f"s3/{account}",
                provider="s3",
                kind="key_pair",
                account=account,
                secret=KeyPair(
                    access_key_id=str(parsed["access_key_id"]),
                    secret_access_key=str(parsed["secret_access_key"]),
                    session_token=(
                        str(parsed["session_token"]) if parsed.get("session_token") else None
                    ),
                    region=(str(parsed["region"]) if parsed.get("region") else None),
                    endpoint_url=(
                        str(parsed["endpoint_url"]) if parsed.get("endpoint_url") else None
                    ),
                ),
                upkeep=Upkeep.NOTHING,
                origin=SignedInOrigin(),
                updated_at=now,
                metadata={
                    name: str(parsed[name])
                    for name in ("principal", "clio_id", "host_id", "provider", "root", "mode")
                    if parsed.get(name)
                },
            )
            return [cred], [], None, False

        if prov == "sftp" and parsed.get("username") and parsed.get("password"):
            cred = Credential(
                id=f"sftp/{account}",
                provider="sftp",
                kind="password",
                account=account,
                secret=Password(
                    username=str(parsed["username"]),
                    password=str(parsed["password"]),
                    host=(str(parsed["host"]) if parsed.get("host") else None),
                    port=(int(parsed["port"]) if parsed.get("port") else None),
                ),
                upkeep=Upkeep.NOTHING,
                origin=SignedInOrigin(),
                updated_at=now,
            )
            return [cred], [], None, False

        tok = str(parsed.get("access_token") or parsed.get("token") or raw_value).strip()
        if not tok:
            return [], [], None, False
        rt = str(parsed.get("refresh_token") or "").strip()
        kind = "oauth"
        if prov == "github":
            kind = "github_app" if rt else "pat"
        renewal = (
            Renewal(
                refresh_token=rt,
                token_endpoint=str(parsed.get("token_endpoint") or ""),
                client_id=str(parsed.get("client_id") or prov),
                client_secret=(
                    str(parsed["client_secret"]) if parsed.get("client_secret") else None
                ),
                single_use=(prov in {"github", "box", "ndp", "onedrive"}),
                refresh_ends_old_secret=(prov == "github"),
                renewer=("github_app_oauth" if prov == "github" else "oauth_refresh"),
            )
            if rt and str(parsed.get("token_endpoint") or "").strip()
            else None
        )
        cred = Credential(
            id=f"{prov}/{account}",
            provider=prov,
            kind=kind,
            account=account,
            secret=Bearer(token=tok),
            renewal=renewal,
            upkeep=Upkeep.ITSELF if renewal is not None else Upkeep.NOTHING,
            expires_at=_parse_timestamp(parsed.get("expires_at")),
            origin=SignedInOrigin(),
            updated_at=now,
        )
        return [cred], [], None, False

    if scope_key.startswith("mcp-oauth/"):
        account = scope_key.split("/", 1)[1].strip() or "default"
        parsed = _load_json_dict(raw_value) or {}
        tok = str(parsed.get("access_token") or raw_value).strip()
        if not tok:
            return [], [], None, False
        rt = str(parsed.get("refresh_token") or "").strip()
        endpoint = str(parsed.get("token_endpoint") or "").strip()
        renewal = (
            Renewal(
                refresh_token=rt,
                token_endpoint=endpoint,
                client_id=str(parsed.get("client_id") or "mcp"),
                client_secret=(
                    str(parsed["client_secret"]) if parsed.get("client_secret") else None
                ),
                single_use=True,
                renewer="oauth_refresh",
            )
            if rt and endpoint
            else None
        )
        cred = Credential(
            id=f"mcp/{account}",
            provider="mcp",
            kind="oauth",
            account=account,
            secret=Bearer(token=tok),
            renewal=renewal,
            upkeep=Upkeep.ITSELF if renewal is not None else Upkeep.NOTHING,
            expires_at=_parse_timestamp(parsed.get("expires_at")),
            origin=SignedInOrigin(),
            updated_at=now,
        )
        return [cred], [], None, False

    return [], [], None, True


def _read_envelope(path: Path, schema: str) -> dict[str, Any] | None:
    """Return the ``entries`` of a 0.9.x owner-only JSON store, or ``None`` if it is not one."""
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("schema") != schema:
        return None
    found = raw.get("entries")
    return found if isinstance(found, dict) else None


def _collect_envelope_stores(sdir: Path, entries: dict[str, str], legacy_files: list[Path]) -> None:
    """Gather the 0.9.x API-key, Codex and storage-account stores kept in ``storage-auth``."""
    api_keys_path = sdir / "provider_api_keys.json"
    api_keys = _read_envelope(api_keys_path, "clio-agent.provider-api-keys.v1")
    if api_keys is not None:
        for prov, item in api_keys.items():
            key = item.get("api_key") if isinstance(item, dict) else item
            if isinstance(prov, str) and prov.strip() and isinstance(key, str) and key.strip():
                entries.setdefault(f"provider-key/{prov.strip().lower()}", key.strip())
        legacy_files.append(api_keys_path)

    codex_path = sdir / "codex_credential.json"
    codex = _read_envelope(codex_path, "clio-agent.codex-credential.v1")
    if codex is not None:
        for name, item in codex.items():
            if not isinstance(name, str) or not isinstance(item, dict):
                continue
            expires_ms = item.get("expires_at_ms")
            payload = {
                "access_token": item.get("access") or item.get("access_token"),
                "refresh_token": item.get("refresh") or item.get("refresh_token"),
                "account": item.get("account_id") or name,
                "expires_at": (
                    float(expires_ms) / 1000 if isinstance(expires_ms, (int, float)) else None
                ),
            }
            entries.setdefault(f"provider-oauth/codex/{name}", json.dumps(payload))
        legacy_files.append(codex_path)

    storage_path = sdir / "credentials.json"
    storage = _read_envelope(storage_path, "clio-agent.storage-credentials.v1")
    if storage is not None:
        for key, item in storage.items():
            if not isinstance(key, str) or not isinstance(item, dict):
                continue
            prov = str(item.get("provider") or "").strip().lower()
            if key.startswith(_S3_KEYS_PREFIX):
                entries.setdefault(
                    f"storage-oauth/s3/{key[len(_S3_KEYS_PREFIX) :]}", json.dumps(item)
                )
            elif item.get("kind") == "account" and prov:
                entries.setdefault(f"storage-oauth/{prov}/{key}", json.dumps(item))
            elif isinstance(item.get("tokens"), dict) and prov:
                # A source login saved before accounts existed: split it into an account and
                # a binding to that account, as StorageAuth itself does on read.
                account_id = "account_" + hashlib.sha256(key.encode()).hexdigest()
                account = {
                    name: item.get(name)
                    for name in ("principal", "clio_id", "host_id", "provider", "mode")
                }
                account.update(kind="account", tokens=item["tokens"])
                entries.setdefault(f"storage-oauth/{prov}/{account_id}", json.dumps(account))
                binding = {name: value for name, value in item.items() if name != "tokens"}
                binding["account_id"] = account_id
                entries.setdefault(f"storage-binding/{key}", json.dumps(binding))
            else:
                entries.setdefault(f"storage-binding/{key}", json.dumps(item))
        legacy_files.append(storage_path)


def _legacy_mcp_connection(key: str) -> tuple[str, str]:
    """The server URL and saved connection name behind a 0.9.x MCP token store key."""
    if key.startswith("["):
        try:
            parsed = json.loads(key)
        except ValueError:
            parsed = None
        if (
            isinstance(parsed, list)
            and len(parsed) == 2
            and isinstance(parsed[0], str)
            and isinstance(parsed[1], str | None)
        ):
            return parsed[0], parsed[1] or ""
    return key, ""


def _migrate_mcp_token_store(
    vault: Vault, path: Path, report: MigrationReport, *, now: datetime
) -> bool:
    """Move a 0.9.x ``mcp_oauth_tokens.json`` into the vault; ``True`` when it may be removed.

    Each connection keeps its sign-in (tokens, expiry, authorization context, registered
    client) and the secrets the person typed for it, under the same vault keys the MCP token
    storage reads, so MCP servers stay signed in across the upgrade.
    """
    entries = _read_envelope(path, _MCP_TOKENS_SCHEMA)
    if entries is None:
        return False
    complete = True
    for key, item in sorted(entries.items()):
        if not isinstance(key, str) or not isinstance(item, dict):
            continue
        server_url, connection_id = _legacy_mcp_connection(key)
        account = mcp_account_key(server_url, connection_id)
        meta: dict[str, Any] = {}
        tokens = item.get("tokens")
        if not (isinstance(tokens, dict) and str(tokens.get("access_token") or "").strip()):
            tokens = None
        if tokens is not None:
            meta["tokens"] = tokens
            if isinstance(item.get("token_expires_at"), int | float):
                meta["token_expiry"] = float(item["token_expires_at"])
        for name in ("authorization_context", "client_info"):
            if isinstance(item.get(name), dict):
                meta[name] = item[name]
        writes: dict[str, str] = {}
        if meta:
            writes[mcp_meta_key(account)] = json.dumps(meta, separators=(",", ":"))
        raw_secrets = item.get("secrets")
        secrets = (
            {str(k): str(v) for k, v in raw_secrets.items() if v}
            if isinstance(raw_secrets, dict)
            else {}
        )
        for name, value in secrets.items():
            writes[mcp_secret_item_key(account, name)] = value
        if secrets:
            writes[mcp_secret_index_key(account)] = json.dumps(sorted(secrets))
        for name, value in writes.items():
            vault.set_secret(name, value)
            if vault.secret(name) == value:
                report.migrated_named_secrets.append(name)
            else:
                report.errors.append(f"Named secret read-back failed for {name}")
                complete = False
        if tokens is not None:
            expiry = meta.get("token_expiry")
            cred = mcp_credential(
                server_url=server_url,
                connection_id=connection_id,
                meta=meta,
                access_token=str(tokens["access_token"]),
                refresh_token=str(tokens.get("refresh_token") or "") or None,
                scope=str(tokens.get("scope") or "") or None,
                expires_at=datetime.fromtimestamp(expiry, tz=UTC) if expiry else None,
                now=now,
            )
            vault.put(cred)
            raw_back = vault.store.get_entry_raw(cred.id)
            if raw_back is None or (
                Credential.model_validate_json(raw_back).secret_values() != cred.secret_values()
            ):
                report.errors.append(f"Read-back verification failed for {cred.id}")
                complete = False
            else:
                report.migrated_credentials.append(cred.id)
    return complete


def _collect_legacy_entries(
    vault: Vault,
    config_dir: Path,
) -> tuple[dict[str, str], list[Path], list[str]]:
    """Gather all legacy scope entries from v1 index, vault.v2.json, keyring, encrypted store, and pre-v2 JSON files."""
    entries: dict[str, str] = {}
    legacy_files: list[Path] = []
    legacy_store_keys: list[str] = []

    legacy_store_dirs = [vault.directory]
    storage_auth_dir = config_dir / "storage-auth"
    if storage_auth_dir != vault.directory:
        legacy_store_dirs.append(storage_auth_dir)

    # 1. Legacy index.json ({"version": 1, "keys": [...]} OR {"schema": "clio.secret_index/v1", "entries": {...}})
    v1_keys: list[str] = []
    seen_v1_keys: set[str] = set()
    for sdir in legacy_store_dirs:
        index_path = sdir / "index.json"
        if not index_path.is_file():
            continue
        try:
            raw_idx = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(raw_idx, dict):
            continue
        if raw_idx.get("version") == 1 and isinstance(raw_idx.get("keys"), list):
            for k in raw_idx["keys"]:
                if isinstance(k, str) and k not in seen_v1_keys:
                    seen_v1_keys.add(k)
                    v1_keys.append(k)
        raw_idx_entries = raw_idx.get("entries")
        if isinstance(raw_idx_entries, dict):
            for k, meta in raw_idx_entries.items():
                if not isinstance(k, str):
                    continue
                if k not in seen_v1_keys:
                    seen_v1_keys.add(k)
                    v1_keys.append(k)
                if k.startswith("storage-binding/") and isinstance(meta, dict):
                    extra = meta.get("extra")
                    binding_payload = dict(extra) if isinstance(extra, dict) else {}
                    if meta.get("provider") and "provider" not in binding_payload:
                        binding_payload["provider"] = meta["provider"]
                    if meta.get("account_id") and "account_id" not in binding_payload:
                        binding_payload["account_id"] = meta["account_id"]
                    entries.setdefault(k, json.dumps(binding_payload))

    # 2. Legacy vault.v2.json (OwnerOnlyFileBackend) and storage-auth/accounts.json
    for sdir in legacy_store_dirs:
        _collect_envelope_stores(sdir, entries, legacy_files)
        v2_json = sdir / "vault.v2.json"
        if v2_json.is_file():
            try:
                raw_v2 = json.loads(v2_json.read_text(encoding="utf-8"))
                if isinstance(raw_v2, dict):
                    raw_entries = (
                        raw_v2.get("entries") if isinstance(raw_v2.get("entries"), dict) else raw_v2
                    )
                    if isinstance(raw_entries, dict):
                        for k, v in raw_entries.items():
                            if isinstance(k, str) and isinstance(v, str):
                                entries.setdefault(k, v)
                        legacy_files.append(v2_json)
            except (OSError, ValueError):
                pass

        accounts_json = sdir / "accounts.json"
        if accounts_json.is_file():
            try:
                raw_acc = json.loads(accounts_json.read_text(encoding="utf-8"))
                if isinstance(raw_acc, dict):
                    acc_map = (
                        raw_acc.get("entries")
                        if isinstance(raw_acc.get("entries"), dict)
                        else raw_acc
                    )
                    if isinstance(acc_map, dict):
                        for key, item in acc_map.items():
                            if not isinstance(key, str) or not isinstance(item, dict):
                                continue
                            if key.startswith("source_") or item.get("kind") == "binding":
                                entries.setdefault(f"storage-binding/{key}", json.dumps(item))
                            else:
                                prov = str(item.get("provider") or "github").strip().lower()
                                entries.setdefault(
                                    f"storage-oauth/{prov}/{key}",
                                    json.dumps(
                                        item.get("tokens")
                                        if isinstance(item.get("tokens"), dict)
                                        else item
                                    ),
                                )
                        legacy_files.append(accounts_json)
            except (OSError, ValueError):
                pass

    # 3. Legacy raw keys in OSKeyringStore or EncryptedFileStore
    store = vault.store
    if isinstance(store, OSKeyringStore):
        for k in v1_keys:
            if k in entries:
                continue
            val = store.get_legacy_raw(k)
            if val is not None:
                entries[k] = val
                legacy_store_keys.append(k)
    elif isinstance(store, EncryptedFileStore) and not store.is_locked:
        for k in store.list_legacy_keys():
            if k in entries:
                continue
            val = store.get_legacy_raw(k)
            if val is not None:
                entries[k] = val
                legacy_store_keys.append(k)

    # 4. Pre-v2 JSON files in config_dir and vault.directory
    search_dirs = [config_dir, vault.directory]
    for base in search_dirs:
        if not base.is_dir():
            continue
        pkeys = base / "provider-api-keys.json"
        if pkeys.is_file():
            try:
                raw = json.loads(pkeys.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for prov, val in raw.items():
                        if isinstance(prov, str) and isinstance(val, str) and val.strip():
                            entries.setdefault(f"provider-key/{prov}", val.strip())
                    legacy_files.append(pkeys)
            except (OSError, ValueError):
                pass

        argonne = base / "argonne-tokens.json"
        if argonne.is_file():
            try:
                text = argonne.read_text(encoding="utf-8")
                if text.strip():
                    entries.setdefault("provider-oauth/argonne/default", text)
                    legacy_files.append(argonne)
            except OSError:
                pass

        mcp_oauth = base / "mcp-oauth-tokens.json"
        if mcp_oauth.is_file():
            try:
                raw = json.loads(mcp_oauth.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for name, val in raw.items():
                        if isinstance(name, str):
                            entries.setdefault(
                                f"mcp-oauth/{name}",
                                json.dumps(val) if not isinstance(val, str) else val,
                            )
                    legacy_files.append(mcp_oauth)
            except (OSError, ValueError):
                pass

        storage_creds = base / "storage-credentials.json"
        if storage_creds.is_file():
            try:
                raw = json.loads(storage_creds.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for prov, val in raw.items():
                        if isinstance(prov, str):
                            entries.setdefault(
                                f"storage-oauth/{prov}/default",
                                json.dumps(val) if not isinstance(val, str) else val,
                            )
                    legacy_files.append(storage_creds)
            except (OSError, ValueError):
                pass

    return entries, legacy_files, legacy_store_keys


def migrate_to_vault(
    vault: Vault,
    *,
    config_dir: Path | None = None,
    force: bool = False,
    delete_legacy: bool = True,
) -> MigrationReport:
    """Perform one-time idempotent migration of legacy secrets into ``vault``."""
    receipt_path = vault.directory / VAULT_MIGRATION_RECEIPT
    lock = FileLock(str(vault.directory / ".vault-migrate.lock"))
    with lock:
        if receipt_path.is_file() and not force:
            return MigrationReport(already_migrated=True)

        report = MigrationReport()
        # A home vault's legacy secrets are those of the home it belongs to, which
        # ``CLIO_HOME_VAULT_DIR`` may put outside this process's own home.
        own = vault.identity.role == "home"
        cfg = config_dir or (default_home_vault_dir().parent if own else default_user_config_dir())
        now = datetime.now(UTC)

        legacy_entries, legacy_files, legacy_store_keys = _collect_legacy_entries(vault, cfg)
        bindings_to_preserve: dict[str, Any] = {}
        verified_keys: set[str] = set()

        for scope_key, raw_val in sorted(legacy_entries.items()):
            try:
                creds, retired, binding, as_named = _convert_scope_entry(
                    scope_key, raw_val, now=now
                )
            except Exception as exc:
                report.errors.append(f"{scope_key}: {exc}")
                continue

            if retired:
                report.retired_codex_keys.extend(retired)
                verified_keys.add(scope_key)
                continue

            if binding is not None:
                bindings_to_preserve.update(binding)
                report.preserved_storage_bindings.append(scope_key)
                verified_keys.add(scope_key)
                continue

            if creds:
                all_verified = True
                for cred in creds:
                    vault.put(cred)
                    # Byte-verify read-back before permitting deletion of legacy source.
                    raw_back = vault.store.get_entry_raw(cred.id)
                    if raw_back is None:
                        all_verified = False
                        report.errors.append(f"Read-back verification failed for {cred.id}")
                        break
                    reloaded = Credential.model_validate_json(raw_back)
                    if reloaded.secret_values() != cred.secret_values():
                        all_verified = False
                        report.errors.append(f"Secret mismatch after write for {cred.id}")
                        break
                    report.migrated_credentials.append(cred.id)
                if all_verified:
                    verified_keys.add(scope_key)
                continue

            if as_named:
                vault.set_secret(scope_key, raw_val)
                if vault.secret(scope_key) == raw_val:
                    report.migrated_named_secrets.append(scope_key)
                    verified_keys.add(scope_key)
                else:
                    report.errors.append(f"Named secret read-back failed for {scope_key}")
            else:
                report.skipped_keys.append(scope_key)

        mcp_dirs = [vault.directory, cfg / "storage-auth"]
        for store_dir in dict.fromkeys(mcp_dirs):
            mcp_path = store_dir / _MCP_TOKENS_FILE
            if _migrate_mcp_token_store(vault, mcp_path, report, now=now):
                legacy_files.append(mcp_path)

        if bindings_to_preserve:
            bindings_path = vault.directory / STORAGE_BINDINGS_FILE
            existing_bindings: dict[str, Any] = {}
            if bindings_path.is_file():
                try:
                    loaded = json.loads(bindings_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        existing_bindings.update(loaded)
                except (OSError, ValueError):
                    pass
            existing_bindings.update(bindings_to_preserve)
            atomic_write_text(
                bindings_path,
                json.dumps(existing_bindings, indent=2, sort_keys=True),
            )

        # Clean up legacy keys/files ONLY when requested and migration completed without errors.
        if delete_legacy and not report.errors:
            store = vault.store
            if isinstance(store, (OSKeyringStore, EncryptedFileStore)):
                for key in legacy_store_keys:
                    if key in verified_keys:
                        try:
                            store.delete_legacy_raw(key)
                        except Exception:
                            logger.debug("Could not delete legacy key %s", key, exc_info=True)
            for path in legacy_files:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    logger.debug("Could not remove legacy file %s: %s", path, exc)

        receipt = {
            "schema": "clio.vault.migration_receipt/v1",
            "migrated_at": format_utc_iso(now),
            "codex_retired_for_chatgpt_plan": bool(report.retired_codex_keys),
            **report.to_dict(),
        }
        if not report.errors:
            atomic_write_text(receipt_path, json.dumps(receipt, indent=2, sort_keys=True))
        return report
