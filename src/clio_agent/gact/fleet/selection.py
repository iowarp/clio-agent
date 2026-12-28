"""Model selection: which model a session or call runs on, checked against the fleet.

Resolution order when a child session starts (design:
``docs/design/sdk/model-fleet.md``, "Design: selection"):

1. an explicit ``model`` on the call (``spawn_agent_task(..., model=)``,
   ``ctx.call(..., model=)``, a workflow step's ``model``);
2. what the session's settings name for the target (``fleet.subagents``,
   :mod:`clio_agent.gact.session_settings`): a model, or the caller's own;
3. the target's preferences: the subagent or agent, then its plugins;
4. the caller's model, which is what children got before selection existed.

Every candidate is checked against the providers the policy allows
(:mod:`clio_agent.policy.model_providers`), the target's effective
:class:`~clio.model.Requires` and the fleet's ``available`` flag. An
explicit model that fails is a typed refusal returned to the caller so its
model can choose another; a failing setting or preference moves down the order and
the child records why. (A setting's model the fleet does not list runs, recorded as
unchecked.) Nothing picks a model the caller did not name: the agent
chooses by calling ``list_models`` and passing ``model``.

A requirement on a fact the fleet does not know (a context size no source
reported) is not a refusal; it is recorded as unverified in the choice.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from clio.model import Requires
from clio_agent.gact.fleet.entries import FleetEntry, account_provider
from clio_agent.gact.session_settings import MAIN_MODEL
from clio_agent.policy.model_providers import PROVIDER_NOT_ALLOWED, provider_refusal

ChoiceSource = Literal["explicit", "prefers", "inherited", "person", "script"]

#: The session-metadata key a child's choice is recorded under.
MODEL_CHOICE_KEY = "model_choice"


class ModelSelectionRefused(ValueError):
    """A named model cannot run this target; ``code`` says why, the message says what to do."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.details = details


@dataclass(frozen=True)
class ModelChoice:
    """What was asked, what runs, why: stored on the session as ``model_choice``."""

    asked: str
    ran: dict[str, str]
    source: ChoiceSource
    #: Why each step down the order was taken, and any requirement left unverified.
    reasons: tuple[str, ...] = ()
    effort: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "reasons": list(self.reasons)}


@dataclass
class Candidate:
    ref: str
    source: ChoiceSource
    origin: str = ""
    effort: str = ""
    require_account: bool = False
    notes: list[str] = field(default_factory=list)


def _split(ref: str) -> tuple[str, str]:
    account, sep, model = ref.partition("/")
    return (account, model) if sep else ("", ref)


def _has_account_model(entries: Sequence[FleetEntry], account: str, model: str) -> bool:
    return any(
        entry.account == account and (entry.model == model or model in entry.aliases)
        for entry in entries
    )


def qualify_model_ref(provider_id: str, model_id: str, entries: Sequence[FleetEntry] = ()) -> str:
    """Combine ``provider_id`` and ``model_id`` into a single ``account/model`` ref.

    A persisted or active ``model_id`` may already carry its own ``provider_id``
    prefix (``copilot`` + ``copilot/gpt-6.2-sol``). Keep that single prefix unless
    the catalog literally serves ``model_id`` under ``provider_id`` (for example
    ``openrouter`` serving ``openrouter/free``). Legitimate upstream namespaces
    under a different prefix (``openrouter`` + ``openai/gpt-oss-120b``) remain
    qualified under ``provider_id``.
    """

    account = provider_id.strip()
    model = model_id.strip()
    if not model:
        return ""
    if not account:
        return model
    prefix = f"{account}/"
    if model.startswith(prefix) and model[len(prefix) :]:
        if not _has_account_model(entries, account, model):
            return model
    return f"{account}/{model}"


def resolve_reference(
    entries: list[FleetEntry],
    ref: str,
    *,
    caller_account: str,
    require_account: bool = False,
) -> FleetEntry:
    """The fleet entry ``ref`` names: an exact ``account/model`` or a bare model id or alias.

    A bare id resolves to an account that serves it, preferring the caller's own.
    When ``require_account`` is true and ``ref`` names an account prefix, resolution
    stays on that account instead of falling back to another account serving ``ref``
    as a bare slash-containing model id.

    Raises:
        ModelSelectionRefused: ``model_unknown`` when nothing in the fleet serves it.
    """

    ref = ref.strip()
    exact = next((entry for entry in entries if entry.ref == ref), None)
    if exact is not None:
        return exact
    account, model = _split(ref)
    matches = [
        entry
        for entry in entries
        if (entry.model == model or model in entry.aliases)
        and (not account or entry.account == account)
    ]
    if not matches and not (require_account and account):
        # A bare id may itself contain a slash (``openai/gpt-oss-120b`` on OpenRouter).
        matches = [entry for entry in entries if entry.model == ref or ref in entry.aliases]
    if not matches:
        known = sorted({entry.ref for entry in entries if entry.available})
        raise ModelSelectionRefused(
            "model_unknown",
            f"no connected account serves {ref!r}; available: {', '.join(known) or 'none'}",
            asked=ref,
            available=known,
        )
    own = [entry for entry in matches if entry.account == caller_account]
    return (own or matches)[0]


def unmet_requirements(
    entry: FleetEntry, requires: Requires, attribution: dict[str, list[str]] | None = None
) -> tuple[list[str], list[str]]:
    """``(unmet, unverified)`` requirement descriptions for ``entry``.

    ``unmet`` names a requirement the model's known facts fail; ``unverified``
    names one the fleet has no fact for.
    """

    attribution = attribution or {}

    def why(key: str) -> str:
        sources = attribution.get(key) or []
        return f" (required by {', '.join(sources)})" if sources else ""

    unmet: list[str] = []
    unverified: list[str] = []
    checks: list[tuple[str, bool | None, str]] = []
    if requires.tool_calling:
        checks.append(("tool_calling", entry.tool_calling, "tool calling"))
    if requires.vision:
        checks.append(("vision", entry.vision, "image input"))
    for key, label, have in (
        ("context_tokens", "context", entry.context_tokens),
        ("output_tokens", "output", entry.output_tokens),
    ):
        need = getattr(requires, key)
        if need:
            ok = None if have is None else have >= need
            checks.append((key, ok, f"{label} of {need:,} tokens (has {have or 'unknown'})"))
    for key, ok, text in checks:
        if ok is None:
            unverified.append(f"{text}{why(key)}: not reported for {entry.ref}")
        elif not ok:
            unmet.append(f"{text}{why(key)}")
    return unmet, unverified


def _refuse_provider(account: str) -> None:
    """Refuse ``account`` when the policy does not allow its provider.

    Raises:
        ModelSelectionRefused: ``provider_not_allowed``, with the allowed providers.
    """

    refusal = provider_refusal(account) if account_provider(account) is not None else None
    if refusal is not None:
        raise ModelSelectionRefused(refusal.code, str(refusal), **refusal.details())


def check_candidate(
    entries: list[FleetEntry],
    candidate: Candidate,
    *,
    requires: Requires,
    attribution: dict[str, list[str]],
    caller_account: str,
) -> FleetEntry:
    """The entry ``candidate`` names, if it can run a target with ``requires``.

    Raises:
        ModelSelectionRefused: ``provider_not_allowed``, ``model_unknown``,
            ``model_unavailable`` or ``model_requirement_unmet``, each naming what to do instead.
    """

    try:
        entry = resolve_reference(
            entries,
            candidate.ref,
            caller_account=caller_account,
            require_account=candidate.require_account,
        )
    except ModelSelectionRefused:
        # An account off the list may serve nothing the fleet shows: its models are not read.
        _refuse_provider(_split(candidate.ref)[0])
        raise
    _refuse_provider(entry.account)
    if not entry.available:
        raise ModelSelectionRefused(
            "model_unavailable",
            f"{entry.ref} cannot run now ({entry.unavailable_reason}); choose another model",
            model=entry.ref,
            reason=entry.unavailable_reason,
        )
    unmet, unverified = unmet_requirements(entry, requires, attribution)
    if unmet:
        fitting = sorted(
            other.ref
            for other in entries
            if other.available and not unmet_requirements(other, requires, attribution)[0]
        )
        raise ModelSelectionRefused(
            "model_requirement_unmet",
            f"{entry.ref} lacks {'; '.join(unmet)}. Models that meet this target's "
            f"requirements: {', '.join(fitting) or 'none connected'}",
            model=entry.ref,
            unmet=unmet,
            fitting=fitting,
        )
    candidate.notes.extend(f"unverified: {text}" for text in unverified)
    return entry


def choose_model(
    entries: list[FleetEntry],
    *,
    explicit: str,
    prefers_chain: list[dict[str, Any]],
    requires: Requires,
    attribution: dict[str, list[str]],
    inherited: dict[str, str],
    explicit_source: ChoiceSource = "explicit",
    setting: dict[str, str] | str | None = None,
    session_id: str = "",
    app: Any = None,
) -> ModelChoice:
    """Choose the model a child runs on (the order in the module docstring).

    ``inherited`` is the caller's ``{provider_id, model_id}``; empty ids mean the
    caller runs on the server's active model, which a child then shares.
    ``explicit_source`` records who named ``explicit``: ``"person"`` when the
    person picked it in settings (a SPOTTER watcher's model), which the
    spending guard treats as already consented. ``setting`` is what the settings of the
    caller's session (``session_id``) name for this target: ``{provider_id, model_id}``,
    or ``"main"`` for the caller's model whatever the target prefers.

    Raises:
        ModelSelectionRefused: An explicit model, or the inherited one, cannot
            run this target.
    """

    caller_account = str(inherited.get("provider_id") or "").strip()
    reasons: list[str] = []
    # A preference naming only an effort applies to whichever model runs, unless
    # the preference that chose the model names its own.
    effort_only = next((p for p in prefers_chain if not p.get("model") and p.get("effort")), {})
    effort, effort_origin = (
        str(effort_only.get("effort") or ""),
        str(effort_only.get("source") or ""),
    )
    if effort:
        reasons.append(f"effort {effort} from {effort_origin}")
    if explicit.strip():
        candidate = Candidate(explicit.strip(), explicit_source, effort=effort)
        entry = check_candidate(
            entries,
            candidate,
            requires=requires,
            attribution=attribution,
            caller_account=caller_account,
        )
        return _choice(explicit, entry, candidate, reasons)
    follows_caller = setting == MAIN_MODEL
    if isinstance(setting, dict):
        setting_provider = str(setting.get("provider_id") or "").strip()
        setting_model = str(setting.get("model_id") or "").strip()
        ref = qualify_model_ref(setting_provider, setting_model, entries)
        candidate = Candidate(
            ref,
            "script",
            origin="the session's settings",
            effort=effort,
            require_account=bool(setting_provider),
        )
        try:
            entry = check_candidate(
                entries,
                candidate,
                requires=requires,
                attribution=attribution,
                caller_account=caller_account,
            )
        except ModelSelectionRefused as refusal:
            if refusal.code == "model_unknown":
                # The catalog has not listed it. The person named it, so it runs, as the
                # caller's own unlisted model does below, and that is recorded.
                reasons.append(f"setting {ref} from {candidate.origin} not checked: {refusal}")
                return ModelChoice(
                    asked=ref,
                    ran=dict(setting),
                    source="script",
                    reasons=tuple(reasons),
                    effort=effort,
                )
            reasons.append(f"setting {ref} from {candidate.origin} not used: {refusal}")
        else:
            return _choice(ref, entry, candidate, reasons)
    inherited_source: ChoiceSource = "script" if follows_caller else "inherited"
    for preference in [] if follows_caller else prefers_chain:
        explicit_model = str(preference.get("model") or "").strip()
        ref = explicit_model or _role_model(
            preference, reasons, entries, caller_account, session_id, app
        )
        if not ref:
            continue
        provider = str(preference.get("provider") or "").strip()
        require_account = not explicit_model
        if provider and explicit_model:
            ref = qualify_model_ref(provider, explicit_model, entries)
            require_account = True
        origin = str(preference.get("source") or "")
        if preference.get("role") and not preference.get("model"):
            origin = f"{origin}, fleet role {preference['role']}".lstrip(", ")
        candidate = Candidate(
            ref,
            "prefers",
            origin=origin,
            effort=str(preference.get("effort") or effort),
            require_account=require_account,
        )
        try:
            entry = check_candidate(
                entries,
                candidate,
                requires=requires,
                attribution=attribution,
                caller_account=caller_account,
            )
        except ModelSelectionRefused as refusal:
            reasons.append(f"preference {ref} from {candidate.origin} not used: {refusal}")
            continue
        return _choice(ref, entry, candidate, reasons)
    provider_id, model_id = caller_account, str(inherited.get("model_id") or "").strip()
    if not provider_id or not model_id:
        return ModelChoice(
            asked="", ran={}, source=inherited_source, reasons=tuple(reasons), effort=effort
        )
    candidate = Candidate(
        qualify_model_ref(provider_id, model_id, entries),
        inherited_source,
        effort=effort,
        require_account=True,
    )
    try:
        entry = check_candidate(
            entries,
            candidate,
            requires=requires,
            attribution=attribution,
            caller_account=caller_account,
        )
    except ModelSelectionRefused as refusal:
        if refusal.code not in {"model_requirement_unmet", PROVIDER_NOT_ALLOWED}:
            # The caller's own model is not in the fleet's view (a model the
            # catalog has not listed): it keeps running there, and that is recorded.
            reasons.append(f"inherited model not checked: {refusal}")
            return ModelChoice(
                asked="",
                ran={"provider_id": provider_id, "model_id": model_id},
                source=inherited_source,
                reasons=tuple(reasons),
                effort=effort,
            )
        raise
    return _choice("", entry, candidate, reasons)


def _role_model(
    preference: dict[str, Any],
    reasons: list[str],
    entries: list[FleetEntry],
    caller_account: str,
    session_id: str,
    app: Any,
) -> str:
    """The ``account/model`` a preference's fleet role names, or "" when it names none.

    An unset role runs on the fast model (:mod:`clio_agent.gact.fleet.fast_model`),
    still checked against the target's requirements. With no fast model the unset
    role is recorded and the selection goes on to the next preference, and finally to
    the caller's model.
    """
    role = str(preference.get("role") or "")
    if not role:
        return ""
    from clio_agent.gact.fleet.fast_model import fast_ref  # noqa: PLC0415
    from clio_agent.gact.fleet_settings import ROLES, fleet_settings  # noqa: PLC0415

    choice = fleet_settings()["judges"].get(role) if role in ROLES else None
    if choice:
        return qualify_model_ref(
            str(choice.get("provider_id") or ""),
            str(choice.get("model_id") or ""),
            entries,
        )
    fast, why = fast_ref(entries, caller_account, session_id, app) if role in ROLES else ("", "")
    if fast:
        reasons.append(f"fleet role {role} is not set; {why} {fast} runs")
        return fast
    reasons.append(f"fleet role {role} is not set; the caller's model runs")
    return ""


def _choice(asked: str, entry: FleetEntry, candidate: Candidate, reasons: list[str]) -> ModelChoice:
    note = [f"from {candidate.origin}"] if candidate.origin else []
    return ModelChoice(
        asked=asked,
        ran={"provider_id": entry.account, "model_id": entry.model},
        source=candidate.source,
        reasons=(*reasons, *note, *candidate.notes),
        effort=candidate.effort,
    )


__all__ = [
    "MODEL_CHOICE_KEY",
    "ModelChoice",
    "ModelSelectionRefused",
    "check_candidate",
    "choose_model",
    "qualify_model_ref",
    "resolve_reference",
    "unmet_requirements",
]
