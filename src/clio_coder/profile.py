"""Thread-local native profile management. Only the installed CLI executes fx."""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import urlsplit

from clio_coder.fx_home import session_home, write_config
from clio_coder.fx_packaging import resolve_fx_binary
from clio_coder.types import CoderError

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
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)


def profile_cli(args: list[str]) -> int:
    """Exec a pinned, non-interactive profile operation under the caller's fence."""
    if (
        not os.environ.get("FX_HOME")
        or len(args) < 2
        or (args[0] == "workspace" and args[1] not in {"list", "add", "remove", "clear"})
        or (args[0] == "mcp" and args[1] not in {"add", "remove"})
        or args[0] not in {"workspace", "mcp"}
    ):
        print("Expected an isolated workspace or MCP operation.", file=sys.stderr)
        return 2
    binary, reason = resolve_fx_binary()
    if binary is None:
        print(reason, file=sys.stderr)
        return 1
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "HOME", "FX_HOME") if k in os.environ}
    os.execve(binary, [str(binary), *args], env)


def _url(value: str, *schemes: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme not in schemes
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.port == 0
        or "\\" in value
        or any(c.isspace() for c in value)
    ):
        raise ValueError("Use a service URL without credentials, query or fragment.")
    return value


def _server(name: str, config: Mapping[str, Any]) -> dict[str, Any]:
    """Translate only credential-free registrations, never machine headers or env."""
    if not _NAME(name) or name.lower().startswith(("clio-", "clio_")):
        raise ValueError("Choose a server name not reserved for CLIO.")
    if not isinstance(config, Mapping) or any(config.get(k) for k in ("headers", "env", "auth")):
        raise ValueError("Only credential-free HTTP or stdio servers are supported.")
    spec: dict[str, Any]
    if isinstance(url := config.get("url"), str) and config.get("type", "http") == "http":
        spec = {"type": "http", "url": _url(url, "http", "https"), "headers": []}
    else:
        command, args = config.get("command"), config.get("args", [])
        if (
            config.get("type", "stdio") != "stdio"
            or not isinstance(command, str)
            or not Path(command).is_absolute()
            or not isinstance(args, list)
            or not all(isinstance(arg, str) for arg in args)
        ):
            raise ValueError("Use an absolute executable path and string arguments.")
        spec = {"command": command, "args": args, "env": []}
    return {"name": name, "_meta": {"fx": {"shared": False, "alwaysLoaded": False}}, **spec}


def approved_servers(
    profile: Mapping[str, Any], existing: Sequence[Mapping[str, Any]]
) -> tuple[Mapping[str, Any], ...]:
    """Send approved entries over ACP, without enabling discovery in a writable home."""
    configured = os.environ.get("CLIO_CODE_FX_PROFILE_MCP_SERVERS", "").strip()
    names = [name.strip() for name in configured.split(",")] if configured else []
    names.extend(profile.get("profile_mcp_servers", []))
    selected = dict(profile.get("mcpServers", {}))
    try:
        if names:
            if any(not _NAME(name) or name.lower() == "all" for name in names):
                raise ValueError("Specify individual MCP server names, not wildcards or 'all'.")
            source = os.environ.get("CLIO_FX_PROFILE_MCP_PATH", "").strip()
            path = Path(source).expanduser() if source else Path.home() / ".fx" / "mcp.json"
            doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
            catalog = doc.get("mcp", doc.get("mcpServers", {}))
            for name in dict.fromkeys(names):
                if name not in catalog:
                    raise CoderError(
                        f"Approved profile server {name!r} not found",
                        reason="profile_mcp_server_not_found",
                    )
                if name in selected:
                    raise ValueError(f"Duplicate MCP server {name!r}")
                selected[name] = catalog[name]
        if any(server.get("name") in selected for server in existing):
            raise ValueError("An MCP server name is already in use by the host.")
        return (*existing, *(_server(name, config) for name, config in selected.items()))
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise CoderError("Invalid approved MCP profile", reason="engine_setting_invalid") from exc


@contextmanager
def _open_dir(
    name: str | Path, parent: int | None = None, *, create: bool = False
) -> Iterator[int]:
    if create:
        with suppress(FileExistsError):
            os.mkdir(name, 0o700, dir_fd=parent)
    fd = os.open(name, _DIRECTORY | _NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _skill_files(home: Path, words: list[str]) -> str:
    if words == ["path"]:
        return str(home / "skills")
    if not all((_DIRECTORY, _NOFOLLOW, _NONBLOCK)) or os.open not in os.supports_dir_fd:
        raise CoderError(
            "Safe skill file access is unavailable on this host.", reason="skill_fs_unsupported"
        )
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    manifest = "SKILL.md"
    with _open_dir(home) as base, _open_dir("skills", base, create=True) as root:
        if words == ["list"]:
            names = []
            with os.scandir(root) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        with _open_dir(entry.name, root) as fd, suppress(FileNotFoundError):
                            info = os.stat(manifest, dir_fd=fd, follow_symlinks=False)
                            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                                names.append(entry.name)
            return "\n".join(sorted(names)) or "No skills installed in this thread's profile."
        if len(words) < 2 or not _NAME(words[1]):
            raise ValueError(PROFILE_COMMANDS["skills"][1])
        action, name, *rest = words
        with _open_dir(name, root, create=action == "create" and bool(rest)) as fd:
            if action == "remove" and not rest:
                os.unlink(manifest, dir_fd=fd)
                return f"Removed skill {name}. Supporting files were kept."
            if action == "create" and rest:
                flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
                with os.fdopen(
                    os.open(manifest, flags, 0o600, dir_fd=fd), "w", encoding="utf-8"
                ) as f:
                    f.write(f"---\nname: {name}\ndescription: {name}\n---\n\n{' '.join(rest)}\n")
                return f"Created skill {name}."
            if action == "show" and not rest:
                src = os.open(manifest, os.O_RDONLY | _NONBLOCK | _NOFOLLOW, dir_fd=fd)
                with os.fdopen(src, "rb") as f:
                    info = os.fstat(src)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 65536:
                        raise ValueError(
                            "Show requires a regular, non-linked manifest of at most 64 KiB."
                        )
                    return f.read(65536).decode()
    raise ValueError(PROFILE_COMMANDS["skills"][1])


def install_receipt(request: Mapping[str, str], calls: Sequence[Mapping[str, Any]]) -> str:
    """A model's answer is not proof of an installation."""
    matching = {
        r["toolCallId"]
        for r in calls
        if r.get("toolCallId") and r.get("name") == "install_skill" and r.get("rawInput") == request
    }
    if not any(r.get("toolCallId") in matching and r.get("status") == "completed" for r in calls):
        raise CoderError("No matching completed native installation.", reason="fx_command_failed")
    return "Native installer completed. Use /skills list to see the installed skills."


def manage_profile(
    command: str,
    words: list[str],
    *,
    binding: Mapping[str, Any],
    instance_home: Path,
    executable: Path,
    binary: Path,
    folder: Callable[[str], str],
    run_confined: Callable[..., str],
) -> dict[str, Any]:
    """Validate requests and only return validated native configuration to the host."""
    cwd = Path(binding["cwd"])
    profile = binding.get("command_profile", {})
    match command, words:
        case "skills", ["install", source, *option] if not option or (
            len(option) == 2 and option[0] == "--skill" and _NAME(option[1])
        ):
            source = _url(source, "https") if "://" in source else folder(source)
            request = {"source": source, **({"skill": option[1]} if option else {})}
            return {
                "prompt": f"Install the requested skill with the native install_skill tool: {json.dumps(request)}",
                "receipt": request,
            }
        case "skills", _:
            return {"text": _skill_files(session_home(instance_home), words)}
        case "workspace", ["list" | "clear"]:
            args = words
        case "workspace", ["add" | "remove" as verb, path]:
            args = [verb, folder(path) if verb == "add" else str((cwd / path).resolve())]
        case "mcp", ["list"]:
            return {
                "text": "\n".join(sorted(profile.get("mcpServers", {})))
                or "No MCP servers registered for this thread."
            }
        case "mcp", [_, name, *_] if not _NAME(name) or name.lower().startswith(("clio-", "clio_")):
            raise ValueError("Choose a server name not reserved for CLIO.")
        case "mcp", ["add", name, addr]:
            args = ["add", name, "--no-login", _url(addr, "http", "https")]
        case "mcp", ["remove", _]:
            args = words
        case "mcp", ["add", _, "--", program, *_] if Path(program).is_absolute():
            args = words
        case _:
            raise ValueError(PROFILE_COMMANDS[command][1])
    with TemporaryDirectory(dir=instance_home) as directory:
        home = Path(directory) / "profile"
        home.mkdir(mode=0o700)
        name, key = (
            ("mcp.json", "mcpServers") if command == "mcp" else ("settings.json", "workspaces")
        )
        config = home / name
        write_config(config, {key: profile.get(key, {})})
        text = run_confined(
            executable,
            ["profile", command, *args, *(["--json"] if command == "workspace" else [])],
            cwd=cwd,
            home=home,
            env={"CLIO_FX_BIN": str(binary), "FX_HOME": str(home)},
        )
        try:
            if command == "workspace":
                row = json.loads(text)
                paths = [
                    d["path"] if d["available"] else f"{d['path']} (unavailable)"
                    for d in row["additional_directories"]
                ]
                text = f"Primary: {row['primary_directory']}\n" + (
                    "\n".join(paths) or "No additional folders."
                )
            if words == ["list"]:
                return {"text": text}
            updated = json.loads(config.read_text(encoding="utf-8")).get(key, {})
            if not isinstance(updated, dict):
                raise ValueError("Invalid native configuration")
            if command == "mcp":
                adding = words[0] == "add"
                if adding != (words[1] in updated):
                    raise ValueError("Native MCP registration did not settle")
                if adding:
                    _server(words[1], updated[words[1]])
                text = f"{'Registered' if adding else 'Removed'} MCP server {words[1]} for this thread."
            return {"text": text, "profile": {**profile, key: updated}}
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise CoderError("Invalid native profile response", reason="fx_command_failed") from exc
