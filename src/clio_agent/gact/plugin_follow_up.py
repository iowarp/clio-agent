"""CLIO's follow-up fix to a plugin the person accepted a moment ago, taken under that yes.

The person said yes to a card, not to every character behind it. While the turn in which they did
still runs, nothing of the plugin has been used yet, and CLIO may find a mistake in it. A version it
writes then is taken without a second card, if all of this holds:

* the version that runs is the one they accepted in this turn, or one taken so since;
* what the card says (what it sees, changes, reaches, installs and shows) is the same, and so are
  the packages it would install;
* a change to its Python runs confined. Where this computer cannot confine it, only its pages,
  which the browser confines, and its text are taken so.

Anything else is asked about, with what is different. Each one taken is on the plugin's record of who
wrote it (``accepted`` of its version, with ``with_version``), and its tool's result says so. The
person can go back to the version before it like to any (**Undo**).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.gact.context import active_turn_id
from clio_agent.gact.trust_question import content_of
from clio_agent.plugins import authored

if TYPE_CHECKING:
    from clio_agent.plugins.personal import PersonalPlugins, PluginFileRow
    from clio_agent.plugins.records import PluginRecord

__all__ = ["note_yes", "take"]


def note_yes(files: PersonalPlugins, record: PluginRecord, session_id: str) -> None:
    """The person accepted ``record`` in the turn that runs now: keep that with the version."""

    if not (turn := active_turn_id()):
        return
    name = authored.record_name(record.marketplace, record.id)
    authored.note_accepted(
        files.store.root, name, turn=turn, session_id=session_id, content=content_of(record)
    )


def _covering(files: PersonalPlugins, row: PluginFileRow, session_id: str) -> int:
    """The version whose card the person said yes to in this turn, when it covers the one that
    waits; 0: none does."""

    waiting, running, turn = row.waiting, row.running, active_turn_id()
    if waiting is None or running is None or not turn or waiting.set_aside:
        return 0
    if waiting.difference is None or not waiting.difference.empty or waiting.packages_changed:
        return 0
    name = authored.record_name(running.marketplace, running.id)
    record = authored.history(files.store.root, name)
    if record is None or len(record["versions"]) < 2:
        return 0
    before = record["versions"][-2]
    yes = before.get("accepted") or {}
    if (yes.get("turn"), yes.get("session_id")) != (turn, session_id):
        return 0
    if yes.get("content") != content_of(running):
        return 0
    if not waiting.can_keep_applying:  # its Python has the person's own access
        written = files.changes(row.ref)
        touched = (*written["added"], *written["removed"], *written["changed"])
        if any(Path(path).suffix not in _PAGES for path in touched):
            return 0
    return int(yes.get("with_version") or before["version"])


#: What runs in the page's frame, or not at all.
_PAGES = frozenset({".html", ".css", ".js", ".mjs", ".md", ".svg", ".png", ".json", ".txt"})


def take(app: Any, session_id: str, files: PersonalPlugins, row: PluginFileRow) -> int:
    """Have the version that waits run under the yes the person gave in this turn.

    Returns:
        The version they said yes to; 0 when this one has to be asked about.

    Raises:
        StoreError: As :meth:`~clio_agent.plugins.personal.PersonalPlugins.accept`.
    """

    from clio_agent.gact.plugin_authoring import installed_changed  # noqa: PLC0415

    version = _covering(files, row, session_id)
    if not version or row.waiting is None:
        return 0
    record = files.accept(row.ref, row.waiting.version)
    name = authored.record_name(record.marketplace, record.id)
    authored.note_accepted(
        files.store.root,
        name,
        turn=active_turn_id(),
        session_id=session_id,
        content=content_of(record),
        with_version=version,
    )
    installed_changed(app)
    return version
