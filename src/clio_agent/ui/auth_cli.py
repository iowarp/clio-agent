"""Standalone ``clio-agent auth`` operator CLI backed by :class:`clio_agent.vault.Vault`.

Subcommands: ``status``, ``list``, ``give``, ``given``, ``take-back``, ``seed``,
``unlock``, ``lock``, ``migrate``, and ``purge-home``.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from clio_schemas.vault import (
    ApiKey,
    Bearer,
    Credential,
    SignedInOrigin,
    Upkeep,
    VaultError,
)

from clio_agent.gact.relay_carrier import get_relay_carrier
from clio_agent.gact.routes.auth_delegations import (
    ITSELF_UPKEEP_WARNING,
    apply_upkeep_overrides,
    parse_duration_seconds,
)
from clio_agent.policy.earlier_sign_ins import earlier_sign_ins_notices
from clio_agent.policy.loader import active_secret_storage_policy
from clio_agent.vault import (
    EncryptedFileStore,
    SecretStoreBlockedError,
    SecretVaultInvalidPassphraseError,
    SecretVaultLockedError,
    get_vault,
    migrate_to_vault,
    reset_vault,
)
from clio_agent.vault.store import delete_store_preference

_BEARER_PROVIDERS = frozenset(
    {
        "github",
        "globus",
        "google_drive",
        "gdrive",
        "ndp",
        "argonne",
        "codex",
        "copilot",
        "box",
        "onedrive",
        "mcp",
    }
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clio-agent auth",
        description="Inspect and manage CLIO's token vault and site delegations.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_status = sub.add_parser("status", help="Show the active token-vault posture and backend.")
    p_status.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_list = sub.add_parser("list", help="List non-secret credential metadata in the token vault.")
    p_list.add_argument("--provider", default="", help="Optional provider filter.")
    p_list.add_argument(
        "--include-external",
        action="store_true",
        help="Include external CLI credentials discovered on this host.",
    )
    p_list.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_give = sub.add_parser(
        "give",
        help="Delegate one or more provider credentials to a remote clio-relay site.",
    )
    p_give.add_argument(
        "site_pos",
        nargs="?",
        default="",
        help="Target clio-relay site id (may also be passed via --site).",
    )
    p_give.add_argument(
        "--site",
        default="",
        dest="site_opt",
        help="Target clio-relay site id.",
    )
    p_give.add_argument(
        "--provider",
        action="append",
        required=True,
        dest="providers",
        help="Provider id to share (repeatable or comma-separated).",
    )
    p_give.add_argument(
        "--for",
        default="4h",
        dest="duration",
        help="Lease duration (e.g. 30m, 4h, 2d, or until-recalled; default: 4h).",
    )
    p_give.add_argument(
        "--upkeep",
        choices=("auto", "source", "itself", "static"),
        default="auto",
        help="Credential upkeep strategy on the site (default: auto).",
    )
    p_give.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_given = sub.add_parser("given", help="List credentials shared with remote sites.")
    p_given.add_argument("--site", default="", help="Filter by site id.")
    p_given.add_argument(
        "--all",
        action="store_true",
        dest="include_all",
        help="Include ended/taken-back delegations.",
    )
    p_given.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_take = sub.add_parser(
        "take-back",
        help="Recall a delegation by delegation_id or take back all delegations on a site.",
    )
    p_take.add_argument(
        "target",
        help="Delegation id (del_...) or target site id.",
    )
    p_take.add_argument(
        "--provider",
        default="",
        help="When taking back by site, limit to delegations including this provider.",
    )
    p_take.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_seed = sub.add_parser(
        "seed",
        help="Seed a credential from an environment variable directly into the token vault.",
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
        help="Optional account username/label.",
    )
    p_seed.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_unlock = sub.add_parser("unlock", help="Unlock the passphrase-encrypted token vault.")
    p_unlock.add_argument(
        "--passphrase-env",
        default="",
        dest="passphrase_env",
        help="Environment variable holding the vault passphrase (otherwise prompts on TTY).",
    )
    p_unlock.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_lock = sub.add_parser("lock", help="Lock the passphrase-encrypted token vault.")
    p_lock.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_migrate = sub.add_parser(
        "migrate",
        help="Migrate legacy credential files into the token vault.",
    )
    p_migrate.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_purge = sub.add_parser(
        "purge-home",
        help="Delete every token-vault credential and named secret owned by this CLIO home.",
    )
    p_purge.add_argument(
        "--yes",
        action="store_true",
        help="Confirm purging all credentials for this CLIO home without prompting.",
    )
    p_purge.add_argument("--json", action="store_true", help="Emit JSON output.")

    return parser


def _emit_error(message: str, *, code: str = "vault_error", as_json: bool) -> int:
    if as_json:
        print(json.dumps({"ok": False, "error": code, "message": message}))
    else:
        print(message, file=sys.stderr)
    return 1


def _cmd_status(as_json: bool) -> int:
    vault = get_vault()
    posture = vault.posture()
    try:
        entries = vault.list()
        entry_count = len(entries)
    except SecretVaultLockedError:
        entry_count = 0
    active_delegations = sum(1 for d in vault.delegations() if d.state != "ended")

    if as_json:
        payload = vault.posture_dict()
        payload.update(
            {
                "vault_id": vault.identity.id,
                "vault_label": vault.identity.label,
                "role": vault.identity.role,
                "directory": str(vault.directory),
                "entry_count": entry_count,
                "active_delegations": active_delegations,
            }
        )
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"Vault:       {vault.identity.label} ({vault.identity.id}, role={vault.identity.role})"
        )
        print(f"Directory:   {vault.directory}")
        print(f"Backend:     {posture.active_backend} ({posture.store_label})")
        print(f"Locked:      {posture.locked}")
        print(f"Policy:      {posture.policy_mode} (locked={posture.policy_locked})")
        print(f"Scope:       {posture.home_scope}")
        print(f"Entries:     {entry_count}")
        print(f"Delegations: {active_delegations} active")
        if posture.host_reason:
            print(f"Reason:      {posture.host_reason}")
        for notice in earlier_sign_ins_notices():
            print(notice.message)
    return 0


def _cmd_list(provider: str, include_external: bool, as_json: bool) -> int:
    vault = get_vault()
    try:
        entries = vault.list(
            provider=provider.strip() or None,
            include_external=include_external,
        )
    except (SecretVaultLockedError, SecretStoreBlockedError, VaultError) as exc:
        return _emit_error(str(exc), as_json=as_json)

    if as_json:
        print(json.dumps({"entries": [e.model_dump(mode="json") for e in entries]}, indent=2))
        return 0

    if not entries:
        print("No credentials stored in the token vault.")
        return 0
    for info in entries:
        exp = info.expires_at or "none"
        print(
            f"{info.id}  provider={info.provider}  kind={info.kind}  "
            f"account={info.account}  upkeep={info.upkeep}  expires={exp}"
        )
    return 0


def _cmd_give(
    site: str,
    raw_providers: list[str],
    duration: str,
    upkeep: str,
    as_json: bool,
) -> int:
    target_site = site.strip()
    if not target_site:
        return _emit_error("Target site is required (pass SITE or --site SITE).", as_json=as_json)

    providers: list[str] = []
    for raw in raw_providers:
        for part in raw.split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in providers:
                providers.append(cleaned)
    if not providers:
        return _emit_error("At least one --provider is required.", as_json=as_json)

    try:
        seconds, until_recalled = parse_duration_seconds(duration)
        lease_until = (
            None
            if until_recalled or seconds is None
            else datetime.now(UTC) + timedelta(seconds=seconds)
        )
        vault = get_vault()
        carrier = get_relay_carrier()
        plan = vault.plan(
            providers,
            [target_site],
            lease_until,
            until_recalled=until_recalled,
            carrier=carrier,
        )
        if upkeep != "auto":
            plan = apply_upkeep_overrides(vault, plan, {"*": upkeep})
        if plan.sites and all(not s.supported for s in plan.sites):
            return _emit_error(
                plan.sites[0].problem or f"Site '{target_site}' cannot receive credentials.",
                code=plan.sites[0].problem_code or "site_unsupported",
                as_json=as_json,
            )
        if not plan.items:
            reasons = (
                "; ".join(f"{ex.provider}: {ex.reason or ex.reason_code}" for ex in plan.excluded)
                or "No requested providers can be shared."
            )
            return _emit_error(reasons, code="no_delegable_providers", as_json=as_json)
        delegations = vault.delegate(plan, carrier)
    except (
        SecretVaultLockedError,
        SecretStoreBlockedError,
        VaultError,
        ValueError,
        RuntimeError,
    ) as exc:
        return _emit_error(str(exc), as_json=as_json)

    has_itself = any(item.upkeep == Upkeep.ITSELF for item in plan.items)
    payload: dict[str, Any] = {
        "ok": True,
        "delegations": [d.model_dump(mode="json") for d in delegations],
        "warning": ITSELF_UPKEEP_WARNING if has_itself else None,
    }
    if as_json:
        print(json.dumps(payload, indent=2))
        return 0

    for d in delegations:
        prov_summary = ", ".join(f"{p.provider}({p.upkeep})" for p in d.providers)
        lease = "until recalled" if d.until_recalled else (d.lease_until or "n/a")
        print(f"Delegated {d.id} -> {d.site_id}: {prov_summary} (lease={lease})")
    if has_itself:
        print(f"Warning: {ITSELF_UPKEEP_WARNING}", file=sys.stderr)
    return 0


def _cmd_given(site: str, include_all: bool, as_json: bool) -> int:
    vault = get_vault()
    items = vault.delegations()
    if not include_all:
        items = [d for d in items if d.state != "ended"]
    if site.strip():
        target = site.strip()
        items = [d for d in items if d.site_id == target or d.site_label == target]

    if as_json:
        print(json.dumps({"delegations": [d.model_dump(mode="json") for d in items]}, indent=2))
        return 0

    if not items:
        print("No active delegations.")
        return 0
    for d in items:
        prov_summary = ", ".join(f"{p.provider}({p.upkeep})" for p in d.providers)
        lease = "until-recalled" if d.until_recalled else (d.lease_until or "n/a")
        print(
            f"{d.id}  site={d.site_id}  state={d.state}  providers=[{prov_summary}]  lease={lease}"
        )
    return 0


def _cmd_take_back(target: str, provider: str, as_json: bool) -> int:
    vault = get_vault()
    carrier = get_relay_carrier()
    cleaned = target.strip()
    if not cleaned:
        return _emit_error("Target delegation id or site name is required.", as_json=as_json)

    matches = []
    direct = vault.ledger.get(cleaned)
    if direct is not None:
        matches = [direct]
    else:
        canon = vault.catalog.canonical_id(provider.strip()) if provider.strip() else ""
        for d in vault.delegations():
            if d.state == "ended":
                continue
            if d.site_id != cleaned and d.site_label != cleaned:
                continue
            if canon and not any(p.provider == canon for p in d.providers):
                continue
            matches.append(d)

    if not matches:
        return _emit_error(
            f"No active delegation found matching '{cleaned}'.",
            code="not_found",
            as_json=as_json,
        )

    results = []
    try:
        for d in matches:
            res = vault.recall(d.id, carrier)
            results.append(res)
    except (SecretVaultLockedError, SecretStoreBlockedError, VaultError) as exc:
        return _emit_error(str(exc), as_json=as_json)

    payload = {
        "ok": True,
        "results": [
            {
                **r.model_dump(mode="json"),
                "removed_on_site": r.site_reached,
                "pending_recall": not r.site_reached,
            }
            for r in results
        ],
    }
    if as_json:
        print(json.dumps(payload, indent=2))
        return 0

    for r in results:
        status = (
            f"removed {r.entries_released} entries on {r.site_id}"
            if r.site_reached
            else f"site {r.site_id} unreachable — queued for automatic take-back"
        )
        print(f"{r.delegation_id}: {status}")
        if r.copied_still_valid:
            print(
                f"  Note: copied credentials still valid until rotated/revoked at provider: "
                f"{', '.join(r.copied_still_valid)}"
            )
    return 0


def _cmd_seed(provider: str, from_env: str, username: str, as_json: bool) -> int:
    policy, _locked = active_secret_storage_policy()
    if not policy.allow_env_credential_seeding:
        return _emit_error(
            "Environment credential seeding is disabled by enterprise security policy "
            "(secret_storage.allow_env_credential_seeding=false).",
            code="seeding_disallowed",
            as_json=as_json,
        )

    token = os.environ.get(from_env, "").strip()
    if not token:
        return _emit_error(
            f"Environment variable {from_env!r} is unset or empty.",
            code="missing_env",
            as_json=as_json,
        )

    provider_id = provider.strip().lower()
    if not provider_id:
        print("Provider name must not be empty.", file=sys.stderr)
        return 2

    vault = get_vault()
    try:
        if provider_id == "gact":
            vault.set_secret("gact-auth/bearer_token", token)
            entry_id = "gact-auth/bearer_token"
            kind = "secret"
            canon = "gact"
        else:
            canon = vault.catalog.canonical_id(provider_id)
            account = username.strip() or "default"
            spec = vault.catalog.get(canon)
            if canon in _BEARER_PROVIDERS:
                if canon == "github":
                    kind = "pat"
                elif spec is not None and spec.kinds:
                    kind = spec.kinds[0].kind
                else:
                    kind = "bearer"
                secret: ApiKey | Bearer = Bearer(token=token)
            else:
                kind = "api_key"
                secret = ApiKey(key=token)
            entry_id = f"{canon}/{account}"
            cred = Credential(
                id=entry_id,
                provider=canon,
                account=account,
                kind=kind,
                secret=secret,
                origin=SignedInOrigin(),
                upkeep=Upkeep.NOTHING,
                updated_at=datetime.now(UTC),
                metadata={"username": username.strip()} if username.strip() else {},
            )
            vault.put(cred)
    except (SecretStoreBlockedError, SecretVaultLockedError, VaultError, ValueError) as exc:
        return _emit_error(str(exc), as_json=as_json)

    posture = vault.posture()
    payload = {
        "ok": True,
        "provider": canon,
        "id": entry_id,
        "kind": kind,
        "backend": posture.active_backend,
        "store_label": posture.store_label,
    }
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"Seeded {canon} ({kind}) into {posture.active_backend} ({entry_id}).")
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
    vault = get_vault()
    try:
        vault.unlock(passphrase)
    except (SecretVaultInvalidPassphraseError, SecretStoreBlockedError, ValueError) as exc:
        return _emit_error(str(exc), as_json=as_json)
    posture = vault.posture()
    if as_json:
        print(json.dumps(vault.posture_dict(), indent=2))
    else:
        print(f"Vault unlocked ({posture.active_backend}, {len(vault.list())} entries).")
    return 0


def _cmd_lock(as_json: bool) -> int:
    vault = get_vault()
    vault.lock()
    posture = vault.posture()
    if as_json:
        print(json.dumps(vault.posture_dict(), indent=2))
    else:
        print(f"Vault locked ({posture.active_backend}, locked={posture.locked}).")
    return 0


def _cmd_migrate(as_json: bool) -> int:
    vault = get_vault()
    try:
        report = migrate_to_vault(vault)
    except (SecretStoreBlockedError, SecretVaultLockedError) as exc:
        return _emit_error(str(exc), as_json=as_json)
    data = report.to_dict()
    total = len(report.migrated_credentials) + len(report.migrated_named_secrets)
    status = "nothing_to_migrate" if report.already_migrated else "migrated"
    payload = {
        **data,
        "status": status,
        "total_migrated": total,
        "posture": vault.posture_dict(),
    }
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"Migration {status}: migrated {total} entries "
            f"({len(report.migrated_credentials)} credentials, "
            f"{len(report.migrated_named_secrets)} secrets)."
        )
    return 0 if not report.errors else 1


def _cmd_purge_home(yes: bool, as_json: bool) -> int:
    vault = get_vault()
    posture = vault.posture()
    try:
        entries = vault.list()
    except SecretVaultLockedError:
        entries = []
    named = vault.list_secret_names()
    total_before = len(entries) + len(named)

    if not yes:
        if not sys.stdin.isatty():
            print("Pass --yes to purge all credentials for this CLIO home.", file=sys.stderr)
            return 2
        ans = input(f"Purge all {total_before} vault items for scope {posture.home_scope}? [y/N] ")
        if ans.strip().lower() not in {"y", "yes"}:
            print("Aborted.", file=sys.stderr)
            return 1

    removed = 0
    if isinstance(vault.store, EncryptedFileStore):
        if vault.store.reset():
            removed = max(total_before, 1)
        delete_store_preference(vault.directory)
        reset_vault()
    else:
        for info in entries:
            if vault.store.delete_entry_raw(info.id):
                removed += 1
        for name in named:
            if vault.store.delete_named(name):
                removed += 1

    payload = {
        "ok": True,
        "home_scope": posture.home_scope,
        "directory": str(vault.directory),
        "removed": removed,
    }
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"Purged {removed} vault items for {posture.home_scope}.")
    return 0


def run_auth_cli(arguments: Sequence[str]) -> int:
    """Entry point for ``clio-agent auth <subcommand>``."""
    args = _build_parser().parse_args(list(arguments))
    if args.subcommand == "status":
        return _cmd_status(args.json)
    if args.subcommand == "list":
        return _cmd_list(args.provider, args.include_external, args.json)
    if args.subcommand == "give":
        site = args.site_opt or args.site_pos
        return _cmd_give(site, args.providers, args.duration, args.upkeep, args.json)
    if args.subcommand == "given":
        return _cmd_given(args.site, args.include_all, args.json)
    if args.subcommand == "take-back":
        return _cmd_take_back(args.target, args.provider, args.json)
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
