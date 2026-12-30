"""The same conversation for ``FakeHost``, for the server's host, and for the host inside a
plugin's process, so one suite can ask all three the same."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from clio._host_rules import HostAccess
from clio.host import Capability, PluginHost, ViewRows
from clio.testing import FakeHost
from clio_agent.gact.types import Message, Part
from clio_agent.hooks._worker_messages import HostCall, decode, encode
from clio_agent.plugin_host import OpenedFile, RemoteHost, host_for, serve_host_call
from clio_agent.plugins.builtin_records import BUILTIN_MARKETPLACE
from clio_agent.plugins.declaration import (
    PluginDeclaration,
    RoleKind,
    RolePart,
    SettingPart,
    SignInPart,
    SubagentPart,
)

HEADERS = {"X-GACT-Version": "0.3"}
PLUGIN = "lab-notebook"
SETTINGS = {"limit": 20, "unit": "mm"}
FILE = {"map.txt": b"0123456789", "map.idx": b"index"}


def declaration(
    plugin: str,
    capabilities: Any = None,
    *,
    network: tuple[str, ...] = (),
    sign_ins: tuple[SignInPart, ...] = (),
) -> PluginDeclaration:
    """The plugin of the suite, with one of each part a host reads of it."""

    listed = tuple(Capability) if capabilities is None else capabilities
    return PluginDeclaration(
        id=plugin,
        capabilities=tuple(str(name) for name in listed),  # type: ignore[arg-type]
        network=network,
        parts=(
            *sign_ins,
            *(SettingPart(name=name, default=value) for name, value in SETTINGS.items()),
            RolePart(name="summary"),
            RolePart(name="kind", role=RoleKind.classifier),
            SubagentPart(name="helper", prompt="Help."),
        ),
    )


class FakeWorld:
    """Conversations of a :class:`FakeHost`."""

    name = "fake"

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.answers: list[Any] = []
        self._hosts = {
            "main": FakeHost(
                plugin=PLUGIN,
                workspace=folder,
                settings=SETTINGS,
                models={"summary": "short", "kind": "note"},
                file=FILE,
            )
        }
        self._hosts["main"].world.answers = self.answers
        self.main = self._add(self._hosts.pop("main"))

    def _add(self, host: FakeHost) -> str:
        self._hosts[host.conversation] = host
        return host.conversation

    def branch(self, of: str) -> str:
        return self._add(self._hosts[of].branch())

    def child(self, of: str) -> str:
        return self._add(self._hosts[of].child("helper"))

    def call(self, conversation: str, tool: str, result: Any = None, **fields: Any) -> str:
        return self._hosts[conversation].record_call(tool, result, **fields)

    def rewind(self, conversation: str, ref: str) -> None:
        self._hosts[conversation].rewind(ref)

    def clear(self, conversation: str) -> None:
        self._hosts[conversation].clear()

    def answer(self, choice: str) -> None:
        self.answers.append(choice)

    async def host(
        self,
        conversation: str | None = None,
        *,
        plugin: str = PLUGIN,
        call: str = "",
        step: tuple[str, int] = ("", 0),
        access: HostAccess = HostAccess.full,
        capabilities: Any = None,
    ) -> PluginHost:
        conversation = self.main if conversation is None else conversation
        host = self._hosts[conversation] if conversation else self._hosts[self.main].outside()
        host = host.of(
            plugin,
            access=access,
            capabilities=tuple(Capability) if capabilities is None else capabilities,
        )
        return host.during(call, step=step[0], place=step[1]) if call else host

    def close(self) -> None:
        return None


class ServerWorld:
    """Conversations of a running server, with a workspace of their own."""

    name = "server"

    def __init__(self, app: FastAPI, client: TestClient, folder: Path) -> None:
        self.app, self.client, self.folder = app, client, folder
        made = client.post(
            "/v1/workspaces", json={"name": "bench", "root_path": str(folder)}, headers=HEADERS
        )
        assert made.status_code in (200, 201), made.text
        self.workspace = made.json()["id"]
        self._calls = 0
        #: What the plugin declares besides, for :func:`declaration`.
        self.declares: dict[str, Any] = {}
        self.main = self._session("Bench")

    def _session(self, title: str, **fields: Any) -> str:
        created = self.app.state.sessions.create(workspace_id=self.workspace, title=title, **fields)
        return str(created.id)

    def permission(self, answer: str) -> None:
        """Answer the next permission request of the main conversation, once it is there."""

        asked = f"/v1/permissions?session_id={self.main}&status=pending"
        self.when(
            lambda: self.client.get(asked, headers=HEADERS).json()["permissions"],
            lambda rows: self.client.post(
                f"/v1/permissions/{rows[0]['id']}", json={"action": answer}, headers=HEADERS
            ),
        )

    def refuses_alone(self) -> None:
        """Nobody is there in the main conversation, and it refuses what one would be asked."""

        settings = {"session_settings": {"trust.unattended": "refuse"}}
        self.app.state.sessions.update(self.main, approval_mode="bypass", metadata_patch=settings)

    def branch(self, of: str) -> str:
        made = self.client.post(f"/v1/sessions/{of}/fork", json={}, headers=HEADERS)
        assert made.status_code == 201, made.text
        return str(made.json()["id"])

    def child(self, of: str) -> str:
        """A subagent as the task layer records one: its assignment is under its parent's."""

        from clio_agent.arc.task_types import BackendReference, TaskOwner, TaskSnapshot
        from clio_agent.gact.assignment_anchor import anchor_assignment

        name = self._session(
            "helper", parent_session_id=of, metadata={"session_type": "agent_task"}
        )
        history, stamp = self.app.state.task_history, datetime.now(UTC).isoformat()
        parent = anchor_assignment(self.app, of, "work")
        handle = f"task_{name}"
        history.record_snapshot(
            TaskSnapshot(
                handle=handle,
                kind="Subagent",
                owner=TaskOwner(
                    human_id=parent.owner.human_id,
                    session_id=name,
                    assignment_id=handle,
                    parent_handle=parent.handle,
                ),
                label="helper",
                description="help",
                description_missing=False,
                invocation_id=f"call_{name}",
                tool="spawn_agent_task",
                created_at=stamp,
                updated_at=stamp,
                backend=BackendReference(
                    owner="conversation", server="clio", session=name, task_id=handle
                ),
                status="running",
            ),
            observation_id=f"obs_{name}",
        )
        return name

    def call(
        self,
        conversation: str,
        tool: str,
        result: Any = None,
        *,
        arguments: Mapping[str, Any] | None = None,
        view_rows: ViewRows | None = None,
    ) -> str:
        self._calls += 1
        name = f"call_{self._calls:03d}"
        began = datetime.now(UTC)
        ended = began + timedelta(seconds=1)
        event = (
            {
                "ui_event": {
                    "view": view_rows.view,
                    "rows": [dict(row) for row in view_rows.rows],
                    "group": view_rows.group,
                    "key": view_rows.key,
                }
            }
            if view_rows is not None
            else {}
        )
        messages = self.app.state.messages.setdefault(conversation, [])
        turn = f"msg_{self._calls:03d}"
        stamps = {"created_at": began.isoformat(), "updated_at": began.isoformat()}
        messages.append(
            Message(
                id=turn,
                turn_id=turn,
                session_id=conversation,
                role="user",
                parts=[Part(type="text", text=f"run {tool}")],
                **stamps,
            )
        )
        messages.append(
            Message(
                id=turn + "_reply",
                turn_id=turn,
                session_id=conversation,
                role="assistant",
                parts=[
                    Part(
                        type="tool_call",
                        call_id=name,
                        tool_name=tool,
                        input=dict(arguments or {}),
                        metadata={"started_at": began.isoformat()},
                    ),
                    Part(
                        type="tool_result",
                        call_id=name,
                        tool_name=tool,
                        content=[Part(type="text", text=json.dumps(result))],
                        structured_content=result if isinstance(result, dict) else None,
                        metadata={"completed_at": ended.isoformat(), **event},
                    ),
                ],
                **stamps,
            )
        )
        return f"call:{conversation}/{name}"

    def rewind(self, conversation: str, ref: str) -> None:
        turn = next(
            message.turn_id
            for message in self.app.state.messages[conversation]
            for part in message.parts
            if part.call_id == ref.rpartition("/")[2]
        )
        done = self.client.post(
            f"/v1/sessions/{conversation}/rewind",
            json={"message_id": turn, "include_target": True},
            headers=HEADERS,
        )
        assert done.status_code == 200, done.text

    def clear(self, conversation: str) -> None:
        done = self.client.post(f"/v1/sessions/{conversation}/commands/clear", json={})
        assert done.status_code == 200, done.text

    def answer(self, choice: str) -> None:
        """Answer the next question of the workspace as the app does, once it is there."""

        def questions() -> list[Any]:
            history = self.app.state.task_history
            handles = history.task_handles(kind="Question", active_only=True)
            tasks = [history.task_snapshot(handle) for handle in handles]
            return [task for task in tasks if task is not None and task.raw_status == "pending"]

        self.when(
            questions,
            lambda tasks: self.client.post(
                f"/v1/sessions/{tasks[0].owner.session_id}/questions/{tasks[0].handle}/answer",
                json={"selected_options": [choice]},
                headers=HEADERS,
            ),
        )

    @staticmethod
    def when(ready: Callable[[], list[Any]], act: Callable[[list[Any]], Any]) -> None:
        """Do ``act`` with what ``ready`` finds, as soon as it finds something."""

        def wait() -> None:
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                if rows := ready():
                    done = act(rows)
                    assert done.is_success, done.text
                    return
                time.sleep(0.05)

        threading.Thread(target=wait, daemon=True).start()

    def files(self) -> OpenedFile:
        inside = self.folder / ".open"
        inside.mkdir(exist_ok=True)
        for name, data in FILE.items():
            (inside / name).write_bytes(data)
        return OpenedFile({name: inside / name for name in FILE}, "text/plain")

    async def host(
        self,
        conversation: str | None = None,
        *,
        plugin: str = PLUGIN,
        call: str = "",
        step: tuple[str, int] = ("", 0),
        access: HostAccess = HostAccess.full,
        capabilities: Any = None,
    ) -> PluginHost:
        return host_for(
            plugin,
            None,
            self.main if conversation is None else conversation,
            app=self.app,
            workspace=self.workspace,
            call=call,
            step=step,
            turn="",
            access=access,
            declaration=declaration(plugin, capabilities, **self.declares),
            marketplace=BUILTIN_MARKETPLACE,  # where the hosts the person adds are kept
            file=self.files(),
        )

    def close(self) -> None:
        return None


class WorkerWorld(ServerWorld):
    """The same server, with the plugin's code behind the messages of its own process."""

    name = "worker"

    async def host(self, *args: Any, **kwargs: Any) -> PluginHost:
        served: Any = await super().host(*args, **kwargs)

        async def ask(message: HostCall) -> Any:
            arrived = decode(encode(message))
            assert isinstance(arrived, HostCall)
            return decode(encode(await serve_host_call(served, arrived)))

        return await RemoteHost.connect(served.plugin, "1", ask)
