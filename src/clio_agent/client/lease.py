"""Staying counted by a server that cannot watch this script's process.

A server counts the scripts that use it (``gact/attached_clients.py``), and one a script
started stops when the last leaves. It watches the process of a script on its own machine;
one on another machine holds a lease instead, and :class:`Lease` renews it from a thread of
its own until the client closes. A lease that ran out meanwhile (the machine slept, the
network was gone) is answered 404, and the client attaches again.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

import httpx

logger = logging.getLogger("clio_agent.client")


class Lease:
    """Renews one client's registration until :meth:`stop`."""

    def __init__(
        self, http: httpx.Client, view: dict[str, Any], attach: Callable[[], dict[str, Any]]
    ) -> None:
        """Start renewing.

        Args:
            http: The client's connection to the server.
            view: What the server answered to the registration; it names ``lease_s``.
            attach: Registers again, for a lease that ran out.
        """

        self.client_id = str(view["client_id"])
        self._http = http
        self._attach = attach
        self._every = float(view["lease_s"]) / 4
        self._over = threading.Event()
        self._thread = threading.Thread(target=self._keep, name="clio-client-lease", daemon=True)
        self._thread.start()

    def stop(self) -> str:
        """Stop renewing; the registration to release."""

        self._over.set()
        self._thread.join(timeout=10)
        return self.client_id

    def _keep(self) -> None:
        while not self._over.wait(self._every):
            try:
                path = f"/v1/server/clients/{self.client_id}/renew"
                response = self._http.post(path, timeout=self._every)
                if response.status_code == 404:
                    self.client_id = str(self._attach()["client_id"])
                    logger.warning(
                        "the CLIO server no longer counted this script; attached again "
                        "reason=client_lease_lapsed"
                    )
            except Exception as exc:  # noqa: BLE001 - logged; the next round tries again
                logger.warning(
                    "this script's registration was not renewed: %s "
                    "reason=client_lease_not_renewed",
                    exc,
                )


__all__ = ["Lease"]
