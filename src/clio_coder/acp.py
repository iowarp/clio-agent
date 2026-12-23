"""clio-coder's ACP endpoint. Engine and client requests can cross in flight."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from typing import Any, BinaryIO

from clio_coder import __version__, engines, fx_adapter
from clio_coder.checkpoints import CHECKPOINT_ERRORS, Checkpoints
from clio_coder.types import CoderError


def _reply(identity: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": identity, "result": result}


def _error(identity: Any, exc: Exception) -> dict[str, Any]:
    reason = getattr(exc, "reason", "coder_request_failed")
    return {
        "jsonrpc": "2.0",
        "id": identity,
        "error": {
            "code": -32000,
            "message": str(exc),
            "data": {"reason": reason, **getattr(exc, "details", {})},
        },
    }


class CodingSession:
    """One isolated coding session, including its engine request identities and checkpoints."""

    def __init__(
        self,
        sid: str,
        workspace: dict[str, Any],
        command: tuple[str, ...],
        engine: engines.Engine,
        model: str,
    ) -> None:
        self.engine = engine
        self.model = model
        self.setup: dict[str, Any] | None = None
        self.setting: tuple[str, dict[str, Any]] | None = None
        self.requested = ""
        self.applied: set[str] = set()
        self.owned_options: set[str] = set()
        self.workspace = workspace
        self.points = Checkpoints(sid, workspace, command)
        self.pending: dict[int | str, str] = {}
        self.remote = ""
        self.session_params: dict[str, Any] = {}
        self.steering = False
        self.rewind: dict[str, Any] | None = None
        self.before_rewind = ""

    def _options(self, result: dict[str, Any]) -> None:
        """The account, model and permission ceiling belong to the launching client."""
        if "configOptions" not in result:
            return
        owned = {"mode", "provider"} | ({"model"} if self.model else set())
        self.owned_options.update(
            engines.control_id(result["configOptions"], key, self.engine) for key in owned
        )
        result["configOptions"] = [
            opt for opt in result["configOptions"] if opt["id"] not in self.owned_options
        ]

    def _negotiate(self, frame: dict[str, Any], remote: str) -> dict[str, Any] | None:
        """Finish startup under the original request id before accepting any prompt."""
        if self.setup is not None:
            assert self.setting is not None
            method, params = self.setting
            result = self.setup["result"]
            if method == "session/set_config_option":
                options = frame["result"].get("configOptions")
                if not options or not any(
                    opt["id"] == params["configId"] and opt["currentValue"] == params["value"]
                    for opt in options
                ):
                    raise CoderError(
                        "Engine did not confirm the required setting", reason="setting_unconfirmed"
                    )
                result["configOptions"] = options
            elif method == "session/set_mode":
                result["modes"]["currentModeId"] = params["modeId"]
            else:
                result["models"]["currentModelId"] = params["modelId"]
            frame["result"] = result
            self.setting = None
        if self.engine == engines.FX:
            options = frame["result"].get("configOptions") or []
            if not any(
                opt.get("id") == "provider" and opt.get("currentValue") == "clio_proxy"
                for opt in options
            ):
                raise CoderError("Engine did not select clio_proxy", reason="provider_unconfirmed")
        for category, value in (("mode", self.engine.ask_mode), ("model", self.model)):
            if not value:
                continue
            change = engines.setting_request(
                frame["result"], remote, category, value, engine=self.engine
            )
            if change:
                if category in self.applied:
                    raise CoderError(
                        f"Engine reset the required {category}", reason="setting_unconfirmed"
                    )
                self.applied.add(category)
                if self.setup is None:
                    self.setup = frame
                self.setting = change
                return {
                    "jsonrpc": "2.0",
                    "id": frame["id"],
                    "method": change[0],
                    "params": change[1],
                }
        self.setup = None
        self._options(frame["result"])
        if self.engine == engines.FX:
            meta = frame["result"].setdefault("_meta", {})
            version = meta.get("fx", {}).get("hooksVersion")
            meta["hooks"] = (
                {"version": 1, "captureContent": False}
                if type(version) is int and version == 1
                else {"reason": "engine_hooks_not_negotiated"}
            )
        return None

    def from_client(self, frame: dict[str, Any]) -> tuple[bool, dict[str, Any] | None]:
        """Return (to_engine, frame). Permission replies keep the engine's id untouched."""
        method = frame.get("method")
        if not method:
            return True, frame
        if "id" not in frame:
            return (True, frame) if method == "session/cancel" else (False, None)
        identity = frame["id"]
        params = frame.setdefault("params", {})
        if identity in self.pending:
            raise CoderError("Duplicate request id", reason="duplicate_request")
        if method == "initialize" and self.engine == engines.FX:
            caps = params.setdefault("clientCapabilities", {})
            caps.setdefault("_meta", {})["fx"] = {"configOptionUpdates": True}
            caps.setdefault("session", {})["notices"] = {}
        elif method in ("session/new", "session/load", "session/resume"):
            if self.pending or self.remote:
                raise CoderError("Use one engine process per session", reason="session_busy")
            self.requested = params["sessionId"] if method != "session/new" else ""
            self.applied.clear()
            self.session_params = {"cwd": params["cwd"], "mcpServers": params.get("mcpServers", [])}
            if self.engine == engines.FX:
                fx_adapter.session_params(params, self.workspace, new=method == "session/new")
        elif method.startswith("session/") and (
            not self.remote or params.get("sessionId") != self.remote or self.rewind or self.setup
        ):
            raise CoderError("Session is not ready or has changed", reason="session_busy")
        elif (
            method == "session/set_mode"
            or (method == "session/set_model" and self.model)
            or (
                method == "session/set_config_option"
                and params.get("configId") in self.owned_options
            )
        ):
            raise CoderError("Setting controlled by the launcher", reason="host_owned_setting")
        elif method == "_session/steering":
            if (
                not self.steering
                or params.get("sessionId") != self.remote
                or "session/prompt" not in self.pending.values()
            ):
                return False, _reply(identity, {"outcome": "promptRequired"})
            if self.engine == engines.FX:
                frame["method"] = "session/prompt"
                fx_adapter.steer_params(params)
        elif method == "session/prompt":
            if "session/prompt" in self.pending.values():
                raise CoderError("Session is not idle or has changed", reason="session_busy")
        elif method in ("_session/prepare_rewind", "_session/rewind"):
            if self.pending or not self.remote or params.get("sessionId") != self.remote:
                raise CoderError("Rewind requires the idle session", reason="checkpoint_busy")
            if method == "_session/prepare_rewind":
                self.before_rewind = self.points.snapshot()
                return False, _reply(identity, {"id": self.before_rewind, "files": True})
            before, self.before_rewind = self.before_rewind, ""
            point, mode = params["checkpoint"], params["mode"]
            if not self.workspace or not isinstance(point, dict):
                raise CoderError("No checkpoint for this session", reason="checkpoint_missing")
            if mode in ("files", "paired") and (not before or before != params.get("before")):
                raise CoderError("Recovery snapshot changed", reason="checkpoint_binding_changed")
            if mode == "files":
                return False, _reply(
                    identity,
                    {"sessionId": self.remote, "archive": self.points.restore(point, before)},
                )
            if mode not in ("paired", "summary"):
                raise CoderError("Invalid rewind mode", reason="invalid_rewind_mode")
            if not self.points.command:
                raise CoderError("No local session history", reason="checkpoint_no_native_session")
            new_params = dict(self.session_params)
            self.applied.clear()
            if mode == "paired":
                new_params["sessionId"] = self.points.clone(point)
                params["clone"] = new_params["sessionId"]
            fx_adapter.session_params(new_params, self.workspace, new=mode == "summary")
            self.rewind = params
            frame["method"] = "session/load" if mode == "paired" else "session/new"
            frame["params"] = new_params
        self.pending[identity] = method
        return True, frame

    def from_engine(self, frame: dict[str, Any]) -> dict[str, Any] | None:
        """Expose safe hook facts and translate engine extensions to the client contract."""
        if "method" in frame:
            if frame["method"] == "libfx/hook" and self.engine == engines.FX:
                if "session/prompt" not in self.pending.values():
                    return None
                return {
                    "jsonrpc": "2.0",
                    "method": "_session/hook",
                    "params": {"sessionId": self.remote, **fx_adapter.hook_frame(frame["params"])},
                }
            if frame["method"] == "session/update" and self.rewind is not None:
                return None
            if frame["method"] == "session/update":
                update = frame["params"]["update"]
                if update.get("sessionUpdate") == "config_option_update":
                    self._options(update)
                elif self.engine == engines.FX and "command_result" in update:
                    fx_adapter.command_output(update)
            return frame
        method = self.pending.pop(frame["id"], None)
        result = frame.get("result")
        if method in ("session/new", "session/load", "session/resume", "_session/rewind"):
            if not isinstance(result, dict):
                self.rewind = self.setup = self.setting = None
                return frame
            requested = self.rewind.get("clone", "") if self.rewind else self.requested
            original = self.setup["result"] if self.setup else result
            remote = original.get("sessionId") or requested
            if not isinstance(remote, str) or not remote or (requested and remote != requested):
                raise CoderError(
                    "Engine session identity mismatch", reason="session_identity_mismatch"
                )
            if request := self._negotiate(frame, remote):
                self.pending[frame["id"]] = method
                return request
            result = frame["result"]
        if method == "_session/rewind":
            rewind, self.rewind = self.rewind, None
            if not isinstance(result, dict) or rewind is None:
                return frame
            if rewind["mode"] == "paired":
                result["sessionId"] = result.get("sessionId") or rewind["clone"]
                if result["sessionId"] != rewind["clone"]:
                    raise CoderError(
                        "Loaded a different session", reason="checkpoint_history_changed"
                    )
                result["archive"] = self.points.restore(rewind["checkpoint"], rewind["before"])
            self.remote = result["sessionId"]
        if not isinstance(result, dict):
            return frame
        if method == "initialize":
            result["agentInfo"] = {"name": "clio-coder", "version": __version__}
            caps = result.get("agentCapabilities", {}).get("_meta", {}).get("fx", {})
            self.steering = (
                caps.get("steering") is True
                if self.engine == engines.FX
                else result.get("_meta", {}).get("steering", {}).get("supported") is True
            )
            meta = result.setdefault("_meta", {})
            meta["engine"] = self.engine.name
            meta["steering"] = {"supported": self.steering}
            meta["checkpoints"] = {"supported": bool(self.workspace)}
        elif method in ("session/new", "session/load", "session/resume"):
            self.remote = result.get("sessionId") or self.requested
        elif method == "session/set_config_option":
            self._options(result)
        elif method == "_session/steering" and self.engine == engines.FX:
            delivery = fx_adapter.steer_result(result)
            frame["result"] = delivery
            if delivery["outcome"] == "startedNewTurn":
                frame["result"] = {**result, **delivery}
                if self.workspace:
                    frame["result"].setdefault("_meta", {})["checkpoint"] = self.points.capture(
                        self.remote
                    )
        elif method == "session/prompt":
            reason = result.get("stopReason")
            if self.engine == engines.FX and reason in fx_adapter.STOP_REASONS:
                result["stopReason"] = fx_adapter.STOP_REASONS[reason]
            if self.workspace and reason:
                result.setdefault("_meta", {})["checkpoint"] = self.points.capture(self.remote)
        return frame


def _read(stream: BinaryIO, client: bool, frames: queue.Queue[tuple[bool, bytes]]) -> None:
    try:
        for line in stream:
            frames.put((client, line))
    finally:
        frames.put((client, b""))


def serve(
    argv: list[str],
    sid: str,
    workspace: dict[str, Any],
    *,
    env: dict[str, str] | None = None,
    engine_spec: engines.Engine = engines.FX,
    model: str = "",
) -> int:
    """Serve full-duplex ACP on stdio. The host's fence also covers the engine child."""
    # Retain the full verified engine command, including the guest write fence, for forks.
    command = tuple(argv[:-1]) if engine_spec == engines.FX and argv[-1] == "acp" else ()
    session = CodingSession(sid, workspace, command, engine_spec, model)
    frames: queue.Queue[tuple[bool, bytes]] = queue.Queue(maxsize=128)
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env) as engine:
        assert engine.stdin and engine.stdout
        # A separate descriptor keeps an engine exit from hanging interpreter shutdown
        # on a reader waiting for the next client frame.
        client = os.fdopen(os.dup(sys.stdin.fileno()), "rb")
        for source, is_client in ((client, True), (engine.stdout, False)):
            threading.Thread(target=_read, args=(source, is_client, frames), daemon=True).start()
        try:
            while True:
                incoming, line = frames.get()
                if not line:
                    break
                frame = json.loads(line)
                try:
                    if incoming:
                        to_engine, outgoing = session.from_client(frame)
                    else:
                        outgoing = session.from_engine(frame)
                        to_engine = (
                            outgoing is not None and "method" not in frame and "method" in outgoing
                        )
                except (*CHECKPOINT_ERRORS, KeyError, TypeError) as exc:
                    if not incoming:
                        session.rewind = session.setup = session.setting = None
                    to_engine, outgoing = False, _error(frame.get("id"), exc)
                if outgoing is not None:
                    dest = engine.stdin if to_engine else sys.stdout.buffer
                    dest.write(json.dumps(outgoing, separators=(",", ":")).encode() + b"\n")
                    dest.flush()
        finally:
            engine.stdin.close()
            try:
                engine.wait(timeout=3)
            except subprocess.TimeoutExpired:
                engine.terminate()
                try:
                    engine.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    engine.kill()
                    engine.wait()
        return engine.returncode
