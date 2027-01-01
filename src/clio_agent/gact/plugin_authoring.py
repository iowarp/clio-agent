"""``make_plugin``, and running a flow whose plugin is not trusted yet.

``make_plugin`` (claimed by the ``builder`` plugin) takes a plugin file: ``plugin.py`` with a
``Plugin`` class, and the files the class names, and after that only what is to change
(:mod:`clio_agent.plugins.authored_changes`). It checks it as ``clio-agent plugin check``
does, running none of it: what is wrong goes back to the model with its file, line and fix, and
nothing is saved, but the version is held, so that the mistake is corrected with a change. A plugin
without a mistake is written among the person's own (:mod:`clio_agent.plugins.authored`).

With ``ask`` the person is asked on its card whether to use it, and
where (:mod:`clio_agent.gact.authored_trust`): in this conversation unless they choose more. Until
then CLIO tries it (:mod:`clio_agent.gact.builder.try_page`) and corrects it. A plugin nobody was
asked about when the turn ends is asked about then (:mod:`clio_agent.gact.plugin_questions`), and a
card that is open always shows the version written last. A fix written after the person's yes, in
the same turn, needs no second one while its card says the same
(:mod:`clio_agent.gact.plugin_follow_up`). The result says what the store has then: written,
accepted and in effect from the next message, declined with the person's words, or waiting. Writing the name of a
plugin Clio wrote makes its next version, with the diff recorded, and so does that of
one the person wrote, whose files are put back when they say no. A plugin of another marketplace
is changed only as the person's variation under a new name (``variation_of``).

``run_flow`` on a flow no trusted plugin of the conversation provides looks for an
installed, untrusted plugin that declares it, read from its files without importing
them, and asks the same way: allowed, that one plugin is trusted, added to the conversation,
and the flow starts.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from clio_agent.flows.outcomes import FlowNotTrusted
from clio_agent.gact import (
    authored_trust,
    plugin_follow_up,
    plugin_questions,
    plugin_scope,
    session_warmup,
)
from clio_agent.gact.agents import prompt_basis
from clio_agent.gact.agents.resolution import (
    AGENT_RESOLUTION_KEY,
    SessionAgentUnavailable,
    pin_session_agent,
    plugin_service,
    session_delta,
)
from clio_agent.gact.agents.tool_instrumentation import native_tool
from clio_agent.gact.authored_trust import PluginState
from clio_agent.gact.builder.checked import finding, no_mistake
from clio_agent.gact.builder.source_folder import SourceFolder, read_folder
from clio_agent.gact.off_loop import schedule_off_loop
from clio_agent.gact.views import made_viewers
from clio_agent.plugins import authored, authored_changes
from clio_agent.plugins.applies_to import AppliesTo
from clio_agent.plugins.authored_changes import PluginChange
from clio_agent.plugins.personal import PersonalPlugins, PluginFileRow
from clio_agent.plugins.personal_state import Place
from clio_agent.plugins.resolve import Delta
from clio_agent.plugins.store import BUILTIN_MARKETPLACE, Approved, StoreError
from clio_agent.tools.tool_settings import self_gated

if TYPE_CHECKING:
    from clio_agent.gact.views.contract import ViewEngine

logger = logging.getLogger(__name__)


def _untrusted_records(store: Any, project: str | None) -> list[Any]:
    """Installed plugins whose installed version may not run yet: never trusted, or an
    update that waits for trust (the waiting version, not the one still in use)."""

    pending = {(r.marketplace, r.id): r for r in store.pending(project)}
    rows = [pending.pop((r.marketplace, r.id), r) for r in store.installed_records(project)]
    return [r for r in [*rows, *pending.values()] if authored_trust.needs_trust(store, r)]


def untrusted_flows(store: Any, project: str | None = None) -> list[dict[str, Any]]:
    """Every flow an untrusted installed plugin declares, read from its files; with those of
    the plugins of ``project``, a conversation's folder."""

    rows: list[dict[str, Any]] = []
    for record in sorted(_untrusted_records(store, project), key=lambda r: (r.marketplace, r.id)):
        root = Path(record.root)
        if not (root / "plugin.json").is_file():
            # Flows come from an Agent Plugins plugin; a Claude Code plugin declares none.
            continue
        review = authored.review(root)
        if not review["flows"]:
            continue
        row = authored_trust.trust_row(store, record)
        rows.extend(
            {
                **row,
                "flow": flow["id"],
                "description": flow["description"],
                "file": flow["file"],
            }
            for flow in review["flows"]
        )
    return rows


def untrusted_flow(store: Any, flow_id: str, project: str | None = None) -> dict[str, Any] | None:
    """The first untrusted installed plugin that declares ``flow_id``, with the flow's file."""

    rows = untrusted_flows(store, project)
    found = next((row for row in rows if row["flow"] == flow_id), None)
    if found is None:
        return None
    return {k: v for k, v in found.items() if k not in {"flow", "description"}}


def refuse_untrusted_flow(app: Any, flow_id: str) -> None:
    """Raise :class:`FlowNotTrusted` when ``flow_id`` is declared by an installed plugin
    that is not trusted: a running flow cannot ask (its agent is fixed), so it is asked
    about when a flow or workflow is started."""

    found = untrusted_flow(plugin_service(app).store, flow_id)
    if found is not None:
        raise FlowNotTrusted(
            f"flow {flow_id!r} is from the {found['plugin']} plugin, not trusted yet; "
            "run_flow, or starting the workflow again, asks the person",
            target=flow_id,
            plugin=found["plugin"],
        )


def installed_changed(app: Any) -> None:
    """Installed plugins ship A2UI catalogs: the next lookup re-reads the set.

    A newly installed, updated or trusted plugin's server environments start building
    in the background (:mod:`clio_agent.gact.plugin_prebuild`); that never fails here.
    A question about a plugin that this answered is closed
    (:func:`clio_agent.gact.plugin_questions.settle`). Connected SSE clients on the global
    event stream are notified via ``plugins.updated``.
    """

    registry = getattr(app.state, "a2ui_catalogs", None)
    if registry is not None:
        registry.invalidate()
    from clio_agent.gact import plugin_prebuild, plugin_questions  # noqa: PLC0415

    plugin_prebuild.schedule(app)
    schedule_off_loop(lambda: plugin_questions.settle(app), label="plugin_questions.settle")
    bus = getattr(app.state, "bus", None)
    if bus is not None:
        from clio_agent.gact.events import GLOBAL_EVENT_STREAM, Event  # noqa: PLC0415

        bus.publish(
            Event(
                type="plugins.updated",
                session_id=GLOBAL_EVENT_STREAM,
                payload={"reason": "installed_changed"},
            )
        )


def installed_review(
    app: Any, name: str, *, plugin: str = "", engine: ViewEngine | None = None
) -> dict[str, Any]:
    """The review of ``name`` (a marketplace, or a plugin of the private marketplace) as
    installed, whether it is exactly what Clio wrote, and what changed since trusted.

    Args:
        app: The app.
        name: The marketplace, or the plugin.
        plugin: Of a marketplace, the one plugin whose card is wanted.
        engine: The app's engine, which decides how well a plugin's page is kept in.
    """

    store = plugin_service(app).store
    entry = store.marketplaces().get(name)
    if entry is not None:
        folder = Path(entry["snapshot"])
        if plugin:  # its own files alone: reading a large marketplace takes seconds
            one = authored_trust.find_record(app, f"{name}/{plugin}")
            if one is None:
                raise LookupError(f"{name}/{plugin} is not installed")
            folder = Path(one.root)
        return {
            **authored.review(folder),
            "authored_by_clio": False,
            "cards": _cards(
                store,
                lambda row: row.marketplace == name and plugin in ("", row.id),
                engine,
                store.project_of(name) or None,
            ),
        }
    record = authored_trust.find_record(app, f"{authored.PRIVATE_MARKETPLACE}/{name}")
    if record is None:
        raise LookupError(f"{name!r} is not installed")
    row = authored_trust.trust_row(store, record)
    return {
        **authored.review(Path(record.root)),
        "authored_by_clio": row["authored_by_clio"],
        "changed_since_trusted": row["changed_since_trusted"],
        "cards": _cards(
            store,
            lambda row: (row.marketplace, row.id) == (record.marketplace, record.id),
            engine,
        ),
    }


def _cards(
    store: Any,
    wanted: Callable[[Any], bool],
    engine: ViewEngine | None,
    project: str | None = None,
) -> list[dict[str, Any]]:
    """The card of each plugin that would run after the person's yes, what it changes of the
    version in use, what its sign-ins lack, the hosts the person approved for it, and how well
    ``engine`` keeps its page in. A version that waits comes before the one that runs."""

    from clio_agent.gact.views.containment import containment_of  # noqa: PLC0415
    from clio_agent.plugin_host._declared import declaration_of  # noqa: PLC0415
    from clio_agent.plugins.card import CardSetting, card, difference  # noqa: PLC0415
    from clio_agent.plugins.code import CodeHome, home_of  # noqa: PLC0415
    from clio_agent.plugins.declaration import RuntimeId, TabPart, ViewerPart  # noqa: PLC0415
    from clio_agent.plugins.own_access import can_confine, outside_containers  # noqa: PLC0415
    from clio_agent.plugins.sign_ins import sign_in_rows  # noqa: PLC0415
    from clio_agent.runtime.managed_runtimes import download_bytes  # noqa: PLC0415

    sizes = {RuntimeId(name.value): size for name, size in download_bytes().items()}
    confines = can_confine()
    running = {
        (row.marketplace, row.id): row for row in store.records(project) if store.trusted(row)
    }
    records = {
        (row.marketplace, row.id): row
        for row in (*store.records(project), *store.pending(project))
        if wanted(row)
    }
    cards = []
    for record in records.values():
        declared = declaration_of(record)
        setting = CardSetting(
            pinned=home_of(record.marketplace, declared.requirements) is CodeHome.server,
            can_confine=confines,
            outside_containers=outside_containers,
            download_bytes=sizes,
        )
        before = running.get((record.marketplace, record.id))
        changed = (
            difference(declaration_of(before), declared, setting)
            if before is not None and before.root != record.root
            else None
        )
        pages = any(part.page for part in declared.parts if isinstance(part, TabPart | ViewerPart))
        rows = sign_in_rows(record.marketplace, declared)
        cards.append(
            {
                "marketplace": record.marketplace,
                "card": card(declared, setting).model_dump(mode="json"),
                "difference": changed and changed.model_dump(mode="json"),
                "sign_ins": [row.model_dump(mode="json") for row in rows],
                **{
                    kind.value: list(store.approved(record.marketplace, record.id, kind))
                    for kind in Approved
                },
                "containment": containment_of(engine).value if pages and engine else None,
            }
        )
    return cards


def add_to_conversation(app: Any, session_id: str, refs: list[str]) -> list[str]:
    """Add the plugins ``refs`` to ``session_id``'s agent; returns the refs it added."""

    from clio_agent.gact.plugin_update_follow import announce  # noqa: PLC0415

    session = app.state.sessions.get(session_id)
    previous = str((getattr(session, "metadata", None) or {}).get(AGENT_RESOLUTION_KEY) or "")
    delta = session_delta(app, session_id)
    added = [ref for ref in refs if ref not in delta.add]
    resolution = pin_session_agent(
        app,
        session_id,
        delta=Delta((*delta.add, *added), tuple(r for r in delta.remove if r not in refs)),
    )
    prompt_basis.settle_basis(app, session_id)
    session_warmup.start_session_warmup(app, session_id, trigger="agent_changed")
    announce(app, session_id, previous, resolution, accepted=added)
    return added


def outside_flows(store: Any, resolved: set[str]) -> list[dict[str, Any]]:
    """Flows that trusted installed plugins declare and this agent does not resolve: running
    one adds its plugin (``ref``) to the conversation, with no question, as it is trusted."""

    rows: list[dict[str, Any]] = []
    for record in store.records():
        if not record.flows or not store.trusted(record):
            continue
        builtin = record.marketplace == BUILTIN_MARKETPLACE
        ref = record.id if builtin else f"{record.marketplace}/{record.id}"
        rows.extend(
            {"flow": flow.id, "description": flow.description, "plugin": record.id, "ref": ref}
            for flow in record.flows
            if flow.id not in resolved
        )
    return rows


async def permit_untrusted_flow(
    app: Any, session_id: str, flow_id: str, call: dict[str, Any]
) -> dict[str, Any] | None:
    """Ask to run ``flow_id`` from an untrusted plugin; trust and add it when allowed.

    Returns ``None`` when no untrusted plugin declares it, ``{"trusted": True, ...}``
    once it can start, or a typed refusal (``flow_not_trusted``, ``flow_not_added``).
    """

    from clio.settings import UnattendedTrust  # noqa: PLC0415
    from clio_agent.gact import unattended, unattended_trust  # noqa: PLC0415
    from clio_agent.gact.project_plugins import session_project  # noqa: PLC0415

    store, project = plugin_service(app).store, session_project(app, session_id)
    found = await asyncio.to_thread(untrusted_flow, store, flow_id, project)
    if found is None:
        return None
    # A script's run has nobody to ask: where its setting accepts, its plugins are trusted
    # until it ends, recorded.
    alone = await asyncio.to_thread(unattended_trust.what_now, app, session_id)
    script = await asyncio.to_thread(unattended.is_unattended, app, session_id)
    if script and alone is UnattendedTrust.accept:
        return await _flow_for_run(app, session_id, store, found)
    record = await asyncio.to_thread(authored_trust.find_record, app, found["ref"], session_id)
    permit = await authored_trust.permit_plugin(
        app,
        session_id,
        record,
        tool="run_flow",
        call=call,
        where="this conversation",
        flow={"flow": flow_id, "file": str(found["file"])},
    )
    if not permit.get("trusted"):
        reason = str(permit["reason"])
        if reason == "plugin_not_trusted":
            reason = "flow_not_trusted"
        return {
            **permit,
            "reason": reason,
            "error": f"running {flow_id!r} was not allowed: {permit['error']}",
        }
    return await _flow_added(app, session_id, found)


async def _flow_added(app: Any, session_id: str, found: dict[str, Any]) -> dict[str, Any]:
    try:
        added = await asyncio.to_thread(add_to_conversation, app, session_id, [found["ref"]])
    except SessionAgentUnavailable as exc:
        return {"accepted": False, "reason": "flow_not_added", "error": str(exc)}
    return {"trusted": True, "plugin": found["plugin"], "added": added}


async def _flow_for_run(
    app: Any, session_id: str, store: Any, found: dict[str, Any]
) -> dict[str, Any]:
    """Trust a flow's plugin until a script's run ends, and add it."""

    from clio_agent.gact import run_trust  # noqa: PLC0415
    from clio_agent.gact.unattended import record_trusted, run_root  # noqa: PLC0415

    run = run_root(app, session_id).id
    try:
        await asyncio.to_thread(
            authored_trust.trust_plugin, store, found, reason=run_trust.REASON, run=run
        )
    except StoreError as exc:
        return {"accepted": False, "reason": "flow_not_added", "error": str(exc)}
    installed_changed(app)
    result = await _flow_added(app, session_id, found)
    if result.get("trusted"):
        await asyncio.to_thread(
            record_trusted, app, session_id, found["plugin"], marketplace=found["marketplace"]
        )
        run_trust.end_with_turn(app, run)
    return result


# ------------------------------------------------------------------ make_plugin


def _taken_elsewhere(store: Any, name: str) -> str:
    """The marketplace that already provides a plugin (or is itself) named ``name``."""

    if name in store.marketplaces() and name != authored.PRIVATE_MARKETPLACE:
        return name
    for record in store.records():
        if record.id == name and record.marketplace != authored.PRIVATE_MARKETPLACE:
            return record.marketplace
    return ""


#: What the model does about a mistake, by where the files came from.
_CORRECT = (
    "Nothing was saved, but CLIO holds what you sent. Correct each finding with changes in "
    "make_plugin: do not send the files again."
)
_CORRECT_FOLDER = (
    "Nothing was saved. Correct each finding in the folder's files and give from_folder again, or "
    "send changes: CLIO holds the files as they were."
)


class _Written(NamedTuple):
    """What a call wrote: where it is, the version's record, and how much of it was there."""

    folder: Path
    version: dict[str, Any]
    #: Of files that were sent whole: their characters, and those that were the same before.
    sent: int = 0
    unchanged: int = 0


def _write(
    files: PersonalPlugins,
    name: str,
    texts: dict[str, str],
    changes: list[PluginChange],
    session_id: str,
    variation_of: str,
    checked: Callable[[Path], None],
    others: dict[str, bytes] | None = None,
) -> _Written | None:
    """Write a version: ``texts`` whole, or ``changes`` made to what CLIO holds. ``others``, beside
    ``texts`` read from a folder: its files that are not text; none otherwise. ``None``: nothing
    new was given, and the version written last stands."""

    store = files.store
    files.refresh()  # what the person has there now
    with store.lock:
        row = _row_of(files, name)
        market = row.ref.partition("/")[0] if row else authored.PRIVATE_MARKETPLACE
        recorded = authored.record_name(market, name)
        saved = row.path if row else None
        held = authored_changes.held_files(store.root, recorded, session_id, saved)
        before = held.files
        variation_of = variation_of or held.variation_of
        if texts and changes:
            raise authored.AuthoredError(
                "files_and_changes",
                "Give files for a whole plugin, or changes to the one there is. A change with "
                "content adds a file or writes one anew.",
            )
        if not texts and not changes and before and not held.draft:
            return None
        if others == {} and texts == before and not held.draft:
            return None  # the folder it was made from, handed over once more
        if not texts and not before:
            raise authored.AuthoredError(
                "plugin_not_written",
                f"There is no plugin {name!r} yet. Give each of its files in files.",
            )
        after = texts or authored_changes.applied(before, changes)
        try:
            folder, version = authored.write(
                store.root,
                name,
                after,
                session_id,
                variation_of=variation_of,
                taken_elsewhere=_taken_elsewhere(store, name),
                where=saved,
                market=market,
                others=others or {},
                checked=checked,
            )
        except authored.AuthoredError as exc:
            if exc.reason in ("check_failed", "plugin_class_missing"):
                authored_changes.hold_draft(
                    store.root, recorded, session_id, saved, after, variation_of
                )
            raise
        authored_changes.drop_draft(store.root, recorded)
        if not texts or not before or others is not None:
            return _Written(folder, version)
        same = authored_changes.unchanged_characters(before, texts)
        return _Written(folder, version, sum(map(len, texts.values())), same)


def _row_of(files: PersonalPlugins, name: str) -> PluginFileRow | None:
    """The file or folder that holds the plugin ``name`` now: the person's, or the project's.

    Raises:
        authored.AuthoredError: ``name_taken_by_file``: a file of that name holds another one.
    """

    everything = files.listed()
    if (row := next((row for row in everything if row.plugin == name), None)) is not None:
        return row
    rows = [row for row in everything if row.place is Place.personal]
    row = next((row for row in rows if name in (row.path.name, row.path.stem)), None)
    if row is None:
        return None
    if row.plugin != row.path.name:  # its id could be read
        raise authored.AuthoredError(
            "name_taken_by_file",
            f"{row.path.name} in My plugins holds the plugin {row.plugin!r}. Pick another name, "
            f"or write {row.plugin!r} to change that one",
        )
    return row  # a mistake keeps its id from being read: this is what is to be corrected


def _of_others(app: Any, session_id: str, files: PersonalPlugins, name: str) -> dict[str, Any]:
    """The refusal to write over a plugin that only other conversations use; empty: none is.

    This conversation was never told of it, so its model may only have picked the same name.
    """

    files.refresh()
    row = next((row for row in files.listed() if row.plugin == name), None)
    if row is None or row.running is None or row.applies_to is not AppliesTo.here:
        return {}
    if row.ref in plugin_scope.used(app, session_id, files):
        return {}
    made = row.running.description
    return {
        "reason": "name_used_in_other_conversations",
        "error": f"{name} is a plugin of the person's that this conversation does not use: "
        f"{made} Nothing was written. For another plugin pick another name. To change that one "
        f"for them, add it here first with offer_plugin(plugin={row.ref!r}), read it with "
        "plugin_files, and send the changes.",
    }


def _version_view(version: dict[str, Any]) -> dict[str, Any]:
    diff = version.get("diff") or {}
    return {
        "version": version["version"],
        "variation_of": version.get("variation_of", ""),
        "added": diff.get("added", []),
        "changed": diff.get("changed", []),
        "removed": diff.get("removed", []),
        "executable_changed": diff.get("executable_changed", []),
        "diff": diff.get("unified", ""),
    }


def _refused(exc: Exception) -> dict[str, Any]:
    """What the model reads of a plugin that was not written."""

    if isinstance(exc, authored.AuthoredError):
        return {"installed": False, "reason": exc.reason, "error": str(exc), **exc.details}
    reason = exc.code if isinstance(exc, StoreError) else "plugin_files_unreadable"
    return {"installed": False, "reason": reason, "error": str(exc)}


async def make_plugin(
    name: str,
    files: dict[str, str] | None = None,
    changes: list[dict[str, Any]] | None = None,
    from_folder: str = "",
    ask: bool = False,
    use_in: str = AppliesTo.here,
    variation_of: str = "",
) -> dict[str, Any]:
    from clio_agent.gact.flow_tools import _runtime  # noqa: PLC0415
    from clio_agent.gact.project_plugins import session_plugins  # noqa: PLC0415

    app, caller = _runtime()
    service = plugin_service(app)
    store = service.store
    if use_in not in AppliesTo:
        return {
            "installed": False,
            "reason": "use_in_unknown",
            "error": f"use_in={use_in!r} is none of {', '.join(AppliesTo)}. Nothing was written.",
        }
    propose = AppliesTo(use_in)
    refusal = await asyncio.to_thread(authored_trust.policy_refusal, Place.personal, name)
    if refusal is not None:
        return {"installed": False, **refusal}
    there = await asyncio.to_thread(session_plugins, app, caller.session_id)
    if others := await asyncio.to_thread(_of_others, app, caller.session_id, there, name):
        return {"installed": False, **others}
    remarks: list[dict[str, Any]] = []

    def checked(folder: Path) -> None:
        remarks.extend(no_mistake(folder, name, service, _CORRECT_FOLDER if source else _CORRECT))

    source: SourceFolder | None = None
    try:
        if from_folder.strip():
            if files or changes:
                raise authored.AuthoredError(
                    "files_and_changes",
                    "Give from_folder alone: every file of the plugin is taken from it.",
                )
            source = await asyncio.to_thread(read_folder, from_folder)
        written = await asyncio.to_thread(
            _write,
            there,
            name,
            source.texts if source else files or {},
            authored_changes.read_changes(changes or []),
            caller.session_id,
            variation_of.strip(),
            checked,
            source.others if source else None,
        )
    except (authored.AuthoredError, StoreError, OSError) as exc:
        return _refused(exc)
    if written is None:
        return await _asked_again(app, caller.session_id, there, name, ask, propose)
    folder, version = written.folder, written.version

    def noticed() -> PluginFileRow | None:
        there.refresh()
        return next((row for row in there.listed() if row.path == folder), None)

    try:
        row = await asyncio.to_thread(noticed)
    except (StoreError, OSError) as exc:
        return _refused(exc)
    installed_changed(app)
    version_view = _version_view(version)
    record = None
    if row is not None:
        record = await asyncio.to_thread(authored_trust.find_record, app, row.ref)
    if row is None or record is None:
        market = row.ref.partition("/")[0] if row else authored.PRIVATE_MARKETPLACE
        await asyncio.to_thread(authored.put_back, store.root, name, market, folder.parent)
        problems = [finding(problem) for problem in row.diagnostics] if row else []
        return {
            "installed": False,
            "reason": str(problems[0]["code"]) if problems else "plugin_not_read",
            "error": str(problems[0]["problem"]) if problems else f"{name} could not be read",
            "findings": problems,
            **version_view,
        }
    recorded = authored.record_name(record.marketplace, name)
    await asyncio.to_thread(authored.note_installed, store.root, recorded, record.executable_digest)
    review = await asyncio.to_thread(authored.review, folder)
    standing = await _standing(app, caller.session_id, there, record, row, name, ask, propose)
    now = await asyncio.to_thread(there.find, name)  # in the project's folder by now, maybe
    return {
        "installed": True,
        "check": "passed",
        "plugin": record.id,
        "ref": row.ref,
        "marketplace": str(standing.get("ref") or row.ref).partition("/")[0],
        **version_view,
        # Where the files are, so a reviewer reads them itself, not a retelling.
        "folder": str(now or folder),
        "files": sorted(review["files"]),
        "flows": [flow["id"] for flow in review["flows"]],
        "tools": [tool["name"] for tool in review["tools"]],
        "hooks": [hook["id"] for hook in review["hooks"]],
        "executable": bool(record.has_executable_parts),
        "warnings": remarks,
        **_sent_again(written),
        **standing,
    }


def _sent_again(written: _Written) -> dict[str, Any]:
    """What the model reads when it wrote files anew of which most was there: the cost of that."""

    if written.unchanged * 2 < written.sent or not written.unchanged:
        return {}
    return {
        "sent_again": f"{written.unchanged:,} of the {written.sent:,} characters you sent were there "
        "already. Next time send only what changes, with changes."
    }


async def _asked_again(
    app: Any,
    session_id: str,
    files: PersonalPlugins,
    name: str,
    ask: bool,
    propose: AppliesTo,
) -> dict[str, Any]:
    """The version written last, with nothing new of it: ask about it now, or say how it stands."""

    row = await asyncio.to_thread(
        lambda: next((it for it in files.listed() if it.plugin == name), None)
    )
    record = None
    if row is not None:
        record = await asyncio.to_thread(authored_trust.find_record, app, row.ref, session_id)
    if row is None or record is None:
        problems = [finding(problem) for problem in row.diagnostics] if row else []
        return {
            "installed": False,
            "reason": "plugin_not_read",
            "error": f"{name} could not be read",
            "findings": problems,
        }
    standing = await _standing(app, session_id, files, record, row, name, ask, propose)
    return {
        "installed": True,
        "plugin": record.id,
        "ref": row.ref,
        "marketplace": str(standing.get("ref") or row.ref).partition("/")[0],
        "executable": bool(record.has_executable_parts),
        **standing,
    }


#: What the model reads of each state, so that it says of the plugin what is so.
_STATE_MESSAGES = {
    PluginState.written: (
        "{plugin} is saved and passed the check. The person was not asked about it{card}, and "
        "nothing of this version runs{before}. Try its pages with try_plugin_page and correct what "
        "is wrong with changes. When it is right, call make_plugin with only name and ask: true."
    ),
    PluginState.accepted: (
        "{plugin} is accepted. It is in effect from the next message, {where}. In this turn its "
        "tools cannot be called and its tabs, hooks and skills are not there yet, so do not say that "
        "they are, and do not look for its tab with look_at_view: try_plugin_page has shown it. "
        "CLIO's app opens a tab it adds by itself once this turn ends. It needs no offer_plugin."
    ),
    PluginState.accepted_here: (
        "{plugin} may run in this conversation, which is on bypass, with no question, and in no "
        "other. It is in effect from the next message; in this turn it is not there yet."
    ),
    PluginState.declined: (
        "The person said no to this version of {plugin}. Nothing of it runs{before}. {said}"
        "Do not say that it is there. A changed version asks them again."
    ),
    PluginState.waiting: (
        "{plugin} waits for the person's answer. Nothing of this version runs{before}, so do "
        "not say that its tools or tabs are there."
    ),
    PluginState.refused: "{plugin} cannot be used: {error}. Nothing of this version runs{before}.",
}
#: Why a version runs that the person was not asked about: they said yes to its card before.
_SAME_CARD = (
    " The person was not asked again: they accepted version {version} in this turn, and what its "
    "card says is the same."
)
#: What a version changes that has an open card.
_ON_THE_CARD = " by you, but the card that is open for it shows this version now"
#: Where an accepted plugin is used, by ``AppliesTo``: what is said of it to the person has to
#: agree.
_WHERE = {
    AppliesTo.here: (
        "in this conversation only: do not say that their other conversations have it. In "
        "another one they can ask for it by name, and they can have it in all of them on its "
        "page under Plugins"
    ),
    AppliesTo.workspace: (
        "in the conversations of this project and in no other: its file is in the project's "
        "folder now"
    ),
    AppliesTo.every_conversation: "here and in all the person's other conversations",
}
#: It is used in another place than CLIO proposed: the person chose, or there was no choice.
_NOT_AS_PROPOSED = (
    " You proposed use_in {proposed}, and it is not used there: {offered} on the card. "
    "Tell the person where it is used. They can change it on its page under Plugins."
)
#: What an accepted plugin cannot do where it was to be used.
_NOT_ADDED = (
    "{plugin} is accepted, but this conversation cannot use it: {why}. Correct that and call "
    "make_plugin again, and do not say that it is there."
)
#: A plugin of text alone runs no code, so nothing waits: it is offered like any other.
_TEXT_ONLY = (
    "{plugin} has text only, so nothing of it waits for the person's trust. It is in no "
    "conversation yet: add it to this one with offer_plugin, or give it to a child with "
    "spawn_agent_task's plugins."
)


async def _standing(
    app: Any,
    session_id: str,
    files: PersonalPlugins,
    record: Any,
    row: PluginFileRow,
    name: str,
    ask: bool,
    propose: AppliesTo,
) -> dict[str, Any]:
    """Ask the person about the version just written, when it is time, and say what became of it:
    ``state`` (:class:`~.authored_trust.PluginState`), ``trusted``, ``message`` and their
    ``comment``."""

    store = files.store
    taken, card = 0, ""
    permit: dict[str, Any]
    if row.waiting is not None:
        try:
            taken = await asyncio.to_thread(plugin_follow_up.take, app, session_id, files, row)
        except StoreError as exc:  # it is asked about, and what is wrong is on the card
            logger.warning("plugin fix not taken reason=%s ref=%s: %s", exc.code, row.ref, exc)
    if taken or (row.waiting is None and row.running is not None):
        if not taken and not record.has_executable_parts and row.applies_to is AppliesTo.here:
            message = _TEXT_ONLY.format(plugin=record.id)
            return {"state": PluginState.waiting.value, "trusted": True, "message": message}
        permit = {
            "trusted": True,
            "state": PluginState.accepted.value,
            "ref": row.ref,
            "applies_to": row.applies_to.value,
        }
    elif not ask:
        await asyncio.to_thread(plugin_questions.settle, app)
        if plugin_questions.open_question(app, row.ref, session_id) is not None:
            card = _ON_THE_CARD
        permit = {"state": PluginState.written.value}
    else:
        permit = await authored_trust.permit_plugin(
            app,
            session_id,
            record,
            tool="make_plugin",
            call={"name": name},
            where="this conversation",
            propose=propose if propose is not AppliesTo.here else None,
        )
        if permit.get("state") == PluginState.accepted:
            await asyncio.to_thread(_note_yes, app, files, str(permit["ref"]), session_id)
    state = PluginState(permit.get("state") or PluginState.accepted)
    applies_to = AppliesTo(permit.get("applies_to") or row.applies_to)
    keys = ("reason", "comment", "error", "applies_to", "ref")
    said: dict[str, Any] = {key: permit[key] for key in keys if key in permit}
    comment = str(permit.get("comment") or "")
    message = _STATE_MESSAGES[state].format(
        plugin=record.id,
        where=_WHERE[applies_to],
        before="; the version from before goes on" if row.running else "",
        said=f"They said: {comment}. " if comment else "",
        error=str(permit.get("error") or "").rstrip("."),
        card=card,
    )
    if taken:
        said["accepted_with_version"] = taken
        message += _SAME_CARD.format(version=taken)
    if permit.get("trusted") and applies_to is AppliesTo.here:
        # Accepting it added it: this says why when it could not.
        if why := await asyncio.to_thread(plugin_scope.use_in, app, session_id, permit["ref"]):
            message = _NOT_ADDED.format(plugin=record.id, why=why.rstrip("."))
    if permit.get("trusted") and applies_to is not propose is not AppliesTo.here:
        offered = "it was a choice" if permit.get("proposal_shown") else "it was no choice"
        message += _NOT_AS_PROPOSED.format(proposed=propose.value, offered=offered)
    if permit.get("trusted"):
        opens = await asyncio.to_thread(made_viewers.opened_by, store, str(permit["ref"]))
        said["opens"] = opens
        message += _opening(opens, made_viewers.types_of(record))
        from clio_agent.plugin_host._declared import declaration_of  # noqa: PLC0415
        from clio_agent.plugins.sign_ins import asked_later  # noqa: PLC0415

        market = str(permit["ref"]).partition("/")[0]
        if lacks := await asyncio.to_thread(asked_later, market, declaration_of(record)):
            message += f" {lacks}"
    return {
        "state": state.value,
        "trusted": bool(permit.get("trusted")),
        **said,
        "message": message,
    }


def _note_yes(app: Any, files: PersonalPlugins, ref: str, session_id: str) -> None:
    """Keep that the person accepted the version that runs, for a fix in the same turn."""

    if (record := authored_trust.find_record(app, ref, session_id)) is not None:
        plugin_follow_up.note_yes(files, record, session_id)


def _opening(opens: list[str], all_types: list[str]) -> str:
    """What the model reads of the files the plugin's viewers are for."""

    said = ""
    if opens:
        said += (
            f" {', '.join(opens)} files open with its viewer now, by themselves, and one that is "
            "open already changes to it: do not send the person to Open with."
        )
    if other := [kind for kind in all_types if kind not in opens]:
        said += (
            f" {', '.join(other)} files go on opening as before, because the person did not have "
            "its viewer open them: it is under Open with… in such a file's Open options."
        )
    return said


_DESCRIPTION = """\
Make a plugin of the person's own, or change one: a tab, a viewer for a file type, a tool, a \
behavior that asks or refuses, a command, a skill. A plugin is one plugin.py with a Plugin class \
that lists what it brings, and beside it the files the class names (views/*.html with their scripts \
and styles, skills/<name>/SKILL.md, Python modules). Load the capture skill first: it says how the \
class is written, and has a whole plugin for each kind to start from.
1. Write it once: name and files, or from_folder when its files are on disk already, in your \
scratch folder or the workspace: never send as an argument what you wrote to disk. It is read, \
never run. A mistake comes back in findings with its file, line and fix.
2. After that send changes, never the files again, for a finding too: CLIO holds what you sent. Or \
edit the folder and give from_folder again.
3. Try a tab or a viewer with try_plugin_page, and correct what is wrong.
4. Then ask the person, once: ask: true, with the last changes or with name alone. They read a \
card that says what the plugin can do, and choose where it is used. Say with use_in where they \
asked for it: the card proposes that, and they decide. A plugin without a page can be written and asked about in one call.
state says what became of it, applies_to where it is used, from the next message. A fix after \
their yes, in the same turn, asks again only if the card would say something else.
A plugin of a marketplace is never edited: write a variation under a new name, with variation_of."""


def build_make_plugin_tool() -> Any:
    from clio_agent.gact.builder.presentation import make_plugin_presentation  # noqa: PLC0415

    return self_gated(
        native_tool(
            make_plugin,
            name="make_plugin",
            domain="agents",
            title="Make plugin",
            desc=_DESCRIPTION,
            args={
                "name": {
                    "type": "string",
                    "description": "The plugin's id: the class name in lowercase with hyphens "
                    "(NotesTab is notes-tab), or the id the class states.",
                },
                "files": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "default": {},
                    "description": "The first version: every file's path, such as plugin.py or "
                    "views/notes.html, mapped to its whole text. plugin.py is always there.",
                },
                "changes": {
                    "type": "array",
                    "default": [],
                    "description": "Changes to the version there is, made in order. Each has a "
                    "path, and one of: old_string and new_string, an exact replacement as "
                    "fs_edit_file makes it; content, a new file or one written anew; remove: true.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "old_string": {"type": "string"},
                            "new_string": {"type": "string"},
                            "replace_all": {"type": "boolean"},
                            "content": {"type": "string"},
                            "remove": {"type": "boolean"},
                        },
                        "required": ["path"],
                    },
                },
                "from_folder": {
                    "type": "string",
                    "default": "",
                    "description": "In place of files: the folder you wrote them to, which holds "
                    "plugin.py and nothing that is not the plugin's.",
                },
                "ask": {
                    "type": "boolean",
                    "default": False,
                    "description": "Ask the person now whether to use it, and wait for their "
                    "answer. Leave it out while you still try and correct it.",
                },
                "use_in": {
                    "type": "string",
                    "enum": [place.value for place in AppliesTo],
                    "default": AppliesTo.here.value,
                    "description": "With ask: where the card proposes the plugin is used, as the "
                    "person put it. here: this conversation, also when they did not say. "
                    "workspace: they want it in any conversation of this workspace or project. "
                    "every_conversation: they want it always, everywhere. They choose on the card.",
                },
                "variation_of": {
                    "type": "string",
                    "default": "",
                    "description": "marketplace/plugin this is a variation of, if any.",
                },
            },
            presentation=make_plugin_presentation,
        )
    )
