"""Adapter registry bootstrap for CLIO's unified AuthEngine."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from clio_agent.auth.adapters.api_key_model import ApiKeyModelAdapter
from clio_agent.auth.adapters.argonne import ArgonneAuthAdapter
from clio_agent.auth.adapters.claude_code import ClaudeCodeAuthAdapter
from clio_agent.auth.adapters.codex import CodexAuthAdapter
from clio_agent.auth.adapters.copilot import CopilotAuthAdapter
from clio_agent.auth.adapters.credentials_storage import ObsidianAuthAdapter, S3CredentialsAdapter
from clio_agent.auth.adapters.local_model import LocalModelAdapter
from clio_agent.auth.adapters.mcp import McpAuthAdapter
from clio_agent.auth.adapters.oauth_storage import OAuthStorageAdapter
from clio_agent.providers.catalog import PROVIDERS

if TYPE_CHECKING:
    from clio_agent.auth.engine import AuthEngine


def register_default_adapters(engine: AuthEngine, app: Any) -> None:
    """Register every model, storage, Obsidian, S3, and MCP adapter on ``engine``."""
    del app
    argonne_targets = tuple(p.id for p in PROVIDERS if p.provider_kind == "argonne")
    codex_targets = tuple(p.id for p in PROVIDERS if p.provider_kind == "codex")
    claude_targets = tuple(p.id for p in PROVIDERS if p.provider_kind == "claude_code")
    copilot_targets = tuple(p.id for p in PROVIDERS if p.provider_kind == "copilot")

    if argonne_targets:
        engine.register(ArgonneAuthAdapter(argonne_targets))
    if codex_targets:
        engine.register(CodexAuthAdapter(codex_targets))
    if claude_targets:
        engine.register(ClaudeCodeAuthAdapter(claude_targets))
    if copilot_targets:
        engine.register(CopilotAuthAdapter(copilot_targets))

    for provider in PROVIDERS:
        if provider.provider_kind in ("argonne", "codex", "claude_code", "copilot"):
            continue
        if provider.requires_api_key:
            engine.register(ApiKeyModelAdapter(provider))
        else:
            engine.register(LocalModelAdapter(provider))

    # Data-source OAuth accounts (one generic adapter class, parameterized only by identity).
    engine.register(
        OAuthStorageAdapter(
            provider_id="globus",
            display_name="Globus",
            methods=("redirect_oauth",),
        )
    )
    engine.register(
        OAuthStorageAdapter(
            provider_id="ndp",
            display_name="National Data Platform (NDP)",
            methods=("redirect_oauth",),
        )
    )
    engine.register(
        OAuthStorageAdapter(
            provider_id="github",
            display_name="GitHub",
            methods=("device_code", "redirect_oauth"),
            dependent_targets=copilot_targets,
        )
    )
    engine.register(
        OAuthStorageAdapter(
            provider_id="google_drive",
            display_name="Google Drive",
            methods=("redirect_oauth",),
        )
    )

    # Credential-based data sources.
    engine.register(ObsidianAuthAdapter())
    engine.register(S3CredentialsAdapter())

    # Wildcard MCP server auth (`mcp:oauth:<name>` / `mcp:secret:<name>`).
    engine.register(McpAuthAdapter())
