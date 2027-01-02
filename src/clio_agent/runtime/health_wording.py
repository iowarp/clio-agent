"""What each health row means for the person, and what they do about it (owner module).

The probes describe a row for engineers: mechanism, ports, process ids, counts. A person
reading ``GET /v1/health`` needs one short sentence saying what the row means for them,
and a next step written as what they do. This module holds both for every row and
situation, keyed only by the row's family (its name before any ``:``) and its typed
state and ``details["reason"]``, never by its prose. The probe's own text moves to the
wire ``detail`` field, which the interface folds under Technical details.

Every summary sentence is static (no counts, paths or ports), so each has a stable key,
``health.<row>.<state or reason>``, that a client can translate. The next steps, with
their own keys and typed params, live in :mod:`clio_agent.runtime.health_remedies`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping

from clio_agent.runtime.health_remedies import (
    NO_ACTION,
    NO_ACTION_KEY,
    NO_ACTION_TEXTS,
    NextStep,
    next_step,
    row_family,
)
from clio_agent.runtime.status import IntegrationState, IntegrationStatus

__all__ = [
    "NO_ACTION",
    "NO_ACTION_KEY",
    "ROWS",
    "NextStep",
    "next_step",
    "plain_next_action",
    "plain_summary",
    "row_family",
    "summary_key",
    "technical_detail",
]


@dataclass(frozen=True)
class RowWording:
    """The plain sentences for one health row, by state, with typed-reason overrides."""

    ready: str
    degraded: str
    unavailable: str = ""
    skipped: str = ""
    reasons: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))


def _row(
    ready: str,
    degraded: str,
    *,
    unavailable: str = "",
    skipped: str = "",
    reasons: dict[str, str] | None = None,
) -> RowWording:
    return RowWording(ready, degraded, unavailable, skipped, MappingProxyType(reasons or {}))


_MEMORY_LOSS = "Conversations may stop working until it recovers."

ROWS: Mapping[str, RowWording] = MappingProxyType(
    {
        "api": _row(
            "CLIO's service is running.",
            "CLIO's service isn't fully working.",
            unavailable="CLIO's service can't be reached.",
            skipped="CLIO's service is running.",
        ),
        "doctor": _row(
            "CLIO has checked its services.",
            "CLIO couldn't check its services.",
            reasons={"doctor_boot_collection_in_progress": "CLIO is still checking its services."},
        ),
        "agent": _row(
            "The agent is ready.",
            "The agent couldn't start, so conversations can't run.",
        ),
        "lm_provider": _row(
            "The language model is ready.",
            "The language model isn't fully working, so conversations may fail.",
            unavailable="The language model can't be reached, so conversations can't run.",
            skipped="The language model is set up; CLIO checks it when a conversation starts.",
            reasons={
                "lm_provider_unconfigured": "Choose a language model when starting a session.",
                "lm_provider_status_pending": "CLIO is still checking the language model.",
                "provider_not_allowed": (
                    "The language model's provider isn't one your organization allows, "
                    "so conversations can't run on it."
                ),
                "auth_absent": "Sign in to the language model provider to use it.",
                "auth_unverified": "CLIO couldn't confirm the language model sign-in.",
                "auth_check_required": (
                    "CLIO confirms the language model sign-in when a conversation starts."
                ),
                "codex_sdk_not_installed": "The language model's software isn't installed.",
                "sdk_package_absent": "The language model's software isn't installed.",
                "cli_binary_absent": "The language model's software isn't installed.",
            },
        ),
        "arc": _row(
            "Conversation memory is working.",
            f"Conversation memory isn't fully working. {_MEMORY_LOSS}",
            unavailable=f"Conversation memory is unavailable. {_MEMORY_LOSS}",
            reasons={"clio_core_starting": "Conversation memory is still starting."},
        ),
        "clio_core": _row(
            "Memory storage is running.",
            f"Memory storage isn't fully working. {_MEMORY_LOSS}",
            unavailable=f"Memory storage isn't running. {_MEMORY_LOSS}",
            reasons={"clio_core_starting": "Memory storage is still starting."},
        ),
        "clio_core_attach": _row(
            "CLIO is connected to memory storage.",
            f"CLIO couldn't connect to memory storage. {_MEMORY_LOSS}",
        ),
        "clio_core_config_adoption": _row(
            "Memory storage uses this CLIO's settings.",
            "Memory storage is running with settings from an earlier start.",
        ),
        "clio_core_ram_cap": _row(
            "Memory storage keeps its memory use within a set limit.",
            "Memory storage may use more of this computer's memory than intended.",
        ),
        "clio_core_liveness": _row(
            "CLIO is watching its connection to memory storage.",
            "CLIO lost its connection to memory storage.",
            reasons={
                "clio_core_store_quarantined": (
                    "Part of the stored memory was set aside because it couldn't be read."
                )
            },
        ),
        "clio_core_daemon_memory": _row(
            "Memory storage's memory use is normal.",
            "Memory storage is using a lot of this computer's memory.",
        ),
        "clio_core_daemon_replaced": _row(
            "Memory storage was restarted and is working.",
            "Memory storage was restarted unexpectedly.",
        ),
        "clio_core_daemon_log_flood": _row(
            "Memory storage's log is back to normal.",
            "Memory storage is writing too much to its log and may slow CLIO down.",
        ),
        "clio_core_metadata_restore": _row(
            "Stored memory was checked and repaired where needed.",
            "Some saved conversations couldn't be read back.",
            unavailable="Stored memory couldn't be read fully, so some conversations may be missing.",
        ),
        "clio_core_search": _row(
            "Searching memory works.",
            "Searching memory isn't working.",
        ),
        "clio_core_write": _row(
            "Saving to memory works.",
            "Saving to memory isn't working.",
        ),
        "cte_store_location": _row(
            "Memory is stored where CLIO expects it.",
            "Memory storage still points at its old folder.",
            reasons={
                "cte_store_relocation_pending": (
                    "Memory storage moves to its new folder the next time CLIO starts."
                ),
                "cte_store_location_elsewhere": "Memory is stored in another folder and used there.",
            },
        ),
        "cte_cold_tier_disk": _row(
            "There is room to store memory.",
            "Memory storage is running out of space.",
            reasons={
                "cte_cold_tier_occupancy_unmeasurable": (
                    "Memory storage has space set aside; this computer can't show how much is used."
                ),
            },
        ),
        "cte_metadata_log": _row(
            "Memory storage's index is a normal size.",
            "Memory storage's index is very large and may slow CLIO down.",
        ),
        "file_policy": _row(
            "The agent reads and writes files only in allowed folders.",
            "The file access rules have a problem, so file tools may not work.",
        ),
        "gateway": _row(
            "Tools are available to the agent.",
            "No tools are available to the agent.",
            unavailable="Tools couldn't be loaded for the agent.",
        ),
        "mcp_launchers": _row(
            "The programs that start tools are available.",
            "Some programs that start tools are missing, so those tools won't run.",
        ),
        "mcp_launcher": _row(
            "The program that starts these tools is available.",
            "The program that starts some tools is missing, so those tools won't run.",
            unavailable="The program that starts some tools is missing, so those tools won't run.",
        ),
        "mcp_yaml": _row(
            "The tool settings file can be read.",
            "A tool settings file can't be read, so the tools it lists aren't available.",
        ),
        "hdf5": _row(
            "HDF5 files can be read.",
            "HDF5 files can't be read.",
        ),
        "parquet": _row(
            "Parquet files can be read.",
            "Parquet files can't be read.",
        ),
        "sandbox": _row(
            "Agent commands run with operating-system protection.",
            "Operating-system protection is off; the agent still follows workspace access rules.",
            skipped=(
                "Operating-system protection isn't set up; "
                "the agent still follows workspace access rules."
            ),
            reasons={
                "sandbox_fence_pending_restart": (
                    "Restart CLIO to turn on operating-system protection."
                ),
                "sandbox_check_failed": (
                    "Agent commands run with less operating-system protection than this "
                    "computer can give, because a check of it failed."
                ),
                "sandbox_weaker_than_before": (
                    "Agent commands run with less operating-system protection than CLIO used "
                    "here before."
                ),
                "sandbox_proxy_failed": (
                    "CLIO could not open the proxy that holds the programs it starts to its "
                    "network rules."
                ),
            },
        ),
        "sandbox_conformance": _row(
            "Every agent process runs with the configured protection.",
            "Some agent processes run without the configured protection.",
            skipped="There is no protection to check because it isn't set up.",
        ),
        "fence_ssh": _row(
            "Protected commands can use ssh.",
            "Protected commands can't use ssh.",
            skipped="Protected commands don't need ssh support on this computer.",
        ),
        "compaction_prompt": _row(
            "Long conversations can be summarized to save space.",
            "The conversation summary prompt is broken, so long conversations may not fit.",
        ),
        "browser": _row(
            "The agent's web browser is installed.",
            "The agent's web browser needs attention.",
            unavailable="The agent's web browser can't be used.",
            skipped="The agent's web browser is installed the first time it opens a page.",
            reasons={
                "browser_runtime_preparing": "The agent's web browser is being installed.",
                "browser_runtime_install_failed": "The agent's web browser couldn't be installed.",
            },
        ),
        "certificates": _row(
            "CLIO can check the certificates of websites and services.",
            "CLIO can't open secure connections, because a certificate setting is wrong.",
        ),
        "managed_policy": _row(
            "Your organization's policy applies on this computer.",
            "The managed policy of this computer needs attention.",
            reasons={
                "policy_not_loaded": (
                    "The managed policy of this computer cannot be used, and CLIO does not start "
                    "without it."
                ),
                "setting_ignored": (
                    "Your own hooks.managed_config was ignored: only the managed policy names the "
                    "administrator's hooks file."
                ),
                "variable_ignored": (
                    "CLIO_MANAGED_POLICY_PATH was ignored, because this computer has a managed "
                    "policy."
                ),
                "earlier_sign_ins_need_store": (
                    "Your earlier sign-ins are in files the rules for secrets do not let CLIO use, "
                    "and this computer has no credential store to move them to."
                ),
                "earlier_sign_ins_need_unlock": (
                    "Your earlier sign-ins are in files the rules for secrets do not let CLIO use. "
                    "Unlock the encrypted vault to move them into it."
                ),
                "earlier_sign_ins_not_moved": (
                    "Your earlier sign-ins are in files the rules for secrets do not let CLIO use, "
                    "and could not be moved. Sign in again."
                ),
                "policy_changeable": (
                    "The person who runs CLIO can change the managed policy, so it does not hold "
                    "them to anything."
                ),
                "policy_ignored": (
                    "A second policy was ignored, because another one on this computer applies."
                ),
            },
        ),
        "ripgrep": _row(
            "Fast file search is available.",
            "Fast file search isn't available, so searching files is slower.",
        ),
        "managed_packages": _row(
            "Document tools are installed.",
            "Document tools couldn't be installed, so documents can't be previewed.",
            skipped="Document tools are installed the first time you open a document.",
            reasons={
                "managed_packages_preparing": (
                    "Document tools are getting ready in the background."
                ),
                "managed_packages_not_prepared": (
                    "Document tools aren't set up yet; they are installed the first time you use them."
                ),
                "managed_packages_python_missing": (
                    "Document tools need repair because their Python environment is missing."
                ),
            },
        ),
        "child_reaper": _row(
            "CLIO's background processes stop when CLIO stops.",
            "Some background processes may keep running after CLIO stops.",
        ),
        "child_processes": _row(
            "CLIO's background processes are running normally.",
            "CLIO's background processes need attention.",
            reasons={"no_children": "No background processes are running."},
        ),
        "child_parentage": _row(
            "All of CLIO's background processes belong to this CLIO.",
            "Some background processes are no longer attached to CLIO.",
            reasons={"orphan_scan_collecting": "CLIO is still checking its background processes."},
        ),
        "store_migrations": _row(
            "Your data is up to date.",
            "Your data was upgraded when CLIO started, because installation skipped it.",
            unavailable="Your data couldn't be upgraded.",
        ),
        "unreadable_files": _row(
            "CLIO read all your files.",
            "CLIO couldn't read one of your files, kept it beside the new one and started without it.",
        ),
        "arc_store_format": _row(
            "Your conversation data can be read.",
            "Some of your conversation data needs attention.",
            unavailable="This CLIO can't read your conversation data.",
            skipped="Another CLIO is using your conversation data.",
        ),
        "default_marketplace": _row(
            "Skills and tools are ready.",
            "Additional skills and tools couldn't be set up yet; you can keep chatting.",
            reasons={
                "default_marketplace_syncing": (
                    "Setting up additional skills and tools in the background; you can chat now."
                ),
            },
        ),
    }
)

#: The sentence for a row this catalog does not know yet.
_UNKNOWN = _row(
    "Working normally.",
    "Needs attention; the technical details say why.",
    unavailable="Not available; the technical details say why.",
)


def _summary_choice(item: IntegrationStatus) -> tuple[str, str]:
    """``(sentence id, sentence)`` for ``item``: a typed reason, else its state.

    A state with no sentence of its own borrows one (skipped reads as ready, unavailable
    as degraded), and the id names the sentence actually used, so equal keys mean equal
    text.
    """

    wording = ROWS.get(row_family(item.name), _UNKNOWN)
    reason = str((item.details or {}).get("reason") or "")
    if reason in wording.reasons:
        return reason, wording.reasons[reason]
    state = item.state
    if state is IntegrationState.READY:
        return "ready", wording.ready
    if state is IntegrationState.SKIPPED:
        return ("skipped", wording.skipped) if wording.skipped else ("ready", wording.ready)
    if state is IntegrationState.UNAVAILABLE and wording.unavailable:
        return "unavailable", wording.unavailable
    return "degraded", wording.degraded


def plain_summary(item: IntegrationStatus) -> str:
    """The one short sentence a person reads for ``item``."""

    return _summary_choice(item)[1]


def summary_key(item: IntegrationStatus) -> str:
    """The stable message key of :func:`plain_summary`: ``health.<row>.<sentence id>``."""

    family = row_family(item.name)
    prefix = family if family in ROWS else "unknown"
    return f"health.{prefix}.{_summary_choice(item)[0]}"


def plain_next_action(item: IntegrationStatus) -> str:
    """The row's next step as text (see :func:`next_step`)."""

    return next_step(item).text


def technical_detail(item: IntegrationStatus) -> str:
    """The probe's own text for the folded technical details, including any note the
    plain next action replaced."""

    parts = [item.summary.strip()]
    note = (item.next_action or "").strip()
    bare = " ".join(note.split()).lower() in NO_ACTION_TEXTS
    if not bare and note != plain_next_action(item):
        parts.append(note)
    return "\n".join(part for part in parts if part)
