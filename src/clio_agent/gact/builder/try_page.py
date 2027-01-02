"""``try_plugin_page``: what a plugin's page looks like and says, before the person is asked.

The builder used to write a stand-in for the page library and a document for each plugin it made,
and still saw only half of how a page runs. This shows the version written last, accepted or not, in
CLIO's own browser as the app would show it (:mod:`clio_agent.gact.views.trial`), with a file of the
workspace or with data the model gives, and returns a picture with what the page told of itself and
what went wrong.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import secrets
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Literal

from fastapi import HTTPException

from clio_agent.gact.views.trial_run import HEIGHT, WIDTH, NotShown, show_page, told_lines
from clio_agent.runtime import trace
from clio_agent.tools.result_errors import ToolFailure

if TYPE_CHECKING:
    from clio_agent.gact.builder.source_folder import SourceFolder
    from clio_agent.gact.views.openings import OpenView
    from clio_agent.gact.views.trial import Step, Trial
    from clio_agent.plugins.declaration import TabPart, ViewerPart
    from clio_agent.plugins.records import PluginRecord

__all__ = ["build_try_plugin_page_tool"]

#: The bounds of the size that may be asked, in CSS pixels.
_BOUNDS = (240, 1600)
_MOST_STEPS = 12
_ACTIONS = ("click", "hover", "fill", "press")


@dataclass(frozen=True)
class _Asked:
    """One call, read."""

    plugin: str
    view: str
    file: str
    data: Mapping[str, Any]
    steps: tuple[Step, ...]
    themes: tuple[Literal["light", "dark"], ...]
    size: tuple[int, int]
    #: The files of a folder the agent wrote, in place of the version there is.
    source: SourceFolder | None = None


def _steps(rows: Sequence[Mapping[str, Any]]) -> tuple[Step, ...]:
    from clio_agent.gact.views.trial import Step  # noqa: PLC0415

    if len(rows) > _MOST_STEPS:
        raise NotShown("too_many_steps", f"At most {_MOST_STEPS} steps in one trial.")
    found = []
    for number, row in enumerate(rows, start=1):
        action, selector = row.get("action"), str(row.get("selector") or "")
        if action not in _ACTIONS or not selector:
            raise NotShown(
                "step_invalid",
                f"Step {number} needs an action ({', '.join(_ACTIONS)}) and the CSS selector of "
                "what it is done to.",
            )
        at = row.get("at")
        if at is not None and (len(at) != 2 or not all(0 <= float(it) <= 1 for it in at)):
            raise NotShown("step_invalid", f"Step {number}: at is [x, y], each from 0 to 1.")
        place = (float(at[0]), float(at[1])) if at is not None else None
        found.append(Step(action, selector, str(row.get("text") or ""), place))
    return tuple(found)


def _part(record: PluginRecord, name: str) -> TabPart | ViewerPart:
    """The view of a plugin that is meant."""

    from clio_agent.plugins.view_pages import declared_views  # noqa: PLC0415

    declared = declared_views(record)
    every: list[TabPart | ViewerPart] = [*declared.tabs, *declared.viewers]
    views = [part for part in every if part.page]
    if not views:
        raise NotShown("no_page", f"{record.id} has no tab or viewer with a page to try.")
    wanted = name.rpartition("/")[2]
    found = [part for part in views if not wanted or part.name == wanted]
    if len(found) != 1:
        names = ", ".join(part.name for part in views)
        raise NotShown("view_not_named", f"Say which view to try: {names}.")
    return found[0]


async def _version(
    app: Any, session_id: str, asked: _Asked, kept: Path
) -> tuple[PluginRecord, bool]:
    """The version that is tried, and whether it was accepted: that of the folder the agent wrote,
    read into ``kept``, or the one ``make_plugin`` wrote last."""

    from clio_agent.gact.plugin_questions import candidate  # noqa: PLC0415
    from clio_agent.gact.project_plugins import session_plugins  # noqa: PLC0415

    if asked.source is not None:
        return await asyncio.to_thread(_of_folder, app, asked.source, asked.plugin, kept), False
    plugins = await asyncio.to_thread(session_plugins, app, session_id)
    await asyncio.to_thread(plugins.refresh)
    rows = await asyncio.to_thread(plugins.listed)
    row = next((it for it in rows if it.plugin == asked.plugin), None)
    record = None
    if row is not None:
        record = await asyncio.to_thread(candidate, plugins, row.ref) if row.waiting else None
        record = record or row.running
    if row is None or record is None:
        raise NotShown(
            "plugin_not_found",
            f"There is no version of {asked.plugin!r} to try. Write it with make_plugin first, or "
            "give from_folder: one with a mistake is not saved.",
        )
    return record, row.running is not None and record.root == row.running.root


def _of_folder(app: Any, source: SourceFolder, name: str, kept: Path) -> PluginRecord:
    """The plugin in a folder the agent wrote, checked as ``make_plugin`` does and read as it would
    be saved. Nothing of it is saved."""

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.gact.builder.checked import finding, no_mistake  # noqa: PLC0415
    from clio_agent.gact.builder.source_folder import write_folder  # noqa: PLC0415
    from clio_agent.plugins.authored import PRIVATE_MARKETPLACE, AuthoredError  # noqa: PLC0415
    from clio_agent.plugins.personal_versions import read_file  # noqa: PLC0415

    folder = kept / (name or "plugin")
    write_folder(source, folder)
    try:
        no_mistake(folder, name, plugin_service(app), "Correct each finding in the folder's files.")
    except AuthoredError as exc:
        raise NotShown(exc.reason, str(exc), **exc.details) from exc
    reading = read_file(kept / "store", PRIVATE_MARKETPLACE, folder, lambda _plugin: ())
    if reading.record is None:
        rows = [finding(row) for row in reading.diagnostics]
        raise NotShown("plugin_not_read", "The plugin cannot be read.", findings=rows)
    return reading.record


async def _opened(app: Any, session_id: str, asked: _Asked, kept: Path) -> tuple[OpenView, bool]:
    """The view as an opening, which only this trial has, and whether its version was accepted."""

    from clio_agent.gact.views.contract import (  # noqa: PLC0415
        Containment,
        OpenedFile,
        ViewOpening,
        ViewScope,
        WorkspaceFileSource,
        requests_off,
    )
    from clio_agent.gact.views.openings import (  # noqa: PLC0415
        LEASE_SECONDS,
        OpenView,
        open_file,
    )
    from clio_agent.gact.views.page_packages import page_packages  # noqa: PLC0415
    from clio_agent.gact.views.page_source import PageSourceError, source_of  # noqa: PLC0415
    from clio_agent.gact.views.protocol import PageCapability, ViewPlacement  # noqa: PLC0415
    from clio_agent.plugins.declaration import ViewerPart  # noqa: PLC0415

    record, accepted = await _version(app, session_id, asked, kept)
    part = _part(record, asked.view)
    session = app.state.sessions.get(session_id)
    workspace = str(getattr(session, "workspace_id", "") or "")
    source = source_of(record, part, workspace, session_id)
    npm = None
    if source.npm_requirements:
        if not accepted:
            raise NotShown(
                "packages_not_accepted",
                f"{part.name} imports npm packages ({', '.join(source.npm_requirements)}). CLIO "
                "fetches and runs none before the person has accepted the plugin. Ask them to "
                "use it, then look at the page with look_at_view.",
            )
        try:
            npm = await asyncio.to_thread(page_packages, app, source, wait=True)
        except PageSourceError as exc:
            raise NotShown(exc.reason.value, str(exc)) from exc
    viewer = isinstance(part, ViewerPart)
    placement = (
        ViewPlacement.viewer
        if viewer
        else ViewPlacement.page
        if getattr(part, "navigation", False)
        else ViewPlacement.tab
    )
    if viewer != bool(asked.file):
        raise NotShown(
            "file_needed" if viewer else "file_not_taken",
            f"{part.name} is a viewer: name a file of the workspace it opens "
            f"({', '.join(source.files)})."
            if viewer
            else f"{part.name} is a tab, which opens no file. Leave file out.",
        )
    file: WorkspaceFileSource | None = None
    opened: OpenedFile | None = None
    companions: list[OpenedFile] = []
    writable = False
    if asked.file:
        path = await asyncio.to_thread(_in_workspace, app, workspace, asked.file)
        file = WorkspaceFileSource(kind="workspace_file", path=path)
        try:
            opened, companions, writable = await open_file(app, workspace, file, source)
        except PageSourceError as exc:
            raise NotShown(exc.reason.value, str(exc)) from exc
        except HTTPException as exc:
            raise NotShown("file_not_readable", f"CLIO does not show {asked.file}") from exc
    key = secrets.token_urlsafe(24)
    opening = ViewOpening(
        id=key,
        frame=f"/v1/views/{key}/frame",
        lease_seconds=LEASE_SECONDS,
        containment=Containment.contained,
        view=f"{record.id}/{part.name}",
        placement=placement,
        title=source.title,
        plugin_title=source.plugin_title,
        plugin_version=source.plugin_version,
        scope=ViewScope.conversation,
        workspace_id=workspace,
        session_id=session_id,
        file=opened,
        companions=companions,
        allowed=[PageCapability(one) for one in source.capabilities],
        off=requests_off(
            ViewScope.conversation, placement, edits=source.edits, file_writable=writable
        ),
    )
    return OpenView(opening, source, file, on_screen=False, npm=npm), accepted


def _in_workspace(app: Any, workspace_id: str, file: str) -> str:
    """A path as a page's file is named: from the workspace's folder."""

    from clio_agent.gact.artifacts.minting import _workspace_root  # noqa: PLC0415

    path = Path(file)
    root = _workspace_root(app, workspace_id)
    if path.is_absolute() and root is not None:
        if not path.resolve().is_relative_to(root.resolve()):
            raise NotShown("file_not_readable", f"{file} is outside the workspace.")
        return path.resolve().relative_to(root.resolve()).as_posix()
    return path.as_posix()


def _together(trials: Sequence[Trial]) -> tuple[bytes, tuple[int, int]]:
    """The pictures side by side, as one."""

    from PIL import Image  # noqa: PLC0415 - heavy

    pictures = [Image.open(io.BytesIO(trial.png)).convert("RGB") for trial in trials]
    gap = 12 if len(pictures) > 1 else 0
    width = sum(it.width for it in pictures) + gap * (len(pictures) - 1)
    whole = Image.new("RGB", (width, max(it.height for it in pictures)), (128, 128, 128))
    left = 0
    for picture in pictures:
        whole.paste(picture, (left, 0))
        left += picture.width + gap
    out = io.BytesIO()
    whole.save(out, "PNG")
    return out.getvalue(), whole.size


def _in_both(trials: Sequence[Trial], rows: str) -> list[str]:
    """Lines of the trials, once; those of one look alone say which."""

    held = [list(getattr(trial, rows)) for trial in trials]
    found: list[str] = []
    for trial, lines in zip(trials, held, strict=True):
        for line in lines:
            alone = len(trials) > 1 and not all(line in other for other in held)
            shown = f"{line} (only in the {trial.theme} look)" if alone else line
            if shown not in found:
                found.append(shown)
    return found


def _model_text(facts: Mapping[str, Any]) -> str:
    looks = " and, to its right, ".join(f"the {theme} look" for theme in facts["themes"])
    size = "x".join(str(side) for side in facts["size"])
    lines = [f"This image is {facts['title']}, {size} pixels, in {looks}."]
    return "\n".join([*lines, *told_lines(facts)])


def _failure(exc: NotShown) -> ToolFailure:
    said = str(exc)
    row = {"ok": False, "reason": exc.reason, "error": said, "text": said, **exc.details}
    return ToolFailure(row)


_DESCRIPTION = """\
See the page of a plugin you are making, before the person is asked about it.

It shows a tab or a viewer of the version make_plugin wrote last, accepted or not, or of the files
you have in a folder (``from_folder``), in CLIO's own browser as the app would, and gives you a picture in the light and the dark look, the page's
view.state lines, the errors of its scripts with file and line, and the files and hosts it asked
for and did not get. Use it in place of a page or a stand-in for the page library of your own.

A viewer needs ``file``, a real file of the workspace. Nothing of the plugin's Python runs before
the person accepted it: give what its data functions return in ``data``, by their names. A tool
a button calls is answered from there too, and never run. No host is reached. ``steps`` are taken
before the picture: point at a value, press a button, type."""


def _try(
    pictures: bool,
    plugin: str,
    view: str,
    file: str,
    data: Mapping[str, Any],
    steps: Sequence[Mapping[str, Any]],
    theme: str,
    size: tuple[int, int],
    from_folder: str,
) -> dict[str, Any]:
    """One call: read it, try the page, and say what came of it."""

    from clio_agent.gact.builder.source_folder import read_folder  # noqa: PLC0415
    from clio_agent.gact.builder.tools import _active  # noqa: PLC0415
    from clio_agent.plugins.authored import AuthoredError  # noqa: PLC0415

    app, session_id = _active()
    low, high = _BOUNDS
    try:
        if theme not in ("light", "dark", "both"):
            raise NotShown("theme_unknown", "theme is light, dark or both.")
        themes: tuple[Literal["light", "dark"], ...] = (
            ("light", "dark") if theme == "both" else ("light",) if theme == "light" else ("dark",)
        )
        asked = _Asked(
            plugin.strip(),
            view.strip(),
            file.strip(),
            data,
            _steps(steps),
            themes,
            (min(max(size[0], low), high), min(max(size[1], low), high)),
            read_folder(from_folder) if from_folder.strip() else None,
        )
        with TemporaryDirectory(prefix="clio-try-") as kept:
            view_shown, trials = show_page(
                app,
                lambda: _opened(app, session_id, asked, Path(kept).resolve()),
                answers=asked.data,
                steps=asked.steps,
                themes=themes,
                size=asked.size,
            )
    except AuthoredError as exc:
        return _failure(NotShown(exc.reason, str(exc), **exc.details))
    except NotShown as exc:
        return _failure(exc)
    return _shown(app, session_id, view_shown, trials, asked, pictures)


def _shown(
    app: Any,
    session_id: str,
    view: OpenView,
    trials: list[Trial],
    asked: _Asked,
    pictures: bool,
) -> dict[str, Any]:
    """The picture as the call's image, with what the page said; a model that takes no images gets
    the words, and the person the picture."""

    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415
        declare_structured_content,
    )
    from clio_agent.gact.mcp_app_look import keep_picture  # noqa: PLC0415
    from clio_agent.gact.model_media import deliver  # noqa: PLC0415
    from clio_agent.gact.view_image_tool import VIEW_IMAGE_DESCRIPTOR_TYPE  # noqa: PLC0415

    png, pixels = _together(trials)
    saved = keep_picture(
        app, session_id, png, f"trial_{uuid.uuid4().hex[:12]}", designation="plugin_page_trial"
    )
    errors, failed = _in_both(trials, "errors"), _in_both(trials, "failed")
    facts: dict[str, Any] = {
        "plugin": view.source.plugin[1],
        "view": view.opening.view,
        "title": f"{view.opening.title} of the plugin {view.opening.plugin_title}",
        "file": asked.file,
        "themes": list(asked.themes),
        "size": list(asked.size),
        "ready": all(trial.ready for trial in trials),
        "state": _in_both(trials, "state"),
        "errors": errors,
        "failed_requests": failed,
        "asked": _in_both(trials, "asked"),
        "text": trials[0].text,
    }
    trace.event(
        "PLUGINS",
        "plugin_page_tried view=%s ready=%s errors=%d failed=%d",
        view.opening.view,
        facts["ready"],
        len(errors),
        len(failed),
    )
    said = _model_text(facts)
    kept = {
        "sha256": hashlib.sha256(png).hexdigest(),
        **({"artifact_id": saved["artifact_id"]} if "artifact_id" in saved else {}),
        **facts,
    }
    if not pictures:
        return {"picture": "This model takes no images: judge the page by its words.", **kept}
    delivered = deliver(
        {
            **kept,
            "type": VIEW_IMAGE_DESCRIPTOR_TYPE,
            "path": saved["path"],
            "media_type": "image/png",
            "size_bytes": len(png),
            "snapshot": saved["snapshot"],
            "snapshot_sha256": saved["snapshot_sha256"],
            "pixels": list(pixels),
            "model_text": said,
        },
        tool="try_plugin_page",
    )
    declare_structured_content(delivered)
    return delivered


def build_try_plugin_page_tool(*, pictures: bool = True) -> Any:
    """Build the declared native tool. ``pictures``: the agent's model takes images."""

    from clio_agent.gact.agents.tool_instrumentation import native_tool  # noqa: PLC0415
    from clio_agent.gact.builder import presentation  # noqa: PLC0415

    def try_plugin_page(
        plugin: str = "",
        from_folder: str = "",
        view: str = "",
        file: str = "",
        data: dict[str, Any] | None = None,
        steps: list[dict[str, Any]] | None = None,
        theme: str = "both",
        width: int = WIDTH,
        height: int = HEIGHT,
    ) -> dict[str, Any]:
        size = (width, height)
        return _try(pictures, plugin, view, file, data or {}, steps or [], theme, size, from_folder)

    return native_tool(
        try_plugin_page,
        name="try_plugin_page",
        domain="agents",
        title="Try plugin page",
        desc=_DESCRIPTION,
        args={
            "plugin": {
                "type": "string",
                "default": "",
                "description": "The plugin's name, for the version make_plugin wrote last.",
            },
            "from_folder": {
                "type": "string",
                "default": "",
                "description": "In place of plugin: the folder you wrote its files to, in your "
                "scratch folder or the workspace. Nothing of it is saved.",
            },
            "view": {
                "type": "string",
                "default": "",
                "description": "The tab or viewer, when it has several.",
            },
            "file": {
                "type": "string",
                "default": "",
                "description": "For a viewer: a file of the workspace.",
            },
            "data": {
                "type": "object",
                "default": {},
                "description": "What the page's data functions and tools answer, by name: "
                '{"notes": ["The pump is loud"]}.',
            },
            "steps": {
                "type": "array",
                "default": [],
                "description": "What to do on the page before the picture, in order.",
                "items": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": list(_ACTIONS)},
                        "selector": {"type": "string", "description": "CSS, in the page."},
                        "text": {
                            "type": "string",
                            "description": "What to fill in, or the key to press.",
                        },
                        "at": {
                            "type": "array",
                            "items": {"type": "number"},
                            "description": "Where on it: [x, y] from 0 to 1, from its top left.",
                        },
                    },
                    "required": ["action", "selector"],
                },
            },
            "theme": {
                "type": "string",
                "enum": ["both", "light", "dark"],
                "default": "both",
                "description": "Both looks are one picture, light at the left.",
            },
            "width": {"type": "integer", "default": WIDTH, "description": "360 is a phone."},
            "height": {"type": "integer", "default": HEIGHT},
        },
        presentation=presentation.try_plugin_page,
        read_only=True,
    )
