"""Claude Agent SDK ``ClaudeAgentOptions`` construction for the bare-model transport.

Owner module for the SDK-options glue used by the ``claude_code`` session pool
(:mod:`clio_agent.providers.claude_code_sessions`, the one client path the engine
rides): the #895 thinking wiring and the S2 tuning (B4 ``system_prompt``, B11
``env``, B12 ``cli_path``, B15 ``max_buffer_size``).
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

__all__ = [
    "build_sdk_options",
    "output_format_key",
    "require_claude_agent_sdk",
    "system_prompt_file",
    "thinking_key",
    "with_context_limit",
    "with_output_cap",
]

#: A system prompt file unused this long is removed when another one is written.
_PROMPT_FILE_TTL_S = 7 * 24 * 3600


def require_claude_agent_sdk() -> Any:
    """Import the Claude Agent SDK, installing it once when absent.

    The single SDK-transport import/selection seam: every ``sdk`` path gets a
    typed reason (``ClaudeCodeCLIUnavailableError``) rather than a raw
    ``ImportError`` trace. The SDK installs via the ``claude-code`` extra; from
    0.2.187 it accepts the mcp-2 core directly (CLIO uses the SDK
    purely as an LLM provider and never touches its SDK-MCP-server bridging
    surface).
    """
    try:
        import claude_agent_sdk  # noqa: PLC0415
    except ImportError:
        from clio_agent.providers.claude_code_errors import (  # noqa: PLC0415
            CLAUDE_CODE_INSTALL_FAILED_MESSAGE,
            ClaudeCodeCLIUnavailableError,
        )
        from clio_agent.providers.dependencies import (  # noqa: PLC0415
            ProviderDependencyInstallError,
            ensure_claude_code_support,
        )

        try:
            ensure_claude_code_support()
            import claude_agent_sdk  # noqa: PLC0415
        except (ImportError, ProviderDependencyInstallError) as install_exc:
            raise ClaudeCodeCLIUnavailableError(CLAUDE_CODE_INSTALL_FAILED_MESSAGE) from install_exc
    return claude_agent_sdk


#: The Claude CLI reads its per-reply output cap from this variable.
MAX_OUTPUT_ENV = "CLAUDE_CODE_MAX_OUTPUT_TOKENS"
_CAP_KEY = "max_output_tokens"
#: The Claude CLI falls back from 1M to 200K context when this variable is set to 1.
DISABLE_1M_ENV = "CLAUDE_CODE_DISABLE_1M_CONTEXT"
_DISABLE_1M_KEY = "disable_1m_context"


def with_output_cap(thinking: dict[str, Any] | None, max_tokens: int | None) -> Any:
    """The SDK call config with the operator's per-reply output cap folded in.

    ``lm.max_tokens`` (0 or unset: the CLI's own default) rides the same config as the
    thinking settings, so the session-pool key, the pre-connect and reconnects all see
    it; :func:`build_sdk_options` hands it to the CLI as ``CLAUDE_CODE_MAX_OUTPUT_TOKENS``.
    A reply cut at the cap ends as ``max_tokens``, a typed truncation.
    """
    if not max_tokens or int(max_tokens) <= 0:
        return thinking
    return {**(thinking or {}), _CAP_KEY: int(max_tokens)}


def with_context_limit(thinking: dict[str, Any] | None, *, disable_1m: bool) -> Any:
    """Fold a user's 200K working-context choice into the SDK call config.

    Rides the same dict as thinking and output cap so :func:`thinking_key` keeps 1M
    and 200K pooled CLI sessions separate; :func:`build_sdk_options` hands it to the
    CLI as ``CLAUDE_CODE_DISABLE_1M_CONTEXT=1``.
    """
    if not disable_1m:
        return thinking
    return {**(thinking or {}), _DISABLE_1M_KEY: True}


def thinking_key(thinking: dict[str, Any] | None) -> str | None:
    """Stable, hashable identity for an SDK thinking config (pool/session key)."""
    if not thinking:
        return None
    return json.dumps(thinking, sort_keys=True)


def output_format_key(output_format: dict[str, Any] | None) -> str | None:
    """Stable, hashable identity for an SDK output_format config (pool/session key)."""
    if not output_format:
        return None
    return json.dumps(output_format, sort_keys=True)


def build_sdk_options(
    *,
    model: str | None,
    cwd: str | None,
    stream: bool,
    thinking: dict[str, Any] | None,
    system_prompt: str | None = None,
    output_format: dict[str, Any] | None = None,
    stderr: Any | None = None,
) -> Any:
    """Build ``ClaudeAgentOptions`` for the bare-model transport (both SDK paths).

    Bare-model transport: Claude Code's own tools, MCP servers, plugins, and skills
    are disabled; ``setting_sources=[]`` keeps the model isolated from filesystem
    settings; and clio's ReAct loop drives tools. ``stream`` adds
    ``include_partial_messages``. ``thinking`` (#895) is the resolved SDK thinking
    config (``{"type":"disabled"}`` / ``{"type":"enabled","budget_tokens":N}`` /
    ``{"type":"adaptive","effort":<level>}``, whose ``effort`` key becomes
    ``ClaudeAgentOptions.effort``); ``None`` sends nothing so the CLI default governs.

    Args:
        system_prompt: B4 -- CLIO's own system message (never the ``claude_code``
            preset), handed to the CLI as a file (:func:`system_prompt_file`).
            ``None``/``""`` omits the field so the CLI's own default (no persona
            injected, since ``setting_sources=[]`` already drops the built-in Claude
            Code preamble) applies.
        stderr: B17 -- callback invoked with each stderr line the CLI subprocess
            writes (only piped by the SDK when this is set). ``None`` disables it.
    """
    from claude_agent_sdk import ClaudeAgentOptions  # noqa: PLC0415
    from clio_schemas.vault import (  # noqa: PLC0415
        Bearer,
        CredentialExpired,
        CredentialMissing,
    )

    from clio_agent.providers.claude_code_runtime import (  # noqa: PLC0415
        MAX_BUFFER_SIZE,
        QUIET_ENV,
        resolve_cli_path,
    )
    from clio_agent.vault import get_vault  # noqa: PLC0415

    env_map: dict[str, str] = {**_claude_isolated_env(), **QUIET_ENV}
    site_vault = bool(os.environ.get("CLIO_VAULT_DIR", "").strip())
    try:
        cred = get_vault().get("claude_code")
    except CredentialExpired as exc:
        raise PermissionError(f"Claude Code credential has expired: {exc}") from exc
    except CredentialMissing as exc:
        if site_vault:
            raise PermissionError(
                "Claude Code credential is not available in the site vault."
            ) from exc
        cred = None
    if cred is not None and isinstance(cred.secret, Bearer) and cred.secret.token.strip():
        env_map["CLAUDE_CODE_OAUTH_TOKEN"] = cred.secret.token.strip()

    kwargs: dict[str, Any] = {
        "tools": [],
        # ``max_turns`` counts assistant turns per SDK SESSION, not per query. A
        # #901 delta run intentionally sends many queries under ONE session_id, so
        # 1 kills the run's second delta query with error_max_turns (surfaced by
        # AGENT-COPPER14 turn 2 once scope-keyed connections made delta engage
        # reliably). 0 = unlimited: clio removed deterministic turn caps from its
        # agent — the model decides when it is done, and with ``tools=[]`` the SDK
        # cannot agent-loop within a query anyway.
        "max_turns": 0,
        "allowed_tools": [],
        # An empty mcp_servers map alone does not suppress MCPs from user, project,
        # or plugin configuration. The SDK documents strict_mcp_config as the
        # isolation switch; keep both explicit so account-local connectors never
        # appear in CLIO's bare-model prompt.
        "mcp_servers": {},
        "strict_mcp_config": True,
        # ``None`` means the CLI's default skill discovery still applies. An empty
        # list is the SDK's explicit "skills off" value.
        "skills": [],
        "plugins": [],
        "permission_mode": "bypassPermissions",
        "setting_sources": [],
        "cwd": cwd,
        # B11: quiet environment (telemetry/update-check network calls skipped at
        # CLI startup) + CLIO-home cache/data/temp dirs so claude never writes
        # caches to the user's C: profile. Merged by the SDK with inherited env.
        "env": env_map,
        # B12: pinned bundled CLI (``None`` restores the SDK's own discovery when
        # this platform's wheel does not vendor one).
        "cli_path": resolve_cli_path(),
        # B15: named constant, not the SDK's tight 1 MiB default -- see
        # claude_code_runtime.MAX_BUFFER_SIZE for why.
        "max_buffer_size": MAX_BUFFER_SIZE,
    }
    if model:
        kwargs["model"] = model
    if stream:
        kwargs["include_partial_messages"] = True
    if system_prompt:
        kwargs["system_prompt"] = {"type": "file", "path": str(system_prompt_file(system_prompt))}
    if output_format is not None:
        kwargs["output_format"] = output_format
    if stderr is not None:
        kwargs["stderr"] = stderr
    if thinking is not None:
        # dialect_wire.thinking_wire carries the SDK effort inside the
        # claude_code_thinking config so every path (and the session-pool key)
        # sees one value; the SDK takes it as its own option (CLI ``--effort``).
        # The output cap rides the same way (with_output_cap).
        config = dict(thinking)
        cap = config.pop(_CAP_KEY, None)
        if cap:
            kwargs["env"][MAX_OUTPUT_ENV] = str(cap)
        if config.pop(_DISABLE_1M_KEY, False):
            kwargs["env"][DISABLE_1M_ENV] = "1"
        effort = config.pop("effort", None)
        if config:
            kwargs["thinking"] = config
        if effort is not None:
            kwargs["effort"] = effort
    return ClaudeAgentOptions(**kwargs)


def _claude_isolated_env() -> dict[str, str]:
    from clio_agent.runtime.tool_isolation import claude_env_overrides  # noqa: PLC0415

    return claude_env_overrides()


def system_prompt_file(text: str) -> Path:
    """The file the Claude Code CLI reads ``text`` from (``--system-prompt-file``).

    On the command line (``--system-prompt``) a clio system prompt with its tool rules
    passes Windows' 32,767-character CreateProcess limit: the spawn fails with WinError
    206, which the SDK reports as "Claude Code not found". The file is content-addressed
    under the user cache dir (one file per distinct prompt, written once by an atomic
    replace, its mtime refreshed on reuse); writing a new one removes files unused for
    a week.
    """
    from clio_agent import paths  # noqa: PLC0415 - keep this module import-light

    folder = paths.user_cache_dir() / "claude-code" / "system-prompts"
    path = folder / f"{hashlib.sha256(text.encode('utf-8')).hexdigest()[:32]}.md"
    if path.exists():
        os.utime(path)
        return path
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{path.stem}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    cutoff = time.time() - _PROMPT_FILE_TTL_S
    for old in folder.glob("*.md"):
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink()
        except FileNotFoundError:
            continue  # removed by a concurrent writer
    return path
