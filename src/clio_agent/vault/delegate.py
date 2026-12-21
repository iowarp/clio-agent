"""Delegation carrier protocol, local-directory carrier, ledger, and background keeper."""

from __future__ import annotations

import asyncio
import builtins
import hashlib
import json
import logging
import os
import secrets
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from clio_schemas.vault import (
    VAULT_DELEGATION_SCHEMA,
    Bundle,
    Credential,
    CredentialInfo,
    DelegatedOrigin,
    Delegation,
    DelegationState,
    ReceiveReport,
    SignInRequired,
    SiteTargetStatus,
    Upkeep,
    VaultError,
)

from .catalog import format_utc_iso, refresh_invalidates_old_secret
from .mint import get_minter
from .paths_internal import atomic_write_text
from .store.windows_acl import ensure_private_dir

if TYPE_CHECKING:
    from .vault import Vault

logger = logging.getLogger(__name__)

__all__ = [
    "Carrier",
    "Keeper",
    "Ledger",
    "LocalDirCarrier",
    "credential_secret_digest",
]


def credential_secret_digest(credential: Credential) -> str:
    """Return a non-secret SHA-256 prefix identifying the current secret material."""
    dumped = credential.secret.model_dump(mode="json")
    material = json.dumps(dumped, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(material).hexdigest()[:24]


class Carrier(Protocol):
    """Transport connecting a home vault to target site vaults."""

    def where(self, site_id: str) -> SiteTargetStatus: ...

    def send(self, site_id: str, bundle: Bundle) -> ReceiveReport: ...

    def remove(self, site_id: str, delegation_id: str) -> int: ...

    def list_remote(self, site_id: str) -> list[CredentialInfo]: ...


class LocalDirCarrier:
    """In-process :class:`Carrier` targeting local site vault directories on disk."""

    def __init__(
        self,
        site_dirs: dict[str, Path],
        *,
        site_labels: dict[str, str] | None = None,
        probe_transport: Any = None,
    ) -> None:
        self._site_dirs = {k: Path(v) for k, v in site_dirs.items()}
        self._site_labels = dict(site_labels or {})
        self._probe_transport = probe_transport

    def _open_site(self, site_id: str) -> Vault:
        from .vault import Vault

        if site_id not in self._site_dirs:
            raise KeyError(f"Unknown local site: {site_id!r}")
        label = self._site_labels.get(site_id, site_id)
        return Vault.open(
            self._site_dirs[site_id],
            role="site",
            label=label,
            probe_transport=self._probe_transport,
        )

    def where(self, site_id: str) -> SiteTargetStatus:
        label = self._site_labels.get(site_id, site_id)
        if site_id not in self._site_dirs:
            return SiteTargetStatus(
                site_id=site_id,
                site_label=label,
                supported=False,
                problem_code="unreachable",
                problem=f"No vault directory is configured for site {label}.",
            )
        site_dir = self._site_dirs[site_id]
        site = self._open_site(site_id)
        posture = site.posture()
        if posture.active_backend == "policy_blocked":
            return SiteTargetStatus(
                site_id=site_id,
                site_label=label,
                supported=False,
                vault_dir=str(site_dir),
                problem_code="policy_blocked",
                problem=posture.host_reason or "Site vault is blocked by organization policy.",
            )
        store_kind: Literal["owner_file", "os_keyring"] = (
            "os_keyring" if posture.active_backend == "os_keyring" else "owner_file"
        )
        return SiteTargetStatus(
            site_id=site_id,
            site_label=label,
            supported=True,
            vault_dir=str(site_dir),
            store_kind=store_kind,
        )

    def send(self, site_id: str, bundle: Bundle) -> ReceiveReport:
        site = self._open_site(site_id)
        return site.receive(bundle)

    def remove(self, site_id: str, delegation_id: str) -> int:
        site = self._open_site(site_id)
        return site.release(delegation_id)

    def list_remote(self, site_id: str) -> list[CredentialInfo]:
        site = self._open_site(site_id)
        return site.list()


class Ledger:
    """Durable, non-secret per-delegation ledger stored in ``delegations/<id>.json``."""

    def __init__(self, directory: Path) -> None:
        self._dir = ensure_private_dir(directory / "delegations")

    def _path(self, delegation_id: str) -> Path:
        safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in delegation_id)
        return self._dir / f"{safe}.json"

    def delivered_digests(self, delegation_id: str) -> dict[str, str]:
        path = self._path(delegation_id)
        if not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        digests = raw.get("delivered_digests")
        if not isinstance(digests, dict):
            return {}
        return {
            str(k): str(v)
            for k, v in digests.items()
            if isinstance(k, str) and isinstance(v, str) and k and v
        }

    def save(
        self,
        delegation: Delegation,
        *,
        delivered_digests: dict[str, str] | None = None,
    ) -> None:
        existing_digests = (
            self.delivered_digests(delegation.id) if delivered_digests is None else None
        )
        payload: dict[str, Any] = {
            "schema": VAULT_DELEGATION_SCHEMA,
            "delegation": delegation.model_dump(mode="json"),
        }
        if delivered_digests is not None:
            payload["delivered_digests"] = dict(sorted(delivered_digests.items()))
        elif existing_digests:
            payload["delivered_digests"] = dict(sorted(existing_digests.items()))
        atomic_write_text(self._path(delegation.id), json.dumps(payload, indent=2, sort_keys=True))

    def get(self, delegation_id: str) -> Delegation | None:
        path = self._path(delegation_id)
        if not path.is_file():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        data = raw.get("delegation") if isinstance(raw, dict) and "delegation" in raw else raw
        try:
            return Delegation.model_validate(data)
        except Exception:
            return None

    def list(self, *, include_ended: bool = True) -> list[Delegation]:
        out: list[Delegation] = []
        if not self._dir.is_dir():
            return out
        for path in sorted(self._dir.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                data = (
                    raw.get("delegation") if isinstance(raw, dict) and "delegation" in raw else raw
                )
                item = Delegation.model_validate(data)
            except Exception:
                continue
            if not include_ended and item.state == "ended":
                continue
            out.append(item)
        return out

    def active_for_site_parent(self, site_id: str, credential_id: str) -> builtins.list[Delegation]:
        matches: builtins.list[Delegation] = []
        for item in self.list(include_ended=False):
            if item.site_id != site_id or item.state in {"ended", "taking_back"}:
                continue
            if any(p.credential_id == credential_id for p in item.providers):
                matches.append(item)
        return matches


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    except ValueError:
        return None


class Keeper:
    """Home-vault upkeep engine keeping active delegations fresh and retrying recalls."""

    def __init__(
        self,
        vault: Vault,
        carrier: Carrier,
        *,
        interval_s: float | None = None,
        claim_timeout_s: float = 120.0,
    ) -> None:
        self._vault = vault
        self._carrier = carrier
        if vault.carrier is None:
            vault.set_carrier(carrier)
        self._interval_s = (
            float(interval_s) if interval_s is not None else float(vault.settings.keeper_interval_s)
        )
        self._claim_timeout_s = claim_timeout_s
        self._task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None

    @staticmethod
    def _try_reap_stale_claim(claim_path: Path) -> bool:
        reap_path = claim_path.with_name(f"{claim_path.name}.reap.{secrets.token_hex(8)}")
        try:
            os.rename(claim_path, reap_path)
        except OSError:
            return False
        try:
            reap_path.unlink(missing_ok=True)
        except OSError:
            pass
        return True

    def _acquire_claim(self) -> Path | None:
        claims_dir = ensure_private_dir(self._vault.directory / "claims")
        claim_path = claims_dir / "_keeper.claim"
        now = time.time()
        for _ in range(2):
            try:
                fd = os.open(str(claim_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                try:
                    os.write(fd, f"{os.getpid()} {now:.3f}\n".encode("ascii"))
                finally:
                    os.close(fd)
                return claim_path
            except FileExistsError:
                try:
                    age = now - claim_path.stat().st_mtime
                except FileNotFoundError:
                    continue
                if age > self._claim_timeout_s:
                    self._try_reap_stale_claim(claim_path)
                    continue
                return None
        return None

    @staticmethod
    def _release_claim(claim_path: Path | None) -> None:
        if claim_path is None:
            return
        try:
            claim_path.unlink()
        except FileNotFoundError:
            pass

    def _clean_stale_claims(self) -> int:
        claims_dir = self._vault.directory / "claims"
        if not claims_dir.is_dir():
            return 0
        removed = 0
        now = time.time()
        for p in claims_dir.glob("*.claim"):
            if p.name == "_keeper.claim":
                continue
            try:
                if now - p.stat().st_mtime > self._claim_timeout_s:
                    if self._try_reap_stale_claim(p):
                        removed += 1
            except FileNotFoundError:
                continue
        return removed

    def run_once(self) -> dict[str, Any]:
        """Run one full upkeep pass across all delegations under ``claims/_keeper.claim``."""
        claim = self._acquire_claim()
        if claim is None:
            return {"skipped": True, "reason": "keeper_claim_held"}
        try:
            summary: dict[str, Any] = {
                "skipped": False,
                "refreshed_delegations": 0,
                "retried_recalls": 0,
                "ended_expired": 0,
                "needs_attention": 0,
                "swept_leases": 0,
                "cleaned_claims": self._clean_stale_claims(),
            }
            now = datetime.now(UTC)
            if self._vault.identity.role == "site":
                summary["swept_leases"] = self._vault.sweep()
                return summary

            for item in self._vault.delegations():
                if item.state == "ended":
                    continue

                # Action 1: Retry taking_back delegations on previously unreachable sites.
                if item.state == "taking_back":
                    result = self._vault.recall(item.id, self._carrier)
                    summary["retried_recalls"] += 1
                    if not result.site_reached:
                        summary["needs_attention"] += 1
                    continue

                # Action 2: End expired leases and clean up sites / minted children.
                lease_dt = _parse_iso(item.lease_until)
                if not item.until_recalled and lease_dt is not None and lease_dt <= now:
                    self._vault.recall(item.id, self._carrier)
                    summary["ended_expired"] += 1
                    continue

                # Action 3 & 4: Renew source-upkeep credentials nearing expiry or rotated and push updates.
                digests = self._vault.ledger.delivered_digests(item.id)
                digests_changed = False
                entries_to_push: list[tuple[int, Credential, bool, str, str, datetime | None]] = []
                updated_providers = list(item.providers)
                hard_attention_state: DelegationState | None = None
                hard_attention_provider: str | None = None
                hard_error_code = ""
                hard_error = ""
                nearest_deadline: datetime | None = None

                def _record_hard_attention(
                    state: DelegationState,
                    provider_id: str,
                    code: str,
                    message: str,
                ) -> None:
                    nonlocal hard_attention_state, hard_attention_provider
                    nonlocal hard_error_code, hard_error
                    if hard_attention_provider is None:
                        hard_attention_state = state
                        hard_attention_provider = provider_id
                        hard_error_code = code
                        hard_error = message

                for idx, prov in enumerate(item.providers):
                    if prov.upkeep != Upkeep.SOURCE:
                        continue
                    home_cred = self._vault._get_entry(prov.credential_id)
                    spec = self._vault.catalog.require(prov.provider)
                    ks = spec.kind_spec(home_cred.kind if home_cred is not None else None)
                    margin = max(
                        timedelta(seconds=self._interval_s * 2),
                        (
                            timedelta(seconds=home_cred.renewal.renew_margin_s)
                            if home_cred is not None and home_cred.renewal is not None
                            else ks.renew_margin
                        ),
                    )
                    invalidates_old = refresh_invalidates_old_secret(ks, home_cred)
                    prov_exp = _parse_iso(prov.expires_at)
                    home_exp = home_cred.expires_at if home_cred is not None else None
                    if prov_exp is not None and home_exp is not None:
                        exp_dt: datetime | None = min(prov_exp, home_exp)
                    else:
                        exp_dt = prov_exp if prov_exp is not None else home_exp

                    digest_mismatch = False
                    if invalidates_old and home_cred is not None:
                        home_digest = credential_secret_digest(home_cred)
                        recorded_digest = digests.get(prov.credential_id)
                        if recorded_digest is None:
                            if item.state == "working" and prov.expires_at == format_utc_iso(
                                home_cred.expires_at
                            ):
                                digests[prov.credential_id] = home_digest
                                digests_changed = True
                            else:
                                digest_mismatch = True
                        elif recorded_digest != home_digest:
                            digest_mismatch = True

                    within_margin = exp_dt is not None and (exp_dt - now) <= margin
                    needs_action = (
                        within_margin
                        or digest_mismatch
                        or (item.state == "needs_home" and item.attention_provider == prov.provider)
                    )
                    if not needs_action:
                        if exp_dt is not None and (
                            nearest_deadline is None or exp_dt < nearest_deadline
                        ):
                            nearest_deadline = exp_dt
                        continue

                    try:
                        if home_cred is None:
                            fresh = self._vault.get(
                                prov.provider,
                                account=prov.account,
                                min_life=margin,
                            )
                        else:
                            home_needs_renew = home_cred.rejected_at is not None or (
                                home_cred.expires_at is not None
                                and (home_cred.expires_at - now) <= margin
                            )
                            if home_needs_renew:
                                fresh = self._vault._renew_entry_with_claim(
                                    home_cred,
                                    min_life=timedelta(0),
                                    renew_margin=margin,
                                    propagate=False,
                                )
                            else:
                                fresh = home_cred
                    except SignInRequired as exc:
                        _record_hard_attention(
                            "needs_provider_signin", prov.provider, exc.code, str(exc)
                        )
                        continue
                    except VaultError as exc:
                        _record_hard_attention("needs_home", prov.provider, exc.code, str(exc))
                        continue

                    fresh_ks = spec.kind_spec(fresh.kind)
                    fresh_invalidates_old = refresh_invalidates_old_secret(fresh_ks, fresh)
                    # Never copy a single-use refresh token to a site.
                    site_cred = fresh.model_copy(
                        update={
                            "renewal": None,
                            "upkeep": Upkeep.SOURCE,
                            "origin": DelegatedOrigin(
                                vault_id=self._vault.identity.id,
                                vault_label=self._vault.identity.label,
                            ),
                            "rejected_at": None,
                        }
                    )
                    fallback_exp = prov_exp if prov_exp is not None else fresh.expires_at
                    entries_to_push.append(
                        (
                            idx,
                            site_cred,
                            fresh_invalidates_old,
                            spec.id,
                            spec.title,
                            fallback_exp,
                        )
                    )
                    if fresh.expires_at is not None and (
                        nearest_deadline is None or fresh.expires_at < nearest_deadline
                    ):
                        nearest_deadline = fresh.expires_at

                # Action 5 & 6: Verify renew_until deadlines and heal rejected itself-upkeep site entries.
                if hard_attention_provider is None and any(
                    p.upkeep == Upkeep.ITSELF for p in item.providers
                ):
                    remote_by_id: dict[str, CredentialInfo] = {}
                    try:
                        for rinfo in self._carrier.list_remote(item.site_id):
                            remote_by_id[rinfo.id] = rinfo
                    except Exception:
                        remote_by_id = {}

                    for idx, prov in enumerate(item.providers):
                        if prov.upkeep != Upkeep.ITSELF:
                            continue
                        info_list = self._vault.list(provider=prov.provider)
                        for info in info_list:
                            if info.id == prov.credential_id and info.renew_until:
                                ru = _parse_iso(info.renew_until)
                                if ru is not None and ru <= now:
                                    _record_hard_attention(
                                        "needs_provider_signin",
                                        prov.provider,
                                        "sign_in_required",
                                        f"Sign-in renewal window ended for {prov.provider}.",
                                    )
                                    break
                        if hard_attention_provider is not None:
                            break

                        remote_entry = remote_by_id.get(prov.credential_id)
                        if remote_entry is not None and remote_entry.rejected_at:
                            spec = self._vault.catalog.require(prov.provider)
                            try:
                                fresh_parent = self._vault.get(
                                    prov.provider,
                                    account=prov.account,
                                    min_life=spec.kind_spec().renew_margin,
                                )
                            except SignInRequired as exc:
                                _record_hard_attention(
                                    "needs_provider_signin", prov.provider, exc.code, str(exc)
                                )
                                break
                            except VaultError as exc:
                                _record_hard_attention(
                                    "needs_home", prov.provider, exc.code, str(exc)
                                )
                                break

                            ks = spec.kind_spec(fresh_parent.kind)
                            if ks.minter:
                                if ks.minter == "chatgpt_sessions":
                                    _record_hard_attention(
                                        "needs_provider_signin",
                                        prov.provider,
                                        "sign_in_required",
                                        (
                                            f"Site session for {spec.title} was invalidated and "
                                            "needs a replacement session."
                                        ),
                                    )
                                    break
                                try:
                                    replacement = get_minter(ks.minter).mint(
                                        fresh_parent,
                                        site_id=item.site_id,
                                        label=f"clio-{item.site_label}",
                                        expires_at=lease_dt,
                                        host_id=f"{self._vault.host_id}-{item.site_id}",
                                    )
                                    entries_to_push.append(
                                        (
                                            idx,
                                            replacement,
                                            False,
                                            spec.id,
                                            spec.title,
                                            replacement.expires_at,
                                        )
                                    )
                                except VaultError as exc:
                                    _record_hard_attention(
                                        "needs_home", prov.provider, exc.code, str(exc)
                                    )
                                    break
                            elif ks.refresh == "reusable":
                                replacement = fresh_parent.model_copy(
                                    update={
                                        "upkeep": Upkeep.ITSELF,
                                        "origin": DelegatedOrigin(
                                            vault_id=self._vault.identity.id,
                                            vault_label=self._vault.identity.label,
                                        ),
                                        "rejected_at": None,
                                    }
                                )
                                entries_to_push.append(
                                    (
                                        idx,
                                        replacement,
                                        False,
                                        spec.id,
                                        spec.title,
                                        replacement.expires_at,
                                    )
                                )

                new_state: DelegationState = (
                    hard_attention_state if hard_attention_state is not None else "working"
                )
                needs_home_by: str | None = (
                    format_utc_iso(nearest_deadline) if new_state == "working" else None
                )
                attention_provider: str | None = hard_attention_provider
                last_error_code = hard_error_code
                last_error = hard_error

                if entries_to_push:
                    bundle = Bundle(
                        delegation_id=item.id,
                        from_vault=self._vault.identity,
                        lease_until=lease_dt,
                        until_recalled=item.until_recalled,
                        entries=[entry for _, entry, _, _, _, _ in entries_to_push],
                    )
                    try:
                        report = self._carrier.send(item.site_id, bundle)
                        by_id = {e.id: e for e in report.entries}
                        for idx, entry, _, _, _, _ in entries_to_push:
                            rep = by_id.get(entry.id)
                            updated_providers[idx] = updated_providers[idx].model_copy(
                                update={
                                    "expires_at": (
                                        rep.expires_at
                                        if rep and rep.expires_at
                                        else format_utc_iso(entry.expires_at)
                                    ),
                                    "probe": rep.probe if rep else "ok",
                                }
                            )
                            digests[entry.id] = credential_secret_digest(entry)
                            digests_changed = True
                        summary["refreshed_delegations"] += 1
                        if hard_attention_provider is None:
                            new_state = "working"
                            needs_home_by = format_utc_iso(nearest_deadline)
                            attention_provider = None
                            last_error_code = ""
                            last_error = ""
                    except Exception as exc:
                        rotating = next(
                            (
                                (prov_id, prov_title)
                                for _, _, inv, prov_id, prov_title, _ in entries_to_push
                                if inv
                            ),
                            None,
                        )
                        if rotating is not None:
                            rotating_provider_id, rotating_title = rotating
                            new_state = "needs_home"
                            needs_home_by = None
                            attention_provider = rotating_provider_id
                            last_error_code = "renewal_push_unreachable"
                            last_error = (
                                f"Could not reach {item.site_label} to send the renewed "
                                f"{rotating_title} sign-in."
                            )
                        else:
                            raw_code = str(
                                getattr(exc, "reason", None) or getattr(exc, "code", None) or ""
                            ).strip()
                            last_error_code = raw_code or "unreachable"
                            new_state = (
                                "needs_site_signin"
                                if last_error_code == "needs_sign_in"
                                else "needs_home"
                            )
                            earliest_exp: datetime | None = None
                            for _, _, _, _, _, exp_candidate in entries_to_push:
                                if exp_candidate is not None and (
                                    earliest_exp is None or exp_candidate < earliest_exp
                                ):
                                    earliest_exp = exp_candidate
                            needs_home_by = format_utc_iso(earliest_exp or nearest_deadline)
                            attention_provider = entries_to_push[0][3]
                            last_error = (
                                f"Could not reach {item.site_label} to send refreshed sign-ins."
                            )

                candidate = item.model_copy(
                    update={
                        "providers": updated_providers,
                        "state": new_state,
                        "needs_home_by": needs_home_by,
                        "attention_provider": attention_provider,
                        "last_error_code": last_error_code,
                        "last_error": last_error,
                    }
                )
                if candidate != item or digests_changed:
                    updated = candidate.model_copy(
                        update={"updated_at": format_utc_iso(now) or item.updated_at}
                    )
                    self._vault.ledger.save(updated, delivered_digests=digests)
                if new_state != "working":
                    summary["needs_attention"] += 1

            return summary
        finally:
            self._release_claim(claim)

    async def start(self) -> None:
        """Start the periodic background upkeep loop."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()

        async def _loop() -> None:
            assert self._stop_event is not None
            while not self._stop_event.is_set():
                try:
                    await asyncio.to_thread(self.run_once)
                except Exception:
                    logger.exception("vault keeper upkeep tick failed")
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=self._interval_s)
                except TimeoutError:
                    continue

        self._task = asyncio.create_task(_loop(), name="clio-vault-keeper")

    async def stop(self) -> None:
        """Stop the periodic background upkeep loop."""
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None:
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
