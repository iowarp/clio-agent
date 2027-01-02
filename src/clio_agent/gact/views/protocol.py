"""What a plugin's page and CLIO say to each other, as the server reads it.

JSON-RPC 2.0 in the MCP Apps message format, between a page in a sandboxed frame and the
app. The app's twin is gact-tui ``packages/core/src/v3/view-protocol.ts``; both decode the
golden files in ``tests/fixtures/plugin_views/``.

In the app a message carries bytes as buffers. Here a message is JSON, where bytes are
written ``{"$bytes": "<base64>"}``: the form of the golden files and of anything that keeps
a message. The app and the server never exchange file bytes that way: they travel as raw
HTTP bodies.

What a page sends is untrusted: an unknown method, an unknown field or a value over a limit
is refused with a :class:`ViewErrorReason`, never cut or ignored.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    ValidationError,
    model_validator,
)
from pydantic.alias_generators import to_camel
from pydantic_core import PydanticCustomError

from clio_agent.gact.file_views import MAX_STATE_LINE_CHARS, MAX_STATE_LINES
from clio_agent.gact.mcp_app_context import MAX_MODEL_CONTEXT_BYTES
from clio_agent.gact.mcp_app_look import MAX_SNAPSHOT_BASE64

__all__ = [
    "VIEW_METHODS",
    "VIEW_PROTOCOL_VERSION",
    "FileFacts",
    "MediaKind",
    "PageCapability",
    "ViewError",
    "ViewErrorReason",
    "ViewMessage",
    "ViewOffReason",
    "ViewPlacement",
    "ViewProtocolError",
    "ViewSide",
    "decode_message",
    "decode_result",
    "encode_message",
    "encode_result",
    "error_code",
    "read_model",
]

#: The version ``ui/initialize`` agrees on. A page that asks for another is refused.
VIEW_PROTOCOL_VERSION = "1"

#: A file's name, and a path, a locator or a reference (the limits of ``file_views``).
MAX_FILE_NAME_CHARS = 400
MAX_PATH_CHARS = 4096
#: One picture: what the app look route takes in base64.
MAX_LOOK_BYTES = MAX_SNAPSHOT_BASE64 * 3 // 4
#: A function's or tool's arguments, ``clio/memory``, an A2UI action.
MAX_JSON_BYTES = MAX_MODEL_CONTEXT_BYTES
#: One file read or data result: the most the desktop app carries in one response.
MAX_TRANSFER_BYTES = 64 * 1024 * 1024
MAX_CONTENTS_CHARS = 4_000_000
#: A draft, and what a selection says: as much as a full ``clio/state``.
MAX_TEXT_CHARS = MAX_STATE_LINES * MAX_STATE_LINE_CHARS
MAX_LABEL_CHARS = 80
MAX_CONTROLS = 32
MAX_PROPOSAL_FILES = 16
MAX_PROPOSAL_BYTES = 256 * 1024 * 1024
#: One picture of a camera, or one run of samples.
MAX_MEDIA_BYTES = 4 * 1024 * 1024


class ViewSide(StrEnum):
    """Who sends a message."""

    page = "page"
    clio = "clio"


class ViewErrorReason(StrEnum):
    """Why a request was refused or failed. The message beside it is for a person."""

    invalid_request = "invalid_request"
    unknown_method = "unknown_method"
    too_large = "too_large"
    #: The request came before ``ui/initialize`` was answered.
    not_initialized = "not_initialized"
    protocol_version_unsupported = "protocol_version_unsupported"
    #: This opening does not offer the request; ``off`` in the opening says why.
    off = "off"
    #: The plugin declares no such data function or tool.
    not_declared = "not_declared"
    #: No such file, companion, artifact, entry or export here.
    not_found = "not_found"
    #: The file is not the version the page read before.
    file_changed = "file_changed"
    #: The person, a rule or a behavior said no.
    refused = "refused"
    cancelled = "cancelled"
    timed_out = "timed_out"
    #: The plugin's own code failed; the message is the plugin's.
    plugin_failed = "plugin_failed"
    #: A data function tried to change something: that is for a tool, which the page calls.
    read_only = "read_only"
    #: The plugin's process ended while its code ran. The next request starts another.
    plugin_stopped = "plugin_stopped"
    #: The agent cannot be reached now.
    unavailable = "unavailable"
    #: The view was closed, its plugin turned off, or its lease ran out.
    view_closed = "view_closed"


class PageCapability(StrEnum):
    """What a page may use only when its plugin lists it or the person allowed it: the names of
    ``clio.host.FOR_PAGES``."""

    live_connections = "live_connections"
    microphone = "microphone"
    camera = "camera"
    answer = "answer"
    thinking = "thinking"
    send_messages = "send_messages"
    save_changes = "save_changes"


class MediaKind(StrEnum):
    """What CLIO opens for a page and passes on."""

    microphone = "microphone"
    camera = "camera"


class ViewPlacement(StrEnum):
    """A tab of a conversation, a plugin's own page in the left bar, or a file's viewer."""

    tab = "tab"
    page = "page"
    viewer = "viewer"


class ViewOffReason(StrEnum):
    """Why an opening does not offer a request."""

    #: No conversation: nobody to tell, and no permissions to act under.
    no_conversation = "no_conversation"
    #: The conversation does not have the plugin, so its tools are not there.
    plugin_not_in_conversation = "plugin_not_in_conversation"
    #: The view shows no file.
    no_file = "no_file"
    #: The viewer does not declare ``edits``.
    edits_not_declared = "edits_not_declared"
    #: A file CLIO may not write.
    file_read_only = "file_read_only"
    #: A version that was kept, or an attached file: a save makes another of it.
    fixed_version = "fixed_version"
    #: The page is shown in an exported conversation, or for one: it is a saved copy.
    saved_copy = "saved_copy"


class ViewProtocolError(ValueError):
    """A message this protocol refuses, with its typed reason.

    The message is for a person, whom the page may show it. ``detail`` is for the plugin's author:
    what in the plugin led to it, and what to do there.
    """

    def __init__(self, reason: ViewErrorReason, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.detail = detail


def error_code(reason: ViewErrorReason) -> int:
    """The JSON-RPC code ``reason`` travels with; the reason is what code reads."""
    if reason is ViewErrorReason.unknown_method:
        return -32601
    if reason in (ViewErrorReason.invalid_request, ViewErrorReason.too_large):
        return -32602
    return -32000


# -- values --------------------------------------------------------------------------------


def _too_large(limit: int) -> PydanticCustomError:
    return PydanticCustomError("too_large", "is over {limit} bytes", {"limit": limit})


def _reads_bytes(limit: int) -> BeforeValidator:
    def read(value: Any) -> bytes:
        if isinstance(value, bytes):
            data = value
        elif isinstance(value, Mapping) and set(value) == {"$bytes"}:
            try:
                data = base64.b64decode(value["$bytes"], validate=True)
            except (TypeError, ValueError) as exc:
                raise PydanticCustomError("bytes_invalid", "must be base64 bytes") from exc
        else:
            raise PydanticCustomError("bytes_invalid", "must be bytes")
        if len(data) > limit:
            raise _too_large(limit)
        return data

    return BeforeValidator(read)


def _write_bytes(value: bytes) -> dict[str, str]:
    return {"$bytes": base64.b64encode(value).decode("ascii")}


type TransferBytes = Annotated[
    bytes, _reads_bytes(MAX_TRANSFER_BYTES), PlainSerializer(_write_bytes)
]
type ProposalBytes = Annotated[
    bytes, _reads_bytes(MAX_PROPOSAL_BYTES), PlainSerializer(_write_bytes)
]
type LookBytes = Annotated[bytes, _reads_bytes(MAX_LOOK_BYTES), PlainSerializer(_write_bytes)]


def _json(limit: int) -> Callable[[Any], Any]:
    def check(value: Any) -> Any:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if len(text.encode("utf-8", "surrogatepass")) > limit:
            raise _too_large(limit)
        return value

    return check


type JsonSetting = Annotated[Any, AfterValidator(_json(MAX_JSON_BYTES))]
type JsonObject = Annotated[dict[str, Any], AfterValidator(_json(MAX_JSON_BYTES))]
type JsonResult = Annotated[Any, AfterValidator(_json(MAX_TRANSFER_BYTES))]
type RequestId = (
    Annotated[str, Field(min_length=1, max_length=80)] | Annotated[int, Field(strict=True, ge=0)]
)
type Label = Annotated[str, Field(min_length=1, max_length=MAX_LABEL_CHARS)]
type ControlId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
type Icon = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
type Reference = Annotated[str, Field(min_length=1, max_length=MAX_PATH_CHARS)]
type Text = Annotated[str, Field(min_length=1)]
type StateLines = Annotated[
    list[Annotated[str, Field(max_length=MAX_STATE_LINE_CHARS)]], Field(max_length=MAX_STATE_LINES)
]
#: What a proposal changes, in one sentence.
type Summary = Annotated[str, Field(min_length=1, max_length=MAX_STATE_LINE_CHARS)]
type Count = Annotated[int, Field(ge=0)]
type Positive = Annotated[int, Field(gt=0)]

_FILE_NAME = re.compile(r"(?!\.{1,2}\Z)[^/\\\x00-\x1f]+")
_WORKSPACE_PATH = re.compile(r"(?!/|[A-Za-z]:|(?:.*/)?\.\.(?:/|\Z))[^\\\x00-\x1f]+")
_LINK = re.compile(r"https?://[^\s/?#@]+(?:[/?#]\S*)?", re.IGNORECASE)


def _matching(pattern: re.Pattern[str], problem: str) -> AfterValidator:
    def check(value: str) -> str:
        if not pattern.fullmatch(value):
            raise PydanticCustomError("text_refused", "{problem}", {"problem": problem})
        return value

    return AfterValidator(check)


#: The name of a file beside the open one. Never a path: a page is not told where files are.
type FileName = Annotated[
    str,
    Field(min_length=1, max_length=MAX_FILE_NAME_CHARS),
    _matching(_FILE_NAME, "must be a file name, not a path"),
]
#: A place in the workspace, relative to its folder, with ``/`` between names.
type WorkspacePath = Annotated[
    str,
    Field(min_length=1, max_length=MAX_PATH_CHARS),
    _matching(_WORKSPACE_PATH, "must be a path inside the workspace"),
]


class _FromPage(BaseModel):
    """Written by a page: a field CLIO does not know is refused."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )


class _FromClio(BaseModel):
    """Written by CLIO: a field may be added within one protocol version."""

    model_config = ConfigDict(
        extra="ignore",
        frozen=True,
        strict=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )


class Nothing(_FromPage):
    """No fields: the answer that only says it was done."""


class OpenFile(_FromPage):
    """The file the viewer was opened on."""

    kind: Literal["open"]


class CompanionFile(_FromPage):
    """A file beside it that matches the viewer's ``companions``."""

    kind: Literal["companion"]
    name: FileName


class ArtifactFile(_FromPage):
    """An artifact in the opening's scope, by the reference a data function, a tool or an
    A2UI component gave: ``artifact:<id>`` or ``artifact://<workspace>/<name>@v3``."""

    kind: Literal["artifact"]
    uri: Annotated[str, Field(max_length=MAX_PATH_CHARS, pattern=r"^artifact:")]


type FileTarget = Annotated[OpenFile | CompanionFile | ArtifactFile, Field(discriminator="kind")]


class FileFacts(_FromClio):
    """A file as a page knows it. ``version`` changes when its content does."""

    name: FileName
    mime_type: str
    size: Count
    version: Text


# -- what a page asks ----------------------------------------------------------------------


class Theme(_FromClio):
    """CLIO's look: the MCP Apps style variables, and its own tokens as ``--clio-<token>``."""

    mode: Literal["light", "dark"]
    variables: dict[Annotated[str, Field(pattern=r"^--")], str]


class ViewIdentity(_FromClio):
    """The view the page is."""

    plugin: Text
    id: Text
    title: Text
    placement: ViewPlacement


class ViewContext(_FromClio):
    """What a page starts from."""

    theme: Theme
    #: The person's CLIO language and time zone, not the browser's.
    locale: Annotated[str, Field(min_length=2)]
    time_zone: Text
    view: ViewIdentity
    file: FileFacts | None = None
    companions: list[FileFacts] = []
    #: What to show first: a place in the file, or an entry of the tab.
    locator: Reference | None = None
    #: What the page last gave ``clio/memory``, after a reload.
    memory: JsonSetting = None
    #: What it last gave with ``everywhere``: the person's settings of this view on this device.
    settings: JsonSetting = None
    #: What the page may use beyond sound and video. The person may turn one off.
    allowed: list[PageCapability] = []
    #: The view covers the conversation too, by ``clio/enlarge`` or the person's own control.
    enlarged: bool = False


class HostInfo(_FromClio):
    name: str
    version: str


class OffRequest(_FromClio):
    """A request this opening refuses with ``off``."""

    request: str
    reason: ViewOffReason


class InitializeParams(_FromPage):
    protocol_version: Annotated[str, Field(min_length=1, max_length=40)]


class InitializeResult(_FromClio):
    protocol_version: str
    host_info: HostInfo
    host_context: ViewContext
    off: list[OffRequest]


class CancelledParams(_FromPage):
    """Ends what a request began: a running call, a follow, a proposal nobody has saved."""

    request_id: RequestId


class CallMeta(_FromPage):
    progress_token: RequestId


class DataParams(_FromPage):
    """One of the plugin's data functions; with ``follow``, its later results too. With a token,
    it is told how far CLIO is with what the function waits for, such as its plugin's packages."""

    name: Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")]
    args: JsonObject = {}
    follow: bool = False
    meta: Annotated[CallMeta | None, Field(alias="_meta")] = None


class _DataFields(_FromClio):
    value: JsonResult = None
    data: Annotated[TransferBytes | None, Field(alias="bytes")] = None
    mime_type: Text | None = None
    #: Of bytes that are a part of something larger: where they start, and its size.
    start: Count | None = None
    size: Count | None = None

    @property
    def _is_value(self) -> bool:
        return "value" in self.model_fields_set

    @property
    def _is_bytes(self) -> bool:
        return self.data is not None and self.mime_type is not None


class DataResult(_DataFields):
    """A value, or bytes with their media type, and how many results came before."""

    revision: Count

    @model_validator(mode="after")
    def _one_result(self) -> DataResult:
        if self._is_value == self._is_bytes:
            raise PydanticCustomError("data_result", "needs a value, or bytes with a mimeType")
        return self


class FileReadParams(_FromPage):
    """``length`` bytes from ``start``, fewer at the end of the file."""

    target: FileTarget
    start: Count
    length: Annotated[int, Field(gt=0, le=MAX_TRANSFER_BYTES)]
    #: Refused with ``file_changed`` when the file is no longer this version.
    version: Annotated[str, Field(min_length=1, max_length=200)] | None = None


class FileReadResult(_FromClio):
    data: Annotated[TransferBytes, Field(alias="bytes")]
    size: Count
    version: Text
    mime_type: str


class ProposedFile(_FromPage):
    target: FileTarget
    #: The version that was edited; without it, the one the page read last.
    version: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    data: Annotated[ProposalBytes, Field(alias="bytes")]


class ProposeParams(_FromPage):
    """Edited versions, offered to the person's Save."""

    files: Annotated[list[ProposedFile], Field(min_length=1, max_length=MAX_PROPOSAL_FILES)]
    #: One sentence for the person and the agent: what changed.
    summary: Summary

    @model_validator(mode="after")
    def _together(self) -> ProposeParams:
        if sum(len(file.data) for file in self.files) > MAX_PROPOSAL_BYTES:
            raise _too_large(MAX_PROPOSAL_BYTES)
        targets = [file.target for file in self.files]
        if any(target in targets[:index] for index, target in enumerate(targets)):
            raise PydanticCustomError("file_twice", "a file may be proposed once")
        return self


class ProposeResult(_FromClio):
    proposal: Text


class FileSaveParams(_FromPage):
    """The person's edits of one file, saved by the page itself (``save_changes``). It is written
    only while the file is still ``version``: for another, ``file_changed`` says so, and the page
    puts the edits into the newer one and saves again."""

    target: FileTarget
    #: The version that was edited; empty for a companion the page found none of.
    version: Annotated[str, Field(max_length=200)]
    data: Annotated[ProposalBytes, Field(alias="bytes")]
    #: One sentence for the agent: what changed.
    summary: Summary


class FileSaveResult(_FromClio):
    """The file as it is now: what the page edits next is this version."""

    file: FileFacts


class ToolCallParams(_FromPage):
    """One of the plugin's own tools; with a token, its progress is reported."""

    name: Annotated[str, Field(min_length=1, max_length=128)]
    arguments: JsonObject = {}
    meta: Annotated[CallMeta | None, Field(alias="_meta")] = None


class ContentBlock(BaseModel):
    """An MCP content block, kept as sent."""

    model_config = ConfigDict(extra="allow", frozen=True)

    type: str


class ToolCallResult(_FromClio):
    """``is_error`` is the tool's own failure, not a refusal."""

    content: list[ContentBlock]
    structured_content: dict[str, Any] | None = None
    is_error: bool | None = None


class Button(_FromPage):
    id: ControlId
    label: Label
    icon: Icon
    pressed: bool | None = None
    disabled: bool | None = None


class ModeOption(_FromPage):
    id: ControlId
    label: Label
    icon: Icon


class Modes(_FromPage):
    id: ControlId
    label: Label
    #: The option in use.
    value: ControlId
    options: Annotated[list[ModeOption], Field(min_length=1, max_length=MAX_CONTROLS)]


class MenuAction(_FromPage):
    id: ControlId
    label: Label
    icon: Icon | None = None
    checked: bool | None = None
    disabled: bool | None = None


class Fact(_FromPage):
    text: Label
    error: bool | None = None


class ExportFormat(_FromPage):
    id: ControlId
    label: Label
    description: Annotated[str, Field(max_length=MAX_STATE_LINE_CHARS)] | None = None


class ControlsParams(_FromPage):
    """What CLIO draws in the frame around the page. The whole set each time."""

    buttons: Annotated[list[Button], Field(max_length=MAX_CONTROLS)] = []
    modes: Annotated[list[Modes], Field(max_length=MAX_CONTROLS)] = []
    menu: Annotated[list[MenuAction], Field(max_length=MAX_CONTROLS)] = []
    facts: Annotated[list[Fact], Field(max_length=MAX_CONTROLS)] = []
    #: Formats for the frame's Export to; CLIO asks for the bytes with ``clio/export``.
    exports: Annotated[list[ExportFormat], Field(max_length=MAX_CONTROLS)] = []
    #: Whether Copy offers the contents; CLIO asks for them with ``clio/contents``.
    contents: bool = False
    title: Label | None = None
    #: The person's edits are not saved: CLIO says so, and asks before the view is closed.
    unsaved: bool = False

    @model_validator(mode="after")
    def _unique(self) -> ControlsParams:
        ids = [row.id for row in self.buttons]
        ids += [row.id for row in self.modes]
        ids += [row.id for row in self.menu]
        if len(set(ids)) != len(ids):
            raise PydanticCustomError("control_twice", "control ids must be unique")
        return self


class StateParams(_FromPage):
    """What is on screen, as lines the agent reads."""

    lines: StateLines


class Selection(_FromPage):
    label: Label
    #: Where it is in the file or tab, for ``clio/focus`` to return to.
    locator: Reference | None = None
    text: Annotated[str, Field(max_length=MAX_TEXT_CHARS)]


class SelectionParams(_FromPage):
    """What the person selected, offered as Add to message; ``None`` when nothing is."""

    selection: Selection | None


class MemoryParams(_FromPage):
    """View settings CLIO hands back after a reload."""

    value: JsonSetting
    #: For every file and conversation the view is opened with on this device, and kept there. It
    #: comes back as ``settings``. Else for this file or tab, while the app runs.
    everywhere: bool = False


type EntityId = Annotated[str, Field(min_length=1, max_length=400)]
type ConversationId = Annotated[str, Field(min_length=1, max_length=200)]


class OpenFileTarget(_FromPage):
    kind: Literal["file"]
    path: WorkspacePath
    locator: Reference | None = None
    line: Positive | None = None
    page: Positive | None = None


class OpenFolderTarget(_FromPage):
    kind: Literal["folder"]
    path: WorkspacePath


class OpenArtifactTarget(_FromPage):
    kind: Literal["artifact"]
    id: EntityId


class OpenConversationTarget(_FromPage):
    kind: Literal["conversation"]
    id: EntityId
    #: Open it where it made this call.
    call: EntityId | None = None


class OpenWorkTarget(_FromPage):
    kind: Literal["call", "run", "task", "question"]
    id: EntityId
    conversation: ConversationId | None = None


class OpenParams(_FromPage):
    """Something of CLIO's to open."""

    target: Annotated[
        OpenFileTarget
        | OpenFolderTarget
        | OpenArtifactTarget
        | OpenConversationTarget
        | OpenWorkTarget,
        Field(discriminator="kind"),
    ]


class DraftParams(_FromPage):
    """Text for the message box. Only the person sends it."""

    text: Annotated[str, Field(min_length=1, max_length=MAX_TEXT_CHARS)]


class LinkParams(_FromPage):
    """An address CLIO shows, and opens on the person's click."""

    url: Annotated[
        str,
        Field(max_length=MAX_PATH_CHARS),
        _matching(_LINK, "must be an http or https address"),
    ]


class LinkResult(_FromClio):
    opened: bool


class EnlargeParams(_FromPage):
    """Cover the conversation with the view, or go back beside it: the canvas's own control,
    which the person undoes with the same button or Escape."""

    enlarged: bool


class EnlargeResult(_FromClio):
    enlarged: bool


class AllowParams(_FromPage):
    """Something the page needs. The person is asked when nobody said that it may. A yes to
    ``live_connections`` loads the page again."""

    capability: PageCapability


class AllowResult(_FromClio):
    allowed: bool


class AnswerParams(_FromPage):
    """The agent's answer in the view's conversation, as it is written, and with ``thinking`` its
    visible thinking. Never what it asks of its tools, or what they return."""

    thinking: bool = False


class AnswerPart(_FromClio):
    """Text the agent wrote: all of a part after ``start``. One that starts before the end of
    what the page has takes its place, as when a behavior revised the answer."""

    id: Text
    kind: Literal["text", "thinking"]
    start: Count
    text: str


class AnswerNow(_FromClio):
    """The newest answer. ``ended``: it is whole, or was stopped."""

    id: Text
    parts: list[AnswerPart]
    ended: bool


class AnswerResult(_FromClio):
    """The newest answer as it is now; ``None``: the agent has not answered yet."""

    answer: AnswerNow | None = None


class ListenAction(StrEnum):
    """What a page asks of CLIO's own dictation."""

    #: Listen. Answered once it is over.
    start = "start"
    #: The person has said it: take the words.
    finish = "finish"
    #: Stop, and take nothing.
    discard = "discard"


class ListenParams(_FromPage):
    """CLIO's own dictation, for the person to talk in place of typing. The page never has the
    microphone or the words: they go in the message box, and are sent when the page may
    (``send_messages``). With ``until_pause``, it is over once they stop talking."""

    action: ListenAction = ListenAction.start
    until_pause: bool = True


class ListenOutcome(StrEnum):
    """What became of what the person said."""

    sent = "sent"
    #: It waits in the message box.
    drafted = "drafted"
    #: Nothing was heard.
    nothing = "nothing"
    #: The person or the page stopped it.
    discarded = "discarded"


class ListenResult(_FromClio):
    """``None`` for ``finish`` and ``discard``: the ``start`` request has the outcome."""

    outcome: ListenOutcome | None = None


class MediaParams(_FromPage):
    """The person's microphone or camera, which CLIO opens. What it gives follows as
    ``clio/media/data`` until the page cancels the request or ``clio/media/ended`` comes."""

    kind: MediaKind


class MediaResult(_FromClio):
    """What the data is: single-channel samples as 32-bit floats at ``rate`` a second, or JPEG
    pictures of this size."""

    mime_type: Text
    rate: Positive | None = None
    width: Positive | None = None
    height: Positive | None = None


class A2UIActionParams(_FromPage):
    """An action of an A2UI component the page shows. One meant for the agent becomes a
    draft: a page never sends a message."""

    catalog_id: Reference
    message: JsonObject


class A2UIActionResult(BaseModel):
    """The reply of an action on any surface, kept as sent."""

    model_config = ConfigDict(extra="allow", frozen=True)

    status: str


class UnsupportedParams(_FromPage):
    """The page cannot show this file: CLIO opens the next viewer that fits."""

    message: Annotated[str, Field(min_length=1, max_length=MAX_STATE_LINE_CHARS)]


# -- what CLIO says ------------------------------------------------------------------------


class HostContextChangedParams(_FromClio):
    theme: Theme | None = None
    locale: Annotated[str, Field(min_length=2)] | None = None
    time_zone: Text | None = None
    allowed: list[PageCapability] | None = None
    enlarged: bool | None = None


class ProgressParams(_FromClio):
    progress_token: RequestId
    progress: float
    total: float | None = None
    message: str | None = None


class ViewError(_FromClio):
    reason: ViewErrorReason
    message: str


class DataChangedParams(_DataFields):
    """A followed function's new result, or why following it ended."""

    request: RequestId
    revision: Count | None = None
    error: ViewError | None = None

    @model_validator(mode="after")
    def _one_outcome(self) -> DataChangedParams:
        result = self.revision is not None and self._is_value != self._is_bytes
        nothing = self.revision is None and not self._is_value and self.data is None
        if not (result and self.error is None) and not (nothing and self.error is not None):
            raise PydanticCustomError("data_changed", "needs a result with a revision, or an error")
        return self


class AnswerChangedParams(AnswerNow):
    """What was written since. Another ``id`` is a new answer."""

    request: RequestId


class MediaDataParams(_FromClio):
    """The next samples of a microphone, or the next picture of a camera."""

    request: RequestId
    bytes: Annotated[bytes, _reads_bytes(MAX_MEDIA_BYTES), PlainSerializer(_write_bytes)]


class MediaEndedParams(_FromClio):
    """The microphone or camera is off: the person turned it off, or it went."""

    request: RequestId


class FileChangedParams(_FromClio):
    """The open file and its companions, as they are now."""

    file: FileFacts
    companions: list[FileFacts]


class ProposalState(StrEnum):
    """What became of a proposal. A conflict waits for the person; the others end it."""

    conflict = "conflict"
    saved = "saved"
    discarded = "discarded"
    failed = "failed"


class ProposalParams(_FromClio):
    proposal: Text
    state: ProposalState
    #: The files written, with their new versions.
    files: list[FileFacts] = []
    message: str = ""


class ControlParams(_FromClio):
    """The person used a control; ``value`` is the option of a mode group."""

    id: ControlId
    value: ControlId | None = None


class FocusParams(_FromClio):
    """Something in CLIO links to an entry or a place of this view."""

    locator: Reference


class FocusResult(_FromPage):
    found: bool


class LookParams(_FromClio):
    """The longest side of the picture in pixels, and the screen's device pixel ratio."""

    max_side: Positive
    scale: Annotated[float, Field(gt=0)]


class LookGap(_FromPage):
    what: Label
    reason: Label
    count: Positive | None = None


class LookResult(_FromPage):
    """A PNG of what the page shows, its size on screen, and what it leaves out."""

    image: LookBytes
    width: Annotated[float, Field(gt=0)]
    height: Annotated[float, Field(gt=0)]
    scale: Annotated[float, Field(gt=0)]
    skipped: Annotated[list[LookGap], Field(max_length=MAX_STATE_LINES)] = []
    lines: StateLines = []


class ExportParams(_FromClio):
    id: ControlId


class ExportResult(_FromPage):
    name: FileName
    mime_type: Annotated[str, Field(min_length=1, max_length=200)]
    data: Annotated[ProposalBytes, Field(alias="bytes")]


class ContentsParams(_FromClio):
    """The person chose Copy."""


class ContentsResult(_FromPage):
    text: Annotated[str, Field(max_length=MAX_CONTENTS_CHARS)]


# -- methods and messages ------------------------------------------------------------------


@dataclass(frozen=True)
class ViewMethod:
    """One method: who sends it, what it carries, and what answers it (a notification has
    no result)."""

    sender: ViewSide
    params: type[BaseModel]
    result: type[BaseModel] | None = None


_PAGE, _CLIO = ViewSide.page, ViewSide.clio

#: Every message of the protocol, by method.
VIEW_METHODS: Mapping[str, ViewMethod] = {
    "ui/initialize": ViewMethod(_PAGE, InitializeParams, InitializeResult),
    "ui/notifications/initialized": ViewMethod(_PAGE, Nothing),
    "notifications/cancelled": ViewMethod(_PAGE, CancelledParams),
    "clio/data": ViewMethod(_PAGE, DataParams, DataResult),
    "clio/file/read": ViewMethod(_PAGE, FileReadParams, FileReadResult),
    "clio/file/propose": ViewMethod(_PAGE, ProposeParams, ProposeResult),
    "clio/file/save": ViewMethod(_PAGE, FileSaveParams, FileSaveResult),
    "tools/call": ViewMethod(_PAGE, ToolCallParams, ToolCallResult),
    "clio/controls": ViewMethod(_PAGE, ControlsParams, Nothing),
    "clio/state": ViewMethod(_PAGE, StateParams, Nothing),
    "clio/selection": ViewMethod(_PAGE, SelectionParams, Nothing),
    "clio/memory": ViewMethod(_PAGE, MemoryParams, Nothing),
    "clio/open": ViewMethod(_PAGE, OpenParams, Nothing),
    "clio/draft": ViewMethod(_PAGE, DraftParams, Nothing),
    "clio/link": ViewMethod(_PAGE, LinkParams, LinkResult),
    "clio/enlarge": ViewMethod(_PAGE, EnlargeParams, EnlargeResult),
    "clio/allow": ViewMethod(_PAGE, AllowParams, AllowResult),
    "clio/answer": ViewMethod(_PAGE, AnswerParams, AnswerResult),
    "clio/listen": ViewMethod(_PAGE, ListenParams, ListenResult),
    "clio/media": ViewMethod(_PAGE, MediaParams, MediaResult),
    "clio/a2ui/action": ViewMethod(_PAGE, A2UIActionParams, A2UIActionResult),
    "clio/unsupported": ViewMethod(_PAGE, UnsupportedParams, Nothing),
    # The person pressed Escape in the page: the keyboard goes back to CLIO.
    "clio/leave": ViewMethod(_PAGE, Nothing),
    "ui/notifications/host-context-changed": ViewMethod(_CLIO, HostContextChangedParams),
    "notifications/progress": ViewMethod(_CLIO, ProgressParams),
    "clio/data/changed": ViewMethod(_CLIO, DataChangedParams),
    "clio/answer/changed": ViewMethod(_CLIO, AnswerChangedParams),
    "clio/media/data": ViewMethod(_CLIO, MediaDataParams),
    "clio/media/ended": ViewMethod(_CLIO, MediaEndedParams),
    "clio/file/changed": ViewMethod(_CLIO, FileChangedParams),
    "clio/file/proposal": ViewMethod(_CLIO, ProposalParams),
    "clio/control": ViewMethod(_CLIO, ControlParams),
    "clio/focus": ViewMethod(_CLIO, FocusParams, FocusResult),
    "clio/look": ViewMethod(_CLIO, LookParams, LookResult),
    "clio/export": ViewMethod(_CLIO, ExportParams, ExportResult),
    "clio/contents": ViewMethod(_CLIO, ContentsParams, ContentsResult),
}


@dataclass(frozen=True)
class ViewMessage:
    """One decoded message: a request (``method`` and ``id``), a notification (``method``),
    a result to decode with :func:`decode_result`, or an ``error``."""

    method: str = ""
    id: str | int | None = None
    params: BaseModel | None = None
    result: Any = None
    error: ViewError | None = None


class _ErrorData(BaseModel):
    reason: ViewErrorReason


class _ErrorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: int
    message: str
    data: _ErrorData


class _Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    jsonrpc: Literal["2.0"]
    id: RequestId | None = None
    method: str | None = None
    params: Any = None
    result: Any = None
    error: _ErrorBody | None = None


#: The pydantic errors that only say a value is over its limit.
_SIZE_ERRORS = frozenset({"too_large", "too_long", "string_too_long", "less_than_equal"})


def _refusal(what: str, exc: ValidationError) -> ViewProtocolError:
    errors = exc.errors(include_url=False, include_input=False)
    oversized = all(error["type"] in _SIZE_ERRORS for error in errors)
    where = ".".join(str(part) for part in errors[0]["loc"])
    return ViewProtocolError(
        ViewErrorReason.too_large if oversized else ViewErrorReason.invalid_request,
        f"{what}: {where + ': ' if where else ''}{errors[0]['msg']}",
    )


def read_model[M: BaseModel](model: type[M], what: str, value: Any) -> M:
    """``value`` (parsed JSON) as ``model``.

    Raises:
        ViewProtocolError: ``too_large`` or ``invalid_request``, naming ``what`` and the field.
    """
    try:
        # From JSON text, so the names of an enum are read and "1" is not a number.
        return model.model_validate_json(json.dumps(value))
    except ValidationError as exc:
        raise _refusal(what, exc) from exc
    except (TypeError, ValueError) as exc:
        raise ViewProtocolError(ViewErrorReason.invalid_request, f"{what}: is not JSON") from exc


def decode_message(sender: ViewSide, value: Any) -> ViewMessage:
    """Decode one JSON message ``sender`` sent.

    Raises:
        ViewProtocolError: ``unknown_method``, ``too_large`` or ``invalid_request``.
    """
    envelope = read_model(_Envelope, "message", value)
    fields = envelope.model_fields_set
    answers = fields & {"result", "error"}
    invalid = ViewErrorReason.invalid_request
    if envelope.method is None:
        if envelope.id is None or len(answers) != 1:
            raise ViewProtocolError(invalid, "message: is no request, result or error")
        error = envelope.error
        if error is None:
            return ViewMessage(id=envelope.id, result=envelope.result)
        return ViewMessage(
            id=envelope.id, error=ViewError(reason=error.data.reason, message=error.message)
        )
    method = envelope.method
    if answers:
        raise ViewProtocolError(invalid, "message: is both a request and an answer")
    spec = VIEW_METHODS.get(method)
    if spec is None or spec.sender is not sender:
        raise ViewProtocolError(
            ViewErrorReason.unknown_method, f"{method}: is not a method the {sender} sends"
        )
    if (spec.result is None) != (envelope.id is None):
        problem = "takes no id" if spec.result is None else "needs an id"
        raise ViewProtocolError(invalid, f"{method}: {problem}")
    params = envelope.params if envelope.params is not None else {}
    return ViewMessage(method, envelope.id, params=read_model(spec.params, method, params))


def decode_result(method: str, value: Any) -> BaseModel:
    """Decode the result of a request.

    Raises:
        ViewProtocolError: ``too_large`` or ``invalid_request``.
        KeyError: ``method`` is no request of this protocol.
    """
    model = VIEW_METHODS[method].result
    if model is None:
        raise KeyError(method)
    return read_model(model, f"{method} result", value)


def encode_result(result: BaseModel) -> dict[str, Any]:
    """``result`` as JSON: the fields that were set, under their wire names."""
    return result.model_dump(mode="json", by_alias=True, exclude_unset=True)


def encode_message(message: ViewMessage) -> dict[str, Any]:
    """``message`` as a JSON-RPC message."""
    out: dict[str, Any] = {"jsonrpc": "2.0"}
    if message.id is not None:
        out["id"] = message.id
    if message.error is not None:
        reason = message.error.reason
        out["error"] = {
            "code": error_code(reason),
            "message": message.error.message,
            "data": {"reason": reason.value},
        }
    elif message.method:
        out["method"] = message.method
        out["params"] = encode_result(message.params) if message.params is not None else {}
    else:
        out["result"] = message.result
    return out
