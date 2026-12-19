"""Deterministic, byte-verified migration from legacy plaintext secret stores.

Migration invariants (Section 2.6):
1. Acquire ``<secret_dir>/.migration.lock`` (cross-process ``filelock``).
2. Fail closed when posture is ``policy_blocked`` (never migrate into plaintext
   and never serve legacy plaintext JSON). Defer cleanly when ``encrypted_file``
   is locked (never delete legacy files before read-back verification).
3. For every migrated secret, write into ``SecretStore``, read back, and compare
   byte-for-byte before unlinking/rewriting the legacy source file.
4. Write non-secret ``<secret_dir>/migration_receipt.json`` before deleting any
   legacy plaintext file, and never leave ``.bak`` plaintext copies behind.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from filelock import FileLock

from clio_agent.secrets.protocol import SecretStore
from clio_agent.secrets.windows_acl import (
    ensure_private_dir,
    read_private_text,
    write_private_text,
)

logger = logging.getLogger(__name__)

__all__ = [
    "ARGONNE_AUTH_CLIENT_ID",
    "ARGONNE_APP_NAME",
    "MCP_SERVER_SECRETS_ENTRY",
    "MIGRATION_RECEIPT_FILENAME",
    "NON_SECRET_HTTP_HEADERS",
    "MigrationReport",
    "migrate_legacy_secrets",
]

MIGRATION_RECEIPT_FILENAME = "migration_receipt.json"
MCP_SERVER_SECRETS_ENTRY = "clio-server-secrets"
ARGONNE_AUTH_CLIENT_ID = "58fdd3bc-e1c3-4ce5-80ea-8d6b87cfb944"
ARGONNE_APP_NAME = "alcf_agentics_workflow"

NON_SECRET_HTTP_HEADERS = frozenset({"accept", "content-type", "user-agent"})
_SECRET_REF_RE = re.compile(r"^\$\{secret\.[A-Za-z0-9._-]+\}$")
_SAFE_KEY_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass
class MigrationReport:
    """Structured summary of one startup migration pass (strictly zero secret values)."""

    status: str  # "migrated" | "nothing_to_migrate" | "policy_blocked" | "vault_locked" | "error"
    backend: str
    home_scope: str
    migrated_counts: dict[str, int] = field(default_factory=dict)
    removed_files: list[str] = field(default_factory=list)
    rewritten_files: list[str] = field(default_factory=list)
    reason: str = ""

    @property
    def total_migrated(self) -> int:
        return sum(self.migrated_counts.values())


def _write_and_verify(
    store: SecretStore,
    scope_key: str,
    payload: str,
    *,
    metadata: dict[str, Any] | None = None,
) -> None:
    store.set_secret(scope_key, payload, metadata=metadata)
    readback = store.get_secret(scope_key)
    if readback != payload:
        raise RuntimeError(
            f"Secret migration byte-for-byte read-back mismatch for key {scope_key!r}"
        )


def _read_json_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(read_private_text(path))
    except (OSError, ValueError) as exc:
        logger.warning("legacy_secret_file_unreadable path=%s error=%s", path, exc)
        return None
    return data if isinstance(data, dict) else None


def _migrate_storage_credentials(store: SecretStore, path: Path) -> int | None:
    raw = _read_json_file(path)
    if raw is None or raw.get("schema") != "clio-agent.storage-credentials.v1":
        return None
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return None

    count = 0
    for entry_key, entry_val in entries.items():
        if not isinstance(entry_val, dict):
            continue
        key_str = str(entry_key)
        if key_str.startswith("s3-keys:"):
            source_id = key_str[len("s3-keys:") :]
            payload = json.dumps(entry_val, separators=(",", ":"), sort_keys=True)
            _write_and_verify(
                store,
                f"storage-s3/{source_id}",
                payload,
                metadata={
                    "provider": "s3",
                    "source_id": source_id,
                    "export_class": "static_secret",
                    "label": f"S3 ({source_id})",
                },
            )
            count += 1
        elif key_str.startswith("account_"):
            provider = str(entry_val.get("provider") or "unknown")
            tokens_obj = entry_val.get("tokens")
            exp_val = entry_val.get("expires_at")
            if exp_val is None and isinstance(tokens_obj, dict):
                exp_val = tokens_obj.get("expires_at")
            payload = json.dumps(entry_val, separators=(",", ":"), sort_keys=True)
            _write_and_verify(
                store,
                f"storage-oauth/{provider}/{key_str}",
                payload,
                metadata={
                    "provider": provider,
                    "account_id": key_str,
                    "export_class": "access_token_only",
                    "expires_at": exp_val,
                    "scopes": entry_val.get("scopes") or entry_val.get("declared_scopes") or [],
                    "label": f"{provider} ({key_str})",
                    "extra": {
                        "principal": entry_val.get("principal", ""),
                        "clio_id": entry_val.get("clio_id", ""),
                        "host_id": entry_val.get("host_id", ""),
                        "root": entry_val.get("root", ""),
                        "mode": entry_val.get("mode", ""),
                        "saved_at": entry_val.get("saved_at"),
                        "invalid": bool(entry_val.get("invalid", False)),
                    },
                },
            )
            count += 1
        elif (
            "access_token" in entry_val
            or "refresh_token" in entry_val
            or isinstance(entry_val.get("tokens"), dict)
        ):
            provider = str(entry_val.get("provider") or "unknown")
            tokens_obj = entry_val.get("tokens")
            exp_val = entry_val.get("expires_at")
            if exp_val is None and isinstance(tokens_obj, dict):
                exp_val = tokens_obj.get("expires_at")
            payload = json.dumps(entry_val, separators=(",", ":"), sort_keys=True)
            _write_and_verify(
                store,
                f"storage-oauth/{provider}/{key_str}",
                payload,
                metadata={
                    "provider": provider,
                    "source_id": key_str,
                    "export_class": "access_token_only",
                    "expires_at": exp_val,
                    "scopes": entry_val.get("scopes") or [],
                    "label": f"{provider} ({key_str})",
                },
            )
            count += 1
        elif entry_val.get("account_id") or entry_val.get("provider"):
            # Pure source -> account binding (non-secret) goes into index.json only.
            provider = str(entry_val.get("provider") or "")
            store.set_metadata(
                f"storage-binding/{key_str}",
                {
                    "provider": provider,
                    "source_id": key_str,
                    "account_id": str(entry_val.get("account_id") or ""),
                    "extra": {
                        "principal": entry_val.get("principal", ""),
                        "clio_id": entry_val.get("clio_id", ""),
                        "host_id": entry_val.get("host_id", ""),
                        "root": entry_val.get("root", ""),
                        "mode": entry_val.get("mode", ""),
                        "consent_required": bool(entry_val.get("consent_required", False)),
                        "consent_scopes": entry_val.get("consent_scopes") or [],
                        "disconnected": bool(entry_val.get("disconnected", False)),
                    },
                },
            )
    return count


def _migrate_provider_api_keys(store: SecretStore, path: Path) -> int | None:
    raw = _read_json_file(path)
    if raw is None or raw.get("schema") != "clio-agent.provider-api-keys.v1":
        return None
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return None

    count = 0
    for provider_id, entry_val in entries.items():
        if not isinstance(entry_val, dict):
            continue
        api_key = entry_val.get("api_key")
        if not isinstance(api_key, str) or not api_key:
            continue
        _write_and_verify(
            store,
            f"provider-key/{provider_id}",
            api_key,
            metadata={
                "provider": str(provider_id),
                "export_class": "static_secret",
                "label": f"Provider API key ({provider_id})",
            },
        )
        count += 1
    return count


def _migrate_codex_credential(store: SecretStore, path: Path) -> int | None:
    raw = _read_json_file(path)
    if raw is None or raw.get("schema") != "clio-agent.codex-credential.v1":
        return None
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return None
    cred = entries.get("default")
    if not isinstance(cred, dict):
        return 0
    payload = json.dumps(cred, separators=(",", ":"), sort_keys=True)
    _write_and_verify(
        store,
        "provider-oauth/codex/default",
        payload,
        metadata={
            "provider": "codex",
            "account_id": str(cred.get("account_id") or ""),
            "export_class": "access_token_only",
            "expires_at": (
                float(cred["expires_at_ms"]) / 1000.0
                if isinstance(cred.get("expires_at_ms"), (int, float))
                else cred.get("expires_at")
            ),
            "label": "Codex OAuth",
        },
    )
    return 1


def _migrate_mcp_oauth_tokens(store: SecretStore, path: Path) -> int | None:
    raw = _read_json_file(path)
    if raw is None or raw.get("schema") != "clio-agent.mcp-oauth-tokens.v1":
        return None
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return None

    count = 0
    for entry_key, entry_val in entries.items():
        if not isinstance(entry_val, dict):
            continue
        key_str = str(entry_key)
        if key_str == MCP_SERVER_SECRETS_ENTRY:
            for secret_name, secret_val in entry_val.items():
                if not isinstance(secret_val, str) or not secret_val:
                    continue
                _write_and_verify(
                    store,
                    f"mcp-secret/{secret_name}",
                    secret_val,
                    metadata={
                        "provider": "mcp",
                        "export_class": "static_secret",
                        "label": f"MCP secret ({secret_name})",
                    },
                )
                count += 1
            continue

        # DurableFileTokenStorage("clio-server-secrets", connection_id=server) encodes
        # entry keys as JSON `["clio-server-secrets", "<server>"]` with `secrets: {...}`.
        parsed_key: Any = None
        if key_str.startswith("["):
            try:
                parsed_key = json.loads(key_str)
            except ValueError:
                parsed_key = None
        if (
            isinstance(parsed_key, list)
            and len(parsed_key) == 2
            and parsed_key[0] == MCP_SERVER_SECRETS_ENTRY
        ):
            server_name = str(parsed_key[1])
            sec_map = entry_val.get("secrets")
            if isinstance(sec_map, dict):
                for secret_name, secret_val in sec_map.items():
                    if not isinstance(secret_val, str) or not secret_val:
                        continue
                    _write_and_verify(
                        store,
                        f"mcp-secret/{server_name}/{secret_name}",
                        secret_val,
                        metadata={
                            "provider": "mcp",
                            "source_id": server_name,
                            "export_class": "static_secret",
                            "label": f"MCP secret ({server_name}/{secret_name})",
                        },
                    )
                    count += 1
            continue

        sec_map = entry_val.get("secrets")
        if isinstance(sec_map, dict):
            for secret_name, secret_val in sec_map.items():
                if not isinstance(secret_val, str) or not secret_val:
                    continue
                _write_and_verify(
                    store,
                    f"mcp-secret/{key_str}/{secret_name}",
                    secret_val,
                    metadata={
                        "provider": "mcp",
                        "source_id": key_str,
                        "export_class": "static_secret",
                        "label": f"MCP secret ({key_str}/{secret_name})",
                    },
                )
                count += 1

        tokens = entry_val.get("tokens")
        if tokens is not None:
            token_blob = dict(entry_val)
            token_blob.pop("client_info", None)
            token_blob.pop("secrets", None)
            payload = json.dumps(token_blob, separators=(",", ":"), sort_keys=True)
            _write_and_verify(
                store,
                f"mcp-oauth/{key_str}/tokens",
                payload,
                metadata={
                    "provider": "mcp",
                    "export_class": "access_token_only",
                    "expires_at": entry_val.get("token_expires_at"),
                    "label": f"MCP OAuth tokens ({key_str})",
                },
            )
            count += 1

        client_info = entry_val.get("client_info")
        if client_info is not None:
            payload = json.dumps(client_info, separators=(",", ":"), sort_keys=True)
            _write_and_verify(
                store,
                f"mcp-oauth/{key_str}/client",
                payload,
                metadata={
                    "provider": "mcp",
                    "export_class": "static_secret",
                    "label": f"MCP OAuth client ({key_str})",
                },
            )
            count += 1
    return count


def _migrate_argonne_globus_tokens(store: SecretStore, path: Path) -> int:
    raw = _read_json_file(path)
    if raw is None or not raw:
        return 0
    payload = json.dumps(raw, separators=(",", ":"), sort_keys=True)
    _write_and_verify(
        store,
        "provider-oauth/argonne/default",
        payload,
        metadata={
            "provider": "argonne",
            "export_class": "access_token_only",
            "label": "Argonne / ALCF Globus",
        },
    )
    return 1


def _migrate_config_yaml_bearer(store: SecretStore, config_path: Path) -> tuple[int, bool]:
    if not config_path.is_file():
        return 0, False
    try:
        loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        logger.warning("legacy_config_yaml_unreadable path=%s error=%s", config_path, exc)
        return 0, False
    if not isinstance(loaded, dict):
        return 0, False
    gact = loaded.get("gact")
    if not isinstance(gact, dict):
        return 0, False
    auth = gact.get("auth")
    if not isinstance(auth, dict):
        return 0, False
    bearer = auth.get("bearer_token")
    if not isinstance(bearer, str) or not bearer.strip():
        return 0, False

    _write_and_verify(
        store,
        "gact-auth/bearer_token",
        bearer.strip(),
        metadata={
            "provider": "gact",
            "export_class": "never",
            "label": "GACT HTTP bearer token",
        },
    )
    del auth["bearer_token"]
    if not auth:
        del gact["auth"]
    write_private_text(config_path, yaml.safe_dump(loaded, sort_keys=False))
    return 1, True


def _sanitize_secret_key(server_name: str, header_name: str) -> str:
    raw = f"mcp.{server_name}.header.{header_name}".lower()
    return _SAFE_KEY_RE.sub("_", raw).strip("_")


def _migrate_mcp_yaml_headers(store: SecretStore, mcp_path: Path) -> tuple[int, bool]:
    if not mcp_path.is_file():
        return 0, False
    try:
        loaded = yaml.safe_load(mcp_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        logger.warning("legacy_mcp_yaml_unreadable path=%s error=%s", mcp_path, exc)
        return 0, False
    if not isinstance(loaded, dict):
        return 0, False

    migrated = 0
    changed = False
    for top_key in ("mcp_servers", "servers"):
        servers = loaded.get(top_key)
        if not isinstance(servers, dict):
            continue
        for server_name, server_cfg in servers.items():
            if not isinstance(server_cfg, dict):
                continue
            headers = server_cfg.get("headers")
            if not isinstance(headers, dict):
                continue
            for header_name, header_val in list(headers.items()):
                if not isinstance(header_val, str) or not header_val.strip():
                    continue
                if str(header_name).lower() in NON_SECRET_HTTP_HEADERS:
                    continue
                if _SECRET_REF_RE.match(header_val.strip()) or "${" in header_val:
                    continue
                if top_key == "mcp_servers":
                    ref_key = re.sub(r"[^A-Za-z0-9_.-]", "_", f"headers.{header_name}")
                    scope_key = f"mcp-secret/{server_name}/{ref_key}"
                else:
                    ref_key = _sanitize_secret_key(str(server_name), str(header_name))
                    scope_key = f"mcp-secret/{ref_key}"
                _write_and_verify(
                    store,
                    scope_key,
                    header_val,
                    metadata={
                        "provider": "mcp",
                        "source_id": str(server_name),
                        "export_class": "static_secret",
                        "label": f"MCP header ({server_name}/{header_name})",
                    },
                )
                headers[header_name] = f"${{secret.{ref_key}}}"
                migrated += 1
                changed = True

    if changed:
        write_private_text(mcp_path, yaml.safe_dump(loaded, sort_keys=False))
    return migrated, changed


def _candidate_files(secret_dir: Path, config_dir: Path, basename: str) -> list[Path]:
    paths_out: list[Path] = []
    primary = secret_dir / basename
    legacy = config_dir / basename
    if primary.is_file():
        paths_out.append(primary)
    if legacy != primary and legacy.is_file():
        paths_out.append(legacy)
    return paths_out


def _migrate_windows_bare_credential(store: SecretStore) -> str | None:
    """Migrate a bare ``ai.iowarp.clio[.home-<h>]`` WinVault entry to ``<key>@<service>``."""
    backend = getattr(store, "_backend", None)
    migrator = getattr(backend, "migrate_bare_entry", None)
    if not callable(migrator):
        return None
    try:
        migrated_key = migrator()
    except Exception as exc:  # noqa: BLE001
        logger.warning("windows_bare_credential_migration_failed error=%s", exc)
        return None
    if isinstance(migrated_key, str) and migrated_key:
        logger.info("windows_bare_credential_migrated key=%s", migrated_key)
        return migrated_key
    return None


def migrate_legacy_secrets(
    store: SecretStore,
    *,
    config_dir: Path | None = None,
    globus_tokens_path: Path | None = None,
) -> MigrationReport:
    """Migrate all discovered legacy plaintext secrets into ``store`` with read-back proof."""
    posture = store.posture()
    if posture.active_backend == "policy_blocked":
        logger.warning(
            "reason=secret_migration_policy_blocked host_reason=%s",
            posture.host_reason,
        )
        return MigrationReport(
            status="policy_blocked",
            backend=posture.active_backend,
            home_scope=posture.home_scope,
            reason=posture.host_reason or "secret_store_policy_blocked",
        )
    if posture.locked:
        return MigrationReport(
            status="vault_locked",
            backend=posture.active_backend,
            home_scope=posture.home_scope,
            reason="encrypted_vault_locked",
        )

    secret_dir = store.secret_dir
    cfg_dir = (config_dir or store.home_scope.config_dir).expanduser().resolve()
    ensure_private_dir(secret_dir)
    lock = FileLock(str(secret_dir / ".migration.lock"))

    with lock:
        counts: dict[str, int] = {}
        files_to_unlink: list[Path] = []
        rewritten: list[str] = []

        bare_migrated = _migrate_windows_bare_credential(store)
        if bare_migrated is not None:
            counts["windows_bare_target"] = 1

        legacy_json_specs = (
            ("credentials.json", _migrate_storage_credentials),
            ("provider_api_keys.json", _migrate_provider_api_keys),
            ("codex_credential.json", _migrate_codex_credential),
            ("mcp_oauth_tokens.json", _migrate_mcp_oauth_tokens),
        )
        for basename, handler in legacy_json_specs:
            for candidate in _candidate_files(secret_dir, cfg_dir, basename):
                migrated_n = handler(store, candidate)
                if migrated_n is None:
                    continue
                counts[basename] = counts.get(basename, 0) + migrated_n
                files_to_unlink.append(candidate)

        argonne_path = globus_tokens_path
        if argonne_path is None and store.home_scope.is_default:
            argonne_path = (
                Path(os.path.expanduser("~"))
                / ".globus"
                / "app"
                / ARGONNE_AUTH_CLIENT_ID
                / ARGONNE_APP_NAME
                / "tokens.json"
            )
        if argonne_path is not None and argonne_path.is_file():
            argonne_n = _migrate_argonne_globus_tokens(store, argonne_path)
            if argonne_n:
                counts["argonne_globus_tokens.json"] = argonne_n
                files_to_unlink.append(argonne_path)

        bearer_n, bearer_rewritten = _migrate_config_yaml_bearer(store, cfg_dir / "config.yaml")
        if bearer_n:
            counts["config.yaml:gact.auth.bearer_token"] = bearer_n
        if bearer_rewritten:
            rewritten.append(str(cfg_dir / "config.yaml"))

        mcp_n, mcp_rewritten = _migrate_mcp_yaml_headers(store, cfg_dir / "mcp.yaml")
        if mcp_n:
            counts["mcp.yaml:headers"] = mcp_n
        if mcp_rewritten:
            rewritten.append(str(cfg_dir / "mcp.yaml"))

        if not files_to_unlink and not rewritten and not counts:
            return MigrationReport(
                status="nothing_to_migrate",
                backend=posture.active_backend,
                home_scope=posture.home_scope,
            )

        # Write the receipt BEFORE unlinking legacy plaintext files.
        receipt_path = secret_dir / MIGRATION_RECEIPT_FILENAME
        receipt = {
            "schema": "clio.secret_migration_receipt/v1",
            "migrated_at": time.time(),
            "backend": posture.active_backend,
            "store_label": posture.store_label,
            "home_scope": posture.home_scope,
            "counts": counts,
            "removed_files": [str(p) for p in files_to_unlink],
            "rewritten_files": rewritten,
        }
        write_private_text(receipt_path, json.dumps(receipt, indent=2, sort_keys=True) + "\n")

        removed: list[str] = []
        for candidate in files_to_unlink:
            try:
                candidate.unlink(missing_ok=True)
                removed.append(str(candidate))
            except OSError as exc:
                logger.warning("legacy_secret_unlink_failed path=%s error=%s", candidate, exc)

        return MigrationReport(
            status="migrated",
            backend=posture.active_backend,
            home_scope=posture.home_scope,
            migrated_counts=counts,
            removed_files=removed,
            rewritten_files=rewritten,
        )
