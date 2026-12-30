"""The types of file a viewer opens because the person asked CLIO for it.

A viewer CLIO made is there because the person wanted those files shown. So accepting its card
is their pick for it (rule 1 of :mod:`.selection`), for each type of file that would open as plain
text otherwise. Where a type has a viewer already, the card asks, and without their yes the new
one stays under **Open with**.

The pick is kept with the plugin (``opens`` of its place's record), not with the person's other
picks: it holds where the plugin applies, moves with it, and goes with it. :func:`with_made` puts it
among the picks a conversation reads, and :func:`release` gives it up when they pick another.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

from clio_agent.gact.views.contract import ViewerOrigin, ViewerRow
from clio_agent.gact.views.selection import file_type_key, matches_file_pattern
from clio_agent.gact.views.viewer_choices import viewer_choices
from clio_agent.plugins import authored, personal_state
from clio_agent.plugins.builtin_records import BUILTIN_MARKETPLACE
from clio_agent.plugins.records import PluginRecord
from clio_agent.plugins.view_pages import declared_views

if TYPE_CHECKING:
    from clio_agent.plugins.personal import PersonalPlugins
    from clio_agent.plugins.store import PluginStore

#: The types of file the app itself has a viewer for, beside plain text. The app's own rule is
#: ``clioViewerOf``; both are held to ``tests/fixtures/plugin_views/app-viewers.json``.
APP_FILE_TYPES = frozenset(
    ".3mf .avif .csv .diff .docx .gif .glb .gltf .h5 .hdf5 .he5 .htm .html .ipynb .jpeg .jpg "
    ".markdown .md .mermaid .mmd .nc .nc4 .nxs .obj .odp .ods .odt .patch .pdf .ply .png .pptx "
    ".step .stl .stp .svg .tex .webp .xlsx".split()
)


class OpensNow(StrEnum):
    """What opens a type of file before the plugin is there."""

    #: Nothing but plain text, or nothing at all.
    text = "text"
    #: The app's own viewer.
    clio = "clio"
    #: Another plugin's.
    plugin = "plugin"


class OpensFiles(BaseModel):
    """One type of file a new viewer is for, on the plugin's card."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``.scan``, or the whole name of a file without an extension.
    file_type: str
    view: str
    title: str = ""
    #: ``text``: a yes has the viewer open them. Else the person is asked, and it is unticked.
    now: OpensNow
    #: The other plugin's viewer, by its title.
    now_title: str = ""


def _type(pattern: str) -> str:
    """The type of file a pattern stands for: ``.scan`` for ``*.scan``. Empty for one such as
    ``run_*.txt``, whose viewer stays under **Open with**."""

    name = pattern.lower()
    kind = name.removeprefix("*") if name.startswith("*.") else name
    sample = f"a{kind}" if name.startswith("*.") else name
    return kind if not set(kind) & {"*", "?"} and file_type_key(sample) == kind else ""


def types_of(record: PluginRecord) -> list[str]:
    """The types of file the viewers of a plugin are for."""

    kinds = (_type(it) for part in declared_views(record).viewers for it in part.files)
    return list(dict.fromkeys(filter(None, kinds)))


def offered(files: PersonalPlugins, ref: str) -> tuple[OpensFiles, ...]:
    """The types of file the waiting version of a plugin has a viewer for and the version that
    runs has not; none for a plugin CLIO did not write."""

    market, _, plugin = ref.partition("/")
    state = files.store.view()
    entry = state["marketplaces"].get(market) or {}
    record = personal_state.candidate(state, entry, plugin) if entry.get("place") else None
    name = authored.record_name(market, plugin)
    if record is None or authored.authorship(files.store.root, name, Path(record.root)) is None:
        return ()
    runs = personal_state.running(state, entry, plugin)
    had = types_of(runs) if runs is not None else []
    rows: dict[str, OpensFiles] = {}
    for part in declared_views(record).viewers:
        for kind in map(_type, part.files):
            if kind and kind not in had and kind not in rows:
                now, title = _now(files, ref, kind)
                shown = part.title or part.name
                rows[kind] = OpensFiles(
                    file_type=kind, view=part.name, title=shown, now=now, now_title=title
                )
    return tuple(rows.values())


def _now(files: PersonalPlugins, ref: str, kind: str) -> tuple[OpensNow, str]:
    """What opens a type of file without the plugin, and its title when it is another's."""

    if kind in APP_FILE_TYPES:
        return OpensNow.clio, ""
    plugin = ref.partition("/")[2]
    sample = f"a{kind}" if kind.startswith(".") else kind
    picked = viewer_choices().get(kind, "")
    markets = files.store.view()["marketplaces"]
    made = {it for it in files.applied() if it != ref and kind in _kept(markets, it)}
    for record in files.store.records(files.project):
        if record.id == plugin or not files.store.trusted(record):
            continue
        ours = record.marketplace == BUILTIN_MARKETPLACE or (
            (markets.get(record.marketplace) or {}).get("default")
            and not files.store.only_when_picked(record.marketplace, record.id)
        )
        for part in declared_views(record).viewers:
            chosen = picked == f"{record.id}/{part.name}"
            if (ours or chosen or f"{record.marketplace}/{record.id}" in made) and any(
                matches_file_pattern(pattern, sample) for pattern in part.files
            ):
                return OpensNow.plugin, part.title or part.name
    return OpensNow.text, ""


def agreed(rows: Iterable[OpensFiles], answer: Mapping[str, Any] | None) -> list[OpensFiles]:
    """The types a yes has the viewer open: those that opened as text, and those the person
    ticked (``opens`` of the answer's ``input``, which names every one)."""

    said = (answer or {}).get("opens")
    wanted = set(said) if isinstance(said, list) else set()
    return [row for row in rows if row.now is OpensNow.text or row.file_type in wanted]


def keep(store: PluginStore, ref: str, rows: Collection[OpensFiles]) -> None:
    """Have a plugin's viewers open these types of file from now on, where it applies."""

    if not rows:
        return
    market, _, plugin = ref.partition("/")
    with store.changing() as state:
        entry = state["marketplaces"][market]
        kept = entry.setdefault("opens", {}).setdefault(plugin, {})
        for row in rows:
            kept[row.file_type] = {"view": row.view, "at": personal_state.now()}


def _kept(markets: Mapping[str, Any], ref: str) -> Mapping[str, Any]:
    market, _, plugin = ref.partition("/")
    held: Mapping[str, Any] = ((markets.get(market) or {}).get("opens") or {}).get(plugin) or {}
    return held


def opened_by(store: PluginStore, ref: str) -> list[str]:
    """The types of file the viewers of a plugin open by the person's yes to it."""

    return sorted(_kept(store.view()["marketplaces"], ref))


def with_made(
    store: PluginStore, refs: Mapping[str, str], viewers: Iterable[ViewerRow]
) -> dict[str, str]:
    """What the person picked for each type of file, the viewers CLIO made for them included.

    Args:
        store: The plugin store.
        refs: The reference of each plugin of ``viewers``, by id.
        viewers: The viewers there are for who asks. Of two that open one type, the one accepted
            last does.
    """

    markets = store.view()["marketplaces"]
    found: dict[str, tuple[str, str]] = {}
    for row in viewers:
        if row.origin not in (ViewerOrigin.personal, ViewerOrigin.project):
            continue
        for kind, held in _kept(markets, refs[row.plugin]).items():
            if held["view"] == row.view and held["at"] > found.get(kind, ("", ""))[0]:
                found[kind] = (held["at"], row.id)
    return {**viewer_choices(), **{kind: viewer for kind, (_at, viewer) in found.items()}}


def release(store: PluginStore, refs: Iterable[str], file_type: str) -> None:
    """The person picked another viewer for a type of file, or CLIO's own again: those of
    ``refs`` do not open it by themselves any more."""

    markets = store.view()["marketplaces"]
    if not any(file_type in _kept(markets, ref) for ref in refs):
        return
    with store.changing() as state:
        for ref in refs:
            market, _, plugin = ref.partition("/")
            entry = state["marketplaces"].get(market) or {}
            ((entry.get("opens") or {}).get(plugin) or {}).pop(file_type, None)


__all__ = [
    "APP_FILE_TYPES",
    "OpensFiles",
    "OpensNow",
    "agreed",
    "keep",
    "offered",
    "opened_by",
    "release",
    "types_of",
    "with_made",
]
