"""Dispatch standalone operator commands before the interactive CLI boots."""

from __future__ import annotations

from collections.abc import Sequence


def handle_local_command(arguments: Sequence[str]) -> bool:
    """Run a standalone verb, returning whether it handled the supplied arguments."""
    if not arguments:
        return False
    if arguments[0] == "migrate-paths":
        from clio_agent.path_migration import main as migrate_main

        migrate_main(list(arguments[1:]))
        return True
    if arguments[0] == "migrate":
        from clio_agent.gact.store_migrate_command import exit_released
        from clio_agent.gact.store_migrate_command import main as store_migrate_main

        exit_released(store_migrate_main(arguments[1:]))
    if arguments[0] in ("store-check", "reset-store"):
        from clio_agent.gact.store_migrate_command import exit_released
        from clio_agent.gact.store_reset_command import main as store_reset_main

        exit_released(store_reset_main(arguments[0], arguments[1:]))
    if arguments[0] == "web-link":
        from clio_agent.local_api import main as local_api_main
        from clio_agent.server_port import configured_port

        given = list(arguments[1:])
        port = [] if "--port" in given else ["--port", str(configured_port())]
        raise SystemExit(local_api_main(["link", *given, *port]))
    if arguments[0] == "auth":
        from clio_agent.ui.auth_cli import run_auth_cli

        raise SystemExit(run_auth_cli(arguments[1:]))
    if arguments[0] == "setup":
        from clio_agent.ui.setup_cli import run_setup_cli

        raise SystemExit(run_setup_cli(arguments[1:]))
    if arguments[0] == "plugin":
        from clio_agent.plugins.cli import run_plugin_cli

        raise SystemExit(run_plugin_cli(arguments[1:]))
    if arguments[0] == "mcp":
        from clio_agent.ui.mcp_cli import run_mcp_cli

        raise SystemExit(run_mcp_cli(arguments[1:]))
    if arguments[0] == "services":
        from clio_agent.gact.infrastructure.local_services import main as services_main

        raise SystemExit(services_main(arguments[1:]))
    return False
