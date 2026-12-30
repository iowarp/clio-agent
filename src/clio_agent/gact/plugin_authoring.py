"""``make_plugin``, and running a flow whose plugin is not trusted yet.

``make_plugin`` (claimed by the ``builder`` plugin) takes a plugin file: ``plugin.py`` with a
``Plugin`` class, and the files the class names. It checks it as ``clio-agent plugin check``
does, running none of it: what is wrong goes back to the model with its file, line and fix, and
nothing is saved. A plugin without a mistake is written among the person's own
(:mod:`clio_agent.plugins.authored`), and the person is asked on its card whether to use it
(:mod:`clio_agent.gact.authored_trust`). Its result says what the store has then: accepted and
in effect from the next message, declined with the person's words, or waiting. Writing the name of a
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
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.flows.outcomes import FlowNotTrusted
from clio_agent.gact import authored_trust, session_warmup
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
from clio_agent.gact.off_loop import schedule_off_loop
from clio_agent.plugins import authored
from clio_agent.plugins.check import check
from clio_agent.plugins.examples import Example, example_files
from clio_agent.plugins.personal import PersonalPlugins, PluginFileRow
from clio_agent.plugins.personal_state import Place
from clio_agent.plugins.records import Diagnostic
from clio_agent.plugins.resolve import Delta
from clio_agent.plugins.service import PluginService
from clio_agent.plugins.source import CLASS_FILE
from clio_agent.plugins.store import BUILTIN_MARKETPLACE, Approved, StoreError
from clio_agent.tools.tool_settings import self_gated

if TYPE_CHECKING:
    from clio_agent.gact.views.contract import ViewEngine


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
    store: Any, wanted: Callable[[Any], bool], engine: ViewEngine | None
) -> list[dict[str, Any]]:
    """The card of each plugin that would run after the person's yes, what it changes of the
    version in use, what its sign-ins lack, the hosts the person approved for it, and how well
    ``engine`` keeps its page in. A version that waits comes before the one that runs."""

    from clio_agent.gact.views.containment import containment_of  # noqa: PLC0415
    from clio_agent.plugin_host._declared import declaration_of  # noqa: PLC0415
    from clio_agent.plugins.card import CardSetting, card, difference  # noqa: PLC0415
    from clio_agent.plugins.code import CodeHome, home_of  # noqa: PLC0415
    from clio_agent.plugins.declaration import RuntimeId, TabPart, ViewerPart  # noqa: PLC0415
    from clio_agent.plugins.own_access import can_confine  # noqa: PLC0415
    from clio_agent.plugins.sign_ins import sign_in_rows  # noqa: PLC0415
    from clio_agent.runtime.managed_runtimes import download_bytes  # noqa: PLC0415

    sizes = {RuntimeId(name.value): size for name, size in download_bytes().items()}
    confines = can_confine()
    running = {(row.marketplace, row.id): row for row in store.records() if store.trusted(row)}
    records = {
        (row.marketplace, row.id): row
        for row in (*store.records(), *store.pending())
        if wanted(row)
    }
    cards = []
    for record in records.values():
        declared = declaration_of(record)
        setting = CardSetting(
            pinned=home_of(record.marketplace, declared.requirements) is CodeHome.server,
            can_confine=confines,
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
        run_trust.end_with_run(app, run)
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


def _write(
    files: PersonalPlugins,
    name: str,
    texts: dict[str, str],
    session_id: str,
    variation_of: str,
    checked: Callable[[Path], None],
) -> tuple[Path, dict[str, Any]]:
    store = files.store
    files.refresh()  # what the person has there now
    with store.lock:
        where = _where(files, name)
        folder, version = authored.write(
            store.root,
            name,
            texts,
            session_id,
            variation_of=variation_of,
            taken_elsewhere=_taken_elsewhere(store, name),
            where=where,
            checked=checked,
        )
    return folder, version


def _finding(row: Diagnostic) -> dict[str, Any]:
    """A mistake as the model reads it: where, what, and what to write instead."""

    shown = {"file": row.file, "line": row.line, "problem": row.message, "fix": row.fix}
    return {key: value for key, value in shown.items() if value} | {"code": row.code}


def _no_mistake(folder: Path, name: str, service: PluginService) -> list[dict[str, Any]]:
    """Check the new version in ``folder``. It is read, and nothing of it runs.

    Returns:
        What deserves a look and stops nothing.

    Raises:
        authored.AuthoredError: ``check_failed``, with every mistake in ``findings``.
    """

    report = check(folder, service=service)
    rows = [*report.diagnostics, *(row for target in report.targets for row in target.diagnostics)]
    mistakes = [_finding(row) for row in rows if row.severity == "error"]
    ids = [target.id.partition("@")[0] for target in report.targets]
    if ids and ids != [name]:
        mistakes.append(
            {
                "file": CLASS_FILE,
                "problem": f"The plugin's id is {ids[0]!r}, and name is {name!r}.",
                "fix": f"Call make_plugin with name {ids[0]!r}, or rename the class: the id is the "
                f"class name in lowercase with hyphens, unless the class states id = {name!r}.",
                "code": "plugin_name_differs",
            }
        )
    if mistakes:
        raise authored.AuthoredError(
            "check_failed",
            "Nothing was saved. Correct each finding, then call make_plugin again with every "
            "file, the correct ones too.",
            findings=mistakes,
        )
    return [_finding(row) for row in rows if row.severity == "warning"]


def _where(files: PersonalPlugins, name: str) -> Path | None:
    """The person's file or folder that holds the plugin ``name`` now.

    Raises:
        authored.AuthoredError: ``name_taken_by_file``: a file of that name holds another one.
    """

    rows = [row for row in files.listed() if row.place is Place.personal]
    if (row := next((row for row in rows if row.plugin == name), None)) is not None:
        return row.path
    row = next((row for row in rows if name in (row.path.name, row.path.stem)), None)
    if row is None:
        return None
    if row.plugin != row.path.name:  # its id could be read
        raise authored.AuthoredError(
            "name_taken_by_file",
            f"{row.path.name} in My plugins holds the plugin {row.plugin!r}. Pick another name, "
            f"or write {row.plugin!r} to change that one",
        )
    return row.path  # a mistake keeps its id from being read: this is what is to be corrected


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


async def make_plugin(name: str, files: dict[str, str], variation_of: str = "") -> dict[str, Any]:
    from clio_agent.gact.flow_tools import _runtime  # noqa: PLC0415
    from clio_agent.gact.project_plugins import session_plugins  # noqa: PLC0415

    app, caller = _runtime()
    service = plugin_service(app)
    store = service.store
    refusal = await asyncio.to_thread(authored_trust.policy_refusal, Place.personal, name)
    if refusal is not None:
        return {"installed": False, **refusal}
    there = await asyncio.to_thread(session_plugins, app, caller.session_id)
    remarks: list[dict[str, Any]] = []

    def checked(folder: Path) -> None:
        remarks.extend(_no_mistake(folder, name, service))

    try:
        folder, version = await asyncio.to_thread(
            _write, there, name, files, caller.session_id, variation_of.strip(), checked
        )
    except authored.AuthoredError as exc:
        return {"installed": False, "reason": exc.reason, "error": str(exc), **exc.details}
    except (StoreError, OSError) as exc:
        reason = exc.code if isinstance(exc, StoreError) else "plugin_files_unreadable"
        return {"installed": False, "reason": reason, "error": str(exc)}

    def noticed() -> PluginFileRow | None:
        there.refresh()
        return next((row for row in there.listed() if row.path == folder), None)

    try:
        row = await asyncio.to_thread(noticed)
    except (StoreError, OSError) as exc:
        reason = exc.code if isinstance(exc, StoreError) else "plugin_files_unreadable"
        return {"installed": False, "reason": reason, "error": str(exc)}
    installed_changed(app)
    version_view = _version_view(version)
    record = None
    if row is not None:
        record = await asyncio.to_thread(authored_trust.find_record, app, row.ref)
    if row is None or record is None:
        await asyncio.to_thread(authored.put_back, store.root, name)
        problems = [_finding(problem) for problem in row.diagnostics] if row else []
        return {
            "installed": False,
            "reason": str(problems[0]["code"]) if problems else "plugin_not_read",
            "error": str(problems[0]["problem"]) if problems else f"{name} could not be read",
            "findings": problems,
            **version_view,
        }
    await asyncio.to_thread(authored.note_installed, store.root, name, record.executable_digest)
    review = await asyncio.to_thread(authored.review, folder)
    standing = await _standing(app, caller.session_id, record, row, name)
    return {
        "installed": True,
        "check": "passed",
        "plugin": record.id,
        "ref": row.ref,
        "marketplace": authored.PRIVATE_MARKETPLACE,
        **version_view,
        # Where the files are, so a reviewer reads them itself, not a retelling.
        "folder": str(folder),
        "files": sorted(files),
        "flows": [flow["id"] for flow in review["flows"]],
        "tools": [tool["name"] for tool in review["tools"]],
        "hooks": [hook["id"] for hook in review["hooks"]],
        "executable": bool(record.has_executable_parts),
        "warnings": remarks,
        **standing,
    }


#: What the model reads of each state, so that it says of the plugin what is so.
_STATE_MESSAGES = {
    PluginState.accepted: (
        "{plugin} is accepted. It is in effect from the next message, here and in "
        "{where}. In this turn its tools cannot be called and its tabs, hooks and skills are "
        "not there yet, so do not say that they are. CLIO's app opens a tab it adds by itself "
        "once this turn ends. It needs no offer_plugin."
    ),
    PluginState.accepted_here: (
        "{plugin} may run in this conversation, which is on bypass, and in no other: the "
        "person is asked before it applies there. {added}"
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
#: A plugin of text alone runs no code, so nothing waits: it is offered like any other.
_TEXT_ONLY = (
    "{plugin} has text only, so nothing of it waits for the person's trust. It is in no "
    "conversation yet: add it to this one with offer_plugin, or give it to a child with "
    "spawn_agent_task's plugins."
)


async def _standing(
    app: Any, session_id: str, record: Any, row: PluginFileRow, name: str
) -> dict[str, Any]:
    """Ask the person about the version just written, and say what became of it: ``state``
    (:class:`~.authored_trust.PluginState`), ``trusted``, ``message`` and their ``comment``."""

    store = plugin_service(app).store
    if row.waiting is None and row.running is not None:
        if not record.has_executable_parts and row.only_when_picked:
            message = _TEXT_ONLY.format(plugin=record.id)
            return {"state": PluginState.waiting.value, "trusted": True, "message": message}
        permit: dict[str, Any] = {"trusted": True, "state": PluginState.accepted.value}
    else:
        permit = await authored_trust.permit_plugin(
            app,
            session_id,
            record,
            tool="make_plugin",
            call={"name": name},
            where="your conversations",
        )
    state = PluginState(permit.get("state") or PluginState.accepted)
    picked = await asyncio.to_thread(store.only_when_picked, record.marketplace, record.id)
    added = ""
    if state is PluginState.accepted_here:
        added = await asyncio.to_thread(
            _add_here, app, session_id, f"{record.marketplace}/{record.id}"
        )
    said: dict[str, Any] = {
        key: permit[key] for key in ("reason", "comment", "error", "applies_to") if key in permit
    }
    comment = str(permit.get("comment") or "")
    message = _STATE_MESSAGES[state].format(
        plugin=record.id,
        where="the conversations that have it" if picked else "the person's other conversations",
        before="; the version from before goes on" if row.running else "",
        said=f"They said: {comment}. " if comment else "",
        error=str(permit.get("error") or "").rstrip("."),
        added=added,
    )
    return {
        "state": state.value,
        "trusted": bool(permit.get("trusted")),
        **said,
        "message": message,
    }


def _add_here(app: Any, session_id: str, ref: str) -> str:
    """Add what may run here to the conversation; what the model reads of it."""

    from clio_agent.gact.connector_follow import ConnectorAddError, add_plugins  # noqa: PLC0415

    if ref in session_delta(app, session_id).add:
        return "It is in effect from the next message; in this turn it is not there yet."
    try:
        add_plugins(app, session_id, [ref])
    except ConnectorAddError as exc:
        return f"It could not be added here ({exc.reason}): the main agent offers it."
    return "It is in effect from the next message; in this turn it is not there yet."


def _description() -> str:
    """What the model reads of the tool, with one whole plugin: the builder's own example."""

    example = "\n\n".join(
        f"{path}\n{text.strip()}" for path, text in example_files(Example.tab).items()
    )
    return (
        "Make a plugin of the person's own, or change one: a tab, a viewer for a file type, a "
        "tool, a behavior that asks or refuses, a command, a skill. A plugin is one plugin.py "
        "with a Plugin class that lists what it brings, and beside it the files the class names "
        "(views/*.html with their scripts and styles, skills/<name>/SKILL.md, Python modules). "
        "It is read, never run, before the person accepts it. A mistake comes back in findings "
        "with its file, line and fix, and nothing is saved: correct it and call again. Otherwise "
        "the person is asked on a card that says what the plugin can do; state says what they "
        "answered, and an accepted plugin is in effect from the next message.\n"
        "To change a plugin, read it with plugin_files and give every file it is to have. One "
        "of a marketplace is never edited: write a variation under a new name, with "
        "variation_of. The capture skill's references have the other parts.\n\n"
        f"A whole plugin, a tab whose page follows a data function:\n\n{example}"
    )


def build_make_plugin_tool() -> Any:
    from clio_agent.gact.builder.presentation import make_plugin_presentation  # noqa: PLC0415

    return self_gated(
        native_tool(
            make_plugin,
            name="make_plugin",
            domain="agents",
            title="Make plugin",
            desc=_description(),
            args={
                "name": {
                    "type": "string",
                    "description": "The plugin's id: the class name in lowercase with hyphens "
                    "(NotesTab is notes-tab), or the id the class states.",
                },
                "files": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": "Every file of the plugin: its path, such as plugin.py or "
                    "views/notes.html, mapped to its whole text. plugin.py is always there.",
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
