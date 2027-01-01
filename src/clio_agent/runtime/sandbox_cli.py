"""The ``clio sandbox`` CLI verb: ``setup`` / ``status`` — Codex-backed (B-codex-5).

Owner module for the ``clio sandbox setup`` / ``clio sandbox status`` CLI. ``ui/cli.py`` only
parses argv and dispatches to :func:`run_sandbox_cli` (no accretion), exactly as it does for
``doctor``. This module replaces the deleted srt provisioning CLI (``sandbox_provision.py``); the
Codex-specific provisioning primitives it orchestrates live in
:mod:`clio_agent.runtime.sandbox_codex`.

* ``clio sandbox status`` (the default) renders the ``sandbox`` doctor row standalone (reuses
  :func:`~clio_agent.runtime.sandbox.probe_sandbox`).
* ``clio sandbox setup`` provisions the Codex **Windows** write fence: a ONE-TIME self-elevating
  ``codex sandbox`` run that fires codex's setup helper (creating the dedicated
  ``codexsandbox*`` accounts), then — crucially, #1026 no-false-green — VERIFIES enforcement
  before claiming provisioned and records the verdict in the clio-owned marker. Off-win32 setup is
  a typed no-op: codex uses Seatbelt/bubblewrap there, so there is nothing to provision.

HARD SAFETY RULE — the self-elevating ``codex sandbox`` run MUTATES the machine (creates the
``codexsandbox*`` accounts) and pops a UAC prompt, so it is guarded to run ONLY on real win32 and
is NEVER invoked from unit tests: every test injects a fake ``elevator`` / ``verifier`` /
``gate``. :func:`_elevated_codex_setup` asserts ``sys.platform == "win32"`` before touching
ShellExecute — it is the owner-gated manual live gate (``clio sandbox setup``), not a unit path.

PRECONDITIONS ARE TYPED, NEVER RAW: codex absent / below the validated floor yields a typed
reason + the exact install pointer (``npm install -g @openai/codex``), never a stack trace.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from clio_agent.runtime import windows_entries
from clio_agent.runtime.acl_parallel import apply_grant, grant_inherited_read_execute
from clio_agent.runtime.fleet_runtime_paths import (
    CODEX_SANDBOX_USERS,
    FleetGrant,
    build_fleet_runtime_grant_plan,
)

logger = logging.getLogger(__name__)

#: The exact pointer surfaced to a user missing codex (typed guidance, never a raw error).
CODEX_INSTALL_POINTER = "npm install -g @openai/codex"

# Setup OUTCOME statuses (the actions setup can report — a typed verdict the CLI branches on).
STATUS_NOT_WINDOWS = "not_windows"
OUTCOME_ALREADY_PROVISIONED = "already_provisioned"
OUTCOME_PROVISIONED = "provisioned"
OUTCOME_CODEX_ABSENT = "codex_absent"
OUTCOME_SETUP_FAILED = "codex_setup_failed"
OUTCOME_ENFORCEMENT_UNVERIFIED = "codex_enforcement_unverified"

# Typed reasons (no silent fallback — every state explains itself).
REASON_NOT_WINDOWS = "not_windows"
REASON_ALREADY_PROVISIONED = "codex_already_provisioned"
REASON_PROVISIONED = "codex_windows_provisioned"
REASON_SETUP_FAILED = "codex_windows_setup_failed"


@dataclass(frozen=True)
class CodexProvisionResult:
    """Outcome of a ``clio sandbox setup`` run (a typed, loggable record).

    Attributes:
        ok: Whether the Codex Windows fence is provisioned + enforcement-verified after this call
            (True for both a fresh provision AND an idempotent already-provisioned no-op).
        status: One of the ``OUTCOME_*`` / :data:`STATUS_NOT_WINDOWS` tokens.
        reason: A machine-stable typed reason.
        detail: A short human-readable evidence string.
        next_action: The guided next step when action is still required (else "No action ...").
        elevated: Whether this call actually invoked the self-elevation (a UAC prompt).
    """

    ok: bool
    status: str
    reason: str
    detail: str = ""
    next_action: str = ""
    elevated: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# The self-elevating Codex setup step (guarded — win32 only, never unit-run).   #
# --------------------------------------------------------------------------- #

# The real elevation is defined ONLY on win32 (``ctypes.wintypes`` is Windows-only; the
# ``SHELLEXECUTEINFOW`` struct and its launcher live in runtime/win_shell_execute.py); the
# non-win32 branch
# defines a raising stub of the SAME name so the module-scope caller resolves it on every
# platform (mypy analyses the Linux branch) while the win32 names are never referenced off it.
if sys.platform == "win32":  # pragma: no cover - win32 live gate only (CI runs on Linux)
    from clio_agent.runtime.win_shell_execute import (
        launch_elevated_codex_setup as _launch_elevated_codex_setup,
    )

    def _elevated_codex_setup(binary: str) -> tuple[bool, str]:
        """Fire codex's one-time elevated Windows sandbox setup under a SINGLE UAC. win32 only.

        THE machine-mutating, UAC-popping step: a trivial ELEVATED ``codex sandbox`` run creates
        codex's dedicated ``codexsandbox*`` accounts (codex's setup helper runs on the first
        elevated use). An ``[windows] sandbox = "elevated"`` ``-p`` layer over a throwaway allow
        dir is materialized, and ``codex sandbox … -- cmd /c exit`` is launched via
        ``ShellExecuteExW`` with the ``runas`` verb. Returns ``(ok, detail)``; never raises for a
        non-zero exit. The owner-gated MANUAL LIVE GATE — never exercised by CI (unit tests inject
        a fake ``elevator``).
        """
        import tempfile  # noqa: PLC0415 - only on the live-gate path

        from clio_agent.runtime import sandbox_codex as scx  # noqa: PLC0415

        with tempfile.TemporaryDirectory(prefix="clio-agent-codex-setup-") as allow:
            profile = scx.synthesize_codex_profile([allow], firewalled=True)
            layer = scx.write_codex_layer("clio-setup", profile, elevated=True)
            argv = [
                *scx.codex_prefix(binary, "clio-setup", allow, layer_name=layer),
                "cmd",
                "/c",
                "exit",
            ]
            # The approved command uses this allow directory. Keep it alive
            # until the elevated helper finishes, including time spent in UAC.
            try:
                return _launch_elevated_codex_setup(argv)
            finally:
                scx.release_codex_layer(layer)

else:

    def _elevated_codex_setup(binary: str) -> tuple[bool, str]:  # pragma: no cover
        """Non-win32 stub: codex setup elevation is win32-only; the caller guards on platform."""
        raise RuntimeError("codex Windows sandbox setup elevation is win32-only")


def _run_icacls(argv: list[str]) -> tuple[int, str]:  # pragma: no cover - live win32 only
    """Run one ``icacls`` invocation; return ``(returncode, combined_output)``. Never raises."""
    import subprocess  # noqa: PLC0415 - only on the live-gate path

    try:
        proc = subprocess.run(  # noqa: S603
            argv,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, f"{type(exc).__name__}: {exc}"
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def grant_fleet_runtime_access(
    *,
    runner: Optional[Callable[[list[str]], tuple[int, str]]] = None,
    plan: Optional[Sequence[FleetGrant]] = None,
    platform: str = sys.platform,
    combine_users: bool = False,
    parallel: Optional[Callable[[str, Sequence[str]], Any]] = None,
) -> list[dict[str, Any]]:
    """Grant the codex restricted sandbox users read+exec on the fleet runtime (Windows only).

    After the ``codexsandbox*`` accounts exist, ``CreateProcessAsUserW`` still fails ``WinError 5``
    unless those users can read+exec the launcher + uv-managed python/tools + clio-kit cache the
    fleet execs (the per-user profile tree denies them by default). This runs ``icacls`` per path
    per user (:meth:`FleetGrant.icacls_argv`), emitting a STRUCTURED reason record per grant
    (``granted`` / ``skipped_missing`` / ``failed`` / ``skipped_not_windows``) — never a silent
    step. A missing path is a typed skip; a non-zero ``icacls`` is a typed failure that is
    logged and returned for setup to reject. ``runner`` / ``plan`` are injected by
    tests so no real ``icacls`` runs. ``combine_users`` grants all users in one operation;
    any failure marks every user unsuccessful so a partial operation cannot be cached.
    A combined inherited grant first tries ``parallel`` (by default the identical
    subtree-parallel grant in :mod:`clio_agent.runtime.acl_parallel`, live Windows only)
    and falls back to ``icacls`` on any error.
    Returns the per-grant reason records (for the caller/trace).
    """
    reasons: list[dict[str, Any]] = []
    if not platform.startswith("win"):
        logger.info("fleet-runtime grant skipped reason=not_windows")
        reasons.append({"grant": "fleet_runtime_access", "status": "skipped_not_windows"})
        return reasons
    grants = list(plan) if plan is not None else build_fleet_runtime_grant_plan()
    run = runner if runner is not None else _run_icacls
    if parallel is None and runner is None and os.name == "nt":
        parallel = grant_inherited_read_execute
    for grant in grants:
        if not grant.exists:
            logger.info(
                "fleet-runtime grant skipped reason=path_missing label=%s path=%s",
                grant.label,
                grant.path,
            )
            reasons.append({"grant": grant.label, "path": grant.path, "status": "skipped_missing"})
            continue
        for argv in grant.icacls_argv(combine_users=combine_users):
            users = grant.users if combine_users else (argv[3].split(":", 1)[0],)
            rc, out = apply_grant(grant, argv, run, parallel if combine_users else None)
            for user in users:
                record: dict[str, Any] = {
                    "grant": grant.label,
                    "path": grant.path,
                    "user": user,
                    "status": "granted" if rc == 0 else "failed",
                    "rc": rc,
                }
                if rc == 0:
                    logger.info(
                        "fleet-runtime grant ok label=%s path=%s user=%s",
                        grant.label,
                        grant.path,
                        user,
                    )
                else:
                    record["detail"] = out.strip()[:200]
                    logger.warning(
                        "fleet-runtime grant FAILED label=%s path=%s user=%s rc=%s: %s",
                        grant.label,
                        grant.path,
                        user,
                        rc,
                        out.strip()[:200],
                    )
                reasons.append(record)
    return reasons


#: What the one administrator step adds to this computer.
WHAT_SETUP_ADDS = (
    "This adds two local accounts for the agent's commands (CodexSandboxOffline and "
    "CodexSandboxOnline), firewall rules that keep the first from every other computer, and "
    "access for both to read CLIO's programs. Plugins run in Windows containers, which need no "
    "approval. CLIO's uninstaller takes its access entries off your folders again."
)


def _keep(grants: Sequence[Mapping[str, Any]]) -> None:
    """Write down what the accounts were given outside CLIO's folders, for the uninstaller."""
    for row in grants:
        if row.get("status") == "granted" and row.get("path"):
            windows_entries.keep(Path(str(row["path"])), CODEX_SANDBOX_USERS)


def provision_codex_windows(
    *,
    detection: Any = None,
    elevator: Any = None,
    verifier: Any = None,
    marker_writer: Any = None,
    gate: Any = None,
    grantor: Any = None,
    helper_preparer: Callable[[Path, str], dict[str, Any]] | None = None,
    allow_elevation: bool = True,
    platform: str = sys.platform,
    progress: Callable[[str], None] | None = None,
    mxc_preparer: Callable[..., dict[str, Any]] | None = None,
) -> CodexProvisionResult:
    """Idempotently provision the Codex Windows write fence (``clio sandbox setup``) (B-codex-5).

    Flow:

    * off-win32 → typed no-op (:data:`STATUS_NOT_WINDOWS`); codex fences automatically there;
    * codex absent / below the validated floor → the typed install pointer, NO elevation;
    * supported MXC → prove filesystem exclusions and network denial, then reuse
      the qualified native backend WITHOUT accounts, helpers, elevation or ACLs;
    * already provisioned + enforcement-verified → idempotent no-op
      (:data:`OUTCOME_ALREADY_PROVISIONED`), ZERO prompts;
    * accounts present but this installation has no verified receipt → grant runtime access and
      verify the existing fence WITHOUT repeating account creation or a UAC prompt;
    * accounts absent → one self-elevating ``codex sandbox`` setup (creates the ``codexsandbox*``
      accounts), GRANT those restricted users read+exec on the fleet runtime they must launch
      (:func:`grant_fleet_runtime_access` — else ``CreateProcessAsUserW`` fails ``WinError 5``),
      then run the real enforcement check
      (:func:`~clio_agent.runtime.sandbox_codex.verify_codex_enforcement`), persist its verdict in
      the marker, and RE-GATE. A provisioned account whose fence does NOT actually enforce a
      confined write is the honest :data:`OUTCOME_ENFORCEMENT_UNVERIFIED` (advisory-policy
      degrade), never a false green (#1026).

    Every machine-mutating step is injectable so the whole flow is unit-pinnable with fakes:
    ``elevator`` (the UAC elevation), ``verifier`` (the enforcement probe), ``marker_writer`` (the
    marker persist), ``gate`` (the cached provisioned+verified probe) and ``grantor`` (the
    fleet-runtime RX grants) are NEVER their real machine-touching implementations in tests. The
    per-grant reasons land on ``result.extra['fleet_runtime_grants']``. Returns a typed
    :class:`CodexProvisionResult`.
    """
    from clio_agent.runtime import sandbox_codex as scx  # noqa: PLC0415

    if not platform.startswith("win"):
        return CodexProvisionResult(
            ok=False,
            status=STATUS_NOT_WINDOWS,
            reason=REASON_NOT_WINDOWS,
            detail="Not Windows; codex uses Seatbelt/bubblewrap — there is nothing to provision.",
            next_action="No action required on this platform.",
        )

    det = detection if detection is not None else scx.detect_codex(platform=platform)
    if not (det.installed and det.reason == scx.REASON_CODEX_DETECTED):
        return CodexProvisionResult(
            ok=False,
            status=OUTCOME_CODEX_ABSENT,
            reason=det.reason,  # codex_not_installed / codex_version_unsupported
            detail=f"codex runtime not usable ({det.reason}); the Windows fence needs it.",
            next_action=f"Install/upgrade codex: `{CODEX_INSTALL_POINTER}`, then `clio sandbox setup`.",
        )

    from clio_agent.runtime.sandbox_codex_mxc import (  # noqa: PLC0415
        MXC_MIN_VERSION,
        PACKAGED_PYTHON_ACTION,
        REASON_MXC_PACKAGED_PYTHON,
        prepare_mxc,
    )
    from clio_agent.runtime.sandbox_codex_probe import (  # noqa: PLC0415
        RETRY_SETUP_ACTION,
        codex_firewalled,
        codex_setup_record,
        mxc_summary,
        probe_codex_windows_net,
    )

    mxc: dict[str, Any] = {}
    if scx.parse_version(det.version) >= MXC_MIN_VERSION:
        mxc = (mxc_preparer or prepare_mxc)(
            det.binary_path, det.version, progress=progress, retry_unavailable=allow_elevation
        )
        if mxc["status"] == "verified":
            return CodexProvisionResult(
                ok=True,
                status=OUTCOME_PROVISIONED,
                reason=mxc["reason"],
                detail="Native Windows MXC verified; no sandbox accounts, UAC or ACL grants required.",
                next_action="No action required.",
                extra={"implementation": "mxc"},
            )
        if mxc["status"] == "busy":
            return CodexProvisionResult(
                ok=False,
                status=OUTCOME_SETUP_FAILED,
                reason=mxc["reason"],
                detail="Another CLIO process is still verifying native protected execution.",
                next_action="Wait for that setup to finish, then retry Set up protected execution.",
                extra={"implementation": "mxc"},
            )
        if mxc["reason"] == REASON_MXC_PACKAGED_PYTHON:
            # CLIO's confined Python children use this same interpreter. Report the
            # cause now rather than behind the legacy grants and a minute-long check.
            return CodexProvisionResult(
                ok=False,
                status=OUTCOME_SETUP_FAILED,
                reason=mxc["reason"],
                detail=f"{mxc['detail']}.",
                next_action=PACKAGED_PYTHON_ACTION,
                extra={"implementation": "mxc"},
            )
        if progress:
            progress(
                f"Native MXC unavailable ({mxc['reason']}); checking legacy protected execution..."
            )
    from clio_agent.runtime.codex_desktop_access import ensure_runtime_access  # noqa: PLC0415

    grant_fn = grantor if grantor is not None else lambda: ensure_runtime_access(progress=progress)
    if det.source == scx.CODEX_SOURCE_BUNDLED:
        from clio_agent.runtime.codex_windows_helpers import (  # noqa: PLC0415
            CodexWindowsHelpersError,
            ensure_codex_windows_helpers,
        )

        try:
            (helper_preparer or ensure_codex_windows_helpers)(Path(det.binary_path), det.version)
        except CodexWindowsHelpersError as exc:
            return CodexProvisionResult(
                ok=False,
                status=OUTCOME_SETUP_FAILED,
                reason="codex_windows_helpers_unavailable",
                detail=str(exc),
                next_action="Retry Set up protected execution when the matching helper download is available.",
            )
    ready, reason = (
        gate(platform=platform)
        if gate is not None
        else scx.codex_windows_gate(platform=platform, binary=det.binary_path, version=det.version)
    )

    def elevate_setup() -> CodexProvisionResult | None:
        elevate = elevator if elevator is not None else _elevated_codex_setup
        if progress:
            progress(f"{WHAT_SETUP_ADDS} Windows asks for your approval once.")
        ok, detail = elevate(det.binary_path)
        if not ok:
            return CodexProvisionResult(
                ok=False,
                status=OUTCOME_SETUP_FAILED,
                reason=REASON_SETUP_FAILED,
                detail=detail,
                next_action="Re-run `clio sandbox setup` and approve the UAC prompt.",
                elevated=True,
            )
        if progress:
            progress("Sandbox accounts created. Preparing runtime access...")
        return None

    if ready:
        if progress:
            progress("Checking runtime access for the existing protected execution sandbox...")
        # All entry points reuse validated access receipts, repairing only changed roots.
        grant_reasons = grant_fn()
        if failed := _runtime_access_failure(grant_reasons):
            return failed
        _keep(grant_reasons)
        if allow_elevation and gate is None and not codex_firewalled():
            # An earlier CLIO set the accounts up, before it used the one the firewall holds.
            # Without a yes the sandbox stays as it was, and its network is reported as open.
            if failed := elevate_setup():
                logger.warning("windows firewall account not set up: %s", failed.detail)
                if not codex_setup_record().is_file():
                    return failed
            else:
                scx.write_codex_provision_marker(
                    det.version,
                    enforcement_verified=True,
                    enforcement_reason=scx.REASON_CODEX_ENFORCEMENT_VERIFIED,
                    net=probe_codex_windows_net(det.binary_path),
                )
        logger.info(
            "fleet-runtime grants (already-provisioned) statuses=%s",
            [r.get("status") for r in grant_reasons],
        )
        return CodexProvisionResult(
            ok=True,
            status=OUTCOME_ALREADY_PROVISIONED,
            reason=REASON_ALREADY_PROVISIONED,
            detail="Codex Windows write fence already provisioned; fleet-runtime access ensured.",
            next_action="No action required.",
            extra={"fleet_runtime_grants": grant_reasons},
        )

    # Re-prove an existing sandbox; never infer enforcement from account presence
    # or copy another installation's receipt. Only absent accounts need elevation,
    # or accounts this Codex last reported as needing its setup again.
    reverify = (scx.REASON_CODEX_ENFORCEMENT_UNVERIFIED, scx.REASON_CODEX_SETUP_STALE_VERSION)
    if reason == scx.REASON_CODEX_SETUP_STALE_VERSION and progress:
        progress(
            f"Codex changed since protected execution was verified "
            f"({scx.codex_receipt_version()} -> {det.version}); re-verifying..."
        )
    elevated = reason not in reverify or (
        gate is None and scx.codex_setup_refresh_required(det.version)
    )

    def setup_required(detail: str) -> CodexProvisionResult:
        return CodexProvisionResult(
            ok=False,
            status=OUTCOME_SETUP_FAILED,
            reason=scx.REASON_CODEX_WINDOWS_UNPROVISIONED,
            detail=detail,
            next_action="Open Infrastructure > CLIO hosts > Protected execution and select Set up protected execution.",
        )

    if elevated:
        if not allow_elevation:
            return setup_required(
                "Windows protected execution requires its one-time account setup."
            )
        if failed := elevate_setup():
            return failed

    # The codexsandbox* accounts now exist; grant them read+exec on the fleet runtime they must
    # launch (the launcher + uv-managed python/tools + clio-kit cache + Temp traverse) BEFORE the
    # enforcement probe spawns a confined child — CreateProcessAsUserW fails WinError 5 otherwise
    # (proven live). Own-profile DACL edit → no admin. Structured reasons kept on the result.
    if progress:
        progress("Preparing protected access to CLIO's runtime packages...")
    grant_reasons = grant_fn()
    if failed := _runtime_access_failure(grant_reasons, elevated=elevated):
        return failed
    _keep(grant_reasons)
    logger.info(
        "fleet-runtime grants applied statuses=%s",
        [r.get("status") for r in grant_reasons],
    )

    # The accounts are provisioned; now PROVE codex can actually enforce a confined write before
    # claiming the fence (#1026 — no false-green). Persist the verdict in the marker so the
    # ladder/doctor read an honest cached state without re-spawning codex every boot.
    verify = verifier if verifier is not None else scx.verify_codex_enforcement
    if progress:
        progress("Verifying protected execution...")
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    enforced, enforce_reason = verdict = verify(
        det.binary_path, str(paths.user_cache_dir()), platform=platform
    )
    (marker_writer if marker_writer is not None else scx.write_codex_provision_marker)(
        det.version,
        enforcement_verified=enforced,
        enforcement_reason=enforce_reason,
        net=probe_codex_windows_net(det.binary_path) if enforced else None,
    )
    if enforce_reason == scx.REASON_CODEX_WINDOWS_SETUP_REQUIRED and not elevated:
        # The accounts exist, but this Codex no longer accepts their setup.
        detail = getattr(verdict, "detail", "") or "Codex requires its setup again"
        if not allow_elevation:
            return setup_required(f"{detail}.")
        if failed := elevate_setup():
            return failed
        elevated = True
        grant_reasons = grant_fn()
        if failed := _runtime_access_failure(grant_reasons, elevated=True):
            return failed
        enforced, enforce_reason = verdict = verify(
            det.binary_path, str(paths.user_cache_dir()), platform=platform
        )
        (marker_writer if marker_writer is not None else scx.write_codex_provision_marker)(
            det.version,
            enforcement_verified=enforced,
            enforcement_reason=enforce_reason,
            net=probe_codex_windows_net(det.binary_path) if enforced else None,
        )
    if enforced:
        return CodexProvisionResult(
            ok=True,
            status=OUTCOME_PROVISIONED,
            reason=REASON_PROVISIONED,
            detail=(
                "Codex Windows write fence provisioned + enforcement verified (one-time UAC)."
                if elevated
                else "Existing Codex Windows write fence verified for this installation without UAC."
            ),
            next_action="No action required.",
            elevated=elevated,
            extra={"fleet_runtime_grants": grant_reasons},
        )
    # Setup ran and the accounts are real, but codex could NOT enforce a confined write on this
    # host. Report the honest degrade — clio runs on the advisory file policy.
    return CodexProvisionResult(
        ok=False,
        status=OUTCOME_ENFORCEMENT_UNVERIFIED,
        reason=enforce_reason or scx.REASON_CODEX_ENFORCEMENT_UNVERIFIED,
        detail=(
            "Protected execution could not be verified on this host, so no OS write fence is "
            f"in force. {mxc_summary(mxc)}Windows sandbox accounts ({enforce_reason}): "
            f"{getattr(verdict, 'detail', '') or 'the confined write was not refused'}."
        ),
        next_action=RETRY_SETUP_ACTION,
        elevated=elevated,
        extra={"fleet_runtime_grants": grant_reasons},
    )


# --------------------------------------------------------------------------- #
# The CLI verb: `clio sandbox setup` / `clio sandbox status` (cli.py dispatches).#
# --------------------------------------------------------------------------- #


def _runtime_access_failure(
    grants: list[dict[str, Any]], *, elevated: bool = False
) -> CodexProvisionResult | None:
    if not any(item.get("status") == "failed" for item in grants):
        return None
    return CodexProvisionResult(
        ok=False,
        status=OUTCOME_SETUP_FAILED,
        reason="fleet_runtime_access_failed",
        detail="Could not prepare protected access to CLIO's runtime packages.",
        next_action="Retry Set up protected execution and inspect Technical details if it fails again.",
        elevated=elevated,
        extra={"fleet_runtime_grants": grants},
    )


def run_sandbox_cli(
    action: Optional[str], *, json_output: bool = False, assume_yes: bool = False
) -> int:
    """Dispatch the ``sandbox`` CLI verb (``setup`` / ``status``). Returns the process exit code.

    ``ui/cli.py`` only parses argv and calls this (no accretion). ``status`` (the default) renders
    the ``sandbox`` doctor row standalone; ``setup`` runs the idempotent one-time Codex Windows
    provisioning. ``assume_yes`` is accepted for CLI-parity (Codex setup pops a native UAC prompt,
    not an in-terminal consent). Both emit typed, guided output — never a raw traceback.
    """
    act = (action or "status").strip().lower()
    if act == "status":
        return _sandbox_status_cli(json_output=json_output)
    if act == "setup":
        return _sandbox_setup_cli(json_output=json_output)
    if act == "reclaim":
        return _sandbox_reclaim_cli(json_output=json_output)
    _print(
        f"unknown sandbox action: {act!r} (expected setup, status or reclaim)",
        json_output,
        err=True,
    )
    return 2


def _sandbox_reclaim_cli(*, json_output: bool) -> int:
    """Give the person full control of the current folder, through the fence's identity.

    For files a fenced child made owner-only (Python's ``mkdtemp``), which the person can
    neither open nor delete without administrator rights.
    """
    from clio_agent.runtime.fenced_removal import grant_person  # noqa: PLC0415
    from clio_agent.runtime.sandbox import install_sandbox  # noqa: PLC0415

    install_sandbox()
    folder = Path.cwd()
    ok = grant_person(folder, why="cli_reclaim")
    verdict = "you now have full control of" if ok else "could not give you control of"
    _print(f"{verdict} {folder} (details in the trace)", json_output, err=not ok)
    return 0 if ok else 1


def _sandbox_status_cli(*, json_output: bool) -> int:
    """Render the ``sandbox`` doctor row standalone (reuses :func:`probe_sandbox`)."""
    from clio_agent.runtime.sandbox import install_sandbox  # noqa: PLC0415
    from clio_agent.runtime.sandbox_doctor import probe_sandbox  # noqa: PLC0415

    install_sandbox()  # resolve THIS process's backend so the row is real (no server needed)
    row = probe_sandbox()
    if json_output:
        import json  # noqa: PLC0415

        print(json.dumps(row.to_dict(), indent=2))
        return 0
    _render_status_row(row)
    return 0


def _sandbox_setup_cli(*, json_output: bool) -> int:
    """Run ``clio sandbox setup`` — the one-time Codex Windows provisioning (typed, guided).

    Off-Windows this is a typed no-op (codex fences automatically). On Windows it fires codex's
    one-time elevated setup (a native UAC prompt), verifies enforcement, and reports the typed
    verdict.
    """
    if not sys.platform.startswith("win"):
        msg = (
            "No setup needed on this platform: codex resolves an automatic per-process fence "
            "(Seatbelt/bubblewrap). `clio sandbox setup` provisions the one-time Codex Windows "
            "write fence only."
        )
        _print(
            msg, json_output, payload={"status": STATUS_NOT_WINDOWS, "reason": REASON_NOT_WINDOWS}
        )
        return 0
    result = provision_codex_windows(
        progress=lambda detail: print(detail, file=sys.stderr, flush=True)
    )
    if json_output:
        import json  # noqa: PLC0415

        print(
            json.dumps(
                {
                    "ok": result.ok,
                    "status": result.status,
                    "reason": result.reason,
                    "detail": result.detail,
                    "next_action": result.next_action,
                    "elevated": result.elevated,
                },
                indent=2,
            )
        )
        return 0 if result.ok else 1
    from rich.console import Console  # noqa: PLC0415

    console = Console()
    style = "green" if result.ok else "yellow"
    console.print(f"[{style}]sandbox setup: {result.status}[/{style}] ({result.reason})")
    if result.detail:
        console.print(f"  {result.detail}")
    if result.next_action:
        console.print(f"  next: {result.next_action}")
    return 0 if result.ok else 1


def _render_status_row(row: Any) -> None:
    """Print the single ``sandbox`` integration row as a compact table."""
    from rich.console import Console  # noqa: PLC0415
    from rich.markup import escape  # noqa: PLC0415
    from rich.table import Table  # noqa: PLC0415

    styles = {"ready": "green", "degraded": "yellow", "skipped": "cyan"}
    state = row.state.value
    table = Table(title="CLIO Sandbox", show_header=True)
    table.add_column("Mechanism", style="cyan")
    table.add_column("Status")
    table.add_column("Summary")
    table.add_column("Next Action")
    table.add_row(
        escape(str(row.details.get("mechanism", "?"))),
        f"[{styles.get(state, 'white')}]{state}[/{styles.get(state, 'white')}]",
        escape(row.summary),
        escape(row.next_action),
    )
    Console().print(table)


def _print(
    message: str,
    json_output: bool,
    *,
    err: bool = False,
    payload: Optional[dict[str, Any]] = None,
) -> None:
    """Emit a one-line message honoring ``--json`` (typed payload) or rich text."""
    if json_output:
        import json  # noqa: PLC0415

        print(json.dumps(payload if payload is not None else {"message": message}))
        return
    from rich.console import Console  # noqa: PLC0415

    Console().print(f"[{'red' if err else 'white'}]{message}[/]")


__all__ = [
    "CODEX_INSTALL_POINTER",
    "STATUS_NOT_WINDOWS",
    "OUTCOME_ALREADY_PROVISIONED",
    "OUTCOME_PROVISIONED",
    "OUTCOME_CODEX_ABSENT",
    "OUTCOME_SETUP_FAILED",
    "OUTCOME_ENFORCEMENT_UNVERIFIED",
    "REASON_NOT_WINDOWS",
    "REASON_ALREADY_PROVISIONED",
    "REASON_PROVISIONED",
    "REASON_SETUP_FAILED",
    "CodexProvisionResult",
    "CODEX_SANDBOX_USERS",
    "FleetGrant",
    "build_fleet_runtime_grant_plan",
    "grant_fleet_runtime_access",
    "provision_codex_windows",
    "run_sandbox_cli",
]
