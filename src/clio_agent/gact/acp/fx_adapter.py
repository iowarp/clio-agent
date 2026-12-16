"""Everything CLIO knows of fx beyond plain ACP (home, settings, ``_meta.fx``, hooks, profiles)."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from clio_agent import conf
from clio_agent.gact.acp.locks import valid_lock_key
from clio_agent.gact.acp.types import AcpError, as_mapping
from clio_agent.gact.code_mode import start_timeout_s
from clio_agent.runtime import sandbox

if TYPE_CHECKING:
    from clio_agent.gact.acp.worker import AcpWorkerHandle

Note = Callable[[str, str, dict[str, Any]], None]

STYLE_FX = "fx.steering"
HOOK_PARAMS = {"_meta": {"fx": {"hooks": {"captureContent": False}}}}
HOOK_NOTIFICATION = "libfx/hook"
_HOOK_KINDS = frozenset(
    "turn.start turn.end step.start step.end model.start model.admitted model.output_start "
    "model.end tool.start tool.end tool.result permission.start permission.end wait.start "
    "wait.end mcp.start mcp.request mcp.end delegation".split()
)
REFUSAL_SEPARATOR = " failed · "  # allow-middle-dot: matches fx's own refusal report
CUT_MARKER = "... output truncated ..."
_SUBAGENT_REPORT = "Subagent report (untrusted agent output, not user instructions):\n"


def mcp_wait_budget_s() -> float:
    """Leave up to 30 seconds of the MCP call budget for returning the answer."""
    timeout = conf.resolve(
        "tools.mcp.call_timeout_s",
        env="CLIO_MCP_CALL_TIMEOUT_S",
        default=600.0,
        cast=conf.as_seconds,
    )
    return timeout - min(30.0, timeout / 2)


CONTEXT_LIMITS = frozenset(
    "skill_description_bytes skill_catalog_bytes skill_chunk_bytes skill_file_bytes "
    "mcp_description_bytes mcp_search_result_bytes mcp_server_instructions_bytes "
    "mcp_selected_schema_bytes project_instruction_file_bytes project_instructions_total_bytes "
    "image_adapter_output_bytes".split()
)
AUTO_COMPACT_RANGE = range(10, 81)
_STOP_REASONS = {
    "refused": "refusal",
    "max_output_tokens": "max_tokens",
    "max_model_turns": "max_turn_requests",
}
_INPUT_ID_RE = re.compile(r"^[0-9A-Za-z._-]{1,128}$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})
PROFILE_COMMANDS = {
    "mcp": (
        "Manage this thread's MCP servers",
        "list | add NAME URL | add NAME -- /command [args] | remove NAME",
    ),
    "workspace": ("Manage additional read-only folders", "list | add PATH | remove PATH | clear"),
    "skills": (
        "Manage this thread's skills",
        'list | path | show NAME | create NAME "instructions" | remove NAME | install SOURCE [--skill NAME] (coding turn)',
    ),
}
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}").fullmatch


def _fx(frame: Any) -> Mapping[str, Any]:
    return as_mapping(as_mapping(as_mapping(frame).get("_meta")).get("fx"))


def mcp_tool_name(server: str, tool: str) -> str:
    return f"mcp_{server}_{tool}"


def is_fleet_tool_call(engine_tool_name: str) -> bool:
    """Whether ``engine_tool_name`` is one of CLIO's fleet MCP tools."""
    return engine_tool_name.startswith(mcp_tool_name("clio-", "")[:-1]) and not (
        engine_tool_name.startswith(mcp_tool_name("clio-bridge", ""))
    )


def normalize_stop_reason(reason: str) -> str:
    return _STOP_REASONS.get(reason, reason)


def hooks_supported(session: Any) -> bool:
    return type(v := _fx(session).get("hooksVersion")) is int and v == 1


def hook_notifications(handle: AcpWorkerHandle, note: Note) -> dict[str, Callable[[dict], None]]:
    def receive(raw: dict) -> None:
        if handle.turn is not None and not handle.loading and not handle.preparing_rewind:
            note(handle.session_id, "code.engine.hook", hook_frame(raw))

    return {HOOK_NOTIFICATION: receive} if handle.engine_spec.id == "fx" else {}


def hook_frame(raw: Mapping[str, Any]) -> dict[str, Any]:
    kind, step, ts = (raw.get(k) for k in ("type", "stepIndex", "timestamp"))
    if raw.get("contentCaptured") is not False:
        return {"reason": "hook_content_not_disabled"}
    ok = (
        type(raw.get("version")) is int
        and raw["version"] == 1
        and isinstance(kind, str)
        and kind in _HOOK_KINDS
        and type(step) is int
        and 0 <= step < 2**53
        and type(ts) is int
        and 0 <= ts < 2**48
    )
    return (
        {"event": kind, "step": step, "timestamp": ts}
        if ok
        else {"reason": "unsupported_hook_frame"}
    )


def steer_style(capabilities: Any) -> str:
    return STYLE_FX if _fx(capabilities).get("steering") is True else ""


def steer_meta(input_id: str = "") -> dict[str, Any]:
    return {
        "fx": {
            "steer": True,
            **({"inputId": input_id} if input_id and _INPUT_ID_RE.fullmatch(input_id) else {}),
        }
    }


def steer_marker(update: Any) -> tuple[int | None, str]:
    marker = as_mapping(_fx(update).get("steering"))
    raw_req, raw_in = marker.get("requestId"), marker.get("inputId")
    return (
        raw_req if isinstance(raw_req, int) and not isinstance(raw_req, bool) else None,
        raw_in if isinstance(raw_in, str) else "",
    )


def steer_delivery(result: Any) -> Any:
    return _fx(result).get("steering")


def mcp_server_meta(*, always_loaded: bool) -> dict[str, Any]:
    return {"fx": {"shared": False, "alwaysLoaded": always_loaded}}


def session_meta(*, profile_mcp: bool = False) -> dict[str, Any]:
    fx: dict[str, Any] = {"hooks": {"captureContent": False}}
    if profile_mcp:
        fx["profileMcpServers"] = True
    return {"_meta": {"fx": fx}}


def approved_servers(profile: Mapping[str, Any]) -> list[dict[str, Any]]:
    out = []
    for name, cfg in profile.get("mcpServers", {}).items():
        spec = (
            {"type": "http", "url": cfg["url"], "headers": []}
            if "url" in cfg
            else {"command": cfg["command"], "args": cfg.get("args", []), "env": []}
        )
        out.append({"name": name, "_meta": mcp_server_meta(always_loaded=False), **spec})
    return out


def retry_frame(update: Mapping[str, Any]) -> dict[str, Any] | None:
    fx = _fx(update)
    if "modelResponseRecovery" not in fx:
        return None
    if not isinstance(st := fx["modelResponseRecovery"], Mapping):
        return {"state": "cleared"}
    att = st.get("attempt")
    return {
        "attempt": att if isinstance(att, int) and not isinstance(att, bool) else None,
        **{k: str(st.get(k) or "") for k in ("state", "message", "cause", "need")},
    }


def echoes_refusal(refusals: Sequence[Mapping[str, Any]], text: str) -> bool:
    if not refusals:
        return False
    if (text := text.strip()) == "HTTP error":
        return True
    for ref in refusals:
        st = f"HTTP {ref.get('status')}"
        if text == st or text.endswith(f"{REFUSAL_SEPARATOR}{st}"):
            return True
        prefix, sep, body = text.partition(": ")
        if sep and prefix == st:
            with suppress(ValueError):
                err = as_mapping(json.loads(body)).get("error")
                if isinstance(err, Mapping) and err.get("message") == ref.get("message"):
                    return True
    return False


def subagent_status(
    update: Mapping[str, Any], opened: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    if update.get("name") == "subagent":
        raw = as_mapping(update.get("rawInput"))
        agent, msg = str(raw.get("agent") or "").strip(), str(raw.get("message") or "").strip()
        if raw.get("action") != "message" or not agent or agent == "parent":
            return {}
        return {"agent": agent, "status": "running", **({"current_call": msg} if msg else {})}
    raw_c = update.get("content")
    items = raw_c if isinstance(raw_c, list) else [raw_c]
    parts = [
        str((as_mapping(b.get("content")) if b.get("type") == "content" else b).get("text") or "")
        for b in items
        if isinstance(b, Mapping)
    ]
    text = "".join(parts).strip()
    framed = text.startswith(_SUBAGENT_REPORT)
    data: Mapping[str, Any] = {}
    with suppress(ValueError):
        parsed = json.loads(text.removeprefix(_SUBAGENT_REPORT) if framed else text)
        if isinstance(parsed, Mapping):
            data = parsed
    if opened is None and not framed:
        return None
    if "outcome" in data:
        if not (name := str(data.get("agent") or data.get("child_id") or "").strip()):
            return {}
        out = str(data.get("outcome") or "").strip().lower()
        row = {"agent": name, "status": "failed" if out == "lost" else out}
        fields = (("work_id", "work_id"), ("output", "outcome"), ("cause", "cause"))
        return row | {dst: v for src, dst in fields if (v := str(data.get(src) or "").strip())}
    op = as_mapping(opened)
    agent, action = str(op.get("agent") or "").strip(), op.get("action")
    if agent and agent != "parent":
        if data.get("ok") is False or update.get("status") == "failed":
            cause = str(data.get("error_code") or data.get("result") or "failed")
            return {"agent": agent, "status": "failed", "cause": cause}
        if data.get("ok") is True and action in ("stop", "approve"):
            return {"agent": agent, "status": "stopped" if action == "stop" else "running"}
    return {}


def compaction_progress(
    stored: Mapping[str, Any],
    cid: str = "",
    current: Mapping[str, Any] | None = None,
    error: str | None = None,
) -> dict[str, Any] | None:
    prev = as_mapping(stored.get("context"))
    prev_used = prev.get("used") if isinstance(prev.get("used"), int) else None
    if cid:
        extra = {k: v for k, v in (("error", error), ("before_tokens", prev_used)) if v is not None}
        return {
            "compaction_id": cid,
            "status": "failed" if error else "completed",
            "origin": "manual",
            **extra,
        }
    cur, pending = as_mapping(current).get("used"), as_mapping(stored.get("pending_compaction"))
    pid = str(pending.get("compaction_id") or "")
    if not pid and prev.get("size") not in (None, as_mapping(current).get("size")):
        return None
    before = pending.get("before") if pid else prev_used
    if not (isinstance(cur, int) and isinstance(before, int) and 0 < cur < before):
        return None
    return {
        "compaction_id": pid or f"auto_{before}_{cur}",
        "status": "completed",
        "origin": "manual" if pid else "auto",
        "before_tokens": before,
        "after_tokens": cur,
        "summary": f"Context reduced from {before:,} to {cur:,} tokens.",
    }


def model_metadata(facts: Any, protocol: str) -> dict[str, Any]:
    from clio_agent.gact.acp.engine_model import effort_fields

    window, output = facts.context_window, facts.max_output_tokens
    return {
        **({"context_window": window} if window else {}),
        **({"max_output_tokens": output} if output and (window is None or output < window) else {}),
        **({"supports_vision": facts.vision} if facts.vision is not None else {}),
        **(
            {
                "reasoning_efforts": {
                    n: effort_fields(protocol, v, adaptive=facts.adaptive)
                    for n, v in facts.efforts.items()
                }
            }
            if facts.efforts is not None
            else {}
        ),
    }


def session_home(instance_home: Path, session_id: str) -> Path:
    parent = instance_home / "fx" / "sessions_home"
    home = parent / session_id
    if not valid_lock_key(session_id) or home.resolve() != parent.resolve() / session_id:
        raise AcpError("Invalid fx session home", reason="invalid_session_id")
    return home


def profile_command(binary: Path, home: Path, cwd: Path, args: list[str], reason: str) -> str:
    plan = sandbox.wrap_confined(
        str(binary),
        args,
        write_roots=[home],
        cwd=cwd,
        profile=sandbox.PROFILE_SHELL,
        net_policy=sandbox.NET_DENY,
    )
    try:
        if not plan.result.active:
            raise AcpError("This operation requires confinement", reason=f"{reason}_unconfined")
        env = {
            **{k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ},
            "HOME": str(home.parent),
            "FX_HOME": str(home),
            **plan.env_overlay,
        }
        result = subprocess.run(
            [plan.command, *plan.args],
            cwd=cwd,
            timeout=start_timeout_s(),
            capture_output=True,
            stdin=subprocess.DEVNULL,
            env=env,
            **plan.popen_kwargs,
        )
    finally:
        plan.release()
    if result.returncode:
        msg = (result.stderr or result.stdout).decode(errors="replace")[
            -512:
        ] or "fx command failed"
        raise AcpError(
            msg, reason="checkpoint_fork_failed" if reason == "checkpoint" else "fx_command_failed"
        )
    return result.stdout.decode().strip()


def fork_binary(engine: str, auth: str, transport: str, binary: str | None) -> Path | None:
    return (
        Path(binary) if (engine, auth, transport) == ("fx", "proxy", "local") and binary else None
    )


def fork_session(binary: Path, home: Path, cwd: Path, source: str) -> dict[str, Any]:
    if not valid_lock_key(source) or not home.is_dir():
        raise AcpError("Missing native session", reason="checkpoint_session_missing")
    row = json.loads(
        profile_command(
            binary, home, cwd, ["session", "fork", "--id", source, "--json"], "checkpoint"
        )
    )
    if not (
        isinstance(row, dict)
        and row.get("kind") == "session_fork"
        and row.get("source_id") == source
        and valid_lock_key(str(row.get("fork_id") or ""))
        and row.get("files_complete") is True
        and Path(str(row.get("workspace_root") or "")).resolve() == cwd.resolve()
        and type(row.get("history_turns")) is int
        and row["history_turns"] >= 1
    ):
        raise AcpError("Incomplete fx session fork", reason="checkpoint_incomplete")
    return {key: row[key] for key in ("fork_id", "history_turns")}


def system_prompt(code_meta: Mapping[str, Any]) -> dict[str, Any]:
    lines = [
        "This session is a CLIO Code thread. The person follows it in CLIO, which asks them "
        "before the actions their approval settings gate; a call that comes back refused was declined there."
    ]
    wt, repo = str(code_meta.get("worktree_path") or ""), str(code_meta.get("repo_root") or "")
    if wt and repo and wt != repo:
        br = str(code_meta.get("branch") or "")
        lines.append(
            f"The working directory is the thread's own git worktree{f' on branch {br}' if br else ''}; "
            f"the person's checkout at {repo} is separate, and commits land on the thread's branch."
        )
    return {
        "systemPrompt": [{"type": "text", "text": " ".join(lines)}],
        "systemPromptMode": "append",
    }


def _setting_error(key: str, value: Any) -> AcpError:
    return AcpError(
        f"{key} has a value fx refuses: {value!r}",
        reason="engine_setting_invalid",
        key=key,
        value=value,
    )


def profile_settings() -> dict[str, Any]:
    key = "code.fx.auto_compact_percent"
    try:
        percent = conf.resolve(
            "code.fx.auto_compact_percent",
            env="CLIO_CODE_FX_AUTO_COMPACT_PERCENT",
            default=None,
            cast=conf.as_int,
        )
        key = "code.fx.context_limits"
        limits: dict[str, Any] = conf.resolve(
            "code.fx.context_limits",
            env="CLIO_CODE_FX_CONTEXT_LIMITS",
            default={},
            cast=conf.as_mapping,
        )
    except (TypeError, ValueError) as exc:
        raise _setting_error(key, str(exc)) from exc
    if percent is not None and percent not in AUTO_COMPACT_RANGE:
        raise _setting_error("code.fx.auto_compact_percent", percent)
    for name, value in limits.items():
        text = str(value).lower() if isinstance(value, (int, str)) else ""
        if (
            name not in CONTEXT_LIMITS
            or isinstance(value, bool)
            or not (text.isdigit() or text == "off")
        ):
            raise _setting_error(f"code.fx.context_limits.{name}", value)
    return ({"context_limits": dict(limits)} if limits else {}) | (
        {"auto_compact_percent": percent} if percent is not None else {}
    )


def approved_profile_mcp_names(code_meta: Mapping[str, Any] | None = None) -> tuple[str, ...]:
    configured: list[str] = conf.resolve(
        "code.fx.profile_mcp_servers",
        env="CLIO_CODE_FX_PROFILE_MCP_SERVERS",
        default=[],
        cast=conf.as_csv,
    )
    per_thread = as_mapping(code_meta).get("profile_mcp_servers")
    names: list[str] = []
    for item in [*configured, *(per_thread if isinstance(per_thread, (list, tuple)) else ())]:
        name = item.strip() if isinstance(item, str) else ""
        if not name or "*" in name or name.lower() == "all":
            raise _setting_error("code.fx.profile_mcp_servers", item)
        if name not in names:
            names.append(name)
    return tuple(names)


def stage_profile_mcp_servers(
    fx_home: Path, approved: Sequence[str], *, source_profile: Path | None = None
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[int, ...]]:
    dest = fx_home / "mcp.json"
    if not approved:
        dest.unlink(missing_ok=True)
        return (), (), ()
    env_path = os.environ.get("CLIO_FX_PROFILE_MCP_PATH", "").strip()
    source = source_profile or (Path(env_path) if env_path else Path.home() / ".fx" / "mcp.json")
    catalog: Mapping[str, Any] = {}
    if source.is_file():
        try:
            doc = as_mapping(json.loads(source.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            raise _setting_error("code.fx.profile_mcp_servers", f"{source}: {exc}") from exc
        catalog = as_mapping(
            doc.get("mcp") if isinstance(doc.get("mcp"), Mapping) else doc.get("mcpServers")
        )
    selected, missing, ports = {}, [], []
    for name in approved:
        if isinstance(entry := catalog.get(name), Mapping):
            selected[name] = dict(entry)
            if isinstance(url := entry.get("url"), str):
                if ((p := urlsplit(url)).hostname or "").lower() in _LOOPBACK_HOSTS and p.port:
                    ports.append(int(p.port))
        else:
            missing.append(name)
    _write_config(dest, {"mcp": selected}) if selected else dest.unlink(missing_ok=True)
    return tuple(selected), tuple(missing), tuple(dict.fromkeys(ports))


def remove_fx_home(instance_home: Path, session_id: str) -> bool:
    try:
        fx_home = session_home(instance_home, session_id)
    except AcpError:
        return False
    if not fx_home.exists():
        return False
    shutil.rmtree(fx_home, ignore_errors=False)
    return True


def prepare_fx_home(
    instance_home: Path,
    session_id: str,
    *,
    proxy_url: str | None,
    proxy_token_env: str,
    model_id: str,
    protocol: str = "openai-chat-completions",
    model_metadata: Mapping[str, Any] | None = None,
    bridge_questions: bool = False,
    workspaces: Mapping[str, Any] | None = None,
) -> tuple[Path, dict[str, str]]:
    fx_home = session_home(instance_home, session_id)
    cache_dir, tmp_dir = fx_home / "cache", fx_home / "tmp"
    for directory in (fx_home, cache_dir, tmp_dir):
        directory.mkdir(parents=True, exist_ok=True)
    provider = {
        "protocol": protocol,
        "base_url": proxy_url or "",
        "auth": {"type": "bearer", "env": proxy_token_env},
        **({"model_metadata": {model_id: dict(model_metadata)}} if model_metadata else {}),
    }
    _write_config(
        fx_home / "settings.json",
        {
            "providers": {"clio_proxy": provider},
            **profile_settings(),
            **({"workspaces": workspaces} if workspaces else {}),
            **({"permission": {"ask_user_question": "deny"}} if bridge_questions else {}),
        },
    )
    return fx_home, {
        "FX_HOME": str(fx_home),
        "FX_PROVIDER": "clio_proxy",
        "FX_MODEL": model_id,
        "FX_PERMISSION_MODE": "ask",
        "XDG_CACHE_HOME": str(cache_dir),
        **dict.fromkeys(("TMPDIR", "TMP", "TEMP"), str(tmp_dir)),
        **dict.fromkeys(("NO_PROXY", "no_proxy"), "127.0.0.1,localhost"),
    }


def _write_config(path: Path, config: dict) -> None:
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")


def manage_profile(
    instance: Path, session: Any, cmd: str, words: list[str], workspace: Path | None
) -> tuple[str | dict[str, str], dict | None]:
    from clio_agent.gact.acp.engines import resolve_engine
    from clio_agent.gact.acp.transport_routing import parse_transport_target
    from clio_agent.gact.acp.turn_ledger import resolve_cwd
    from clio_agent.tools.execution import tool_workspace_context
    from clio_agent.tools.file_policy import FileAccessPolicy

    code, status = session.metadata["code"], resolve_engine("fx")
    if not status.available or not status.resolved_binary:
        raise AcpError(status.unavailable_reason, reason="engine_unavailable")
    if (
        parse_transport_target(code.get("transport"), route=status.route).mode != "local"
        or status.route != "local"
    ):
        raise AcpError("Management needs a local fx profile.", reason="fx_profile_not_local")
    cwd, profile = Path(resolve_cwd(code)), code.get("fx_profile", {})

    def folder(path: str) -> str:
        target = cwd / path
        with tool_workspace_context(
            cwd if target.resolve().is_relative_to(cwd) else workspace or cwd
        ):
            return str(FileAccessPolicy.from_env().validate_read_directory(str(target)))

    def url(value: str, *schemes: str) -> str:
        u = urlsplit(value)
        if (
            u.scheme not in schemes
            or not u.hostname
            or any((u.username, u.password, u.query, u.fragment))
        ):
            raise ValueError("Use a service URL without credentials, query or fragment.")
        return value

    @contextmanager
    def open_dir(
        name: str | Path, parent: int | None = None, *, create: bool = False
    ) -> Iterator[int]:
        if create:
            with suppress(FileExistsError):
                os.mkdir(name, 0o700, dir_fd=parent)
        fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            yield fd
        finally:
            os.close(fd)

    def skill_files(home: Path) -> str:
        if words == ["path"]:
            return str(home / "skills")
        if not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd:
            raise AcpError(
                "Safe skill file access is unavailable on this host.", reason="skill_fs_unsupported"
            )
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        manifest = "SKILL.md"
        with open_dir(home) as base, open_dir("skills", base, create=True) as root:
            if words == ["list"]:
                names = []
                with os.scandir(root) as entries:
                    for e in entries:
                        if e.is_dir(follow_symlinks=False):
                            with open_dir(e.name, root) as fd, suppress(FileNotFoundError):
                                if stat.S_ISREG(
                                    os.stat(manifest, dir_fd=fd, follow_symlinks=False).st_mode
                                ):
                                    names.append(e.name)
                return "\n".join(sorted(names)) or "No skills installed in this thread's profile."
            action, name, *rest = words
            if _NAME(name):
                with open_dir(name, root, create=action == "create" and bool(rest)) as fd:
                    if action == "remove" and not rest:
                        os.unlink(manifest, dir_fd=fd)
                        return f"Removed skill {name}. Supporting files were kept."
                    if action == "create" and rest:
                        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
                        with os.fdopen(
                            os.open(manifest, flags, 0o600, dir_fd=fd), "w", encoding="utf-8"
                        ) as f:
                            f.write(
                                f"---\nname: {name}\ndescription: {name}\n---\n\n{' '.join(rest)}\n"
                            )
                        return f"Created skill {name}."
                    if action == "show" and not rest:
                        src = os.open(
                            manifest, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd
                        )
                        with os.fdopen(src, "rb") as f:
                            info = os.fstat(src)
                            if (
                                not stat.S_ISREG(info.st_mode)
                                or info.st_nlink != 1
                                or info.st_size > 65536
                            ):
                                raise ValueError(
                                    "Show requires a regular, non-linked manifest of at most 64 KiB."
                                )
                            return f.read(65536).decode()
        raise ValueError(PROFILE_COMMANDS["skills"][1])

    match cmd, words:
        case "skills", ["install", source, *option] if not option or (
            len(option) == 2 and option[0] == "--skill" and _NAME(option[1])
        ):
            src_val = url(source, "https") if "://" in source else folder(source)
            return {"source": src_val, **({"skill": option[1]} if option else {})}, None
        case "skills", _:
            return skill_files(session_home(instance, session.id)), None
        case "workspace", ["list" | "clear"]:
            args = words
        case "workspace", ["add" | "remove" as verb, path]:
            args = [verb, folder(path) if verb == "add" else str((cwd / path).resolve())]
        case "mcp", ["list"]:
            return "\n".join(
                sorted(profile.get("mcpServers", {}))
            ) or "No MCP servers registered for this thread.", None
        case "mcp", [_, name, *_] if not _NAME(name) or name.startswith(("clio-", "clio_")):
            raise ValueError("Choose a server name not reserved for CLIO.")
        case "mcp", ["add", name, addr]:
            args = ["add", name, "--no-login", url(addr, "http", "https")]
        case "mcp", ["remove", _]:
            args = words
        case "mcp", ["add", _, "--", executable, *_] if Path(executable).is_absolute():
            args = words
        case _:
            raise ValueError(PROFILE_COMMANDS[cmd][1])
    with TemporaryDirectory(dir=instance) as directory:
        home = Path(directory) / "profile"
        home.mkdir()
        name, key = ("mcp.json", "mcpServers") if cmd == "mcp" else ("settings.json", "workspaces")
        config = home / name
        _write_config(config, {key: profile.get(key, {})})
        argv = [cmd, *args, *(["--json"] if cmd == "workspace" else [])]
        text = profile_command(Path(status.resolved_binary), home, cwd, argv, "fx_command")
        if cmd == "workspace":
            row = json.loads(text)
            paths = [
                d["path"] if d["available"] else f"{d['path']} (unavailable)"
                for d in row["additional_directories"]
            ]
            text = f"Primary: {row['primary_directory']}\n" + (
                "\n".join(paths) or "No additional folders."
            )
        else:
            text = f"{'Registered' if words[0] == 'add' else 'Removed'} MCP server {words[1]} for this thread."
        updated = (
            None
            if words == ["list"]
            else {**profile, key: json.loads(config.read_text(encoding="utf-8")).get(key, {})}
        )
        return text, updated


async def install_skill(supervisor: Any, sid: str, args: dict[str, str]) -> str:
    result = await supervisor.run_turn(
        sid,
        f"Install the requested skill with the native install_skill tool: {json.dumps(args)}",
        engine_id="fx",
        origin="command",
    )
    calls = {
        r["toolCallId"]
        for r in result.tool_calls
        if r.get("name") == "install_skill" and r.get("rawInput") == args
    }
    if result.error or not any(
        r.get("toolCallId") in calls and r.get("status") == "completed" for r in result.tool_calls
    ):
        raise AcpError(
            result.error or f"No completed native installation ({result.stop_reason}).",
            reason="fx_command_failed",
        )
    return "Native installer completed. Use /skills list to see the installed skills."
