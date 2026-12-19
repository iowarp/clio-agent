"""Standalone CLI entry point for ``python -m clio_agent.vault`` (zero CLIO server imports)."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

from clio_schemas.vault import Bundle, VaultError

from .catalog import default_catalog
from .paths_internal import default_home_vault_dir, default_site_vault_dir
from .probe import probe_credential
from .vault import Vault

__all__ = ["main"]


def _open_cli_vault(args: argparse.Namespace) -> Vault:
    raw_dir = getattr(args, "vault_dir", None)
    role_arg: str | None = getattr(args, "role", None)
    role: Literal["home", "site"]
    if role_arg == "site":
        role = "site"
    elif role_arg == "home":
        role = "home"
    else:
        role = "site" if os.environ.get("CLIO_VAULT_DIR", "").strip() else "home"

    if raw_dir:
        return Vault.open(Path(raw_dir), role=role, env=os.environ)
    if role == "site" or os.environ.get("CLIO_VAULT_DIR", "").strip():
        return Vault.open(default_site_vault_dir(), role=role, env=os.environ)
    return Vault.open(default_home_vault_dir(), role=role, env=os.environ)


def _print_json(data: Any) -> None:
    sys.stdout.write(json.dumps(data, indent=2, sort_keys=True) + "\n")


def _cmd_where(args: argparse.Namespace) -> int:
    vault = _open_cli_vault(args)
    posture = vault.posture()
    payload = {
        "vault_dir": str(vault.directory),
        "role": vault.identity.role,
        "vault_id": vault.identity.id,
        "label": vault.identity.label,
        "store_kind": "os_keyring" if posture.active_backend == "os_keyring" else "owner_file",
        "active_backend": posture.active_backend,
        "store_label": posture.store_label,
        "locked": posture.locked,
        "supported": posture.active_backend != "policy_blocked",
        "host_reason": posture.host_reason,
    }
    if args.json:
        _print_json(payload)
    else:
        print(f"Vault directory: {payload['vault_dir']}")
        print(f"Role: {payload['role']} ({payload['vault_id']})")
        print(f"Store: {payload['store_label']} ({payload['active_backend']})")
        if payload["host_reason"]:
            print(f"Note: {payload['host_reason']}")
    return 0 if payload["supported"] else 2


def _cmd_status(args: argparse.Namespace) -> int:
    vault = _open_cli_vault(args)
    posture = vault.posture()
    entries = vault.list(include_external=True)
    providers = sorted({e.provider for e in entries})
    payload: dict[str, Any] = {
        "vault": vault.identity.model_dump(mode="json"),
        "vault_dir": str(vault.directory),
        "posture": posture.model_dump(mode="json"),
        "credential_count": len(entries),
        "providers": providers,
    }
    if args.json:
        _print_json(payload)
    else:
        print(f"Vault: {vault.identity.label} ({vault.identity.role}, {vault.identity.id})")
        print(f"Directory: {vault.directory}")
        print(f"Store: {posture.store_label} [{posture.active_backend}]")
        if posture.locked:
            print("Status: locked (passphrase required)")
        print(f"Credentials: {len(entries)}")
        if entries:
            print("Providers: " + ", ".join(providers))
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    vault = _open_cli_vault(args)
    items = vault.list(provider=args.provider, include_external=args.include_external)
    if args.json:
        _print_json([item.model_dump(mode="json") for item in items])
        return 0
    if not items:
        print("No credentials stored.")
        return 0
    for item in items:
        exp = item.expires_at or "no expiry"
        print(f"{item.id}  [{item.kind}]  upkeep={item.upkeep}  expires={exp}")
    return 0


def _cmd_catalog(args: argparse.Namespace) -> int:
    rows = default_catalog().to_rows()
    if args.json:
        _print_json(rows)
        return 0
    header = f"{'PROVIDER':<14} {'KIND':<16} {'REFRESH':<12} {'SITE UPKEEP':<12} {'SWARM':<8}"
    print(header)
    print("-" * len(header))
    for row in rows:
        print(
            f"{str(row['provider']):<14} "
            f"{str(row['kind']):<16} "
            f"{str(row['refresh']):<12} "
            f"{str(row['site_upkeep']):<12} "
            f"{str(row['swarm_default']):<8}"
        )
    return 0


def _cmd_receive(args: argparse.Namespace) -> int:
    raw = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read()
    bundle = Bundle.model_validate_json(raw)
    if not args.role:
        args.role = "site"
    vault = _open_cli_vault(args)
    report = vault.receive(bundle)
    _print_json(report.model_dump(mode="json"))
    return 0


def _cmd_release(args: argparse.Namespace) -> int:
    if not args.role:
        args.role = "site"
    vault = _open_cli_vault(args)
    released = vault.release(args.delegation_id)
    payload = {"delegation_id": args.delegation_id, "entries_released": released}
    if args.json:
        _print_json(payload)
    else:
        print(f"Released {released} entry(s) for delegation {args.delegation_id}.")
    return 0


def _cmd_sweep(args: argparse.Namespace) -> int:
    if not args.role:
        args.role = "site"
    vault = _open_cli_vault(args)
    swept = vault.sweep()
    payload = {"swept_count": swept}
    if args.json:
        _print_json(payload)
    else:
        print(f"Swept {swept} expired entry(s).")
    return 0


def _cmd_probe(args: argparse.Namespace) -> int:
    vault = _open_cli_vault(args)
    infos = vault.list(provider=args.provider, include_external=True)
    results: list[dict[str, Any]] = []
    any_failed = False
    for info in infos:
        try:
            cred = vault.get(info.provider, account=info.account, resource=info.resource)
            res = probe_credential(cred)
            results.append(
                {
                    "id": info.id,
                    "provider": info.provider,
                    "status": res.status,
                    "http_status": res.http_status,
                    "detail": res.detail,
                }
            )
            if res.status in {"rejected", "unreachable"}:
                any_failed = True
        except VaultError as exc:
            any_failed = True
            results.append(
                {
                    "id": info.id,
                    "provider": info.provider,
                    "status": "rejected",
                    "http_status": None,
                    "detail": str(exc),
                }
            )

    if args.json:
        _print_json(results)
    else:
        for row in results:
            print(f"{row['id']}: {row['status']} {row['detail']}".rstrip())
    return 1 if any_failed else 0


def _try_attach_relay_carrier(vault: Vault) -> None:
    if vault.identity.role != "home" or vault.carrier is not None:
        return
    try:
        mod = importlib.import_module("clio_agent.gact.relay_carrier")
        relay_carrier_cls = getattr(mod, "RelayCarrier", None)
        if callable(relay_carrier_cls):
            vault.set_carrier(relay_carrier_cls())
    except Exception:  # noqa: BLE001
        pass


def _cmd_check(args: argparse.Namespace) -> int:
    vault = _open_cli_vault(args)
    if args.check_kind == "refresh":
        try:
            if vault.identity.role == "home":
                _try_attach_relay_carrier(vault)
                cred = vault.renew(args.provider)
            else:
                cred = vault.get(args.provider, min_life=timedelta(days=36500))
            payload: dict[str, Any] = {
                "provider": cred.provider,
                "id": cred.id,
                "status": "ok",
                "expires_at": cred.expires_at.isoformat() if cred.expires_at else None,
            }
            if vault.identity.role == "home":
                payload["delegations"] = [
                    {
                        "id": d.id,
                        "site_id": d.site_id,
                        "state": d.state,
                        "last_error": d.last_error,
                    }
                    for d in vault.ledger.list(include_ended=False)
                    if any(p.credential_id == cred.id for p in d.providers)
                ]
            _print_json(payload)
            return 0
        except VaultError as exc:
            _print_json(
                {
                    "provider": args.provider,
                    "status": "error",
                    "code": exc.code,
                    "message": str(exc),
                }
            )
            return 1

    if args.check_kind == "sessions":
        entries = vault.list(provider=args.provider, include_external=False)
        session_payload: dict[str, Any] = {
            "provider": args.provider,
            "sessions": [e.model_dump(mode="json") for e in entries],
            "count": len(entries),
        }
        _print_json(session_payload)
        return 0

    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m clio_agent.vault",
        description="Standalone CLIO token vault CLI.",
    )
    parser.add_argument("--vault-dir", default=None, help="Explicit vault directory override.")
    parser.add_argument(
        "--role",
        choices=("home", "site"),
        default=None,
        help="Explicit vault role override.",
    )
    parser.add_argument(
        "--json",
        dest="global_json",
        action="store_true",
        help="Emit JSON output.",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_where = sub.add_parser("where", help="Report target vault directory and storage backend.")
    p_where.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_where.set_defaults(func=_cmd_where)

    p_status = sub.add_parser("status", help="Show vault identity, store posture, and count.")
    p_status.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_status.set_defaults(func=_cmd_status)

    p_list = sub.add_parser("list", help="List non-secret credential metadata.")
    p_list.add_argument("--provider", default=None, help="Filter by provider ID.")
    p_list.add_argument(
        "--include-external",
        action="store_true",
        help="Also include external CLI/env credentials.",
    )
    p_list.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_list.set_defaults(func=_cmd_list)

    p_cat = sub.add_parser("catalog", help="Show built-in provider catalog and sharing rules.")
    p_cat.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_cat.set_defaults(func=_cmd_catalog)

    p_recv = sub.add_parser("receive", help="Receive a vault bundle JSON on stdin or from --file.")
    p_recv.add_argument("--file", default=None, help="Optional bundle JSON file path.")
    p_recv.set_defaults(func=_cmd_receive)

    p_rel = sub.add_parser("release", help="Release site leases for one delegation ID.")
    p_rel.add_argument("delegation_id", help="Delegation identifier to release.")
    p_rel.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_rel.set_defaults(func=_cmd_release)

    p_sweep = sub.add_parser("sweep", help="Sweep expired site leases and orphaned entries.")
    p_sweep.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_sweep.set_defaults(func=_cmd_sweep)

    p_probe = sub.add_parser("probe", help="Probe stored credentials against upstream providers.")
    p_probe.add_argument("provider", nargs="?", default=None, help="Optional provider ID.")
    p_probe.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_probe.set_defaults(func=_cmd_probe)

    p_check = sub.add_parser("check", help="Diagnostic checks for refresh and sessions.")
    check_sub = p_check.add_subparsers(dest="check_kind", required=True)
    p_check_ref = check_sub.add_parser("refresh", help="Test live refresh for one provider.")
    p_check_ref.add_argument("provider", help="Provider ID to refresh.")
    p_check_ref.set_defaults(func=_cmd_check)

    p_check_sess = check_sub.add_parser("sessions", help="Inspect stored sessions for a provider.")
    p_check_sess.add_argument("provider", help="Provider ID (for example codex).")
    p_check_sess.set_defaults(func=_cmd_check)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "global_json", False):
        args.json = True
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
