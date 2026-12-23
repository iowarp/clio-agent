"""Relay's own command, run as its plugin runs it: the version pinned, on its settings."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Sequence
from typing import TYPE_CHECKING

from clio_agent.client.api._base import CannotChange

if TYPE_CHECKING:
    from clio_agent.client.api.compute import ComputeSites
    from clio_agent.client.client import ClioClient

#: Seconds one command may take; the first downloads relay.
_TIMEOUT_S = 600.0


def run_relay(client: ClioClient, sites: ComputeSites, arguments: Sequence[str]) -> str:
    """Run ``clio-relay <arguments>`` on the server's relay settings; what it printed.

    Raises:
        CannotChange: The server is on another machine, relay is not installed, or the
            command failed.
    """

    if not (client._in_process or client.options.is_local):
        raise CannotChange(
            f"The CLIO server at {client.options.base_url} is on another machine, where this "
            "script cannot run relay's command. Add the site there, on relay's Compute page."
        )
    if not sites.installed or not sites.relay.get("project"):
        raise CannotChange(
            "Relay is not installed on this CLIO. Install the clio-relay plugin first: run an "
            "agent that carries it, or add it in CLIO's plugin library."
        )
    uv = shutil.which("uv")
    if uv is None:
        raise CannotChange("Relay's command needs uv, which is not on this script's PATH")
    project, config = sites.relay["project"], sites.relay["config_dir"]
    # Its environment is kept beside its settings: the plugin's own folder is read only.
    env = {
        **os.environ,
        "CLIO_RELAY_CONFIG_DIR": config,
        "UV_PROJECT_ENVIRONMENT": os.path.join(os.path.dirname(config), "command-env"),
    }
    argv = [
        uv,
        "run",
        "--quiet",
        "--project",
        project,
        "--frozen",
        "--no-dev",
        "clio-relay",
        *arguments,
    ]
    try:
        done = subprocess.run(  # noqa: S603 - relay's own command, no shell
            argv,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CannotChange(f"Relay's command could not be run: {exc}") from exc
    if done.returncode:
        said = (done.stderr.strip() or done.stdout.strip())[-800:]
        raise CannotChange(f"Relay refused: {said}")
    return done.stdout


__all__ = ["run_relay"]
