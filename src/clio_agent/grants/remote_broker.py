"""Remote Grant Issuer bridge, ``0600`` ``SO_PEERCRED`` Unix-socket broker, and ``tmpfs`` files.

Implements Deliverable 8 of the secure token storage plan (§8.4, §8.6):

- **Workstation side** (:class:`LaptopRelayIssuer`, :class:`IssuerStreamHub`):
  enforces ``SecretStoragePolicy`` remote-forwarding locks, dispatches
  ``clio.issuer.v1`` (:class:`IssuerWireFrame`) NDJSON frames over ``clio-relay``,
  and pushes ``grant_revoked`` frames immediately on revoke or provider sign-out.
- **Remote host side** (:class:`UnixSocketIssuerClient`,
  :class:`RemoteBrokerServer`, :class:`TmpfsMaterializer`,
  :class:`RemoteGrantSession`): hardens the broker process
  (``PR_SET_DUMPABLE=0``, ``RLIMIT_CORE=0``, ``umask 0077``), connects to
  ``CLIO_RELAY_ISSUER_SOCK`` (or serves a local ``0600`` ``SO_PEERCRED``
  ``AF_UNIX`` socket), materializes CLI/plugin token files strictly on verified
  ``tmpfs`` under ``$XDG_RUNTIME_DIR``, leaves zero secret files in
  ``~/.config``, wipes RAM + ``tmpfs`` immediately on ``grant_revoked``, and
  fails closed with ``transport_unavailable`` on link drop.

Self-contained above :mod:`clio_agent.secrets` — zero imports from ``gact``,
``providers``, ``tools``, or ``arc``.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import logging
import os
import secrets
import socket
import stat
import struct
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from clio_schemas.grants import (
    ISSUER_WIRE_SCHEMA_VERSION,
    AcquireCredentialRequest,
    AcquireCredentialResponse,
    Grant,
    GrantRevokedPush,
    IssueGrantRequest,
    IssueGrantResponse,
    IssuerError,
    IssuerMethod,
    IssuerWireFrame,
    RevokeGrantRequest,
    RevokeGrantResponse,
)
from clio_schemas.secret_storage import CredentialLocationInfo, SecretStoragePolicy
from pydantic import ValidationError

from clio_agent.grants.client import CredentialClient
from clio_agent.grants.errors import GrantError
from clio_agent.grants.local_issuer import IssuerProtocol, LocalIssuer, get_local_issuer
from clio_agent.grants.provider_catalog import ProviderCatalog, default_provider_catalog
from clio_agent.grants.token import parse_utc_iso, private_key_from_b64
from clio_agent.secrets.windows_acl import ensure_private_dir, restrict_to_current_user

logger = logging.getLogger(__name__)

__all__ = [
    "CLIO_GRANT_BUNDLE_FILE_ENV",
    "CLIO_RELAY_ISSUER_SOCK_ENV",
    "IssuerStreamHub",
    "LaptopRelayIssuer",
    "ProcessHardeningStatus",
    "RemoteBrokerServer",
    "RemoteGrantSession",
    "TmpfsMaterializer",
    "UnixSocketIssuerClient",
    "get_active_remote_grant_session",
    "get_issuer_stream_hub",
    "harden_broker_process",
    "reset_active_remote_grant_session",
    "reset_issuer_stream_hub",
    "verify_tmpfs_runtime_dir",
]

CLIO_RELAY_ISSUER_SOCK_ENV = "CLIO_RELAY_ISSUER_SOCK"
CLIO_GRANT_BUNDLE_FILE_ENV = "CLIO_GRANT_BUNDLE_FILE"

_PR_SET_DUMPABLE = 4
_SO_PEERCRED_LINUX = 17  # socket.SO_PEERCRED on Linux when absent on stubs
_TMPFS_FSTYPES = frozenset({"tmpfs", "ramfs"})
_MAX_WIRE_LINE_BYTES = 2 * 1024 * 1024
_DEFAULT_RPC_TIMEOUT_S = 30.0
_CACHE_SAFETY_MARGIN_S = 15.0
_RECENT_PUSH_RING_SIZE = 128

PushCallback = Callable[[IssuerWireFrame], None]


# ---------------------------------------------------------------------------
# Process & tmpfs hardening (POSIX / Linux remote side)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProcessHardeningStatus:
    """Structured result of :func:`harden_broker_process`."""

    platform: str
    core_limit_zero: bool
    dumpable_disabled: bool
    umask_restricted: bool
    detail: str = ""


def harden_broker_process(*, disable_dumpable: bool = True) -> ProcessHardeningStatus:
    """Apply ``RLIMIT_CORE=0``, ``umask(0o077)``, and optionally ``PR_SET_DUMPABLE=0`` (Linux).

    ``disable_dumpable=True`` is appropriate for a dedicated broker process
    (:class:`RemoteBrokerServer`). In-process ``clio-agent`` consumers pass
    ``disable_dumpable=False`` because Linux ``PR_SET_DUMPABLE=0`` makes
    ``/proc/<pid>/fd`` root-owned, which blocks same-UID ``clio-core`` shared
    memory ``memfd`` attachment (``shm_attach: Permission denied``).
    """
    core_zero = False
    dumpable_off = False
    umask_ok = False
    notes: list[str] = []

    if os.name == "posix":
        with contextlib.suppress(OSError):
            os.umask(0o077)
            umask_ok = True
        try:
            import resource  # noqa: PLC0415

            setrlimit = getattr(resource, "setrlimit", None)
            rlimit_core = getattr(resource, "RLIMIT_CORE", None)
            if callable(setrlimit) and rlimit_core is not None:
                setrlimit(rlimit_core, (0, 0))
                core_zero = True
        except Exception as exc:  # noqa: BLE001
            notes.append(f"rlimit_core:{type(exc).__name__}")

    if disable_dumpable and sys.platform.startswith("linux"):
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            prctl = libc.prctl
            prctl.argtypes = [
                ctypes.c_int,
                ctypes.c_ulong,
                ctypes.c_ulong,
                ctypes.c_ulong,
                ctypes.c_ulong,
            ]
            prctl.restype = ctypes.c_int
            rc = int(prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0))
            if rc == 0:
                dumpable_off = True
            else:
                notes.append(f"prctl_errno:{ctypes.get_errno()}")
        except Exception as exc:  # noqa: BLE001
            notes.append(f"prctl:{type(exc).__name__}")
    elif not disable_dumpable and sys.platform.startswith("linux"):
        notes.append("pr_set_dumpable:skipped_for_clio_core_memfd_ipc")

    return ProcessHardeningStatus(
        platform=sys.platform,
        core_limit_zero=core_zero,
        dumpable_disabled=dumpable_off,
        umask_restricted=umask_ok,
        detail="; ".join(notes),
    )


def _linux_mount_fstype(target: Path) -> str | None:
    """Resolve the Linux mount filesystem type for ``target`` from ``/proc/self/mounts``."""
    mounts_path = Path("/proc/self/mounts")
    if not mounts_path.is_file():
        return None
    resolved = str(target.resolve())
    best_len = -1
    best_fstype: str | None = None
    try:
        for line in mounts_path.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            mountpoint = parts[1].replace("\\040", " ").replace("\\011", "\t")
            fstype = parts[2]
            if resolved == mountpoint or (
                mountpoint == "/" or resolved.startswith(mountpoint.rstrip("/") + "/")
            ):
                if len(mountpoint) > best_len:
                    best_len = len(mountpoint)
                    best_fstype = fstype
    except OSError:
        return None
    return best_fstype


def verify_tmpfs_runtime_dir(
    base_dir: Path | None = None,
    *,
    scope: str = "default",
    require_tmpfs_on_linux: bool = True,
) -> Path:
    """Return an owner-only ``0700`` runtime directory verified to reside on ``tmpfs`` on Linux.

    Fails closed with :class:`GrantError` (``vault_policy_blocked``) if
    ``$XDG_RUNTIME_DIR`` is unset or points to a non-memory filesystem on Linux
    (such as NFS, Lustre, GPFS, or local disk), so short-lived remote tokens
    never touch persistent or shared storage.
    """
    if base_dir is None:
        raw = os.environ.get("XDG_RUNTIME_DIR", "").strip()
        if not raw:
            raise GrantError(
                "vault_policy_blocked",
                (
                    "XDG_RUNTIME_DIR is not set; remote broker refuses to write token files "
                    "outside a verified memory-backed runtime directory."
                ),
            )
        base = Path(raw)
    else:
        base = Path(base_dir)

    if base.is_symlink():
        raise GrantError(
            "vault_policy_blocked",
            f"Runtime directory '{base}' must not be a symlink.",
        )
    if not base.exists():
        raise GrantError(
            "vault_policy_blocked",
            f"Runtime directory '{base}' does not exist.",
        )

    if os.name == "posix":
        st = os.lstat(base)
        if not stat.S_ISDIR(st.st_mode):
            raise GrantError(
                "vault_policy_blocked",
                f"Runtime path '{base}' is not a directory.",
            )
        uid = getattr(os, "getuid", lambda: -1)()
        if uid >= 0 and st.st_uid != uid:
            raise GrantError(
                "vault_policy_blocked",
                f"Runtime directory '{base}' is not owned by the current user (uid={uid}).",
            )

    if sys.platform.startswith("linux") and require_tmpfs_on_linux:
        fstype = _linux_mount_fstype(base)
        if fstype not in _TMPFS_FSTYPES:
            raise GrantError(
                "vault_policy_blocked",
                (
                    f"Runtime directory '{base}' is on filesystem '{fstype or 'unknown'}', "
                    "not tmpfs/ramfs; refusing to materialize remote tokens on non-tmpfs storage."
                ),
                detail={"fstype": fstype or "unknown"},
            )

    safe_scope = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in scope).strip("_")
    safe_scope = safe_scope or "default"
    root = base / "clio-grants"
    scoped = root / safe_scope
    for directory in (root, scoped):
        if directory.is_symlink():
            raise GrantError(
                "vault_policy_blocked",
                f"Refusing to use symlinked runtime path '{directory}'.",
            )
        ensure_private_dir(directory)
        if os.name == "posix":
            os.chmod(directory, 0o700)
            st_dir = os.lstat(directory)
            uid = getattr(os, "getuid", lambda: -1)()
            if uid >= 0 and st_dir.st_uid != uid:
                raise GrantError(
                    "vault_policy_blocked",
                    f"Runtime path '{directory}' is owned by another user.",
                )
    return scoped


def _zeroize_and_unlink(path: Path) -> bool:
    """Best-effort overwrite with zeros and unlink ``path``."""
    try:
        if path.is_symlink() or not path.exists():
            path.unlink(missing_ok=True)
            return False
        if path.is_file():
            size = path.stat().st_size
            if size > 0:
                with contextlib.suppress(OSError):
                    with path.open("r+b") as handle:
                        handle.write(b"\x00" * size)
                        handle.flush()
            path.unlink(missing_ok=True)
            return True
    except OSError:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)
    return False


def _atomic_write_0600(path: Path, text: str) -> Path:
    ensure_private_dir(path.parent)
    if os.name == "posix":
        os.chmod(path.parent, 0o700)
    fd, tmp_name = tempfile.mkstemp(prefix=".tok-", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        fchmod = getattr(os, "fchmod", None)
        if os.name == "posix" and fchmod is not None:
            fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
        restrict_to_current_user(tmp_path)
        os.replace(tmp_path, path)
        restrict_to_current_user(path)
        if os.name == "posix":
            os.chmod(path, 0o600)
    except BaseException:
        _zeroize_and_unlink(tmp_path)
        raise
    return path


class TmpfsMaterializer:
    """Materializes short-lived CLI/plugin token files strictly on verified ``tmpfs``."""

    def __init__(
        self,
        base_dir: Path | None = None,
        *,
        scope: str | None = None,
        require_tmpfs_on_linux: bool = True,
    ) -> None:
        self._root = verify_tmpfs_runtime_dir(
            base_dir,
            scope=scope or f"pid-{os.getpid()}-{secrets.token_hex(4)}",
            require_tmpfs_on_linux=require_tmpfs_on_linux,
        )
        self._lock = threading.RLock()
        self._files_by_grant: dict[str, set[Path]] = {}

    @property
    def root(self) -> Path:
        return self._root

    def _grant_dir(self, grant_id: str) -> Path:
        safe = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in grant_id)
        safe = safe or "grant"
        d = self._root / safe
        ensure_private_dir(d)
        if os.name == "posix":
            os.chmod(d, 0o700)
        return d

    def _track(self, grant_id: str, path: Path) -> Path:
        with self._lock:
            self._files_by_grant.setdefault(grant_id, set()).add(path)
        return path

    def materialize_account_grant_file(
        self,
        grant_id: str,
        provider_id: str,
        *,
        access_token: str,
        expires_at: str,
        resource_server: str = "",
        scopes: Sequence[str] = (),
    ) -> Path:
        """Write a v1 ``CLIO_ACCOUNT_<PROVIDER>_FILE`` JSON grant file on ``tmpfs``."""
        norm = "".join(
            ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in provider_id.strip().lower()
        )
        target = self._grant_dir(grant_id) / f"{norm}.json"
        doc = {
            "version": 1,
            "provider": provider_id.strip().lower(),
            "written_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "grant_id": grant_id,
            "tokens": [
                {
                    "resource_server": resource_server,
                    "access_token": access_token,
                    "token_type": "Bearer",
                    "expires_at": expires_at,
                    "scopes": [str(s) for s in scopes],
                }
            ],
        }
        _atomic_write_0600(target, json.dumps(doc, separators=(",", ":")) + "\n")
        return self._track(grant_id, target)

    def materialize_gh_hosts_file(
        self,
        grant_id: str,
        *,
        oauth_token: str,
        username: str = "clio-grant",
        host: str = "github.com",
    ) -> Path:
        """Write an ephemeral ``gh`` ``hosts.yml`` under ``tmpfs`` (for ``GH_CONFIG_DIR``)."""
        gh_dir = self._grant_dir(grant_id) / "gh"
        target = gh_dir / "hosts.yml"
        body = (
            f"{host}:\n"
            f"    user: {username}\n"
            f"    oauth_token: {oauth_token}\n"
            f"    git_protocol: https\n"
        )
        _atomic_write_0600(target, body)
        return self._track(grant_id, target)

    def files_for_grant(self, grant_id: str) -> list[Path]:
        with self._lock:
            return sorted(self._files_by_grant.get(grant_id, set()))

    def wipe_grant(self, grant_id: str) -> list[str]:
        """Zeroize and unlink every ``tmpfs`` file materialized for ``grant_id``."""
        with self._lock:
            paths = list(self._files_by_grant.pop(grant_id, set()))
        removed: list[str] = []
        for path in paths:
            if _zeroize_and_unlink(path):
                removed.append(str(path))
        grant_dir = self._root / "".join(
            ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in grant_id
        )
        if grant_dir.is_dir():
            for sub in sorted(grant_dir.rglob("*"), reverse=True):
                if sub.is_file() or sub.is_symlink():
                    if _zeroize_and_unlink(sub):
                        removed.append(str(sub))
                elif sub.is_dir():
                    with contextlib.suppress(OSError):
                        sub.rmdir()
            with contextlib.suppress(OSError):
                grant_dir.rmdir()
        return removed

    def wipe_all(self) -> list[str]:
        """Zeroize and unlink all materialized files and remove this session's ``tmpfs`` dir."""
        with self._lock:
            grant_ids = list(self._files_by_grant.keys())
        removed: list[str] = []
        for gid in grant_ids:
            removed.extend(self.wipe_grant(gid))
        if self._root.is_dir():
            for sub in sorted(self._root.rglob("*"), reverse=True):
                if sub.is_file() or sub.is_symlink():
                    if _zeroize_and_unlink(sub):
                        removed.append(str(sub))
                elif sub.is_dir():
                    with contextlib.suppress(OSError):
                        sub.rmdir()
            with contextlib.suppress(OSError):
                self._root.rmdir()
        return removed


# ---------------------------------------------------------------------------
# Workstation side: LaptopRelayIssuer & IssuerStreamHub
# ---------------------------------------------------------------------------


def enforce_remote_forwarding_policy(policy: SecretStoragePolicy) -> None:
    """Fail closed when ``SecretStoragePolicy`` forbids ``laptop_relay`` forwarding."""
    if not policy.allow_remote_grant_forwarding:
        raise GrantError(
            "issuer_policy_denied",
            "Remote credential grant forwarding is disabled by SecretStoragePolicy.",
            detail={"policy_field": "allow_remote_grant_forwarding"},
        )
    if "laptop_relay" not in policy.allowed_issuer_locations:
        raise GrantError(
            "issuer_policy_denied",
            "Issuer location 'laptop_relay' is not permitted by SecretStoragePolicy.",
            detail={"policy_field": "allowed_issuer_locations"},
        )


class LaptopRelayIssuer:
    """Workstation-side ``clio.issuer.v1`` frame dispatcher over :class:`LocalIssuer`.

    Enforces ``SecretStoragePolicy`` forwarding locks on every remote ``issue``
    and ``acquire_credential`` call, while always permitting ``revoke``.
    """

    def __init__(
        self,
        local_issuer: LocalIssuer | None = None,
        *,
        policy_resolver: Callable[[], SecretStoragePolicy] | None = None,
    ) -> None:
        self._issuer = local_issuer or get_local_issuer()
        self._policy_resolver = policy_resolver or (lambda: self._issuer.store.policy)

    @property
    def local_issuer(self) -> LocalIssuer:
        return self._issuer

    def policy(self) -> SecretStoragePolicy:
        return self._policy_resolver()

    @staticmethod
    def make_revocation_push_frame(push: GrantRevokedPush) -> IssuerWireFrame:
        return IssuerWireFrame(
            schema_version=ISSUER_WIRE_SCHEMA_VERSION,
            frame_type="push",
            push_kind="grant_revoked",
            ok=True,
            payload=push.model_dump(mode="json"),
        )

    def handle_frame(
        self,
        raw_frame: IssuerWireFrame | Mapping[str, Any] | str,
        *,
        target_site: str | None = None,
    ) -> IssuerWireFrame:
        """Validate and execute one ``clio.issuer.v1`` request frame."""
        correlation_id = ""
        method: IssuerMethod = "acquire_credential"
        try:
            if isinstance(raw_frame, str):
                parsed_obj: Any = json.loads(raw_frame)
                frame = IssuerWireFrame.model_validate(parsed_obj)
            elif isinstance(raw_frame, IssuerWireFrame):
                frame = raw_frame
            else:
                frame = IssuerWireFrame.model_validate(dict(raw_frame))
            correlation_id = frame.correlation_id
            if frame.method is not None:
                method = frame.method
        except (ValueError, ValidationError) as exc:
            err = IssuerError(
                code="grant_malformed",
                message=f"Invalid clio.issuer.v1 wire frame: {exc}",
            )
            return IssuerWireFrame(
                frame_type="response",
                correlation_id=correlation_id or "invalid",
                method=method,
                ok=False,
                error=err,
            )

        if frame.frame_type != "request" or frame.method is None:
            return IssuerWireFrame(
                frame_type="response",
                correlation_id=frame.correlation_id or "invalid",
                method=method,
                ok=False,
                error=IssuerError(
                    code="grant_malformed",
                    message=f"Expected request frame, got frame_type={frame.frame_type!r}.",
                ),
            )

        try:
            payload = self._dispatch(frame.method, frame.payload, target_site=target_site)
            return IssuerWireFrame(
                frame_type="response",
                correlation_id=frame.correlation_id,
                method=frame.method,
                ok=True,
                payload=payload,
            )
        except GrantError as exc:
            return IssuerWireFrame(
                frame_type="response",
                correlation_id=frame.correlation_id,
                method=frame.method,
                ok=False,
                error=exc.to_issuer_error(),
            )
        except ValidationError as exc:
            return IssuerWireFrame(
                frame_type="response",
                correlation_id=frame.correlation_id,
                method=frame.method,
                ok=False,
                error=IssuerError(
                    code="grant_malformed",
                    message=f"Invalid {frame.method} payload: {exc}",
                ),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "laptop_relay_issuer_dispatch_error method=%s error=%s",
                frame.method,
                type(exc).__name__,
            )
            return IssuerWireFrame(
                frame_type="response",
                correlation_id=frame.correlation_id,
                method=frame.method,
                ok=False,
                error=IssuerError(
                    code="transport_unavailable",
                    message=f"Issuer failed to process '{frame.method}' ({type(exc).__name__}).",
                    retryable=True,
                ),
            )

    def _dispatch(
        self,
        method: IssuerMethod,
        payload: Mapping[str, Any],
        *,
        target_site: str | None,
    ) -> dict[str, Any]:
        if method == "revoke":
            req_revoke = RevokeGrantRequest.model_validate(dict(payload))
            resp_revoke = self._issuer.revoke(req_revoke)
            return resp_revoke.model_dump(mode="json")

        # Forwarding gate applies to both issue and acquire_credential on remote streams.
        policy = self._policy_resolver()
        enforce_remote_forwarding_policy(policy)

        if method == "issue":
            req_issue = IssueGrantRequest.model_validate(dict(payload))
            if target_site:
                if req_issue.target_site == "local":
                    req_issue = req_issue.model_copy(update={"target_site": target_site})
                elif req_issue.target_site != target_site:
                    raise GrantError(
                        "issuer_policy_denied",
                        (
                            f"Stream for site '{target_site}' cannot issue a grant for "
                            f"'{req_issue.target_site}'."
                        ),
                        detail={
                            "stream_site": target_site,
                            "requested_site": req_issue.target_site,
                        },
                    )
            resp_issue = self._issuer.issue(req_issue)
            return resp_issue.model_dump(mode="json")

        if method == "acquire_credential":
            req_acq = AcquireCredentialRequest.model_validate(dict(payload))
            if target_site and req_acq.grant.target_site not in {target_site, "local"}:
                raise GrantError(
                    "issuer_policy_denied",
                    (
                        f"Grant '{req_acq.grant.grant_id}' targets site "
                        f"'{req_acq.grant.target_site}', not '{target_site}'."
                    ),
                    detail={
                        "grant_id": req_acq.grant.grant_id,
                        "stream_site": target_site,
                        "grant_site": req_acq.grant.target_site,
                    },
                )
            resp_acq = self._issuer.acquire_credential(req_acq)
            return resp_acq.model_dump(mode="json")

        raise GrantError("grant_malformed", f"Unsupported Issuer method '{method}'.")


@dataclass
class _AsyncStreamSubscriber:
    target_site: str
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue[IssuerWireFrame]


class IssuerStreamHub:
    """Tracks connected ``clio-relay`` Issuer streams and fans out ``grant_revoked`` pushes."""

    def __init__(self, local_issuer: LocalIssuer) -> None:
        self._issuer = local_issuer
        self._relay_issuer = LaptopRelayIssuer(local_issuer)
        self._lock = threading.RLock()
        self._subscribers: dict[str, _AsyncStreamSubscriber] = {}
        self._recent_pushes: deque[IssuerWireFrame] = deque(maxlen=_RECENT_PUSH_RING_SIZE)
        self._unsubscribe = local_issuer.subscribe_revocations(self._on_revocation)

    @property
    def local_issuer(self) -> LocalIssuer:
        return self._issuer

    @property
    def relay_issuer(self) -> LaptopRelayIssuer:
        return self._relay_issuer

    def close(self) -> None:
        self._unsubscribe()

    def connected_sites(self) -> list[str]:
        with self._lock:
            return sorted(
                {sub.target_site for sub in self._subscribers.values() if sub.target_site}
            )

    def recent_push_frames(self, *, target_site: str | None = None) -> list[IssuerWireFrame]:
        with self._lock:
            frames = list(self._recent_pushes)
        if not target_site:
            return frames
        out: list[IssuerWireFrame] = []
        for frame in frames:
            site = str(frame.payload.get("target_site") or "")
            if not site or site == target_site:
                out.append(frame)
        return out

    def register_async_stream(
        self,
        *,
        target_site: str,
        loop: asyncio.AbstractEventLoop,
    ) -> tuple[str, asyncio.Queue[IssuerWireFrame]]:
        """Register an async WebSocket/SSE subscriber and return ``(sub_id, queue)``."""
        sub_id = f"sub_{secrets.token_hex(8)}"
        queue: asyncio.Queue[IssuerWireFrame] = asyncio.Queue(maxsize=256)
        with self._lock:
            self._subscribers[sub_id] = _AsyncStreamSubscriber(
                target_site=target_site.strip(),
                loop=loop,
                queue=queue,
            )
        return sub_id, queue

    def unregister_async_stream(self, sub_id: str) -> None:
        with self._lock:
            self._subscribers.pop(sub_id, None)

    def _on_revocation(self, push: GrantRevokedPush) -> None:
        frame = LaptopRelayIssuer.make_revocation_push_frame(push)
        with self._lock:
            self._recent_pushes.append(frame)
            targets = list(self._subscribers.values())
        for sub in targets:
            if push.target_site and sub.target_site and sub.target_site != push.target_site:
                continue
            with contextlib.suppress(RuntimeError):
                sub.loop.call_soon_threadsafe(self._enqueue_nowait, sub.queue, frame)

    @staticmethod
    def _enqueue_nowait(
        queue: asyncio.Queue[IssuerWireFrame],
        frame: IssuerWireFrame,
    ) -> None:
        if queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                queue.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            queue.put_nowait(frame)


_HUB_LOCK = threading.Lock()
_DEFAULT_HUB: IssuerStreamHub | None = None
_DEFAULT_HUB_ISSUER_ID: int | None = None


def get_issuer_stream_hub(local_issuer: LocalIssuer | None = None) -> IssuerStreamHub:
    """Return the process-wide :class:`IssuerStreamHub` bound to the active :class:`LocalIssuer`."""
    global _DEFAULT_HUB, _DEFAULT_HUB_ISSUER_ID
    issuer = local_issuer or get_local_issuer()
    ident = id(issuer)
    with _HUB_LOCK:
        if _DEFAULT_HUB is None or _DEFAULT_HUB_ISSUER_ID != ident:
            if _DEFAULT_HUB is not None:
                _DEFAULT_HUB.close()
            _DEFAULT_HUB = IssuerStreamHub(issuer)
            _DEFAULT_HUB_ISSUER_ID = ident
        return _DEFAULT_HUB


def reset_issuer_stream_hub() -> None:
    global _DEFAULT_HUB, _DEFAULT_HUB_ISSUER_ID
    with _HUB_LOCK:
        if _DEFAULT_HUB is not None:
            _DEFAULT_HUB.close()
        _DEFAULT_HUB = None
        _DEFAULT_HUB_ISSUER_ID = None


# ---------------------------------------------------------------------------
# Remote side: UnixSocketIssuerClient (talks to clio-relay's 0600 socket)
# ---------------------------------------------------------------------------


@dataclass
class _PendingCall:
    event: threading.Event
    response: IssuerWireFrame | None = None
    error: GrantError | None = None


class UnixSocketIssuerClient(IssuerProtocol):
    """Thread-safe NDJSON ``clio.issuer.v1`` client over an ``AF_UNIX`` socket.

    Connects directly to ``clio-relay``'s ``0600`` ``SO_PEERCRED`` Unix socket
    (``CLIO_RELAY_ISSUER_SOCK``) or to a local :class:`RemoteBrokerServer`
    socket. Dispatches asynchronous ``grant_revoked`` push frames immediately
    and fails closed with ``transport_unavailable`` on any disconnect.
    """

    def __init__(
        self,
        socket_path: str | Path,
        *,
        timeout_s: float = _DEFAULT_RPC_TIMEOUT_S,
        on_push: PushCallback | None = None,
    ) -> None:
        self._socket_path = Path(socket_path)
        self._timeout_s = float(timeout_s)
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._reader_thread: threading.Thread | None = None
        self._pending: dict[str, _PendingCall] = {}
        self._push_callbacks: list[PushCallback] = []
        if on_push is not None:
            self._push_callbacks.append(on_push)
        self._closed = False
        self._disconnect_reason = ""

    @property
    def socket_path(self) -> Path:
        return self._socket_path

    @property
    def is_connected(self) -> bool:
        with self._lock:
            return self._sock is not None and not self._closed

    def add_push_callback(self, callback: PushCallback) -> Callable[[], None]:
        with self._lock:
            self._push_callbacks.append(callback)

        def _remove() -> None:
            with self._lock:
                with contextlib.suppress(ValueError):
                    self._push_callbacks.remove(callback)

        return _remove

    def connect(self) -> None:
        """Open the ``AF_UNIX`` stream and start the background NDJSON reader."""
        af_unix = getattr(socket, "AF_UNIX", None)
        if af_unix is None:
            raise GrantError(
                "transport_unavailable",
                "AF_UNIX sockets are not supported on this platform.",
            )
        with self._lock:
            if self._sock is not None and not self._closed:
                return
            self._closed = False
            self._disconnect_reason = ""
            sock = socket.socket(af_unix, socket.SOCK_STREAM)
            sock.settimeout(self._timeout_s)
            try:
                sock.connect(str(self._socket_path))
                sock.settimeout(None)
            except OSError as exc:
                sock.close()
                raise GrantError(
                    "transport_unavailable",
                    f"Cannot connect to Issuer socket '{self._socket_path}': {exc}",
                    retryable=True,
                ) from exc
            self._sock = sock
            self._reader_thread = threading.Thread(
                target=self._reader_loop,
                args=(sock,),
                name=f"clio-issuer-sock-{secrets.token_hex(3)}",
                daemon=True,
            )
            self._reader_thread.start()

    def close(self) -> None:
        self._fail_all_pending("Issuer socket closed by client.")

    def _fail_all_pending(self, reason: str) -> None:
        with self._lock:
            self._closed = True
            self._disconnect_reason = reason
            sock = self._sock
            self._sock = None
            pending = list(self._pending.values())
            self._pending.clear()
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                sock.close()
        err = GrantError("transport_unavailable", reason, retryable=True)
        for waiter in pending:
            waiter.error = err
            waiter.event.set()

    def _reader_loop(self, sock: socket.socket) -> None:
        buf = bytearray()
        try:
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    self._fail_all_pending("Issuer relay link closed (EOF).")
                    return
                buf.extend(chunk)
                if len(buf) > _MAX_WIRE_LINE_BYTES:
                    self._fail_all_pending("Issuer wire frame exceeded maximum line size.")
                    return
                while True:
                    nl = buf.find(b"\n")
                    if nl < 0:
                        break
                    raw_line = bytes(buf[:nl]).strip()
                    del buf[: nl + 1]
                    if not raw_line:
                        continue
                    self._handle_incoming_line(raw_line)
        except OSError as exc:
            self._fail_all_pending(f"Issuer socket read failed: {exc}")

    def _handle_incoming_line(self, raw_line: bytes) -> None:
        try:
            frame = IssuerWireFrame.model_validate(json.loads(raw_line.decode("utf-8")))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Ignoring malformed IssuerWireFrame line: %s", exc)
            return

        if frame.frame_type == "push":
            with self._lock:
                callbacks = list(self._push_callbacks)
            for cb in callbacks:
                try:
                    cb(frame)
                except Exception:  # noqa: BLE001
                    logger.debug("Issuer push callback raised", exc_info=True)
            return

        if frame.frame_type == "response":
            with self._lock:
                waiter = self._pending.pop(frame.correlation_id, None)
            if waiter is not None:
                waiter.response = frame
                waiter.event.set()

    def request_frame(self, method: IssuerMethod, payload: Mapping[str, Any]) -> IssuerWireFrame:
        """Send one correlated request frame and block until the matching response arrives."""
        with self._lock:
            if self._closed:
                raise GrantError(
                    "transport_unavailable",
                    self._disconnect_reason or "Issuer relay link is closed.",
                    retryable=True,
                )
            if self._sock is None:
                self.connect()
            sock = self._sock
            if sock is None:
                raise GrantError(
                    "transport_unavailable",
                    "Issuer socket is not connected.",
                    retryable=True,
                )
            corr_id = f"req_{secrets.token_hex(12)}"
            waiter = _PendingCall(event=threading.Event())
            self._pending[corr_id] = waiter

        frame = IssuerWireFrame(
            frame_type="request",
            correlation_id=corr_id,
            method=method,
            ok=True,
            payload=dict(payload),
        )
        wire = (frame.model_dump_json() + "\n").encode("utf-8")
        try:
            with self._write_lock:
                sock.sendall(wire)
        except OSError as exc:
            self._fail_all_pending(f"Issuer socket write failed: {exc}")
            raise GrantError(
                "transport_unavailable",
                f"Issuer socket write failed: {exc}",
                retryable=True,
            ) from exc

        if not waiter.event.wait(timeout=self._timeout_s):
            with self._lock:
                self._pending.pop(corr_id, None)
            raise GrantError(
                "transport_unavailable",
                f"Issuer RPC '{method}' timed out after {self._timeout_s:.1f}s.",
                retryable=True,
            )

        if waiter.error is not None:
            raise waiter.error
        if waiter.response is None:
            raise GrantError(
                "transport_unavailable",
                f"Issuer RPC '{method}' received no response.",
                retryable=True,
            )
        if not waiter.response.ok:
            if waiter.response.error is not None:
                raise GrantError.from_issuer_error(waiter.response.error)
            raise GrantError(
                "transport_unavailable",
                f"Issuer RPC '{method}' failed without error details.",
            )
        return waiter.response

    def issue(self, request: IssueGrantRequest) -> IssueGrantResponse:
        resp = self.request_frame("issue", request.model_dump(mode="json"))
        return IssueGrantResponse.model_validate(resp.payload)

    def acquire_credential(self, request: AcquireCredentialRequest) -> AcquireCredentialResponse:
        resp = self.request_frame("acquire_credential", request.model_dump(mode="json"))
        return AcquireCredentialResponse.model_validate(resp.payload)

    def revoke(self, request: RevokeGrantRequest) -> RevokeGrantResponse:
        resp = self.request_frame("revoke", request.model_dump(mode="json"))
        return RevokeGrantResponse.model_validate(resp.payload)


# ---------------------------------------------------------------------------
# Remote side: 0600 SO_PEERCRED Unix-socket Broker Server
# ---------------------------------------------------------------------------


def _peer_uid(conn: socket.socket) -> int | None:
    """Return the connecting process's UID via ``SO_PEERCRED`` (Linux) or ``getpeereid``."""
    if sys.platform.startswith("linux"):
        opt = getattr(socket, "SO_PEERCRED", _SO_PEERCRED_LINUX)
        try:
            creds = conn.getsockopt(socket.SOL_SOCKET, opt, struct.calcsize("3i"))
            _pid, uid, _gid = struct.unpack("3i", creds)
            return int(uid)
        except OSError:
            return None
    getpeereid = getattr(conn, "getpeereid", None)
    if callable(getpeereid):
        try:
            pair = getpeereid()
            if isinstance(pair, tuple) and len(pair) >= 1 and isinstance(pair[0], int):
                return int(pair[0])
        except OSError:
            return None
    return None


@dataclass(frozen=True)
class _RemoteCachedCredential:
    response: AcquireCredentialResponse
    expires_at_s: float


class RemoteBrokerServer:
    """Local ``0600`` ``SO_PEERCRED`` Unix-socket broker daemon on a remote host (e.g., Ares).

    Proxies ``clio.issuer.v1`` requests upstream over ``CLIO_RELAY_ISSUER_SOCK``,
    coalesces short-lived credentials in RAM (never on disk), owns a
    :class:`TmpfsMaterializer` under verified ``$XDG_RUNTIME_DIR``, and wipes
    RAM + ``tmpfs`` immediately upon receiving a ``grant_revoked`` push.
    """

    def __init__(
        self,
        *,
        upstream_socket_path: str | Path,
        listen_socket_path: str | Path | None = None,
        tmpfs_base_dir: Path | None = None,
        require_tmpfs_on_linux: bool = True,
        harden_process: bool = True,
    ) -> None:
        self._hardening = harden_broker_process() if harden_process else None
        self._materializer = TmpfsMaterializer(
            tmpfs_base_dir,
            scope=f"broker-{os.getpid()}-{secrets.token_hex(4)}",
            require_tmpfs_on_linux=require_tmpfs_on_linux,
        )
        self._listen_path = (
            Path(listen_socket_path)
            if listen_socket_path is not None
            else (self._materializer.root / "broker.sock")
        )
        self._upstream = UnixSocketIssuerClient(
            upstream_socket_path,
            on_push=self._on_upstream_push,
        )
        self._lock = threading.RLock()
        self._cache: dict[tuple[str, str, tuple[str, ...], str], _RemoteCachedCredential] = {}
        self._revoked_grants: dict[str, str] = {}
        self._clients: set[socket.socket] = set()
        self._server_sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._running = False

    @property
    def hardening(self) -> ProcessHardeningStatus | None:
        return self._hardening

    @property
    def listen_socket_path(self) -> Path:
        return self._listen_path

    @property
    def materializer(self) -> TmpfsMaterializer:
        return self._materializer

    def start(self) -> Path:
        """Connect upstream and start listening on the ``0600`` ``SO_PEERCRED`` Unix socket."""
        af_unix = getattr(socket, "AF_UNIX", None)
        if af_unix is None:
            raise GrantError(
                "transport_unavailable",
                "RemoteBrokerServer requires POSIX AF_UNIX sockets.",
            )
        self._upstream.connect()
        ensure_private_dir(self._listen_path.parent)
        if os.name == "posix":
            os.chmod(self._listen_path.parent, 0o700)
        if self._listen_path.exists():
            self._listen_path.unlink()

        srv = socket.socket(af_unix, socket.SOCK_STREAM)
        old_umask = os.umask(0o177) if os.name == "posix" else None
        try:
            srv.bind(str(self._listen_path))
            if os.name == "posix":
                os.chmod(self._listen_path, 0o600)
            srv.listen(32)
        except BaseException:
            srv.close()
            raise
        finally:
            if old_umask is not None:
                os.umask(old_umask)

        with self._lock:
            self._server_sock = srv
            self._running = True
            self._accept_thread = threading.Thread(
                target=self._accept_loop,
                args=(srv,),
                name="clio-remote-broker-accept",
                daemon=True,
            )
            self._accept_thread.start()
        return self._listen_path

    def stop(self) -> None:
        with self._lock:
            self._running = False
            srv = self._server_sock
            self._server_sock = None
            clients = list(self._clients)
            self._clients.clear()
            self._cache.clear()
        if srv is not None:
            with contextlib.suppress(OSError):
                srv.close()
        for conn in clients:
            with contextlib.suppress(OSError):
                conn.close()
        self._upstream.close()
        with contextlib.suppress(OSError):
            self._listen_path.unlink(missing_ok=True)
        self._materializer.wipe_all()

    def _accept_loop(self, srv: socket.socket) -> None:
        expected_uid = getattr(os, "getuid", lambda: -1)()
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            peer_uid = _peer_uid(conn)
            if expected_uid >= 0 and peer_uid != expected_uid:
                logger.warning(
                    "remote_broker_rejected_peer expected_uid=%s peer_uid=%s",
                    expected_uid,
                    peer_uid,
                )
                with contextlib.suppress(OSError):
                    conn.close()
                continue
            with self._lock:
                if not self._running:
                    with contextlib.suppress(OSError):
                        conn.close()
                    return
                self._clients.add(conn)
            threading.Thread(
                target=self._serve_client,
                args=(conn,),
                name=f"clio-remote-broker-cli-{secrets.token_hex(3)}",
                daemon=True,
            ).start()

    def _serve_client(self, conn: socket.socket) -> None:
        buf = bytearray()
        try:
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buf.extend(chunk)
                if len(buf) > _MAX_WIRE_LINE_BYTES:
                    return
                while True:
                    nl = buf.find(b"\n")
                    if nl < 0:
                        break
                    raw_line = bytes(buf[:nl]).strip()
                    del buf[: nl + 1]
                    if not raw_line:
                        continue
                    resp_frame = self._handle_client_line(raw_line)
                    conn.sendall((resp_frame.model_dump_json() + "\n").encode("utf-8"))
        except OSError:
            return
        finally:
            with self._lock:
                self._clients.discard(conn)
            with contextlib.suppress(OSError):
                conn.close()

    def _handle_client_line(self, raw_line: bytes) -> IssuerWireFrame:
        corr_id = "invalid"
        method: IssuerMethod = "acquire_credential"
        try:
            frame = IssuerWireFrame.model_validate(json.loads(raw_line.decode("utf-8")))
            corr_id = frame.correlation_id or corr_id
            if frame.method is not None:
                method = frame.method
        except Exception as exc:  # noqa: BLE001
            return IssuerWireFrame(
                frame_type="response",
                correlation_id=corr_id,
                method=method,
                ok=False,
                error=IssuerError(code="grant_malformed", message=f"Invalid wire frame: {exc}"),
            )

        if frame.frame_type != "request" or frame.method is None:
            return IssuerWireFrame(
                frame_type="response",
                correlation_id=corr_id,
                method=method,
                ok=False,
                error=IssuerError(code="grant_malformed", message="Expected request frame."),
            )

        try:
            if frame.method == "acquire_credential":
                req = AcquireCredentialRequest.model_validate(frame.payload)
                resp = self._handle_acquire(req)
                return IssuerWireFrame(
                    frame_type="response",
                    correlation_id=frame.correlation_id,
                    method="acquire_credential",
                    ok=True,
                    payload=resp.model_dump(mode="json"),
                )
            if frame.method == "revoke":
                req_rev = RevokeGrantRequest.model_validate(frame.payload)
                resp_rev = self._upstream.revoke(req_rev)
                self._apply_revocation(req_rev.grant_id, req_rev.reason)
                return IssuerWireFrame(
                    frame_type="response",
                    correlation_id=frame.correlation_id,
                    method="revoke",
                    ok=True,
                    payload=resp_rev.model_dump(mode="json"),
                )
            upstream_resp = self._upstream.request_frame(frame.method, frame.payload)
            return IssuerWireFrame(
                frame_type="response",
                correlation_id=frame.correlation_id,
                method=frame.method,
                ok=True,
                payload=upstream_resp.payload,
            )
        except GrantError as exc:
            if exc.code == "grant_revoked":
                gid = exc.detail.get("grant_id") or str(
                    frame.payload.get("grant", {}).get("grant_id", "")
                    if isinstance(frame.payload.get("grant"), Mapping)
                    else ""
                )
                if gid:
                    self._apply_revocation(gid, exc.message)
            return IssuerWireFrame(
                frame_type="response",
                correlation_id=frame.correlation_id,
                method=frame.method,
                ok=False,
                error=exc.to_issuer_error(),
            )
        except ValidationError as exc:
            return IssuerWireFrame(
                frame_type="response",
                correlation_id=frame.correlation_id,
                method=frame.method,
                ok=False,
                error=IssuerError(code="grant_malformed", message=str(exc)),
            )

    def _handle_acquire(self, request: AcquireCredentialRequest) -> AcquireCredentialResponse:
        gid = request.grant.grant_id
        with self._lock:
            revoked_reason = self._revoked_grants.get(gid)
        if revoked_reason is not None:
            raise GrantError(
                "grant_revoked",
                f"Grant '{gid}' has been revoked ({revoked_reason}).",
                detail={"grant_id": gid},
            )

        cache_key = (
            gid,
            request.resource,
            tuple(sorted(request.actions)),
            request.resource_server or "",
        )
        now = time.time()
        margin = max(float(request.min_ttl_s), _CACHE_SAFETY_MARGIN_S)
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached is not None and (cached.expires_at_s - now) >= margin:
                return cached.response

        resp = self._upstream.acquire_credential(request)
        try:
            exp_s = parse_utc_iso(resp.expires_at)
        except GrantError:
            exp_s = now + 60.0
        with self._lock:
            if gid in self._revoked_grants:
                raise GrantError(
                    "grant_revoked",
                    f"Grant '{gid}' was revoked during credential acquisition.",
                    detail={"grant_id": gid},
                )
            self._cache[cache_key] = _RemoteCachedCredential(response=resp, expires_at_s=exp_s)
        return resp

    def _apply_revocation(self, grant_id: str, reason: str) -> None:
        with self._lock:
            self._revoked_grants[grant_id] = reason
            stale = [k for k in self._cache if k[0] == grant_id]
            for k in stale:
                self._cache.pop(k, None)
        self._materializer.wipe_grant(grant_id)

    def _on_upstream_push(self, frame: IssuerWireFrame) -> None:
        if frame.push_kind == "grant_revoked":
            try:
                push = GrantRevokedPush.model_validate(frame.payload)
                self._apply_revocation(push.grant_id, push.reason)
            except Exception:  # noqa: BLE001
                logger.debug("Malformed grant_revoked push payload", exc_info=True)
        wire = (frame.model_dump_json() + "\n").encode("utf-8")
        with self._lock:
            clients = list(self._clients)
        for conn in clients:
            with contextlib.suppress(OSError):
                conn.sendall(wire)


# ---------------------------------------------------------------------------
# Remote agent runtime: RemoteGrantSession (consumes CLIO_RELAY_ISSUER_SOCK)
# ---------------------------------------------------------------------------


@dataclass
class _RemoteGrantEntry:
    """One independent signed grant held by a :class:`RemoteGrantSession`."""

    grant: Grant
    client: CredentialClient
    providers: frozenset[str]
    revoked: bool = False
    revocation_reason: str = ""


class RemoteGrantSession:
    """In-process remote Grant consumer for a CLIO agent running on a remote host (e.g., Ares).

    Reads short-lived credentials strictly over ``CLIO_RELAY_ISSUER_SOCK`` using
    one or more signed leaf :class:`Grant` objects + ephemeral ``sk_leaf`` keys
    (e.g., an independent inference grant and one or more data grants), caches
    them only in RAM, materializes CLI/plugin token files strictly on verified
    ``tmpfs``, and wipes RAM + ``tmpfs`` immediately for each revoked grant
    upon ``grant_revoked``.
    """

    def __init__(
        self,
        *,
        grant: Grant,
        leaf_private_key_b64: str,
        socket_path: str | Path,
        extra_grants: Sequence[tuple[Grant, str]] = (),
        catalog: ProviderCatalog | None = None,
        tmpfs_base_dir: Path | None = None,
        require_tmpfs_on_linux: bool = True,
        harden_process: bool = True,
        disable_dumpable: bool = False,
    ) -> None:
        self._hardening = (
            harden_broker_process(disable_dumpable=disable_dumpable) if harden_process else None
        )
        self._catalog = catalog or default_provider_catalog()
        self._grant = grant
        self._transport = UnixSocketIssuerClient(
            socket_path,
            on_push=self._on_push,
        )
        self._entries: list[_RemoteGrantEntry] = []
        self._entries_by_id: dict[str, _RemoteGrantEntry] = {}
        self._provider_entry: dict[str, _RemoteGrantEntry] = {}
        for g, key_b64 in ((grant, leaf_private_key_b64), *tuple(extra_grants)):
            providers = frozenset(self._resolve_grant_providers(g, self._catalog))
            entry = _RemoteGrantEntry(
                grant=g,
                client=CredentialClient(
                    grant=g,
                    holder_private_key=private_key_from_b64(key_b64),
                    issuer=self._transport,
                ),
                providers=providers,
            )
            self._entries.append(entry)
            self._entries_by_id[g.grant_id] = entry
            for pid in providers:
                self._provider_entry.setdefault(pid, entry)
        self._client = self._entries[0].client
        self._materializer = TmpfsMaterializer(
            tmpfs_base_dir,
            scope=f"agent-{os.getpid()}-{secrets.token_hex(4)}",
            require_tmpfs_on_linux=require_tmpfs_on_linux,
        )
        self._lock = threading.RLock()
        self._cache: dict[tuple[str, str, str, tuple[str, ...], str], _RemoteCachedCredential] = {}
        self._revocation_callbacks: list[Callable[[GrantRevokedPush], None]] = []
        self._providers: frozenset[str] = frozenset(self._provider_entry.keys())
        self._transport.connect()

    @staticmethod
    def _resolve_grant_providers(grant: Grant, catalog: ProviderCatalog) -> list[str]:
        found: list[str] = []
        for perm in grant.blocks[-1].permissions:
            spec = catalog.resolve_for_resource(perm.resource)
            if spec is not None and spec.provider_id not in found:
                found.append(spec.provider_id)
        return found

    def _entry_for_provider(self, provider_id: str) -> _RemoteGrantEntry:
        norm = provider_id.strip().lower()
        return self._provider_entry.get(norm, self._entries[0])

    @property
    def grant(self) -> Grant:
        return self._grant

    @property
    def grant_id(self) -> str:
        return self._grant.grant_id

    @property
    def hardening(self) -> ProcessHardeningStatus | None:
        return self._hardening

    @property
    def materializer(self) -> TmpfsMaterializer:
        return self._materializer

    @property
    def providers(self) -> frozenset[str]:
        return self._providers

    @property
    def revoked(self) -> bool:
        with self._lock:
            return all(entry.revoked for entry in self._entries)

    @property
    def connected(self) -> bool:
        return not self.revoked and self._transport.is_connected

    def grant_id_for(self, provider_id: str) -> str:
        return self._entry_for_provider(provider_id).grant.grant_id

    def is_provider_revoked(self, provider_id: str) -> bool:
        entry = self._entry_for_provider(provider_id)
        with self._lock:
            return entry.revoked

    def revocation_reason_for(self, provider_id: str) -> str:
        entry = self._entry_for_provider(provider_id)
        with self._lock:
            return entry.revocation_reason

    def is_provider_connected(self, provider_id: str) -> bool:
        return not self.is_provider_revoked(provider_id) and self._transport.is_connected

    def on_revoked(self, callback: Callable[[GrantRevokedPush], None]) -> Callable[[], None]:
        with self._lock:
            self._revocation_callbacks.append(callback)

        def _unsub() -> None:
            with self._lock:
                with contextlib.suppress(ValueError):
                    self._revocation_callbacks.remove(callback)

        return _unsub

    def covers_provider(self, provider_id: str) -> bool:
        return provider_id.strip().lower() in self._providers

    def location_for(self, provider_id: str) -> CredentialLocationInfo:
        norm = provider_id.strip().lower()
        entry = self._entry_for_provider(norm)
        with self._lock:
            is_revoked = entry.revoked
            reason = entry.revocation_reason
        detail = (
            f"Grant revoked ({reason})"
            if is_revoked
            else ("" if self._transport.is_connected else "Relay issuer link disconnected")
        )
        return CredentialLocationInfo(
            backend="memory",
            store_label="Remote Grant Broker (laptop_relay)",
            scope=f"grant:{entry.grant.grant_id}/{norm}",
            locked=is_revoked,
            policy_locked=False,
            detail=detail,
        )

    def _default_resource_and_actions(
        self, provider_id: str, entry: _RemoteGrantEntry
    ) -> tuple[str, list[str]]:
        norm = provider_id.strip().lower()
        for perm in entry.grant.blocks[-1].permissions:
            spec = self._catalog.resolve_for_resource(perm.resource)
            if spec is not None and spec.provider_id == norm:
                return perm.resource, list(perm.actions)
        return f"{norm}:*", ["read"]

    def acquire_provider_credential(
        self,
        provider_id: str,
        *,
        resource: str | None = None,
        actions: Sequence[str] | None = None,
        min_ttl_s: int = 0,
        resource_server: str | None = None,
    ) -> AcquireCredentialResponse:
        """Acquire a short-lived credential for ``provider_id`` from the remote Issuer."""
        norm = provider_id.strip().lower()
        entry = self._entry_for_provider(norm)
        with self._lock:
            if entry.revoked:
                raise GrantError(
                    "grant_revoked",
                    f"Grant '{entry.grant.grant_id}' has been revoked ({entry.revocation_reason}).",
                    detail={"grant_id": entry.grant.grant_id, "provider_id": norm},
                )
        default_res, default_acts = self._default_resource_and_actions(norm, entry)
        eff_res = resource or default_res
        eff_acts = tuple(sorted(actions or default_acts))
        cache_key = (entry.grant.grant_id, norm, eff_res, eff_acts, resource_server or "")
        now = time.time()
        margin = max(float(min_ttl_s), _CACHE_SAFETY_MARGIN_S)
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached is not None and (cached.expires_at_s - now) >= margin:
                return cached.response

        try:
            resp = entry.client.acquire(
                resource=eff_res,
                actions=list(eff_acts),
                min_ttl_s=min_ttl_s,
                provider_id=norm,
                resource_server=resource_server,
            )
        except GrantError as exc:
            if exc.code == "grant_revoked":
                self._mark_revoked(exc.message, grant_id=entry.grant.grant_id)
            raise

        try:
            exp_s = parse_utc_iso(resp.expires_at)
        except GrantError:
            exp_s = now + 60.0
        with self._lock:
            if entry.revoked:
                raise GrantError(
                    "grant_revoked",
                    f"Grant '{entry.grant.grant_id}' was revoked during credential acquisition.",
                    detail={"grant_id": entry.grant.grant_id, "provider_id": norm},
                )
            self._cache[cache_key] = _RemoteCachedCredential(response=resp, expires_at_s=exp_s)
        return resp

    def materialize_provider_file(
        self,
        provider_id: str,
        *,
        resource: str | None = None,
        actions: Sequence[str] | None = None,
        min_ttl_s: int = 0,
        resource_server: str | None = None,
    ) -> Path:
        """Acquire a short-lived token and write it to verified ``tmpfs`` (``0600``)."""
        entry = self._entry_for_provider(provider_id)
        resp = self.acquire_provider_credential(
            provider_id,
            resource=resource,
            actions=actions,
            min_ttl_s=min_ttl_s,
            resource_server=resource_server,
        )
        return self._materializer.materialize_account_grant_file(
            entry.grant.grant_id,
            provider_id,
            access_token=resp.credential,
            expires_at=resp.expires_at,
            resource_server=resource_server or "",
        )

    def _mark_revoked(self, reason: str, *, grant_id: str | None = None) -> None:
        target_id = grant_id or self._grant.grant_id
        with self._lock:
            entry = self._entries_by_id.get(target_id)
            if entry is not None:
                entry.revoked = True
                entry.revocation_reason = reason
            for key in [k for k in self._cache if k[0] == target_id]:
                self._cache.pop(key, None)
        self._materializer.wipe_grant(target_id)

    def _on_push(self, frame: IssuerWireFrame) -> None:
        if frame.push_kind != "grant_revoked":
            return
        try:
            push = GrantRevokedPush.model_validate(frame.payload)
        except Exception:  # noqa: BLE001
            return
        if push.grant_id not in self._entries_by_id:
            return
        self._mark_revoked(push.reason, grant_id=push.grant_id)
        with self._lock:
            callbacks = list(self._revocation_callbacks)
        for cb in callbacks:
            with contextlib.suppress(Exception):
                cb(push)

    def close(self) -> None:
        self._transport.close()
        with self._lock:
            self._cache.clear()
        self._materializer.wipe_all()

    @classmethod
    def from_env(cls) -> RemoteGrantSession | None:
        """Instantiate from ``CLIO_RELAY_ISSUER_SOCK`` + ``CLIO_GRANT_BUNDLE_FILE`` if both set.

        Accepts either a single-grant JSON object ``{"grant": ..., "leaf_private_key_b64": ...}``
        or a multi-grant bundle ``{"grants": [{"grant": ..., "leaf_private_key_b64": ...}, ...]}``
        so an agent can hold independent inference and data grants with independent revocation.
        """
        sock = os.environ.get(CLIO_RELAY_ISSUER_SOCK_ENV, "").strip()
        bundle_path = os.environ.get(CLIO_GRANT_BUNDLE_FILE_ENV, "").strip()
        if not sock or not bundle_path:
            return None
        path = Path(bundle_path)
        if not path.is_file():
            raise GrantError(
                "grant_malformed",
                f"CLIO_GRANT_BUNDLE_FILE '{path}' does not exist.",
            )
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping):
            raise GrantError("grant_malformed", "Grant bundle file must be a JSON object.")
        raw_items: list[Mapping[str, Any]]
        if isinstance(raw.get("grants"), list):
            raw_items = [item for item in raw["grants"] if isinstance(item, Mapping)]
            if not raw_items:
                raise GrantError("grant_malformed", "Grant bundle 'grants' list is empty.")
        else:
            raw_items = [raw]
        parsed: list[tuple[Grant, str]] = []
        for item in raw_items:
            grant = Grant.model_validate(item.get("grant"))
            leaf_priv = str(item.get("leaf_private_key_b64") or "").strip()
            if not leaf_priv:
                raise GrantError(
                    "grant_malformed",
                    "Grant bundle entry is missing 'leaf_private_key_b64'.",
                )
            parsed.append((grant, leaf_priv))
        first_grant, first_key = parsed[0]
        return cls(
            grant=first_grant,
            leaf_private_key_b64=first_key,
            extra_grants=parsed[1:],
            socket_path=sock,
        )


_REMOTE_SESSION_LOCK = threading.Lock()
_ACTIVE_REMOTE_SESSION: RemoteGrantSession | None = None
_ACTIVE_REMOTE_SESSION_ENV_KEY: tuple[str, str] | None = None


def get_active_remote_grant_session() -> RemoteGrantSession | None:
    """Return the active :class:`RemoteGrantSession` when configured via env, else ``None``."""
    global _ACTIVE_REMOTE_SESSION, _ACTIVE_REMOTE_SESSION_ENV_KEY
    sock = os.environ.get(CLIO_RELAY_ISSUER_SOCK_ENV, "").strip()
    bundle = os.environ.get(CLIO_GRANT_BUNDLE_FILE_ENV, "").strip()
    if not sock or not bundle:
        return None
    env_key = (sock, bundle)
    with _REMOTE_SESSION_LOCK:
        if _ACTIVE_REMOTE_SESSION is not None and _ACTIVE_REMOTE_SESSION_ENV_KEY == env_key:
            return _ACTIVE_REMOTE_SESSION
        if _ACTIVE_REMOTE_SESSION is not None:
            _ACTIVE_REMOTE_SESSION.close()
        _ACTIVE_REMOTE_SESSION = RemoteGrantSession.from_env()
        _ACTIVE_REMOTE_SESSION_ENV_KEY = env_key
        return _ACTIVE_REMOTE_SESSION


def reset_active_remote_grant_session() -> None:
    """Close and clear the cached :class:`RemoteGrantSession`."""
    global _ACTIVE_REMOTE_SESSION, _ACTIVE_REMOTE_SESSION_ENV_KEY
    with _REMOTE_SESSION_LOCK:
        if _ACTIVE_REMOTE_SESSION is not None:
            _ACTIVE_REMOTE_SESSION.close()
        _ACTIVE_REMOTE_SESSION = None
        _ACTIVE_REMOTE_SESSION_ENV_KEY = None
