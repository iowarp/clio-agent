"""What the server lists about plugin pages, and what it answers when the app opens one.

The app's twin is gact-tui ``packages/core/src/v3/plugin-view-contract.ts``; both decode the
golden files in ``tests/fixtures/plugin_views/``. A row is read with ``decode`` and written
with ``encode``; every field is on the wire, so a missing one is a fault and not a default.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)
from pydantic_core import PydanticCustomError

from clio_agent.gact.views.protocol import (
    MAX_PROPOSAL_BYTES,
    MAX_PROPOSAL_FILES,
    FileName,
    FileTarget,
    OffRequest,
    PageCapability,
    ProposalState,
    Summary,
    ViewOffReason,
    ViewPlacement,
    WorkspacePath,
    read_model,
)
from clio_agent.plugins.network_hosts import HostPlace, check_host
from clio_agent.plugins.sign_ins import SignInRow

__all__ = [
    "VIEW_ACCESS_REQUESTED",
    "VIEW_ACCESS_SETTLED",
    "VIEW_HOST_REQUESTED",
    "VIEW_HOST_SETTLED",
    "VIEW_RELOAD",
    "Containment",
    "ConflictKeep",
    "EngineName",
    "NetworkHost",
    "OpenedFile",
    "PageTabRow",
    "PageSaved",
    "ProposalReview",
    "ProposedChange",
    "SaveOutcome",
    "SaveRequest",
    "TabPlacement",
    "ViewEngine",
    "ViewAccessAnswer",
    "ViewAccessRequested",
    "ViewAccessSettled",
    "ViewHostAnswer",
    "ViewHostRequested",
    "ViewHostSettled",
    "ViewOpening",
    "ViewOpeningRefusal",
    "ViewOpeningRequest",
    "ViewProposalRequest",
    "ViewReload",
    "ViewToolProgress",
    "ViewScope",
    "ViewerList",
    "ViewerOrigin",
    "ViewerRow",
    "requests_off",
]

#: Requests that act on a conversation or speak to its agent.
_AGENT_REQUESTS = ("clio/state", "clio/selection", "clio/draft", "clio/answer", "clio/listen")
#: Of those, what a tab of a new conversation has before its first message: there is no answer to
#: follow yet, and what the person says to the tab becomes that message.
_BEFORE_FIRST_MESSAGE = ("clio/answer", "clio/listen")
#: Requests about the file a viewer was opened on.
_FILE_REQUESTS = ("clio/file/propose", "clio/file/save", "clio/unsupported")
#: Of those, what writes it.
_EDIT_REQUESTS = ("clio/file/propose", "clio/file/save")
#: What needs CLIO, its agent or the person there: an exported conversation has none of them.
_LIVE_REQUESTS = (
    "tools/call",
    *_AGENT_REQUESTS,
    "clio/a2ui/action",
    "clio/file/propose",
    "clio/file/save",
    "clio/media",
)


class _Row(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    @classmethod
    def decode(cls, value: Any) -> Self:
        """Read a row from parsed JSON.

        Raises:
            ViewProtocolError: ``invalid_request`` or ``too_large``, naming the field.
        """
        return read_model(cls, cls.__name__, value)

    def encode(self) -> dict[str, Any]:
        """The row as the app reads it."""
        return self.model_dump(mode="json")


type ViewId = Annotated[str, Field(pattern=r"^[^/\s]+/[a-z0-9][a-z0-9-]{0,31}$")]
#: A file name with ``*`` and ``?``, matched against the name alone, ignoring case.
type FilePattern = Annotated[
    str, Field(min_length=1, max_length=100, pattern=r"^[^/\\\x00-\x1f]+$")
]
type Text = Annotated[str, Field(min_length=1)]


def _checked_host(entry: str) -> str:
    try:
        return check_host(entry)
    except ValueError as exc:
        raise PydanticCustomError("host_invalid", "{problem}", {"problem": str(exc)}) from exc


#: An exact host of the internet, the person's network or this computer, with ``:port`` when
#: the port is not a usual one (:mod:`clio_agent.plugins.network_hosts`).
type NetworkHost = Annotated[str, AfterValidator(_checked_host)]


class _ViewRow(_Row):
    """What a tab and a viewer share."""

    #: ``<plugin>/<view>``.
    id: ViewId
    plugin: Text
    #: The plugin's source; empty for one of the person's or the project's own.
    marketplace: str = ""
    #: The plugin's display name, shown on the frame around the page.
    plugin_title: str = ""
    view: Text
    #: In the language of the request.
    title: Annotated[str, Field(min_length=1, max_length=40)]
    #: The other languages the plugin declares, by BCP 47 tag.
    titles: dict[str, str] = {}
    icon: str = ""
    available: bool = True
    #: Why it cannot be opened now, with a sentence in ``detail``.
    reason: str = ""
    detail: str = ""


class TabPlacement(StrEnum):
    """Where a page that is no viewer shows: a conversation's tab, or the left bar."""

    tab = "tab"
    primary = "primary"


class PageTabRow(_ViewRow):
    """A plugin's tab or left-bar page that is a page of its own, not an A2UI resource."""

    #: Tells it from a row of :mod:`clio_agent.gact.plugin_tabs`, which names a server.
    content: Literal["page"] = "page"
    placement: TabPlacement
    #: The schemes of links that open it, at the place the rest of the address names.
    links: list[str] = []


class ViewerOrigin(StrEnum):
    """Where the plugin of a viewer comes from."""

    #: Ships with CLIO.
    builtin = "builtin"
    #: CLIO's pinned default marketplace.
    default_marketplace = "default_marketplace"
    #: Any other marketplace the person added.
    marketplace = "marketplace"
    #: My plugins.
    personal = "personal"
    #: This project's folder.
    project = "project"


class ViewerRow(_ViewRow):
    """One viewer of an installed and trusted plugin."""

    files: Annotated[list[FilePattern], Field(min_length=1)]
    companions: list[FilePattern] = []
    edits: bool = False
    origin: ViewerOrigin
    #: The viewer asks to be the default for its files; heeded only from CLIO's own origins.
    default: bool = False
    #: The person set the plugin to "Only when I pick it".
    only_when_picked: bool = False
    #: A project plugin's workspace; no other workspace offers it.
    workspace_id: str | None = None


class ViewerList(_Row):
    """The viewers of a workspace, with what the person picked for each file type."""

    viewers: list[ViewerRow]
    #: :func:`~clio_agent.gact.views.selection.file_type_key` to a viewer id, ``clio`` or
    #: ``text``.
    choices: dict[str, str] = {}


# -- the opening ---------------------------------------------------------------------------


class _Strict(_Row):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class WorkspaceFileSource(_Strict):
    """A file of the workspace, as it is now."""

    kind: Literal["workspace_file"]
    path: WorkspacePath


class ArtifactSource(_Strict):
    """One version of an artifact."""

    kind: Literal["artifact"]
    id: Text
    version: Annotated[int, Field(gt=0)]


class ResourceSource(_Strict):
    """A file the person attached."""

    kind: Literal["resource"]
    id: Text


type FileSource = Annotated[
    WorkspaceFileSource | ArtifactSource | ResourceSource, Field(discriminator="kind")
]


class EngineName(StrEnum):
    """The browser engine a view is shown in, as the app knows it."""

    #: Chrome, Edge and any other browser built on Chromium.
    chromium = "chromium"
    #: The desktop app on Windows.
    webview2 = "webview2"
    #: The desktop app on Linux, with the WebKit features that open connections on a page's
    #: behalf turned off. The app does not name it when it could not turn them off.
    webkitgtk = "webkitgtk"
    #: The desktop app on macOS.
    wkwebview = "wkwebview"
    firefox = "firefox"
    #: Safari, and every browser on an iPhone or iPad.
    safari = "safari"
    other = "other"


class ViewEngine(_Strict):
    """The engine an opening is for, which decides how well it is contained."""

    name: EngineName
    #: The engine's own version, empty when the app cannot tell.
    version: Annotated[str, Field(max_length=40, pattern=r"^([0-9]+(\.[0-9]+)*)?$")] = ""


class Containment(StrEnum):
    """What the engine keeps a page from doing (:mod:`clio_agent.gact.views.containment`)."""

    #: Requests, navigation, and connections by other means are closed, and this was proven.
    contained = "contained"
    #: Requests and navigation are closed. A page could still open a connection to a host
    #: its plugin did not declare, by a peer connection or a connection made ahead of time,
    #: and what it names or sends there leaves the computer.
    requests_only = "requests_only"


class ViewOpeningRequest(_Strict):
    """The body of ``POST /v1/workspaces/{workspace}/views/openings``."""

    engine: ViewEngine
    view: ViewId
    placement: ViewPlacement
    #: The conversation it is opened in; a left-bar page's own context session. Without one a
    #: viewer or a tab acts for the workspace (:attr:`ViewScope.workspace`).
    session_id: Text | None = None
    #: Exactly for a viewer.
    file: FileSource | None = None
    #: Nobody looks at it: the app has it draw once, to keep what it reads in an exported
    #: conversation. It acts on nothing and nobody is asked about it.
    for_export: bool = False

    @model_validator(mode="after")
    def _fits(self) -> ViewOpeningRequest:
        _check_file(self.placement, self.file)
        if self.placement is ViewPlacement.page and self.session_id is None:
            raise PydanticCustomError("session_missing", "a page needs a session_id")
        return self


def _check_file(placement: ViewPlacement, file: object | None) -> None:
    if (placement is ViewPlacement.viewer) != (file is not None):
        raise PydanticCustomError("file_mismatch", "a viewer, and only one, has a file")


class OpenedFile(_Row):
    """A file of an opening. ``version`` changes when its content does."""

    name: FileName
    media_type: str
    size: Annotated[int, Field(ge=0)]
    version: Text


class ViewScope(StrEnum):
    """Whose records and permissions an opening acts under."""

    #: In a conversation.
    conversation = "conversation"
    #: A left-bar page, in the context session CLIO keeps for it. No agent reads it.
    page = "page"
    #: No conversation: the plugin's records and data are the workspace's.
    workspace = "workspace"


class ViewOpening(_Row):
    """What the app gets back when it opens a view. It ends on close, when the plugin is
    turned off, or when the lease runs out."""

    #: Unguessable: who holds it can load the page and its assets, and nothing else.
    id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{22,128}$")]
    #: The outer document's address on this service.
    frame: str
    #: The app renews the opening within this time while the view is mounted.
    lease_seconds: Annotated[int, Field(gt=0)]
    #: How well the engine that asked keeps the page in.
    containment: Containment
    view: ViewId
    placement: ViewPlacement
    title: Text
    plugin_title: str
    #: The plugin version the page comes from; the app opens a newer one in its place
    #: once renewing says that this is not the current one.
    plugin_version: Text
    scope: ViewScope
    workspace_id: Text
    session_id: str | None
    file: OpenedFile | None
    companions: list[OpenedFile] = []
    #: The plugin's one list of hosts, for its pages and its worker alike.
    network: list[NetworkHost] = []
    #: The hosts the person approved for this plugin, apart from what it declares.
    approved: list[NetworkHost] = []
    #: What its page may use beyond sound and video: stated on its class, or allowed by the
    #: person (:mod:`clio_agent.gact.views.capabilities`).
    allowed: list[PageCapability] = []
    #: Requests answered with ``off``, for the page's ``ui/initialize``.
    off: list[OffRequest] = []

    @model_validator(mode="after")
    def _fits(self) -> ViewOpening:
        if self.frame != f"/v1/views/{self.id}/frame":
            raise PydanticCustomError("frame_mismatch", "frame is not this opening")
        if (self.scope is ViewScope.workspace) != (self.session_id is None):
            raise PydanticCustomError("scope_mismatch", "session_id does not fit the scope")
        _check_file(self.placement, self.file)
        return self


#: The type of the server events below, on ``GET /v1/events``.
VIEW_HOST_REQUESTED = "view.host.requested"
VIEW_HOST_SETTLED = "view.host.settled"
VIEW_ACCESS_REQUESTED = "view.access.requested"
VIEW_ACCESS_SETTLED = "view.access.settled"
VIEW_RELOAD = "view.reload"
VIEW_CHANGED = "view.changed"
VIEW_TOOL_PROGRESS = "view.tool.progress"


class ViewHostRequested(_Row):
    """A view tried what its plugin may not, and the app is to ask the person.

    A page tried a host the plugin did not declare. Or one of the plugin's data functions, which
    only read by themselves, tried one, or a ``method`` other than ``GET`` and ``HEAD``, or the
    person's ``sign_in`` at an address they did not connect. What applies is not empty.

    Sent for a view with no conversation; in one, the question is a permission request like
    any other. The answer goes to ``POST .../views/openings/{opening}/hosts``.
    """

    opening: Text
    plugin: Text
    plugin_title: str
    #: The view's title.
    title: Text
    host: NetworkHost
    #: Seen from the computer CLIO is shown on, which is where the page runs.
    place: HostPlace
    #: A yes does not help yet: CLIO is open over HTTPS, and a browser keeps such a page from
    #: a service on the network that has none. The question says so.
    needs_https: bool = False
    method: str = ""
    #: The connection whose sign-in it is, such as ``ndp``.
    sign_in: str = ""


class ViewHostSettled(_Row):
    """The question about ``host`` is over: answered here or by another app, or withdrawn."""

    opening: Text
    host: NetworkHost
    #: As in the question, to tell two about one host apart.
    method: str = ""
    sign_in: str = ""


class ViewHostAnswer(_Strict):
    """What the person answered."""

    host: NetworkHost
    #: As in the question.
    method: str = ""
    sign_in: str = ""
    #: Kept for the plugin, not for this view alone.
    allow: bool


class ViewAccessRequested(_Row):
    """The plugin of a view needs the person's word for what it may reach on this computer.

    With a ``file``, the open one names that file, which is outside the workspace, and the plugin
    is to read it. With a ``capability``, its page wants to use that, and the plugin does not list
    it. Without either the plugin has to start where nothing can confine it, and ``lacks`` says
    what is open: with no ``sandbox`` its code can read and change anything the person can, and
    go online anywhere; where only the ``network`` is open, it goes online past CLIO. A yes holds
    for both.
    With a ``sign_in``, a data function needs that and it is not there: the person gives a secret
    to ``PUT /v1/plugins/{marketplace}/{plugin}/sign-ins/{name}``, which answers the question, or
    signs in to the connection and then allows.

    Sent for a view with no conversation; in one it is a permission request, except for a sign-in,
    which is asked for above the view that needs it. The answer goes to
    ``POST .../views/openings/{opening}/access``. One question is open above a view at a time.
    """

    opening: Text
    plugin: Text
    plugin_title: str
    #: The view's title.
    title: Text
    #: The path of the file it is to read, on the computer the agent runs on.
    file: str = ""
    capability: PageCapability | Literal[""] = ""
    #: Where the plugin is from, which names its sign-ins and its page with ``plugin``.
    marketplace: str = ""
    sign_in: SignInRow | None = None
    lacks: Literal["", "sandbox", "network"] = ""


class ViewAccessSettled(_Row):
    """The question is over: answered here or by another app, or its view was closed."""

    opening: Text


class ViewAccessAnswer(_Strict):
    """What the person answered. A yes to a plugin's own access or to a capability is kept with
    their trust of it; one to a file holds in the workspace while the server runs."""

    allow: bool
    #: As in the question.
    file: str = ""
    capability: PageCapability | Literal[""] = ""
    #: The sign-in's name. Never its value: the plugin's sign-in route takes that.
    sign_in: str = ""


class ViewReload(_Row):
    """The app is to load the frame of this opening again: its policy has changed."""

    opening: Text
    #: As in :class:`ViewOpening`, now.
    approved: list[NetworkHost]
    allowed: list[PageCapability] = []


class ViewChanged(_Row):
    """Something the view shows is another now.

    Sent to the apps that are there and not kept: one that was away reads what its page
    follows again when it is back.
    """

    opening: Text
    #: The open file, when it or a companion changed; ``null`` when neither did.
    file: OpenedFile | None = None
    companions: list[OpenedFile] = []
    #: The followed data functions that read something which is another now, by the key the
    #: answer to their last read had (``X-Clio-Follow``). The app reads these again.
    follows: list[Text] = []


class ViewToolProgress(_Row):
    """How far a tool a page called is. Sent to the apps that are there and not kept."""

    opening: Text
    #: The id the app gave the call.
    call: Text
    progress: float
    total: float | None = None
    message: str | None = None


class ProposalFile(_Strict):
    """One file of a proposal, whose bytes come in a request of their own."""

    target: FileTarget
    size: Annotated[int, Field(ge=0, le=MAX_PROPOSAL_BYTES)]
    #: The version the page edited; ``null`` for a file it did not find.
    version: Text | None


class ViewProposalRequest(_Strict):
    """A page offers edited files. Nothing is written: the person is shown what would change."""

    summary: Summary
    files: Annotated[list[ProposalFile], Field(min_length=1, max_length=MAX_PROPOSAL_FILES)]


class ProposedChange(_Row):
    """What saving would do to one file."""

    name: FileName
    #: The bytes it would hold.
    size: Annotated[int, Field(ge=0)]
    #: What it holds now; ``null``: there is no such file, and Save makes it.
    size_now: Annotated[int, Field(ge=0)] | None
    #: From the file as it is now to the proposed one, for small text; empty for anything else.
    diff: str
    #: Its contents are those already.
    same: bool
    #: It is not the version the page edited any more: the person says which to keep.
    changed_since: bool
    #: What it holds now stays, as an earlier version. A file over the limit of kept versions
    #: is replaced for good.
    keeps_earlier: bool


class ProposalReview(_Row):
    """What the app shows beside Save, about the files as they are at that moment."""

    proposal: Text
    #: Names what was shown. A save of anything else is refused and shown again.
    review: Text
    summary: Text
    changes: Annotated[list[ProposedChange], Field(min_length=1)]


class ConflictKeep(StrEnum):
    """What the person keeps of a file that changed after the page read it. To keep the file as
    it is, the proposal is dropped."""

    #: The edited version takes the place of the file, which stays as an earlier version.
    mine = "mine"
    #: The file stays, and the edited version goes beside it under a name of its own.
    both = "both"


class SaveRequest(_Strict):
    """The person pressed Save."""

    review: Text
    keep: ConflictKeep | None


class SaveOutcome(_Row):
    """``saved``, or a ``conflict`` that is for the person."""

    state: Literal[ProposalState.saved, ProposalState.conflict]
    #: The files written, with their new versions.
    files: list[OpenedFile]
    #: What there is to decide, with a ``conflict``.
    conflict: ProposalReview | None
    #: What the person should know although it was saved, such as that no earlier version was
    #: kept.
    message: str

    @model_validator(mode="after")
    def _one_outcome(self) -> Self:
        if (self.state is ProposalState.conflict) != (self.conflict is not None):
            raise PydanticCustomError("save_outcome", "a conflict, and nothing else, has a review")
        return self


class PageSaved(_Row):
    """What a page's own save wrote, as ``PUT .../file`` answers it."""

    file: OpenedFile
    #: What the person should know of it all the same, such as a version that was not recorded.
    message: str


class ViewOpeningRefusal(StrEnum):
    """The error codes of the opening route."""

    #: The plugin is off, removed or not trusted.
    view_plugin_off = "view_plugin_off"
    #: The plugin has no such view for this placement.
    view_not_found = "view_not_found"
    #: The tab works in a conversation alone, and it was opened without one.
    view_needs_conversation = "view_needs_conversation"
    view_file_not_found = "view_file_not_found"
    #: The viewer's patterns do not match the file's name.
    view_file_not_matched = "view_file_not_matched"
    #: The page file is missing from the installed version.
    view_page_missing = "view_page_missing"
    #: The npm packages its plugin states are still being installed: ask again in a second. The
    #: error's ``details`` may have ``done`` and ``total``, in packages.
    view_packages_preparing = "view_packages_preparing"
    #: They could not be installed. Asking again tries again.
    view_packages_failed = "view_packages_failed"
    #: CLIO is open at an address no content policy can name, such as ``[::1]``.
    view_address_unsupported = "view_address_unsupported"


def requests_off(
    scope: ViewScope,
    placement: ViewPlacement,
    *,
    edits: bool,
    file_writable: bool,
    carried: bool = True,
    fixed: bool = False,
    for_export: bool = False,
) -> list[OffRequest]:
    """The requests an opening does not offer, for :attr:`ViewOpening.off`.

    Without a conversation there is nobody to tell and no permissions to act under, so what
    speaks to the agent is off, and so are the plugin's tools and A2UI actions unless the
    page has a context session of its own. Reading data and files, controls, memory, links
    and opening things in CLIO stay, and so does Save: the person presses it. A tab of a new
    conversation keeps two more before its first message: following the answer, and having
    CLIO listen, which makes that message of what the person says.

    Args:
        scope: Whose records and permissions the opening acts under.
        placement: Where the view shows.
        edits: Whether the viewer declares ``edits``.
        file_writable: Whether CLIO may write the open file, or what it is saved as.
        carried: Whether the conversation has the plugin. A viewer opens without that, and
            the plugin's tools and behaviors are then not the conversation's.
        fixed: Whether the open file is a version that was kept, or an attached file. Saving it
            makes another file or version, so a page cannot go on saving over it by itself.
        for_export: Whether it is shown for an exported conversation. What works only in CLIO
            is off, there and here alike, so the page draws once what it draws in the export.
    """
    if for_export:
        return [
            OffRequest(request=request, reason=ViewOffReason.saved_copy)
            for request in _LIVE_REQUESTS
        ]
    off: list[tuple[str, ViewOffReason]] = []
    unowned = ViewOffReason.no_conversation if scope is ViewScope.workspace else None
    if unowned is None and not carried:
        unowned = ViewOffReason.plugin_not_in_conversation
    if unowned is not None:
        off.append(("tools/call", unowned))
    if scope is not ViewScope.conversation:
        begins = scope is ViewScope.workspace and placement is ViewPlacement.tab
        off += [
            (request, ViewOffReason.no_conversation)
            for request in _AGENT_REQUESTS
            if not (begins and request in _BEFORE_FIRST_MESSAGE)
        ]
    if unowned is not None:
        off.append(("clio/a2ui/action", unowned))
    if placement is not ViewPlacement.viewer:
        off += [(request, ViewOffReason.no_file) for request in _FILE_REQUESTS]
    elif not edits:
        off += [(request, ViewOffReason.edits_not_declared) for request in _EDIT_REQUESTS]
    elif not file_writable:
        off += [(request, ViewOffReason.file_read_only) for request in _EDIT_REQUESTS]
    elif fixed:
        off.append(("clio/file/save", ViewOffReason.fixed_version))
    return [OffRequest(request=request, reason=reason) for request, reason in off]
