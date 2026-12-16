"""Standalone ``clio-agent auth`` operator CLI (status, seed, unlock, lock, migrate, purge-home)."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from collections.abc import Sequence

from clio_agent import paths
from clio_agent.policy.loader import active_secret_storage_policy
from clio_agent.secrets import (
    SecretStoreBlockedError,
    SecretVaultInvalidPassphraseError,
    get_secret_store,
    migrate_legacy_secrets,
)

_OAUTH_ACCOUNT_PROVIDERS = frozenset({"github", "globus", "google_drive", "ndp"})


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clio-agent auth",
        description="Inspect and manage CLIO's secure credential store.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_status = sub.add_parser("status", help="Show the active secret-store posture and backend.")
    p_status.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_seed = sub.add_parser(
        "seed",
        help="Seed a credential from an environment variable (for CI/test homes).",
    )
    p_seed.add_argument(
        "provider",
        help="Provider id (github, globus, google_drive, ndp, gact, or an LM API-key provider).",
    )
    p_seed.add_argument(
        "--from-env",
        required=True,
        dest="from_env",
        help="Environment variable holding the secret token (never passed on argv).",
    )
    p_seed.add_argument(
        "--username",
        default="",
        help="Optional account username/label for OAuth account providers.",
    )
    p_seed.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_unlock = sub.add_parser("unlock", help="Unlock the passphrase-encrypted secret vault.")
    p_unlock.add_argument(
        "--passphrase-env",
        default="",
        dest="passphrase_env",
        help="Environment variable holding the vault passphrase (otherwise prompts on TTY).",
    )
    p_unlock.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_lock = sub.add_parser("lock", help="Lock the passphrase-encrypted secret vault.")
    p_lock.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_migrate = sub.add_parser(
        "migrate", help="Migrate any legacy plaintext JSON credential files into the SecretStore."
    )
    p_migrate.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_purge = sub.add_parser(
        "purge-home",
        help="Delete every SecretStore entry owned by this CLIO home (used by uninstall --purge).",
    )
    p_purge.add_argument(
        "--yes",
        action="store_true",
        help="Confirm purging all credentials for this CLIO home without prompting.",
    )
    p_purge.add_argument("--json", action="store_true", help="Emit JSON output.")

    return parser


def _cmd_status(as_json: bool) -> int:
    store = get_secret_store()
    posture = store.posture()
    entry_count = len(store.list_metadata())
    if as_json:
        payload = posture.model_dump(mode="json")
        payload["service_name"] = store.home_scope.service_name
        payload["entry_count"] = entry_count
        print(json.dumps(payload, indent=2))
    else:
        print(f"Backend:  {posture.active_backend} ({posture.store_label})")
        print(f"Locked:   {posture.locked}")
        print(f"Policy:   {posture.policy_mode} (locked={posture.policy_locked})")
        print(f"Service:  {store.home_scope.service_name}")
        print(f"Entries:  {entry_count}")
        if posture.host_reason:
            print(f"Reason:   {posture.host_reason}")
    return 0


def _cmd_seed(provider: str, from_env: str, username: str, as_json: bool) -> int:
    policy, _locked = active_secret_storage_policy()
    if not policy.allow_env_credential_seeding:
        msg = (
            "Environment credential seeding is disabled by enterprise security policy "
            "(secret_storage.allow_env_credential_seeding=false)."
        )
        if as_json:
            print(json.dumps({"ok": False, "error": "seeding_disallowed", "message": msg}))
        else:
            print(msg, file=sys.stderr)
        return 1

    token = os.environ.get(from_env, "").strip()
    if not token:
        msg = f"Environment variable {from_env!r} is unset or empty."
        if as_json:
            print(json.dumps({"ok": False, "error": "missing_env", "message": msg}))
        else:
            print(msg, file=sys.stderr)
        return 1

    provider_id = provider.strip().lower()
    if not provider_id:
        print("Provider name must not be empty.", file=sys.stderr)
        return 2

    try:
        if provider_id in _OAUTH_ACCOUNT_PROVIDERS:
            from clio_agent.gact.storage.auth import StorageAuth  # noqa: PLC0415
            from clio_agent.gact.storage.cluster_resource_graph import (  # noqa: PLC0415
                resolve_storage_root,
            )
            from clio_agent.gact.storage.store import SourceStore  # noqa: PLC0415

            source_store = SourceStore(
                resolve_storage_root(paths.user_data_dir() / "connected-sources")
            )
            auth = StorageAuth(paths.user_config_dir() / "storage-auth" / "credentials.json")
            principal = "os-owner:" + getpass.getuser()
            key = auth.seed_access_token(
                principal,
                source_store.clio_id,
                provider_id,
                token,
                username=username,
            )
            loc = auth.account_location(provider_id)
        elif provider_id == "gact":
            from clio_agent.gact.auth import save_bearer_token  # noqa: PLC0415

            save_bearer_token(token)
            key = "gact-auth/bearer_token"
            loc = get_secret_store().location_for(key)
        else:
            from clio_agent.providers.api_key_store import ProviderApiKeyStore  # noqa: PLC0415

            api_store = ProviderApiKeyStore()
            api_store.save(provider_id, token)
            key = f"provider-key/{provider_id}"
            loc = api_store.location(provider_id)
    except SecretStoreBlockedError as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": "secret_store_blocked", "message": str(exc)}))
        else:
            print(str(exc), file=sys.stderr)
        return 1

    payload = {
        "ok": True,
        "provider": provider_id,
        "key": key,
        "credential_location": loc.model_dump(mode="json") if loc is not None else None,
    }
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        backend = loc.backend if loc is not None else "unknown"
        print(f"Seeded {provider_id} credential into {backend} ({key}).")
    return 0


def _cmd_unlock(passphrase_env: str, as_json: bool) -> int:
    if passphrase_env:
        passphrase = os.environ.get(passphrase_env, "")
        if not passphrase:
            print(f"Environment variable {passphrase_env!r} is unset or empty.", file=sys.stderr)
            return 1
    else:
        if not sys.stdin.isatty():
            print(
                "No TTY available; pass --passphrase-env <VAR> to unlock non-interactively.",
                file=sys.stderr,
            )
            return 1
        passphrase = getpass.getpass("CLIO vault passphrase: ")
    store = get_secret_store()
    try:
        store.unlock(passphrase)
    except (SecretVaultInvalidPassphraseError, SecretStoreBlockedError, ValueError) as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(str(exc), file=sys.stderr)
        return 1
    posture = store.posture()
    if as_json:
        print(json.dumps(posture.model_dump(mode="json"), indent=2))
    else:
        print(f"Vault unlocked ({posture.active_backend}, {len(store.list_metadata())} entries).")
    return 0


def _cmd_lock(as_json: bool) -> int:
    store = get_secret_store()
    store.lock()
    posture = store.posture()
    if as_json:
        print(json.dumps(posture.model_dump(mode="json"), indent=2))
    else:
        print(f"Vault locked ({posture.active_backend}, locked={posture.locked}).")
    return 0


def _cmd_migrate(as_json: bool) -> int:
    store = get_secret_store()
    try:
        report = migrate_legacy_secrets(store)
    except SecretStoreBlockedError as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(str(exc), file=sys.stderr)
        return 1
    payload = {
        "status": report.status,
        "backend": report.backend,
        "home_scope": report.home_scope,
        "migrated_counts": report.migrated_counts,
        "total_migrated": report.total_migrated,
        "removed_files": report.removed_files,
        "rewritten_files": report.rewritten_files,
        "reason": report.reason,
        "posture": store.posture().model_dump(mode="json"),
    }
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"Migration {report.status}: migrated {report.total_migrated} entries, "
            f"removed {len(report.removed_files)} legacy files."
        )
    return 0 if report.status in {"migrated", "nothing_to_migrate"} else 1


def _cmd_purge_home(yes: bool, as_json: bool) -> int:
    store = get_secret_store()
    service_name = store.home_scope.service_name
    entry_count = len(store.list_metadata())
    if not yes:
        if not sys.stdin.isatty():
            print("Pass --yes to purge all credentials for this CLIO home.", file=sys.stderr)
            return 2
        ans = input(f"Purge all {entry_count} credentials for {service_name}? [y/N] ")
        if ans.strip().lower() not in {"y", "yes"}:
            print("Aborted.", file=sys.stderr)
            return 1
    removed = store.purge_namespace()
    payload = {"ok": True, "service_name": service_name, "removed": removed}
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"Purged {removed} credentials for {service_name}.")
    return 0


def run_auth_cli(arguments: Sequence[str]) -> int:
    """Entry point for ``clio-agent auth <subcommand>``."""
    args = _build_parser().parse_args(list(arguments))
    if args.subcommand == "status":
        return _cmd_status(args.json)
    if args.subcommand == "seed":
        return _cmd_seed(args.provider, args.from_env, args.username, args.json)
    if args.subcommand == "unlock":
        return _cmd_unlock(args.passphrase_env, args.json)
    if args.subcommand == "lock":
        return _cmd_lock(args.json)
    if args.subcommand == "migrate":
        return _cmd_migrate(args.json)
    if args.subcommand == "purge-home":
        return _cmd_purge_home(args.yes, args.json)
    return 2
