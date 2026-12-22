"""Boot-time doctor collection for ``/v1/health`` (owner module).

The first full doctor collection in a fresh server process is cold: it imports the
tool-server stack to list the gateway and reads every installed plugin's MCP servers
to check the declared launchers (~2-5 s on a cold host). ``/v1/health`` must
answer within a second of the port binding whatever that costs (the ``clio start``
launcher probes with a 1 s timeout; ares, 2026-09-25), and a probe that times out
must not leave another cold collection running per retry.

So the real server (``app.state.server_boot``, set by ``run_server``) starts ONE
collection off the loop at startup. While it is in flight, ``/v1/health`` answers
at once with the rows that are cheap and exact right now -- the API itself, the
typed ``clio_core_attach`` state -- plus a ``doctor`` row whose typed reason
(``doctor_boot_collection_in_progress``) says the full rows are still being
collected. Once it finishes, its report answers the first polls, and later polls share
one collection at a time (``routes.system.shared_health_report``).
In-process test apps never set ``server_boot`` and keep the synchronous path.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from clio_agent.runtime.status import IntegrationState, IntegrationStatus, RuntimeReport

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)

DOCTOR_BOOT_COLLECTION_IN_PROGRESS = "doctor_boot_collection_in_progress"
#: Typed reason: provider support is being restored, so no doctor report is cached.
BOOT_DOCTOR_CACHE_RESTORE_IN_FLIGHT = "provider_support_restore_in_flight"


def start_boot_collection(app: "FastAPI", collect: Callable[["FastAPI"], RuntimeReport]) -> None:
    """Run the first doctor collection on a worker thread (real server only).

    Args:
        app: The GACT app.
        collect: The health route's own collection function (same probes, same env).
    """
    if not getattr(app.state, "server_boot", False):
        return

    from clio_agent.gact.routes.boot_doctor_cache import (  # noqa: PLC0415
        compute_boot_doctor_fingerprint,
        load_cached_boot_report,
        provider_support_restoring,
        save_cached_boot_report,
    )

    fingerprint = compute_boot_doctor_fingerprint()
    restoring = provider_support_restoring()
    cached = None if restoring else load_cached_boot_report(fingerprint)
    if restoring:
        logger.info("boot doctor cache bypassed reason=%s", BOOT_DOCTOR_CACHE_RESTORE_IN_FLIGHT)
    if cached is not None:
        import time  # noqa: PLC0415

        from clio_agent.gact import boot_timing  # noqa: PLC0415

        app.state.boot_doctor_cached_report = cached
        app.state.boot_doctor_cached_until = time.monotonic() + 30.0
        boot_timing.mark(app, "first_doctor_pass_cached")
        return

    async def _collect() -> None:
        try:
            # Native ARC attachment is required before a turn can run. The full
            # doctor imports optional tool stacks; schedule that work after ARC
            # so both cold import graphs do not contend for the interpreter.
            # pending_report continues to publish the exact attach state while
            # this task waits, including a typed failure if attachment fails.
            arc_boot = getattr(app.state, "arc_boot_runner", None)
            if arc_boot is not None:
                await asyncio.shield(arc_boot)
            from clio_agent.gact import boot_timing, first_chat_gate  # noqa: PLC0415

            await first_chat_gate.wait_for_background_slot(app)
            restoring_at_start = provider_support_restoring()
            report = await boot_timing.timed(
                app, "first_doctor_pass", asyncio.to_thread(collect, app)
            )
            if restoring_at_start or provider_support_restoring():
                # Its provider rows describe support that is still being installed:
                # a later launch must probe again, not reuse them.
                logger.info(
                    "boot doctor cache not saved reason=%s", BOOT_DOCTOR_CACHE_RESTORE_IN_FLIGHT
                )
            else:
                save_cached_boot_report(fingerprint, report)
        except Exception as exc:  # noqa: BLE001 - typed log; the next health call collects anew
            logger.warning("health boot collection failed reason=doctor_boot_failed error=%r", exc)

    app.state.health_boot_task = asyncio.get_running_loop().create_task(_collect())


def pending_report(app: "FastAPI") -> RuntimeReport | None:
    """Return the immediate report while the boot collection runs, else ``None``."""
    task = getattr(app.state, "health_boot_task", None)
    if task is None or task.done():
        return None
    from clio_agent.runtime.clio_core_health import (  # noqa: PLC0415
        probe_clio_core_attach,
        probe_clio_core_daemon_replacement,
    )

    return RuntimeReport(
        integrations=[
            IntegrationStatus(
                name="api",
                state=IntegrationState.READY,
                summary="CLIO API is serving.",
                config_source="in-process",
                next_action="No action required.",
                required=True,
            ),
            *probe_clio_core_attach(),
            *probe_clio_core_daemon_replacement(),
            IntegrationStatus(
                name="lm_provider",
                state=IntegrationState.SKIPPED,
                summary="LM provider status is being collected.",
                config_source="in-process:boot-collection",
                next_action="Poll /v1/health again for the provider row.",
                details={"reason": "lm_provider_status_pending"},
                required=False,
            ),
            IntegrationStatus(
                name="doctor",
                state=IntegrationState.DEGRADED,
                summary="Boot-time doctor collection in progress; the full rows follow.",
                config_source="in-process:boot-collection",
                next_action="Poll /v1/health again in a moment.",
                details={"reason": DOCTOR_BOOT_COLLECTION_IN_PROGRESS},
                required=False,
            ),
        ]
    )
