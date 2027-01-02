"""The plain next step for each health row, with a stable key and typed params (owner module).

A probe's ``next_action`` is written for engineers. This catalog says what the person
does instead, keyed by the row's family and its typed ``details["reason"]``, then its
state. Every step has a stable key (``health.no_action``, ``health.next.<id>``) a client
can translate. A step that names a path, command or setting declares each as a typed
param read from the probe's data (or a catalog constant), and its English text fills
them with ``str.format``; a client translating the key fills the same params. A row the
catalog does not cover, or whose data lacks a param, keeps the probe's text and has no
key. :mod:`clio_agent.runtime.health_wording` owns the summaries and the wire wording.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping

from clio_agent.runtime.package_preparation import (
    HEALTH_PYTHON_MISSING_REPAIR_ACTION,
    HEALTH_PYTHON_MISSING_REPAIR_ACTION_KEY,
    PREPARING_ACTION,
    PREPARING_ACTION_KEY,
    REPAIR_ACTION,
    REPAIR_ACTION_KEY,
)
from clio_agent.runtime.status import IntegrationState, IntegrationStatus
from clio_agent.runtime.stronger_sandbox import (
    INSTALL_COMMAND,
    allow_command,
    settings_in_the_way,
)

#: The next action of a row that needs nothing from the person.
NO_ACTION = "No action required."
NO_ACTION_KEY = "health.no_action"
#: Probe next actions that say there is nothing to do, in their many spellings.
NO_ACTION_TEXTS = frozenset(
    {"", "none", "none.", "no action required.", "no action required on this platform."}
)


def row_family(name: str) -> str:
    """The catalog entry a row uses: ``mcp_launcher:uvx`` is an ``mcp_launcher`` row."""

    return name.partition(":")[0]


def _reason(item: IntegrationStatus) -> str:
    return str((item.details or {}).get("reason") or "")


# --------------------------------------------------------------------------- #
# Next steps
# --------------------------------------------------------------------------- #

#: Reads one param of a next step from the probe's data; ``None`` when it is absent.
Param = Callable[[IntegrationStatus], object]


def _detail(key: str) -> Param:
    return lambda item: (item.details or {}).get(key)


def _const(value: str) -> Param:
    return lambda _item: value


def _config_source(item: IntegrationStatus) -> object:
    return item.config_source


def _row_name(item: IntegrationStatus) -> object:
    return item.name


def _login_command(item: IntegrationStatus) -> object:
    binary = (item.details or {}).get("cli_binary")
    return f"{binary} login" if binary else None


@dataclass(frozen=True)
class Remedy:
    """One plain next step: a stable key, its English text, and where each param comes from."""

    key: str
    text: str
    params: Mapping[str, Param] = field(default_factory=lambda: MappingProxyType({}))


def _remedy(key: str, text: str, **params: Param) -> Remedy:
    return Remedy(f"health.next.{key}", text, MappingProxyType(params))


#: Picks the remedy from the row's data (a provider, a flag); ``None`` keeps the probe's text.
Variant = Callable[[IntegrationStatus], "Remedy | None"]


@dataclass(frozen=True)
class NextStep:
    """The next step as the wire carries it: text, its key and typed params when known."""

    text: str
    key: str | None = None
    params: Mapping[str, str] | None = None


NOTHING = Remedy(NO_ACTION_KEY, NO_ACTION)
WAIT = _remedy("wait", "Wait a moment; this updates on its own.")
TRY_AGAIN = _remedy("try_again", "Try again in a moment.")
RESTART = _remedy("restart", "Restart CLIO.")
RESTART_REPORT = _remedy(
    "restart_report",
    "Restart CLIO. If this keeps happening, report it with the technical details.",
)
RESTART_ALL = _remedy("restart_all", "Quit every CLIO on this computer, then start CLIO again.")
REINSTALL = _remedy("reinstall", "Reinstall CLIO.")
REPORT = _remedy("report", "Report this with the technical details. CLIO keeps working meanwhile.")
REPORT_KEEP_STORE = _remedy(
    "report_keep_store",
    "Stop CLIO and report this with the technical details. Don't delete CLIO's stored memory.",
)
CHOOSE_MODEL = _remedy("choose_model", "Choose a language model in the model picker.")
START = _remedy("start", "Start CLIO.")
SEE_OTHER_ROWS = _remedy("see_other_rows", "Check the other rows here for what needs attention.")


def _remove_setting(setting: str) -> Remedy:
    return _remedy(
        "remove_setting",
        "Remove the {setting} setting, then restart CLIO.",
        setting=_const(setting),
    )


def _provider_label(item: IntegrationStatus) -> object:
    """The provider's display name (``LM Studio``), so neither text nor a translation shows an id."""

    from clio_agent.providers.catalog import get_provider

    provider_id = (item.details or {}).get("provider")
    if not provider_id:
        return None
    provider = get_provider(str(provider_id))
    return provider.label if provider is not None else provider_id


_PROVIDER = _provider_label
LM_START_PROVIDER = _remedy(
    "lm_start_provider",
    "Start {provider}, or choose another language model in the model picker.",
    provider=_PROVIDER,
)
LM_SIGN_IN_AGAIN = _remedy(
    "lm_sign_in_again", "Sign in to {provider} again, or check its API key.", provider=_PROVIDER
)
LM_SIGN_IN = _remedy("lm_sign_in", "Sign in to {provider}, or add its API key.", provider=_PROVIDER)
LM_CHECK_PROVIDER = _remedy(
    "lm_check_provider",
    "Check that {provider} is running correctly, then try again.",
    provider=_PROVIDER,
)
LM_LOAD_MODEL = _remedy("lm_load_model", "Load a chat model in {provider}.", provider=_PROVIDER)
LM_INSTALL_ARGONNE = _remedy(
    "lm_install_argonne",
    "Install ALCF support by running {command}.",
    command=_const("pip install 'clio-agent[argonne]'"),
)
LM_SIGN_IN_ARGONNE = _remedy(
    "lm_sign_in_argonne",
    "Sign in to ALCF once by running {command}.",
    command=_const("python -m clio_agent.providers.argonne_auth authenticate"),
)
LM_SIGN_IN_CODEX = _remedy("lm_sign_in_codex", "Sign in to Codex in Settings.")
LM_REFRESH_CODEX = _remedy(
    "lm_refresh_codex", "Open Provider setup, select Codex and refresh its models."
)
LM_INSTALL_CODEX = _remedy(
    "lm_install_codex", "Install Codex support, then check the provider in Settings."
)
LM_CHECK_CODEX = _remedy(
    "lm_check_codex", "Select Check provider in Settings to confirm the sign-in."
)
LM_CHECK_COPILOT = _remedy(
    "lm_check_copilot", "Sign in to GitHub in CLIO, then check GitHub Copilot in Models."
)
LM_CHECK_CLAUDE_CODE = _remedy(
    "lm_check_claude_code", "Open Models and check Claude Code to confirm the sign-in."
)
LM_CHECK = _remedy("lm_check", "Open Models and check the language model to confirm the sign-in.")
LM_INSTALL_COPILOT = _remedy(
    "lm_install_copilot", "Install GitHub Copilot support from Models, then check it there."
)
LM_INSTALL_CLAUDE_CODE = _remedy(
    "lm_install_claude_code", "Install Claude Code support from Models, then check it there."
)
LM_RECHECK_COPILOT = _remedy(
    "lm_recheck_copilot", "Check GitHub Copilot in Models to read the account's models again."
)
LM_INSTALL_CLI = _remedy(
    "lm_install_cli",
    "Install {program} and run {command} once on this computer.",
    program=_detail("cli_binary"),
    command=_login_command,
)


def _by_provider(default: Remedy | None = None, **by: Remedy) -> Variant:
    return lambda item: by.get(str(_PROVIDER(item) or ""), default)


CORE_SETTINGS_ADOPTED = _remedy(
    "core_settings_adopted",
    "Nothing is needed to keep working. To use this CLIO's settings, quit every CLIO on "
    "this computer, then start this one first.",
)
CORE_SET_RAM_LIMIT = _remedy(
    "core_set_ram_limit",
    "Set a memory limit with the {setting} setting (for example 2GB), then restart CLIO.",
    setting=_const("arc.cte.ram_capacity"),
)
CORE_CHECK_DISK = _remedy(
    "core_check_disk",
    "Check that the disk holding CLIO's memory has free space. This clears after the next "
    "successful save.",
)
CORE_MOVE_STORE = _remedy(
    "core_move_store",
    "Close anything using {old_path} or {new_path}, then restart CLIO to finish moving "
    "memory storage.",
    old_path=_detail("recorded"),
    new_path=_detail("cte_dir"),
)
CORE_FREE_SPACE = _remedy(
    "core_free_space",
    "Free up disk space, or raise the limit with the {setting} setting.",
    setting=_const("arc.cte.file_capacity"),
)
INSTALL_CLIO_KIT = _remedy(
    "install_clio_kit",
    "Install clio-kit by running {command}, then restart CLIO.",
    command=_detail("install_command"),
)
INSTALL_LAUNCHER = _remedy(
    "install_launcher",
    "Install {program} so CLIO can find it, then restart CLIO.",
    program=_detail("command"),
)
FIX_SETTINGS_FILE = _remedy(
    "fix_settings_file", "Fix or replace the file {path}, then restart CLIO.", path=_config_source
)
REINSTALL_DATA_SUPPORT = _remedy(
    "reinstall_data_support",
    "Reinstall CLIO to restore support for {format} files.",
    format=_row_name,
)
SANDBOX_REINSTALL_DESKTOP = _remedy("reinstall_desktop", "Reinstall CLIO Desktop.")
SANDBOX_INSTALL_CODEX = _remedy(
    "sandbox_install_codex",
    "Install Codex by running {command}, then restart CLIO.",
    command=_const(INSTALL_COMMAND),
)
SANDBOX_SETUP = _remedy(
    "sandbox_setup",
    "Open Infrastructure > CLIO hosts > Protected execution and select Set up protected "
    "execution, or run {command}.",
    command=_const("clio sandbox setup"),
)
SANDBOX_RESTART_OR_SETUP = _remedy(
    "sandbox_restart_or_setup",
    "Restart CLIO, or run {command}.",
    command=_const("clio sandbox setup"),
)
SANDBOX_ALLOW_USERNS = _remedy(
    "sandbox_allow_userns",
    "Let programs make user namespaces on this computer (run {command}), then restart CLIO.",
    command=lambda _item: allow_command(settings_in_the_way()),
)
SANDBOX_USERNS_BY_HOST = _remedy(
    "sandbox_userns_by_host",
    "Programs here may not make user namespaces, and no setting of this system says so. In a "
    "container, whoever runs it has to allow them. Then restart CLIO.",
)
SANDBOX_REINSTALL = _remedy(
    "sandbox_reinstall",
    "Reinstall CLIO with the installer, then select Set up protected execution again.",
)
SANDBOX_ENABLE = _remedy(
    "sandbox_enable",
    "Turn protection back on with the {setting} setting, then restart CLIO.",
    setting=_const("sandbox.enabled"),
)
BROWSER_NORMAL_USER = _remedy(
    "browser_normal_user",
    "Run CLIO as a normal user, not as root, on a system that allows user namespaces.",
)
RIPGREP_INSTALL = _remedy(
    "ripgrep_install",
    "Connect to the internet; CLIO downloads the search tool the next time it searches "
    "files. Or run {command}.",
    command=_const("python -m clio_agent.runtime.ripgrep"),
)
DOCUMENTS_WAIT = Remedy(PREPARING_ACTION_KEY, PREPARING_ACTION)
DOCUMENTS_RETRY = Remedy(REPAIR_ACTION_KEY, REPAIR_ACTION)
DOCUMENTS_REPAIR = Remedy(
    HEALTH_PYTHON_MISSING_REPAIR_ACTION_KEY, HEALTH_PYTHON_MISSING_REPAIR_ACTION
)
STOP_NORMALLY = _remedy(
    "stop_normally",
    "Quit CLIO normally rather than ending it by force, so its background processes stop with it.",
)
END_LEFTOVER_PROCESSES = _remedy(
    "end_leftover_processes",
    "End the leftover processes named in the technical details, or restart this computer.",
)
PUT_FILE_BACK = _remedy(
    "put_file_back",
    "It is kept as {files}. Correct it and put it back under its old name while CLIO is stopped, "
    "or delete it.",
    files=_detail("kept"),
)
RUN_MIGRATE = _remedy(
    "run_migrate",
    "Stop CLIO, run {command}, then start CLIO again.",
    command=_const("clio-agent migrate"),
)
RETRY_DEFAULT_AGENTS = _remedy(
    "retry_default_agents", "Restart CLIO to try installing its default agents again."
)


def _attach_step(item: IntegrationStatus) -> Remedy:
    return WAIT if (item.details or {}).get("phase") == "starting" else RESTART_REPORT


def _quarantine_step(item: IntegrationStatus) -> Remedy:
    return RESTART if (item.details or {}).get("restart_required") else RESTART_ALL


def _launcher_step(item: IntegrationStatus) -> Remedy:
    return INSTALL_CLIO_KIT if (item.details or {}).get("install_command") else INSTALL_LAUNCHER


def _codex_step(item: IntegrationStatus) -> Remedy:
    bundled = (item.details or {}).get("desktop_bundled")
    return SANDBOX_REINSTALL_DESKTOP if bundled else SANDBOX_INSTALL_CODEX


def _userns_step(_item: IntegrationStatus) -> Remedy:
    return SANDBOX_ALLOW_USERNS if settings_in_the_way() else SANDBOX_USERNS_BY_HOST


def _weaker_step(item: IntegrationStatus) -> Remedy:
    """What helps against the first warning about a sandbox that is weaker than it could be."""
    details = item.details or {}
    warning: Mapping[str, Any] = next(
        (one for one in details.get("weaker") or () if one.get("warns")), {}
    )
    check = str(warning.get("check") or "")
    if check == "codex_linux_fence_unavailable":
        return _userns_step(item)
    if check in ("codex_not_installed", "codex_version_unsupported"):
        return _codex_step(item)
    return SANDBOX_SETUP if check.startswith(("codex_mxc", "codex_windows")) else RESTART_REPORT


#: Remedies that mean the same on every row that reports the reason.
_ANY_ROW = "*"

#: The next step for each row family, by typed reason first, then by probe state.
REMEDIES: Mapping[str, Mapping[str, Remedy | Variant]] = MappingProxyType(
    {
        _ANY_ROW: {
            "clio_core_socket_probe_unavailable": TRY_AGAIN,
            "clio_core_starting": WAIT,
        },
        "api": {
            "gact_unreachable": START,
            "gact_unhealthy": SEE_OTHER_ROWS,
            "gact_capabilities_unavailable": RESTART_REPORT,
            "degraded": RESTART_REPORT,
            "unavailable": RESTART_REPORT,
        },
        "doctor": {"doctor_boot_collection_in_progress": WAIT, "degraded": RESTART_REPORT},
        "agent": {"agent_init_failed": CHOOSE_MODEL},
        "lm_provider": {
            "lm_provider_status_pending": WAIT,
            "lm_provider_unconfigured": CHOOSE_MODEL,
            "lm_config_invalid": CHOOSE_MODEL,
            "lm_endpoint_unreachable": LM_START_PROVIDER,
            "lm_auth_rejected": LM_SIGN_IN_AGAIN,
            "lm_auth_missing": LM_SIGN_IN,
            "lm_models_http_error": LM_CHECK_PROVIDER,
            "lm_models_malformed": LM_CHECK_PROVIDER,
            "lm_no_models_loaded": LM_LOAD_MODEL,
            "argonne_module_import_failed": REINSTALL,
            "globus_sdk_absent": LM_INSTALL_ARGONNE,
            "globus_tokens_absent": LM_SIGN_IN_ARGONNE,
            "auth_absent": LM_SIGN_IN_CODEX,
            "auth_unverified": LM_REFRESH_CODEX,
            "codex_sdk_not_installed": LM_INSTALL_CODEX,
            "auth_check_required": _by_provider(
                LM_CHECK,
                codex=LM_CHECK_CODEX,
                copilot=LM_CHECK_COPILOT,
                claude_code=LM_CHECK_CLAUDE_CODE,
            ),
            "sdk_package_absent": _by_provider(
                copilot=LM_INSTALL_COPILOT, claude_code=LM_INSTALL_CLAUDE_CODE
            ),
            "overlay_malformed": LM_RECHECK_COPILOT,
            "cli_binary_absent": LM_INSTALL_CLI,
            # The Copilot runtime is missing (its reason names which lookup failed).
            "unavailable": _by_provider(copilot=LM_INSTALL_COPILOT),
        },
        "arc": {
            "unknown_arc_backend": _remove_setting("CLIO_ARC_STORE"),
            "unavailable": RESTART_REPORT,
        },
        "clio_core": {"unavailable": RESTART_REPORT},
        "clio_core_attach": {"degraded": _attach_step},
        "clio_core_config_adoption": {
            "clio_core_config_adopted_from_daemon": CORE_SETTINGS_ADOPTED
        },
        "clio_core_ram_cap": {
            "ram_cap_unparseable": CORE_SET_RAM_LIMIT,
            "arena_unbounded": CORE_SET_RAM_LIMIT,
            "ram_cap_unbounded_80pct_dram": CORE_SET_RAM_LIMIT,
        },
        "clio_core_liveness": {
            "clio_core_store_quarantined": _quarantine_step,
            "clio_core_daemon_lost": RESTART,
        },
        "clio_core_daemon_memory": {
            "clio_core_daemon_rss_elevated": RESTART_ALL,
            "clio_core_daemon_rss_critical": RESTART_ALL,
        },
        "clio_core_daemon_log_flood": {"clio_core_daemon_log_flood": RESTART_ALL},
        "clio_core_metadata_restore": {
            "session_record_unreadable": REPORT_KEEP_STORE,
            "unavailable": REPORT_KEEP_STORE,
        },
        "clio_core_search": {"clio_core_search_unavailable": REINSTALL},
        "clio_core_write": {"unavailable": CORE_CHECK_DISK},
        "cte_store_location": {"cte_store_relocation_pending": CORE_MOVE_STORE},
        "cte_cold_tier_disk": {"cte_cold_tier_over_fraction": CORE_FREE_SPACE},
        "cte_metadata_log": {"cte_metadata_log_large": REPORT},
        "gateway": {"degraded": RESTART_REPORT, "unavailable": RESTART_REPORT},
        "mcp_launchers": {"degraded": RESTART_REPORT},
        "mcp_launcher": {"degraded": _launcher_step, "unavailable": _launcher_step},
        "mcp_yaml": {"degraded": FIX_SETTINGS_FILE},
        "hdf5": {"unavailable": REINSTALL_DATA_SUPPORT},
        "parquet": {"unavailable": REINSTALL_DATA_SUPPORT},
        "sandbox": {
            "sandbox_fence_pending_restart": RESTART,
            "sandbox_check_failed": _weaker_step,
            "sandbox_weaker_than_before": _weaker_step,
            "sandbox_proxy_failed": RESTART_REPORT,
            "codex_linux_fence_check_failed": RESTART_REPORT,
            "codex_not_installed": _codex_step,
            "codex_version_unsupported": _codex_step,
            "codex_version_probe_unresponsive": RESTART,
            "codex_windows_unprovisioned": SANDBOX_SETUP,
            "codex_enforcement_unverified": SANDBOX_SETUP,
            "codex_setup_stale_version": SANDBOX_RESTART_OR_SETUP,
            "codex_linux_fence_unavailable": _userns_step,
            "codex_mxc_packaged_python": SANDBOX_REINSTALL,
            "disabled_by_config": SANDBOX_ENABLE,
            "degraded": _codex_step,
        },
        "sandbox_conformance": {"degraded": RESTART_REPORT},
        "fence_ssh": {"fence_ssh_launcher_missing": REINSTALL},
        "compaction_prompt": {"misconfigured": _remove_setting("compaction.prompt_file")},
        "browser": {"unavailable": REINSTALL, "degraded": BROWSER_NORMAL_USER},
        "ripgrep": {"degraded": RIPGREP_INSTALL},
        "managed_packages": {
            "managed_packages_preparing": DOCUMENTS_WAIT,
            "managed_packages_not_prepared": NOTHING,
            "managed_packages_python_missing": DOCUMENTS_REPAIR,
            "degraded": DOCUMENTS_RETRY,
        },
        "child_reaper": {"degraded": STOP_NORMALLY},
        "child_parentage": {
            "orphaned_from_tree": END_LEFTOVER_PROCESSES,
            "degraded": RESTART_REPORT,
        },
        "store_migrations": {"unavailable": RUN_MIGRATE, "degraded": NOTHING},
        "unreadable_files": {"degraded": PUT_FILE_BACK},
        "arc_store_format": {"store_in_use": NOTHING},
        "default_marketplace": {
            "default_marketplace_syncing": NOTHING,
            "degraded": RETRY_DEFAULT_AGENTS,
        },
    }
)

_NO_STEP = NextStep(NO_ACTION, NO_ACTION_KEY)


def _says_no_action(text: str) -> bool:
    """True for every no-op spelling, including "No action required." followed by an
    engineer note (the note stays in the technical detail)."""

    said = " ".join(text.split()).lower()
    return said in NO_ACTION_TEXTS or said.startswith("no action required")


def _catalog_remedy(item: IntegrationStatus) -> Remedy | None:
    """The catalog's remedy for ``item``: its row's reason, any row's reason, its state."""

    family = REMEDIES.get(row_family(item.name), {})
    reason = _reason(item)
    for table, key in (
        (family, reason),
        (REMEDIES[_ANY_ROW], reason),
        (family, item.state.value),
    ):
        if key and key in table:
            entry = table[key]
            return entry if isinstance(entry, Remedy) else entry(item)
    return None


def _render(remedy: Remedy, item: IntegrationStatus) -> NextStep | None:
    """Fill ``remedy`` from the probe's data; ``None`` when a param is missing."""

    values: dict[str, str] = {}
    for name, source in remedy.params.items():
        value = source(item)
        if value is None or not str(value).strip():
            return None
        values[name] = str(value)
    text = remedy.text.format(**values) if values else remedy.text
    return NextStep(text, remedy.key, MappingProxyType(values) if values else None)


def next_step(item: IntegrationStatus) -> NextStep:
    """The row's next step for the person, with its key and params when the catalog has it.

    Ready rows, and skipped rows (they read as ready) the catalog has nothing for, need
    nothing. A row the catalog does not cover keeps the probe's own text, without a key.
    """

    if item.state is IntegrationState.READY:
        return _NO_STEP
    remedy = _catalog_remedy(item)
    step = _render(remedy, item) if remedy is not None else None
    if step is not None:
        return step
    if item.state is IntegrationState.SKIPPED or _says_no_action(item.next_action or ""):
        return _NO_STEP
    return NextStep(item.next_action)
