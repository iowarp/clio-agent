"""The question whether to use a plugin, as the app shows it: its card, at the moment of trust.

One payload serves every place that asks: a plugin CLIO just wrote, a file the person saved, a
project's file, a marketplace's plugin the agent wants to use. It is the ``input`` of an
ordinary permission request (``tool_call.input``), so the request is listed, answered, mirrored
to the conversation the person watches and kept as evidence like any other. An app that knows
the card draws :attr:`PluginQuestion.card` (or, for a change, only
:attr:`PluginQuestion.difference`); any other has the request's summary and
:attr:`PluginQuestion.text`, the same lines in English.

``docs/design/sdk/plugin-platform/contracts.md`` ("The question about a plugin") has the whole
contract, and ``tests/fixtures/plugin_card/question_*.json`` golden payloads.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict, Field

from clio_agent.gact.unread_packages import UnreadPackage
from clio_agent.gact.views.contract import Containment, ViewEngine
from clio_agent.gact.views.made_viewers import OpensFiles, OpensNow, offered
from clio_agent.plugins import authored
from clio_agent.plugins.applies_to import AppliesTo
from clio_agent.plugins.card import (
    Card,
    CardDifference,
    CardSetting,
    SignInLine,
    card,
    difference,
    sign_in_lines,
)
from clio_agent.plugins.card_text import card_text, difference_text
from clio_agent.plugins.declaration import PluginDeclaration, RuntimeId, TabPart, ViewerPart
from clio_agent.plugins.npm_card import BroughtNpm, brought_npm
from clio_agent.plugins.personal_state import Place
from clio_agent.plugins.sign_ins import SignInRow, sign_in_rows
from clio_agent.plugins.store import Approved, StoreError

if TYPE_CHECKING:
    from clio_agent.plugins.personal import PersonalPlugins, Waiting
    from clio_agent.plugins.records import PluginRecord
    from clio_agent.plugins.store import PluginStore


class TrustKind(StrEnum):
    """What a question about a plugin is asked for. The app tells it from others by this."""

    #: Using the plugin.
    add_plugin = "add_plugin"
    #: Running one of its flows, which uses it here.
    run_flow = "run_flow"


class AnswerId(StrEnum):
    """The buttons of the question."""

    accept = "accept"
    #: Accept, and apply later changes to its code and text without a question.
    keep_applying = "keep_applying"
    decline = "decline"


class ReviewState(StrEnum):
    """What became of "Have CLIO review it"."""

    running = "running"
    done = "done"
    failed = "failed"


class _Payload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class QuestionAnswer(_Payload):
    """One button, and the body it posts to ``/v1/permissions/{permission_id}``."""

    id: AnswerId
    action: Literal["allow", "deny"]
    input: dict[str, bool] | None = None


class ChangedFiles(_Payload):
    """The files of the plugin a version adds, removes or changes, by path."""

    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()


class PackageRow(_Payload):
    """One Python package, as it would be installed."""

    name: str
    version: str


class Problem(_Payload):
    """Why the last yes could not be carried out."""

    code: str
    message: str


class PluginReview(_Payload):
    """What the model says of the plugin's code. It is no answer: the person gives that."""

    state: ReviewState
    #: The model that reads the code, as ``provider/model``.
    model: str = ""
    #: When it was asked for, as an ISO time.
    started_at: str = ""
    #: The model's words, in Markdown, as far as they have arrived.
    text: str = ""
    #: Why it failed.
    error: str = ""
    #: The packages the plugin installs, whose code was not read.
    unread: tuple[UnreadPackage, ...] = ()


class PluginQuestion(_Payload):
    """Everything the card shows. It holds no secret and no text of the plugin's files."""

    trust_kind: TrustKind = TrustKind.add_plugin
    #: Names the question, for its own routes.
    question_id: str
    plugin: str
    marketplace: str
    ref: str
    #: The version its author states.
    version: str = ""
    #: The exact files asked about: what is accepted, and nothing else.
    version_id: str
    #: Names its files alone, so a version is known again once its packages were found.
    content: str
    #: Which of the two places its file is in; ``None``: it is a marketplace's.
    place: Place | None = None
    #: Its file, for one in a place.
    path: str = ""
    #: The workspace of a project's, which the routes of My plugins need; empty for others.
    workspace_id: str = ""
    #: Where it is used once the person accepts it, unless they choose another.
    applies_to: AppliesTo
    #: What they can choose, in order; empty: there is no choice. The answer has it as
    #: ``applies_to`` in its ``input``.
    applies_to_choices: tuple[AppliesTo, ...] = ()
    #: The choice CLIO proposes, because the person asked for it there: the app selects it, says
    #: so, and sends what the person chose. An answer that states no place is for
    #: :attr:`applies_to`: nothing is used more widely than an answer says. ``None``: no proposal.
    proposed: AppliesTo | None = None
    #: What it is wanted for, in words of CLIO's: ``this conversation``, ``a child``.
    where: str = ""
    author: str = ""
    authored_by_clio: bool = False

    #: ``None`` for a plugin of another host's format, which states nothing CLIO can show.
    card: Card | None = None
    #: What it changes of the version in use; ``None``: none is in use.
    difference: CardDifference | None = None
    code_changed: bool = True
    files: ChangedFiles = Field(default_factory=ChangedFiles)
    #: The files that can run code changed since a version the person trusted; ``None``: never.
    changed_since_trusted: tuple[str, ...] | None = None
    #: The packages it installs; empty until they are looked up, which accepting it does.
    packages: tuple[PackageRow, ...] = ()
    #: What this computer downloads for them; ``None``: not known.
    packages_bytes: int | None = None
    #: The npm packages it installs, with where from and how large; ``None``: none, or not known.
    npm: BroughtNpm | None = None
    #: Hosts the person approved for it before, apart from those the card names.
    approved_hosts: tuple[str, ...] = ()
    #: What its code that only reads may send (``POST api.example.org``), and where it may use
    #: a sign-in though nobody read its card (``ndp ndp.example.org``).
    approved_methods: tuple[str, ...] = ()
    approved_sign_ins: tuple[str, ...] = ()
    #: What its pages may use, beside what its class lists (``microphone``).
    approved_capabilities: tuple[str, ...] = ()
    #: Its sign-ins as the card's lines, and what each lacks now.
    sign_ins: tuple[SignInLine, ...] = ()
    sign_in_states: tuple[SignInRow, ...] = ()
    #: This computer can confine its code. Else it runs with the person's own access.
    can_confine: bool = False
    #: It has a page of its own.
    has_page: bool = False
    #: The types of file it has a new viewer for, when CLIO made it: a yes has it open those
    #: that are plain text now. For another the person is asked, and the answer has the types
    #: they ticked as ``opens`` in its ``input``.
    opens: tuple[OpensFiles, ...] = ()
    #: How well the asking app's engine keeps that page in; ``None``: no page, or the app did
    #: not say which engine it is (``GET .../questions/{id}?engine=&engine_version=``).
    containment: Containment | None = None

    answers: tuple[QuestionAnswer, ...]
    #: ``GET``: what the code does, read from the files; ``GET``: the text of what changed.
    review_url: str = ""
    changes_url: str = ""
    #: ``POST``: have CLIO read the code and say what it does. The question stays open.
    review_action: str
    review: PluginReview | None = None
    #: What went wrong when the person said yes, which is why it is asked again.
    problem: Problem | None = None
    #: The flow that was to run, and its file, for ``run_flow``.
    flow: str = ""
    file: str = ""
    #: The card, or the difference, in English, one line each.
    text: tuple[str, ...] = ()

    def encode(self) -> dict[str, Any]:
        """The permission request's ``input``."""

        return self.model_dump(mode="json")


def question_id() -> str:
    """A new question's id."""

    return f"plugq_{uuid.uuid4().hex[:12]}"


def content_of(record: PluginRecord) -> str:
    """Names the files of a version, whichever packages were found for it since."""

    return f"{record.executable_digest}:{record.text_digest}"


def placed_question(
    files: PersonalPlugins,
    waiting: Waiting,
    record: PluginRecord,
    *,
    workspace_id: str,
    where: str = "",
    propose: AppliesTo | None = None,
    **more: Any,
) -> PluginQuestion:
    """The question about a plugin file that waits.

    Args:
        files: The plugin files it is among.
        waiting: What waits, as :meth:`~clio_agent.plugins.personal.PersonalPlugins.waiting`.
        record: The version that waits.
        workspace_id: The workspace of the conversation that is asked.
        where: What it is wanted for.
        propose: Where CLIO proposes it is used. Left out where that is no choice here.
        more: Further fields of the question.
    """

    from clio_agent.gact.plugin_pages import PAGE_WORKSPACE  # noqa: PLC0415 - import cycle
    from clio_agent.plugins.personal import can_confine  # noqa: PLC0415
    from clio_agent.plugins.personal_versions import declaration_of  # noqa: PLC0415

    store, stated = files.store, declaration_of(record)
    written = files.changes(waiting.ref)
    by_clio = _by_clio(store, record)
    trusted = _trusted_digest(store, record)
    name = authored.record_name(record.marketplace, record.id)
    since = authored.changed_since(store.root, name, trusted) if by_clio else None
    workspace = workspace_id if waiting.place is Place.project else ""
    choices = tuple(
        to
        for to in waiting.choices
        # The workspace of conversations without a folder is no project of the person's.
        if to is not AppliesTo.workspace or workspace_id != PAGE_WORKSPACE
    )
    query = {"ref": waiting.ref, **({"workspace_id": workspace} if workspace else {})}
    return _question(
        store,
        record,
        stated,
        waiting.card,
        waiting.difference,
        version_id=waiting.version,
        place=waiting.place,
        path=str(waiting.path),
        opens=offered(files, waiting.ref),
        applies_to=waiting.applies_to,
        applies_to_choices=choices,
        proposed=propose if propose in choices else None,
        where=where,
        authored_by_clio=by_clio,
        author="Clio" if by_clio else (waiting.card.author if waiting.card else ""),
        code_changed=waiting.code_changed,
        files=ChangedFiles(
            added=written["added"], removed=written["removed"], changed=written["changed"]
        ),
        changed_since_trusted=since,
        packages=tuple(PackageRow(name=name, version=v) for name, v in waiting.packages),
        packages_bytes=_package_bytes(record),
        can_confine=can_confine(record.marketplace),
        review_url=f"/v1/plugins/{record.id}/review" if waiting.place is Place.personal else "",
        workspace_id=workspace,
        changes_url=f"/v1/plugins/mine/changes?{urlencode(query, safe='/')}",
        keep=waiting.can_keep_applying,
        **more,
    )


def market_question(
    store: PluginStore, record: PluginRecord, *, where: str = "", **more: Any
) -> PluginQuestion:
    """The question about a marketplace's plugin that is not trusted. It is trusted where it
    was asked for: a marketplace's plugin joins only the conversations it is added to."""

    from clio_agent.plugin_host._declared import declaration_of  # noqa: PLC0415
    from clio_agent.plugins.own_access import outside_containers  # noqa: PLC0415
    from clio_agent.plugins.personal import can_confine  # noqa: PLC0415
    from clio_agent.runtime.managed_runtimes import download_bytes  # noqa: PLC0415

    stated = declaration_of(record)
    confined = can_confine(record.marketplace)
    sizes = {RuntimeId(name.value): size for name, size in download_bytes().items()}
    setting = CardSetting(
        can_confine=confined, outside_containers=outside_containers, download_bytes=sizes
    )
    running = next(
        (
            row
            for row in store.every_installed_record()
            if (row.marketplace, row.id) == (record.marketplace, record.id) and store.trusted(row)
        ),
        None,
    )
    written = authored.changes(Path(running.root) if running else None, Path(record.root))
    return _question(
        store,
        record,
        stated,
        card(stated, setting),
        difference(declaration_of(running), stated, setting) if running else None,
        version_id=record.executable_digest,
        applies_to=AppliesTo.here,
        where=where,
        author=stated.author or record.marketplace,
        code_changed=running is None or running.executable_digest != record.executable_digest,
        files=ChangedFiles(
            added=written["added"], removed=written["removed"], changed=written["changed"]
        ),
        can_confine=confined,
        review_url=f"/v1/plugins/{record.marketplace}/review",
        keep=False,
        **more,
    )


def _question(
    store: PluginStore,
    record: PluginRecord,
    stated: PluginDeclaration | None,
    shown: Card | None,
    changed: CardDifference | None,
    *,
    keep: bool,
    **more: Any,
) -> PluginQuestion:
    qid = str(more.pop("question_id", "")) or question_id()
    pages = stated is not None and any(
        part.page for part in stated.parts if isinstance(part, TabPart | ViewerPart)
    )
    kept = {kind: store.approved(record.marketplace, record.id, kind) for kind in Approved}
    text = [] if shown is None else card_text(shown)
    if changed is not None:
        same = f"Its {'code' if more['code_changed'] else 'text'} changed. "
        text = difference_text(changed) or [f"{same}What it can do, by its card, is the same."]
    for row in more.get("opens", ()):
        if row.now is OpensNow.text:
            text.append(f"Opens your {row.file_type} files, in place of plain text")
    if approved := kept[Approved.host]:
        text.append(f"You let it reach {', '.join(approved)} before")
    if sends := kept[Approved.method]:
        text.append(f"You let it send {', '.join(sends)} before")
    if signs := [entry.partition(" ") for entry in kept[Approved.sign_in]]:
        named = ", ".join(f"your {name} sign-in at {host}" for name, _, host in signs)
        text.append(f"You let it use {named} before")
    if uses := kept[Approved.capability]:
        named = ", ".join(word.replace("_", " ") for word in uses)
        text.append(f"You let its pages use {named} before")
    npm = brought_npm(record, ask=True)
    if npm is not None:
        size = f", about {npm.size_bytes / 1e6:.0f} MB" if npm.size_bytes else ""
        text.append(f"Its npm packages: {len(npm.packages)}{size}, from {', '.join(npm.hosts)}")
    return PluginQuestion(
        question_id=qid,
        plugin=record.id,
        marketplace=record.marketplace,
        ref=f"{record.marketplace}/{record.id}",
        content=content_of(record),
        version=record.version,
        card=shown,
        difference=changed,
        approved_hosts=kept[Approved.host],
        approved_methods=kept[Approved.method],
        approved_sign_ins=kept[Approved.sign_in],
        approved_capabilities=kept[Approved.capability],
        sign_ins=sign_in_lines(stated) if stated else (),
        sign_in_states=sign_in_rows(record.marketplace, stated) if stated else (),
        has_page=pages,
        npm=npm,
        answers=answers(keep),
        review_action=f"/v1/plugins/questions/{qid}/review",
        text=tuple(text),
        **more,
    )


def answers(keep: bool) -> tuple[QuestionAnswer, ...]:
    """The buttons, in order. ``keep``: later changes may apply without a question."""

    found = [QuestionAnswer(id=AnswerId.accept, action="allow")]
    if keep:
        found.append(
            QuestionAnswer(id=AnswerId.keep_applying, action="allow", input={"keep_applying": True})
        )
    return (*found, QuestionAnswer(id=AnswerId.decline, action="deny"))


def wants_keeping(row: Mapping[str, Any]) -> bool:
    """Whether an answered request chose "Accept future edits too"."""

    return (row.get("resolution_input") or {}).get("keep_applying") is True


def chosen(question: PluginQuestion, row: Mapping[str, Any]) -> AppliesTo | None:
    """Where the person chose to have it apply as they answered; ``None``: they were not asked.

    Raises:
        StoreError: ``applies_to_not_offered``: the answer has another word.
    """

    if not question.applies_to_choices:
        return None
    said = (row.get("resolution_input") or {}).get("applies_to", question.applies_to)
    if said not in question.applies_to_choices:
        offered = ", ".join(question.applies_to_choices)
        raise StoreError("applies_to_not_offered", f"{said!r} is none of {offered}")
    return AppliesTo(said)


def seen_now(
    question: Mapping[str, Any],
    record: PluginRecord | None,
    engine: ViewEngine | None,
    store: PluginStore,
) -> dict[str, Any]:
    """An open question's payload for one app: what its sign-ins lack now, the hosts still
    approved, and how well that app's engine keeps the plugin's page in.

    Args:
        question: The payload, as it was asked.
        record: The version asked about, while it is there.
        engine: The app's engine, when it says which.
        store: Where the approved hosts are.
    """

    from clio_agent.gact.views.containment import containment_of  # noqa: PLC0415
    from clio_agent.plugin_host._declared import declaration_of  # noqa: PLC0415

    seen = dict(question)
    if record is not None:
        for kind in Approved:
            seen[kind.value] = list(store.approved(record.marketplace, record.id, kind))
    if engine is not None and seen.get("has_page"):
        seen["containment"] = containment_of(engine).value
    if record is not None and seen.get("sign_in_states"):
        rows = sign_in_rows(record.marketplace, declaration_of(record))
        seen["sign_in_states"] = [row.model_dump(mode="json") for row in rows]
    return seen


def _by_clio(store: PluginStore, record: PluginRecord) -> bool:
    if not authored.in_place(record.marketplace):
        return False
    name = authored.record_name(record.marketplace, record.id)
    return authored.authorship(store.root, name, Path(record.root)) is not None


def _trusted_digest(store: PluginStore, record: PluginRecord) -> str:
    entry = store.marketplaces().get(record.marketplace) or {}
    return str((entry.get("trusted_digests") or {}).get(record.id) or "")


def _package_bytes(record: PluginRecord) -> int | None:
    from clio_agent.plugins.environment_errors import PluginPackagesError  # noqa: PLC0415
    from clio_agent.plugins.environments import PluginEnvironments  # noqa: PLC0415
    from clio_agent.plugins.personal_versions import lock_of  # noqa: PLC0415

    lock = lock_of(Path(record.root))
    if lock is None or not lock.requirements:
        return None
    try:
        return PluginEnvironments().size(lock)
    except PluginPackagesError:
        return None  # the lock is of another kind of computer; accepting it says so


__all__ = [
    "AnswerId",
    "AppliesTo",
    "ChangedFiles",
    "PackageRow",
    "PluginQuestion",
    "PluginReview",
    "Problem",
    "QuestionAnswer",
    "ReviewState",
    "TrustKind",
    "answers",
    "chosen",
    "content_of",
    "market_question",
    "placed_question",
    "question_id",
    "seen_now",
    "wants_keeping",
]
