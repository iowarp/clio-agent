"""CLIO authorization, turn locking and shared menu dispatch for a thread's fx profile."""

from __future__ import annotations

import shlex
import subprocess
from typing import Any

from clio_agent.gact.acp import fx_adapter
from clio_agent.gact.acp.engines import choose_engine
from clio_agent.gact.acp.locks import run_lock
from clio_agent.gact.acp.types import AcpError
from clio_agent.gact.off_loop import join_off_loop
from clio_agent.gact.runtime.command_table import command_cwd_for_request, command_row
from clio_agent.gact.session_kind import session_kind
from clio_agent.runtime.sandbox import SandboxCompositionError
from clio_agent.tools.file_policy import FilePolicyError


def _available(session: Any) -> bool:
    code = session.metadata.get("code", {}) if session_kind(session) == "code" else {}
    return (
        code.get("auth_mode") == "proxy"
        and choose_engine(code, (session.model or {}).get("provider_id", "")) == "fx"
    )


def command_rows(session: Any) -> list[dict[str, Any]]:
    if not _available(session):
        return []
    scope = {"kind": "builtin", "source": "fx", "plugin": "fx"}
    return [
        command_row(n, "fx", handler=n, description=d, argument_hint=h, **scope)
        for n, (d, h) in fx_adapter.PROFILE_COMMANDS.items()
    ]


async def run(app: Any, sid: str, command: str, text: str) -> str:
    sup = app.state.acp_supervisor
    with run_lock(sup.lock_dir, sid):
        session = app.state.sessions.get(sid)
        if not _available(session):
            raise AcpError(
                "This thread has no isolated fx profile.", reason="invalid_engine_command"
            )
        code = session.metadata["code"]
        try:
            if len(text.encode()) > 32768:
                raise ValueError("Command input exceeds 32 KiB.")
            words = shlex.split(text) or ["list"]
            modifying = words[0] in {"add", "remove", "clear", "create", "install"}
            if modifying:
                app.state.gact_deps.guard_direct_destructive_action(
                    app,
                    session_id=sid,
                    workspace_id=session.workspace_id,
                    tool_name=f"gact.code.{command}.{words[0]}",
                    args={"session_id": sid},
                    summary=f"Change /{command} in this thread",
                    reason="user_requested_fx_profile_change",
                )
            ws = command_cwd_for_request(app, sid)
            result, profile = await join_off_loop(
                fx_adapter.manage_profile, sup.instance_home, session, command, words, ws
            )
        except FilePolicyError as exc:
            raise AcpError(str(exc), reason="fx_folder_refused", cause=exc.code) from exc
        except (FileNotFoundError, FileExistsError, NotADirectoryError, ValueError) as exc:
            raise AcpError(str(exc), reason="invalid_engine_command") from exc
        except (SandboxCompositionError, OSError, subprocess.SubprocessError) as exc:
            raise AcpError(str(exc), reason="fx_command_unavailable") from exc
        if isinstance(result, str):
            if profile is not None:
                app.state.sessions.update(
                    sid, metadata_patch={"code": {**code, "fx_profile": profile}}
                )
            if modifying:
                await sup.release_idle(sid, reason="fx_profile_changed")
            return result
    receipt = await fx_adapter.install_skill(sup, sid, result)
    await sup.release_idle(sid, reason="fx_profile_changed")
    return receipt
