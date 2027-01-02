"""One page of a plugin, shown by CLIO's own browser: before a person sees it, or behind them.

The page runs as it does in the app: in the two frames of :mod:`.frame_document`, with the headers
of :mod:`.policy`, and speaking :mod:`.protocol`, which refuses here what it refuses there. Where the
app would answer it, :class:`TrialHost` does. The browser is a short-lived one that reaches nothing
(:func:`clio_agent.gact.documents.browser_pdf.offline_browser`), and everything it asks for is
answered here: the outer document, the plugin's files and the page library.

It may be a version nobody accepted. Then nothing of its Python runs: a data function's answer, and
a tool's always, is the one the caller gives. A page being tried reaches no host, declared or not,
and changes nothing: what it would have opened, saved or put in the message box is written down.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import quote, unquote

from clio_agent.gact.views.frame_document import SCRIPT_SOURCE, STYLE_SOURCE, frame_document
from clio_agent.gact.views.look import theme_of
from clio_agent.gact.views.openings import OpenView
from clio_agent.gact.views.page_files import media_type
from clio_agent.gact.views.page_packages import document_with_imports, served_file, unresolved_note
from clio_agent.gact.views.policy import (
    frame_headers,
    page_address,
    page_headers,
    report_address,
)
from clio_agent.gact.views.protocol import (
    VIEW_METHODS,
    VIEW_PROTOCOL_VERSION,
    AllowParams,
    AllowResult,
    AnswerParams,
    AnswerResult,
    ContentBlock,
    ControlsParams,
    DataParams,
    DataResult,
    EnlargeParams,
    EnlargeResult,
    FileFacts,
    FileReadParams,
    FileReadResult,
    HostInfo,
    InitializeParams,
    InitializeResult,
    LinkResult,
    ListenAction,
    ListenOutcome,
    ListenParams,
    ListenResult,
    MediaParams,
    Nothing,
    OffRequest,
    ProposeResult,
    StateParams,
    ToolCallParams,
    ToolCallResult,
    UnsupportedParams,
    ViewContext,
    ViewError,
    ViewErrorReason,
    ViewIdentity,
    ViewMessage,
    ViewProtocolError,
    ViewSide,
    decode_message,
    encode_message,
    encode_result,
)

__all__ = ["Step", "Trial", "TrialHost", "try_page"]

#: ``.invalid`` is reserved: no resolver ever answers for it.
_SERVICE = "https://page.clio.invalid"
#: How long a page may take to say it has drawn, and one step to find what it names.
READY_S = 15.0
_STEP_MS = 5_000
#: After an error the page has this long to be ready all the same.
_AFTER_ERROR_S = 2.0
#: The page has this long to draw after it was ready, and after the last step.
_SETTLE_S = 0.6
#: The most of the page's text, and of its errors, that is told.
_TEXT_CHARS = 1_500
_MOST_ROWS = 20

#: The app's side of the outer frame: it passes each message to the server and back. Bytes travel
#: as the protocol writes them in JSON.
_HOST = """<!doctype html><html><head><meta charset="utf-8"><style>
html,body{margin:0;height:100%;overflow:hidden}iframe{display:block;border:0;width:100%;height:100%}
</style></head><body><script>
const opening = OPENING;
const pack = (v) => v instanceof ArrayBuffer
  ? { $bytes: btoa(Array.from(new Uint8Array(v), (b) => String.fromCharCode(b)).join('')) }
  : Array.isArray(v) ? v.map(pack)
  : v && typeof v === 'object' ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, pack(x)]))
  : v;
const unpack = (v) => Array.isArray(v) ? v.map(unpack)
  : v && typeof v === 'object'
    ? typeof v.$bytes === 'string' ? Uint8Array.from(atob(v.$bytes), (c) => c.charCodeAt(0)).buffer
    : Object.fromEntries(Object.entries(v).map(([k, x]) => [k, unpack(x)]))
  : v;
const frame = document.createElement('iframe');
addEventListener('message', async ({ source, data }) => {
  if (source !== frame.contentWindow || data?.opening !== opening) return;
  const answer = await window.clioAnswer(pack(data.message));
  if (answer) frame.contentWindow.postMessage({ opening, message: unpack(answer) }, '*');
});
frame.setAttribute('sandbox', 'allow-scripts');
frame.src = FRAME;
document.body.append(frame);
</script></body></html>"""


@dataclass(frozen=True)
class Step:
    """One thing a person would do on the page."""

    action: Literal["click", "hover", "fill", "press"]
    selector: str
    #: What is typed, or the key.
    text: str = ""
    #: Where on the element, from its left and top edge, each from 0 to 1; its middle without.
    at: tuple[float, float] | None = None


@dataclass
class Trial:
    """What came of it, in one theme."""

    theme: str
    png: bytes = b""
    #: It said that it has drawn (``view.ready()``).
    ready: bool = False
    #: What it last told the agent of itself (``view.state``).
    state: list[str] = field(default_factory=list)
    #: The words on it.
    text: str = ""
    #: What went wrong in its scripts, with the file and line, and what was refused to it.
    errors: list[str] = field(default_factory=list)
    #: The files and addresses it asked for and did not get.
    failed: list[str] = field(default_factory=list)
    #: What it asked of CLIO that is only written down: a link, a draft, a control in the frame.
    asked: list[str] = field(default_factory=list)

    def said(self, rows: list[str], line: str) -> None:
        """Keep a line, once, and not without end."""

        if line not in rows and len(rows) < _MOST_ROWS:
            rows.append(line[:600])


class TrialHost:
    """What answers a page in the place of the app."""

    def __init__(
        self,
        app: Any,
        view: OpenView,
        theme: Literal["light", "dark"],
        answers: Mapping[str, Any],
        *,
        runs: bool,
        looking: bool = False,
    ) -> None:
        """Answer the page of ``view``.

        Args:
            app: The app.
            view: What is shown.
            theme: The look.
            answers: What its data functions and tools give, by name.
            runs: The version was accepted, so a data function without an answer is run.
            looking: The caller only looks at it, and has nothing to answer with.
        """

        self._app, self._view, self._answers, self._runs = app, view, answers, runs
        self._looking = looking
        self.trial = Trial(theme)
        self._theme = theme_of(theme)
        #: The requests it waits for.
        self.open = 0
        self.ready = asyncio.Event()

    async def answer(self, value: Any) -> dict[str, Any] | None:
        """Answer one message of the page; ``None`` when it takes no answer."""

        held = value if isinstance(value, dict) else {}
        number = held.get("id")
        method = str(held.get("method") or "")
        self.open += 1
        try:
            message = decode_message(ViewSide.page, value)
            result = await self._result(message)
        except ViewProtocolError as exc:
            said = f"{exc} {exc.detail}".rstrip()
            self.trial.said(self.trial.errors, f"{method or 'a message'} was refused: {said}")
            if not isinstance(number, str | int):
                return None
            error = ViewError(reason=exc.reason, message=exc.message)
            return encode_message(ViewMessage(id=number, error=error))
        finally:
            self.open -= 1
        if message.id is None or result is None:
            return None
        return encode_message(ViewMessage(id=message.id, result=encode_result(result)))

    async def _result(self, message: ViewMessage) -> Any:
        params, trial = message.params, self.trial
        match params:
            case InitializeParams():
                if params.protocol_version != VIEW_PROTOCOL_VERSION:
                    raise ViewProtocolError(
                        ViewErrorReason.protocol_version_unsupported,
                        f"CLIO speaks version {VIEW_PROTOCOL_VERSION}.",
                    )
                return self._start()
            case DataParams():
                return await self._data(params)
            case ToolCallParams():
                return self._tool(params)
            case FileReadParams():
                return await self._file(params)
            case StateParams():
                trial.state = list(params.lines)
            case ControlsParams():
                shown = [row.label for row in params.buttons]
                shown += [row.label for row in params.modes]
                shown += [row.label for row in params.menu]
                shown += [row.text for row in params.facts]
                shown += [f"Export to {row.label}" for row in params.exports]
                trial.asked = [line for line in trial.asked if not line.startswith(_CONTROLS)]
                if shown:
                    trial.said(trial.asked, _CONTROLS + ", ".join(shown))
            case UnsupportedParams():
                trial.said(trial.errors, f"It says it cannot show this file: {params.message}")
            case EnlargeParams():
                trial.said(
                    trial.asked,
                    "Covers the conversation" if params.enlarged else "Goes back beside it",
                )
                return EnlargeResult(enlarged=params.enlarged)
            case AllowParams():
                may = params.capability in self._view.opening.allowed
                if not may:
                    word = params.capability.value
                    trial.said(
                        trial.asked,
                        f"Needs {word}, which the person is asked about: list "
                        f"Capability.{word} in capabilities on the class to have it on the card",
                    )
                return AllowResult(allowed=may)
            case AnswerParams():
                return AnswerResult()
            case ListenParams():
                trial.said(trial.asked, f"CLIO's dictation: {params.action.value}")
                return ListenResult(
                    outcome=ListenOutcome.nothing if params.action is ListenAction.start else None
                )
            case MediaParams():
                raise ViewProtocolError(
                    ViewErrorReason.unavailable,
                    f"There is no {params.kind.value} while a page is tried.",
                )
            case _ if message.method == "ui/notifications/initialized":
                self.ready.set()
            case _ if message.method in _NOTED and params is not None:
                said = json.dumps(encode_result(params), ensure_ascii=False)
                trial.said(trial.asked, f"{_NOTED[message.method]}: {said}"[:300])
            case _ if message.method == "clio/a2ui/action":
                raise ViewProtocolError(
                    ViewErrorReason.unavailable, "An action goes nowhere while a page is tried."
                )
        if message.method == "clio/link":
            return LinkResult(opened=False)
        if message.method == "clio/file/propose":
            return ProposeResult(proposal="trial")
        return Nothing() if VIEW_METHODS[message.method].result is Nothing else None

    def _start(self) -> InitializeResult:
        opening = self._view.opening
        plugin, _, name = opening.view.partition("/")

        def facts(file: Any) -> FileFacts:
            return FileFacts(
                name=file.name, mime_type=file.media_type, size=file.size, version=file.version
            )

        return InitializeResult(
            protocol_version=VIEW_PROTOCOL_VERSION,
            host_info=HostInfo(name="CLIO", version="trial"),
            host_context=ViewContext(
                theme=self._theme,
                locale="en-US",
                time_zone="UTC",
                view=ViewIdentity(
                    plugin=plugin, id=name, title=opening.title, placement=opening.placement
                ),
                file=facts(opening.file) if opening.file else None,
                companions=[facts(row) for row in opening.companions],
                allowed=opening.allowed,
            ),
            off=[OffRequest(request=row.request, reason=row.reason) for row in opening.off],
        )

    async def _data(self, asked: DataParams) -> DataResult:
        if asked.name in self._answers:
            return DataResult(value=self._answers[asked.name], revision=0)
        if not self._runs:
            raise ViewProtocolError(
                ViewErrorReason.unavailable,
                f"{asked.name} was not run: nothing of a plugin runs before the person accepted "
                f"it. Give its answer in data, as {{{asked.name!r}: ...}}.",
            )
        from clio_agent.gact.views.data import read_data  # noqa: PLC0415 - heavy

        body = {"args": asked.args}
        found = await read_data(self._app, self._view, asked.name, body, known="")
        content = bytes(found.body)
        if found.headers["X-Clio-Data"] == "value":
            return DataResult(value=json.loads(content), revision=0)
        kind = found.headers["X-Clio-Media-Type"]
        start, _, size = found.headers.get("X-Clio-Part", "").partition("/")
        part = {"start": int(start), **({"size": int(size)} if size != "*" else {})}
        return DataResult(data=content, mime_type=kind, revision=0, **(part if start else {}))

    def _tool(self, asked: ToolCallParams) -> ToolCallResult:
        if asked.name not in self._answers:
            give = f" Give its answer in data, as {{{asked.name!r}: ...}}."
            raise ViewProtocolError(
                ViewErrorReason.unavailable,
                f"{asked.name} was not run: a page that is only looked at changes nothing."
                f"{'' if self._looking else give}",
            )
        given = self._answers[asked.name]
        self.trial.said(
            self.trial.asked,
            f"Runs {asked.name}: {json.dumps(asked.arguments, ensure_ascii=False)}"[:300],
        )
        text = given if isinstance(given, str) else json.dumps(given, ensure_ascii=False)
        block = ContentBlock.model_validate({"type": "text", "text": text})
        if isinstance(given, dict):
            return ToolCallResult(content=[block], structured_content=given)
        return ToolCallResult(content=[block])

    async def _file(self, asked: FileReadParams) -> FileReadResult:
        from clio_agent.gact.views.file_reads import read_file  # noqa: PLC0415 - heavy

        found = await read_file(
            self._app,
            self._view,
            encode_result(asked.target),
            span=f"bytes={asked.start}-{asked.start + asked.length - 1}",
            version=asked.version or "",
        )
        return FileReadResult(
            data=bytes(found.body),
            size=int(found.headers["Content-Range"].rpartition("/")[2]),
            version=found.headers["ETag"].strip('"'),
            mime_type=found.headers["X-Clio-Media-Type"],
        )


_CONTROLS = "In CLIO's frame: "
#: What a page asks of the app that is only written down.
_NOTED = {
    "clio/selection": "Offers for the message",
    "clio/open": "Opens in CLIO",
    "clio/draft": "Writes in the message box",
    "clio/link": "Asks to open the address",
    "clio/file/propose": "Offers to save",
}


class _Served:
    """The address the browser is given, answered here."""

    def __init__(self, host: TrialHost, view: OpenView) -> None:
        self._host, self._view = host, view
        self.opening = view.opening.id
        self.page = page_address(_SERVICE, self.opening)
        self._report = report_address(_SERVICE, self.opening)

    def named(self, text: str) -> str:
        """A text of the browser's with the page's files by their own names."""

        return text.replace(self.page, "").replace(quote(self.page, safe=""), "")

    async def answer(self, route: Any) -> None:
        """Answer one request of the browser, or refuse it."""

        url = str(route.request.url)
        trial = self._host.trial
        if url == f"{_SERVICE}/":
            frame = json.dumps(f"{_SERVICE}{self._view.opening.frame}")
            body = _HOST.replace("OPENING", json.dumps(self.opening)).replace("FRAME", frame)
            await route.fulfill(body=body, content_type="text/html; charset=utf-8")
        elif url == f"{_SERVICE}{self._view.opening.frame}":
            body = frame_document(
                opening=self.opening,
                page=self.page + quote(self._view.source.entry),
                title=self._view.opening.title,
            )
            headers = frame_headers(
                self.page, report=self._report, script=SCRIPT_SOURCE, style=STYLE_SOURCE
            )
            await route.fulfill(
                body=body, headers={**headers, "Content-Type": "text/html; charset=utf-8"}
            )
        elif url == self._report:
            await route.fulfill(status=204)
        elif url.startswith(self.page):
            await self._file(route, unquote(url.removeprefix(self.page).partition("?")[0]))
        else:
            trial.said(trial.failed, f"{url}: {_NO_HOST}")
            await route.abort()

    async def _file(self, route: Any, path: str) -> None:
        found = served_file(self._view, path)
        if found is None:
            headers = page_headers(self.page, (), report=self._report)
            trial = self._host.trial
            trial.said(trial.failed, f"{path}: the plugin has no such file beside its page")
            await route.fulfill(status=404, body="Not found", headers=headers)
            return
        content = await asyncio.to_thread(found.read_bytes)
        content, imports = document_with_imports(self._view, path, content)
        headers = page_headers(self.page, (), report=self._report, imports=imports)
        await route.fulfill(body=content, headers={**headers, "Content-Type": media_type(found)})


_NO_HOST = "a page CLIO shows itself reaches no host"
#: An address in what the browser says of a request it blocked.
_BLOCKED = re.compile(r"(?:https?|wss?)://[^\s'\"]+")
#: A script that cannot be read at all: the browser gives its file and line to the page alone.
_UNREAD = """addEventListener('error', ({ error, message, filename, lineno }) => {
  if (error instanceof SyntaxError && filename) console.debug('clio-unread', filename, lineno, message);
}, true);"""


#: What the browser says that is no fault of the page: a file that is not there is among those that
#: failed, by name, and a newer directive of CLIO's own policy is unknown to some versions.
_NOT_THE_PAGE = ("Failed to load resource", "Unrecognized Content-Security-Policy directive")


async def try_page(
    browser: Any,
    host: TrialHost,
    view: OpenView,
    steps: Sequence[Step],
    size: tuple[int, int],
) -> Trial:
    """Show the page of ``view`` in ``browser``, take the steps, and say what is there then."""

    trial, served = host.trial, _Served(host, view)
    context = await browser.new_context(
        viewport={"width": size[0], "height": size[1]},
        color_scheme=trial.theme,
        service_workers="block",
        accept_downloads=False,
    )
    try:
        await context.route("**/*", served.answer)
        page = await context.new_page()
        page.set_default_timeout(_STEP_MS)
        await page.add_init_script(_UNREAD)

        async def answer(source: Any, value: Any) -> dict[str, Any] | None:
            # The browser gives it to every frame; the page itself speaks to the app's side only.
            return await host.answer(value) if source["frame"] == page.main_frame else None

        await page.expose_binding("clioAnswer", answer)

        def wrong(error: Any) -> None:
            shown = str(getattr(error, "stack", "") or error)
            if getattr(error, "name", "") == "SyntaxError" and served.page not in shown:
                return  # told with its line, by _UNREAD
            text = served.named("\n".join(shown.splitlines()[:3]))
            trial.said(trial.errors, text + unresolved_note(view, text))

        def console(line: Any) -> None:
            text = served.named(str(line.text))
            unread = text.split(" ", 3) if text.startswith("clio-unread ") else []
            if line.type == "debug" and len(unread) == 4:
                trial.said(trial.errors, f"{unread[1]}:{unread[2]}: {unread[3]}")
            if line.type != "error":
                return
            if any(known in text for known in _NOT_THE_PAGE):
                return
            place = served.named(str((line.location or {}).get("url") or ""))
            row = int((line.location or {}).get("lineNumber") or 0) + 1
            blocked = _BLOCKED.search(text) if "Content Security Policy" in text else None
            if blocked:
                trial.said(trial.failed, f"{blocked[0].rstrip('.')}: {_NO_HOST}, so it was blocked")
                return
            text += unresolved_note(view, text)
            at = f"{place}:{row}: " if place and place not in text else ""
            trial.said(trial.errors, f"{at}{text}")

        page.on("pageerror", wrong)
        page.on("console", console)
        await page.goto(f"{_SERVICE}/", wait_until="load", timeout=READY_S * 1000)
        trial.ready = await _ready(host)
        await _quiet(host)
        frame = next((f for f in page.frames if f.url.startswith(served.page)), None)
        for number, step in enumerate(steps if frame is not None else (), start=1):
            try:
                await _take(frame, step)
            except Exception as exc:  # noqa: BLE001 - said to who asked for the step
                why = str(exc).splitlines()[0]
                trial.said(
                    trial.errors, f"Step {number} ({step.action} {step.selector}) failed: {why}"
                )
                break
            await _quiet(host)
        trial.png = bytes(await page.screenshot(type="png"))
        if frame is not None:
            words = frame.evaluate("document.body ? document.body.innerText : ''")
            text = str(await asyncio.wait_for(words, _STEP_MS / 1000))
            trial.text = text.strip()[:_TEXT_CHARS]
        return trial
    finally:
        await context.close()


async def _ready(host: TrialHost) -> bool:
    """Wait until the page said that it has drawn. One with an error is not waited for long."""

    now = asyncio.get_running_loop().time
    until, wrong = now() + READY_S, False
    while not host.ready.is_set() and now() < until:
        if host.trial.errors and not wrong:
            wrong, until = True, min(until, now() + _AFTER_ERROR_S)
        await asyncio.sleep(0.05)
    return host.ready.is_set()


async def _quiet(host: TrialHost) -> None:
    """Wait until the page has its answers and has had time to draw them."""

    until = asyncio.get_running_loop().time() + READY_S
    await asyncio.sleep(_SETTLE_S)
    while host.open and asyncio.get_running_loop().time() < until:
        await asyncio.sleep(0.1)
        if not host.open:
            await asyncio.sleep(_SETTLE_S)


async def _take(frame: Any, step: Step) -> None:
    target = frame.locator(step.selector).first
    where: dict[str, Any] = {}
    if step.at is not None:
        box = await target.bounding_box()
        if box is not None:
            where = {"position": {"x": box["width"] * step.at[0], "y": box["height"] * step.at[1]}}
    if step.action == "click":
        await target.click(**where)
    elif step.action == "hover":
        await target.hover(**where)
    elif step.action == "fill":
        await target.fill(step.text)
    else:
        await target.press(step.text)
