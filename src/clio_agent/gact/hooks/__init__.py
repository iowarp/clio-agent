"""The one CLIO hook system (P2.2).

A declarative, stable-id, tighten-only hook dispatcher over an internal adapter
interface. The subprocess adapter implements the industry exit-0/exit-2 wire; the
four live consumers of the deleted ``clio_agent.runtime.hooks`` registry fire
through the thin module-level ``dispatch_*`` helpers.

See ``docs/design/governance-surfaces-2026-07.md`` (Pillar 2) and
``docs/design/hooks-research-2026-07.md`` (§5.3 wire contract).
"""

from __future__ import annotations

import importlib
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    # adapters
    "HookAdapter": ("clio_agent.gact.hooks.adapters", "HookAdapter"),
    "SubprocessAdapter": ("clio_agent.gact.hooks.adapters", "SubprocessAdapter"),
    "default_adapters": ("clio_agent.gact.hooks.adapters", "default_adapters"),
    # audit
    "HOOK_INVOKED_EVENT": ("clio_agent.gact.hooks.audit", "HOOK_INVOKED_EVENT"),
    "emit_hook_audit": ("clio_agent.gact.hooks.audit", "emit_hook_audit"),
    "get_hook_audit_emitter": ("clio_agent.gact.hooks.audit", "get_hook_audit_emitter"),
    "install_hook_audit_emitter": ("clio_agent.gact.hooks.audit", "install_hook_audit_emitter"),
    "recent_hook_invocations": ("clio_agent.gact.hooks.audit", "recent_hook_invocations"),
    # config
    "HookConfigError": ("clio_agent.gact.hooks.config", "HookConfigError"),
    "HookEntry": ("clio_agent.gact.hooks.config", "HookEntry"),
    "HookMatch": ("clio_agent.gact.hooks.config", "HookMatch"),
    "HookRun": ("clio_agent.gact.hooks.config", "HookRun"),
    "discover_hook_entries": ("clio_agent.gact.hooks.config", "discover_hook_entries"),
    "parse_hook_entries": ("clio_agent.gact.hooks.config", "parse_hook_entries"),
    # defer
    "HOOK_DEFER_PENDING_META": ("clio_agent.gact.hooks.defer", "HOOK_DEFER_PENDING_META"),
    "HOOK_DEFER_RESUME_META": ("clio_agent.gact.hooks.defer", "HOOK_DEFER_RESUME_META"),
    "PRETOOL_DEFER_KIND": ("clio_agent.gact.hooks.defer", "PRETOOL_DEFER_KIND"),
    "REASON_HOOK_DEFER": ("clio_agent.gact.hooks.defer", "REASON_HOOK_DEFER"),
    "TURN_DEFER_KIND": ("clio_agent.gact.hooks.defer", "TURN_DEFER_KIND"),
    "defer_timeout_s": ("clio_agent.gact.hooks.defer", "defer_timeout_s"),
    "park_pretool_defer": ("clio_agent.gact.hooks.defer", "park_pretool_defer"),
    "suspend_turn_defer": ("clio_agent.gact.hooks.defer", "suspend_turn_defer"),
    # dispatcher
    "HookDispatcher": ("clio_agent.gact.hooks.dispatcher", "HookDispatcher"),
    "build_hook_dispatcher": ("clio_agent.gact.hooks.dispatcher", "build_hook_dispatcher"),
    "dispatch_after_model": ("clio_agent.gact.hooks.dispatcher", "dispatch_after_model"),
    "dispatch_before_model": ("clio_agent.gact.hooks.dispatcher", "dispatch_before_model"),
    "dispatch_post_tool": ("clio_agent.gact.hooks.dispatcher", "dispatch_post_tool"),
    "dispatch_post_tool_batch": ("clio_agent.gact.hooks.dispatcher", "dispatch_post_tool_batch"),
    "dispatch_pre_compact": ("clio_agent.gact.hooks.dispatcher", "dispatch_pre_compact"),
    "dispatch_pre_tool": ("clio_agent.gact.hooks.dispatcher", "dispatch_pre_tool"),
    "dispatch_semantic_event": ("clio_agent.gact.hooks.dispatcher", "dispatch_semantic_event"),
    "dispatch_session_end": ("clio_agent.gact.hooks.dispatcher", "dispatch_session_end"),
    "dispatch_session_start": ("clio_agent.gact.hooks.dispatcher", "dispatch_session_start"),
    "dispatch_stop": ("clio_agent.gact.hooks.dispatcher", "dispatch_stop"),
    "dispatch_subagent_start": ("clio_agent.gact.hooks.dispatcher", "dispatch_subagent_start"),
    "dispatch_subagent_stop": ("clio_agent.gact.hooks.dispatcher", "dispatch_subagent_stop"),
    "dispatch_user_prompt_submit": (
        "clio_agent.gact.hooks.dispatcher",
        "dispatch_user_prompt_submit",
    ),
    "get_global_dispatcher": ("clio_agent.gact.hooks.dispatcher", "get_global_dispatcher"),
    "install_global_dispatcher": ("clio_agent.gact.hooks.dispatcher", "install_global_dispatcher"),
    "model_hooks_active": ("clio_agent.gact.hooks.dispatcher", "model_hooks_active"),
    "session_start_may_run_hooks": (
        "clio_agent.gact.hooks.dispatcher",
        "session_start_may_run_hooks",
    ),
    # events
    "AFTER_MODEL": ("clio_agent.gact.hooks.events", "AFTER_MODEL"),
    "BEFORE_MODEL": ("clio_agent.gact.hooks.events", "BEFORE_MODEL"),
    "DENY_CAPABLE_EVENTS": ("clio_agent.gact.hooks.events", "DENY_CAPABLE_EVENTS"),
    "KNOWN_EVENTS": ("clio_agent.gact.hooks.events", "KNOWN_EVENTS"),
    "MODEL_EVENTS": ("clio_agent.gact.hooks.events", "MODEL_EVENTS"),
    "POST_TOOL_BATCH": ("clio_agent.gact.hooks.events", "POST_TOOL_BATCH"),
    "POST_TOOL_USE": ("clio_agent.gact.hooks.events", "POST_TOOL_USE"),
    "PRE_COMPACT": ("clio_agent.gact.hooks.events", "PRE_COMPACT"),
    "PRE_TOOL_USE": ("clio_agent.gact.hooks.events", "PRE_TOOL_USE"),
    "SEMANTIC_EVENT": ("clio_agent.gact.hooks.events", "SEMANTIC_EVENT"),
    "SESSION_END": ("clio_agent.gact.hooks.events", "SESSION_END"),
    "SESSION_START": ("clio_agent.gact.hooks.events", "SESSION_START"),
    "STOP": ("clio_agent.gact.hooks.events", "STOP"),
    "SUBAGENT_START": ("clio_agent.gact.hooks.events", "SUBAGENT_START"),
    "SUBAGENT_STOP": ("clio_agent.gact.hooks.events", "SUBAGENT_STOP"),
    "USER_PROMPT_SUBMIT": ("clio_agent.gact.hooks.events", "USER_PROMPT_SUBMIT"),
    "is_deny_capable": ("clio_agent.gact.hooks.events", "is_deny_capable"),
    # intercept
    "fire_post_tool_batch": ("clio_agent.gact.hooks.intercept", "fire_post_tool_batch"),
    "intercept_from_outcome": ("clio_agent.gact.hooks.intercept", "intercept_from_outcome"),
    "make_post_tool_hook": ("clio_agent.gact.hooks.intercept", "make_post_tool_hook"),
    "pre_tool_interceptor": ("clio_agent.gact.hooks.intercept", "pre_tool_interceptor"),
    "run_post_tool": ("clio_agent.gact.hooks.intercept", "run_post_tool"),
    "set_pre_tool_intercept": ("clio_agent.gact.hooks.intercept", "set_pre_tool_intercept"),
    "stash_pre_tool_intercept": ("clio_agent.gact.hooks.intercept", "stash_pre_tool_intercept"),
    "take_pre_tool_intercept": ("clio_agent.gact.hooks.intercept", "take_pre_tool_intercept"),
    # stop_loop
    "STOP_LOOP_GLOBAL_CAP_DEFAULT": (
        "clio_agent.gact.hooks.stop_loop",
        "STOP_LOOP_GLOBAL_CAP_DEFAULT",
    ),
    "STOP_LOOP_METADATA_KEY": ("clio_agent.gact.hooks.stop_loop", "STOP_LOOP_METADATA_KEY"),
    "StopLoopResult": ("clio_agent.gact.hooks.stop_loop", "StopLoopResult"),
    "evaluate_stop_loop": ("clio_agent.gact.hooks.stop_loop", "evaluate_stop_loop"),
    "global_cap": ("clio_agent.gact.hooks.stop_loop", "global_cap"),
    "read_stop_loop_state": ("clio_agent.gact.hooks.stop_loop", "read_stop_loop_state"),
    "run_stop_hooks": ("clio_agent.gact.hooks.stop_loop", "run_stop_hooks"),
    # trust
    "compute_fingerprint": ("clio_agent.gact.hooks.trust", "compute_fingerprint"),
    "evaluate_trust": ("clio_agent.gact.hooks.trust", "evaluate_trust"),
    # wire
    "HookDecision": ("clio_agent.gact.hooks.wire", "HookDecision"),
    "HookEnvelope": ("clio_agent.gact.hooks.wire", "HookEnvelope"),
    "HookInfraError": ("clio_agent.gact.hooks.wire", "HookInfraError"),
    "HookOutcome": ("clio_agent.gact.hooks.wire", "HookOutcome"),
    "ModelRequest": ("clio_agent.gact.hooks.wire", "ModelRequest"),
    "hook_reasons": ("clio_agent.gact.hooks.wire", "hook_reasons"),
    "wire_annotations": ("clio_agent.gact.hooks.wire", "wire_annotations"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr = target
    value = getattr(importlib.import_module(mod_name), attr)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


__all__ = [
    "AFTER_MODEL",
    "BEFORE_MODEL",
    "DENY_CAPABLE_EVENTS",
    "KNOWN_EVENTS",
    "MODEL_EVENTS",
    "POST_TOOL_BATCH",
    "POST_TOOL_USE",
    "PRE_COMPACT",
    "PRE_TOOL_USE",
    "SEMANTIC_EVENT",
    "SESSION_END",
    "SESSION_START",
    "STOP",
    "SUBAGENT_START",
    "SUBAGENT_STOP",
    "USER_PROMPT_SUBMIT",
    "HookAdapter",
    "HookConfigError",
    "HookDecision",
    "HookDispatcher",
    "HookEntry",
    "HookEnvelope",
    "HookInfraError",
    "HookMatch",
    "HookOutcome",
    "HookRun",
    "HOOK_DEFER_PENDING_META",
    "HOOK_DEFER_RESUME_META",
    "HOOK_INVOKED_EVENT",
    "compute_fingerprint",
    "emit_hook_audit",
    "evaluate_trust",
    "get_hook_audit_emitter",
    "install_hook_audit_emitter",
    "recent_hook_invocations",
    "PRETOOL_DEFER_KIND",
    "REASON_HOOK_DEFER",
    "TURN_DEFER_KIND",
    "ModelRequest",
    "defer_timeout_s",
    "park_pretool_defer",
    "suspend_turn_defer",
    "STOP_LOOP_GLOBAL_CAP_DEFAULT",
    "STOP_LOOP_METADATA_KEY",
    "StopLoopResult",
    "SubprocessAdapter",
    "build_hook_dispatcher",
    "evaluate_stop_loop",
    "global_cap",
    "read_stop_loop_state",
    "run_stop_hooks",
    "default_adapters",
    "discover_hook_entries",
    "dispatch_after_model",
    "dispatch_before_model",
    "dispatch_post_tool",
    "dispatch_post_tool_batch",
    "dispatch_pre_compact",
    "dispatch_pre_tool",
    "dispatch_semantic_event",
    "dispatch_session_end",
    "dispatch_session_start",
    "session_start_may_run_hooks",
    "dispatch_stop",
    "dispatch_subagent_start",
    "dispatch_subagent_stop",
    "dispatch_user_prompt_submit",
    "fire_post_tool_batch",
    "get_global_dispatcher",
    "hook_reasons",
    "install_global_dispatcher",
    "intercept_from_outcome",
    "is_deny_capable",
    "make_post_tool_hook",
    "model_hooks_active",
    "parse_hook_entries",
    "pre_tool_interceptor",
    "run_post_tool",
    "set_pre_tool_intercept",
    "stash_pre_tool_intercept",
    "take_pre_tool_intercept",
    "wire_annotations",
]
