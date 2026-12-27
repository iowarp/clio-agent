"""Manage a CLIO server from a script: install, look, schedule and restrict.

    python manage_server.py ~/src/lab-plugins --workspace ~/data/gauges

It installs a marketplace from a folder, lists what the server can run, gives a
conversation a message for every weekday morning, and forbids shell commands in its
workspace. Then it reads all of that back from the server, and ``--undo`` removes it again.
A schedule fires only while its server runs, so start one that stays up: ``clio start``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import clio
from clio import Action


def set_up(client: clio.ClioClient, source: Path, folder: Path, timezone: str) -> bool:
    """Install, schedule and restrict; returns whether the server says it did."""

    lab = client.marketplaces.install(source, trust=True)
    print(f"installed {lab.marketplace}: {', '.join(lab.plugins)}")
    for problem in lab.diagnostics:
        print("problem:", problem["message"])

    for account in client.models.list():
        print(account.provider, [model.id for model in account.models], account.signed_in)
    print("agents:", [agent.id for agent in client.agents.list()])

    workspace = client.workspaces.create(folder.name, root_path=str(folder))
    session = client.sessions.create(title="Nightly checks", workspace_id=workspace.id)
    client.schedules.add(
        session.id,
        "Check last night's runs and summarize the failures.",
        cron="0 7 * * 1-5",
        timezone=timezone,
    )
    client.policies.add(tool="shell_*", action=Action.deny, workspace=workspace.id)

    # Everything below is read back from the server.
    (schedule,) = client.schedules.list(session.id)
    print(f"next run: {schedule.next_fire_at} ({schedule.cron}, {schedule.timezone})")
    rules = client.policies.list(workspace=workspace.id)
    print("rules:", [(rule.action, rule.tool_name_pattern) for rule in rules])
    return schedule.enabled and [rule.action for rule in rules] == ["deny"]


def undo(client: clio.ClioClient, source: Path, folder: Path) -> None:
    """Remove what :func:`set_up` made."""

    for workspace in client.workspaces.list():
        if Path(workspace.root_path) != folder:
            continue
        for rule in client.policies.list(workspace=workspace.id):
            client.policies.remove(rule)
        for session in client.sessions.list(workspace_id=workspace.id, search="Nightly checks"):
            for schedule in client.schedules.list(session.id):
                client.schedules.delete(schedule)
            client.sessions.delete(session.id)
        client.workspaces.delete(workspace.id)
    for marketplace in client.marketplaces.list():
        if marketplace.source == str(source):
            client.marketplaces.uninstall(marketplace.name)


def main() -> int:
    """Run the example; 0 when the server holds what the script asked for."""

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("marketplace", type=Path, help="a marketplace's folder")
    parser.add_argument("--workspace", type=Path, default=Path.cwd(), help="the folder to watch")
    parser.add_argument("--timezone", default="America/Chicago")
    parser.add_argument("--undo", action="store_true", help="remove it again")
    args = parser.parse_args()
    source, folder = args.marketplace.expanduser().resolve(), args.workspace.expanduser().resolve()

    with clio.connect() as client:
        if args.undo:
            undo(client, source, folder)
            print("removed")
            return 0
        return 0 if set_up(client, source, folder, args.timezone) else 1


if __name__ == "__main__":
    sys.exit(main())
