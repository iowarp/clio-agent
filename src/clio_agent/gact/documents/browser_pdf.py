"""Print a Markdown or HTML file to PDF with the browser CLIO manages.

A short-lived Chromium loads the document from an address that exists nowhere and is answered
here: the document itself, and the pictures, styles, fonts and scripts it names in its own
workspace. Every other request is refused, and Chromium resolves no name and has no way out, so
printing a page never reaches the network and never reads a file the document did not name.
What was left out is returned, for whoever shows the PDF to say.

A Markdown file is drawn by the view kit's ``printMarkdown``: the rendering of the app's own
reading view, with its formulas, diagrams, tables, footnotes and coloured code. The kit travels
with this server, so what a person reads, what the export gives and what the agent looks at are
one rendering, and need no network. Only the kit's scripts run on that page, never one of the
document.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import html
import logging
import mimetypes
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from clio_agent.gact.documents.html_render import (
    HtmlRenderError,
    check_unsandboxed,
    launch_options,
)
from clio_agent.gact.documents.print_reads import ReadFile
from clio_agent.runtime.document_helper_contract import Omission, OmissionPlace
from clio_agent.runtime.document_stack.process import DocumentCancelled, stopped

__all__ = [
    "SUFFIXES",
    "TIME_LIMIT_S",
    "Printed",
    "converter_of",
    "names_files",
    "offline_browser",
    "print_pdf",
]

logger = logging.getLogger(__name__)

MARKDOWN = frozenset({".md", ".markdown"})
SUFFIXES = MARKDOWN | {".html", ".htm"}
_CONVERTER = "chromium"
#: What prints a Markdown file: the app's reading view draws it.
_MARKDOWN_CONVERTER = "chromium-reading-view"

#: The seconds one document may take, its scripts included.
TIME_LIMIT_S = 120.0
_SETTLE_MS = 300
#: No picture or script a document names is read when it is larger than this.
_LARGEST_COMPANION = 64 * 1024 * 1024

#: ``.invalid`` is reserved: no resolver ever answers for it.
_ORIGIN = "https://document.clio.invalid"
#: Nothing leaves this Chromium, whatever a script tries: the routes below answer its requests,
#: and what they do not see (a socket, a name looked up in advance) finds no name and no proxy.
_OFFLINE = [
    "--host-resolver-rules=MAP * ~NOTFOUND",
    "--proxy-server=http://127.0.0.1:9",
    "--proxy-bypass-list=<-loopback>",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--dns-prefetch-disable",
]
#: What a document may name, by Chromium's word for it, and what a person calls it.
_KINDS = {
    "image": "picture",
    "stylesheet": "style sheet",
    "font": "font",
    "script": "script",
    "media": "video or sound",
}

#: Where the page of a Markdown file has the view kit from: an address of its own, so that no
#: name in the document's folder is taken, and no script in it is one of the page.
_KIT = "https://kit.clio.invalid"
_KIT_TYPES = {".js": "text/javascript", ".css": "text/css"}
_MARKDOWN_POLICY = "; ".join(
    [
        "default-src 'none'",
        # The code's colours are WebAssembly.
        f"script-src {_KIT} 'wasm-unsafe-eval'",
        f"style-src {_KIT} 'unsafe-inline'",
        f"font-src {_KIT} data:",
        "img-src * data: blob:",
        "media-src *",
        "base-uri 'none'",
        "form-action 'none'",
    ]
)
_MARKDOWN_PAGE = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{_MARKDOWN_POLICY}"><title>{{title}}</title>
<link rel="stylesheet" href="{_KIT}/view-kit-markdown.css"></head><body></body></html>"""
#: Draws the document and answers, when all of it is drawn, with what could not be.
_DRAW_MARKDOWN = f"""async ({{content, theme}}) => {{
  const {{ printMarkdown }} = await import('{_KIT}/view-kit-markdown.js');
  return printMarkdown(document.body, content, {{ theme, locale: 'en' }});
}}"""


@dataclass(frozen=True)
class _Companion:
    """A file the page named, as it got it."""

    data: bytes
    media_type: str


@dataclass(frozen=True)
class Printed:
    """What a print left out, and the files it read beside the document."""

    omitted: tuple[Omission, ...] = ()
    read: tuple[ReadFile, ...] = ()


@dataclass
class _Document:
    """One document being printed: where it lies, and what was refused to it.

    Attributes:
        markup: Its HTML; for a Markdown file, the page it is drawn on.
        folder: The workspace it may name files of; its own folder outside a workspace.
        address: Its path in ``folder``, from which its links are read.
        markdown: The text of a Markdown file; ``None`` for HTML, which is printed as it is.
        refused: What it named and did not get, once each: the kind, the address, the reason.
        undrawn: What of it is shown as source, and why.
        read: What its print is made of beside it: the files it named, and for Markdown CLIO's.
    """

    markup: str
    folder: Path
    address: str
    markdown: str | None = None
    refused: dict[str, tuple[str, str]] = field(default_factory=dict)
    undrawn: list[tuple[str, str]] = field(default_factory=list)
    read: dict[Path, ReadFile] = field(default_factory=dict)

    @property
    def url(self) -> str:
        return f"{_ORIGIN}/{quote(self.address)}"

    async def answer(self, route: Any) -> None:
        """Answer one request of the page, or refuse it."""
        request = route.request
        if request.is_navigation_request() and request.url == self.url:
            await route.fulfill(body=self.markup, content_type="text/html; charset=utf-8")
            return
        if self.markdown is not None and request.url.startswith(f"{_KIT}/"):
            await _answer_kit(route)
            return
        kind = _KINDS.get(request.resource_type)
        found: _Companion | str = "a printed document only gets the files it names"
        if kind is not None:
            found = await asyncio.to_thread(self._companion, request.url)
        if isinstance(found, _Companion):
            await route.fulfill(body=found.data, content_type=found.media_type)
            return
        self.refused.setdefault(request.url, (kind or "connection", found))
        await route.abort()

    def _companion(self, url: str) -> _Companion | str:
        """The file an address of the page names, or why there is none."""
        from clio_agent.runtime import read_rules  # noqa: PLC0415

        parts = urlsplit(url)
        if f"{parts.scheme}://{parts.netloc}" != _ORIGIN:
            return "it is on the network, which a document is printed without"
        path = (self.folder / unquote(parts.path).lstrip("/")).resolve()
        if not path.is_relative_to(self.folder):
            return "it is outside the document's workspace"
        self.read.setdefault(path, ReadFile.at(path))
        if not path.is_file():
            return "there is no such file"
        if path.stat().st_size > _LARGEST_COMPANION:
            return "it is too large"
        if read_rules.read_decision(path, (self.folder,)).action != read_rules.ACTION_ALLOW:
            return "a read rule keeps CLIO from it"
        data = path.read_bytes()
        self.read[path] = ReadFile.at(path, data)
        return _Companion(data, mimetypes.guess_type(path.name)[0] or "application/octet-stream")

    def omitted(self) -> tuple[Omission, ...]:
        """What is missing from the PDF, for the person who reads it."""
        missing = [(kind, f"{_shown(url)}: {why}") for url, (kind, why) in self.refused.items()]
        drawn_as_source = [(kind, f"it is shown as source: {why}") for kind, why in self.undrawn]
        return tuple(
            Omission(kind, why, OmissionPlace.PAGE, ()) for kind, why in missing + drawn_as_source
        )


async def _answer_kit(route: Any) -> None:
    """Give the page a file of the view kit."""
    from clio_agent.gact.views.kit_files import KIT_FOLDER, kit_file  # noqa: PLC0415

    file = kit_file(KIT_FOLDER + urlsplit(route.request.url).path.lstrip("/"))
    if file is None:
        await route.abort()
        return
    await route.fulfill(
        path=file,
        content_type=_KIT_TYPES.get(file.suffix, "application/octet-stream"),
        # A module is only read from another address when that address allows it.
        headers={"Access-Control-Allow-Origin": "*"},
    )


def _renderer() -> dict[Path, ReadFile]:
    """The view kit's files that draw a document: another kit draws the same text another way.

    The script names what it loads by its content, so it stands for the rest.
    """
    from clio_agent.gact.views.kit_files import KIT_FOLDER, kit_file  # noqa: PLC0415

    names = ("view-kit-markdown.js", "view-kit-markdown.css")
    files = [file for name in names if (file := kit_file(f"{KIT_FOLDER}{name}")) is not None]
    return {file: ReadFile.at(file, file.read_bytes()) for file in files}


def _shown(url: str) -> str:
    named = unquote(url.removeprefix(f"{_ORIGIN}/"))
    return named if len(named) <= 200 else f"{named[:199]}…"


def converter_of(name: str) -> str:
    """What makes the PDF of the Markdown or HTML file ``name``."""
    markdown = Path(name).suffix.lower() in MARKDOWN
    return _MARKDOWN_CONVERTER if markdown else _CONVERTER


def names_files(name: str) -> bool:
    """Whether the document ``name`` has parts in other files, which its PDF shows too."""
    return Path(name).suffix.lower() in SUFFIXES


def print_pdf(
    source: Path,
    output: Path,
    *,
    original: Path | None = None,
    workspace: Path | None = None,
    then: Callable[[Any], Awaitable[None]] | None = None,
) -> Printed:
    """Print ``source`` to ``output`` and return what is missing from it and what it read.

    Args:
        source: The Markdown or HTML file, or a copy of it.
        output: The PDF to write.
        original: Where ``source`` was copied from: its pictures are beside that.
        workspace: The folder it may name files of; the document's own when not given.
        then: Given the browser's page once it is printed, to look at it some other way.

    Raises:
        HtmlRenderError: The browser could not start or the document could not be printed.
        DocumentCancelled: It was stopped.
    """
    place = (original or source).resolve()
    folder = (workspace or place.parent).resolve()
    if not place.is_relative_to(folder):
        folder = place.parent
    text = source.read_text(encoding="utf-8", errors="replace")
    markdown = source.suffix.lower() in MARKDOWN
    document = _Document(
        markup=_MARKDOWN_PAGE.format(title=html.escape(place.stem)) if markdown else text,
        folder=folder,
        address=place.relative_to(folder).as_posix(),
        markdown=text if markdown else None,
        read=_renderer() if markdown else {},
    )
    output.write_bytes(_in_own_thread(document, then=then))
    if document.refused or document.undrawn:
        logger.info(
            "printed without parts source=%s refused=%s undrawn=%s",
            place.name,
            document.refused,
            document.undrawn,
        )
    return Printed(document.omitted(), tuple(document.read.values()))


def _in_own_thread(document: _Document, *, then: Callable[[Any], Awaitable[None]] | None) -> bytes:
    """Run the browser on a loop of its own, whatever loop the caller is on."""
    from clio_agent.runtime.fresh_loop import run_in_new_loop  # noqa: PLC0415

    made: list[bytes] = []
    failed: list[BaseException] = []

    def work() -> None:
        try:
            made.append(run_in_new_loop(_watched(document, then=then)))
        except BaseException as exc:  # noqa: BLE001 - forwards: raised again by the caller
            failed.append(exc)

    thread = threading.Thread(
        target=contextvars.copy_context().run, args=(work,), name="clio-print-pdf", daemon=True
    )
    thread.start()
    thread.join()
    if failed:
        raise failed[0]
    return made[0]


async def _watched(document: _Document, *, then: Callable[[Any], Awaitable[None]] | None) -> bytes:
    """Print it, and end the browser when the person stops or the time is over."""
    task = asyncio.create_task(_print(document, then=then))
    ends = time.monotonic() + TIME_LIMIT_S
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=0.25)
            if stopped():
                raise DocumentCancelled("Printing the document was stopped")
            if not task.done() and time.monotonic() > ends:
                raise HtmlRenderError(
                    "timed_out",
                    f"Printing the document took longer than {TIME_LIMIT_S:.0f} seconds, so it "
                    "was stopped.",
                )
        return task.result()
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


async def _print(document: _Document, *, then: Callable[[Any], Awaitable[None]] | None) -> bytes:
    async with offline_browser() as browser:
        context = await browser.new_context(service_workers="block")
        await context.route("**/*", document.answer)
        page = await context.new_page()
        try:
            await page.goto(document.url, wait_until="load", timeout=TIME_LIMIT_S * 1000)
            if document.markdown is None:
                await page.wait_for_timeout(_SETTLE_MS)
            else:
                await _draw_markdown(page, document)
            pdf = bytes(
                await page.pdf(format="Letter", print_background=True, prefer_css_page_size=True)
            )
            if then is not None:
                await then(page)
            return pdf
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - forwards: a typed failure
            raise HtmlRenderError(
                "print_failed", f"The browser could not print the document: {str(exc)[-600:]}"
            ) from exc


async def _draw_markdown(page: Any, document: _Document) -> None:
    """Draw the document on its page, in the app's light look."""
    from clio_agent.gact.views.look import theme_of  # noqa: PLC0415

    theme = {"mode": "light", "variables": dict(theme_of("light").variables)}
    gaps = await page.evaluate(_DRAW_MARKDOWN, {"content": document.markdown, "theme": theme})
    document.undrawn.extend((str(gap["kind"]), str(gap["reason"])) for gap in gaps)


@contextlib.asynccontextmanager
async def offline_browser() -> AsyncIterator[Any]:
    """A short-lived Chromium of CLIO's that reaches nothing: what a page asks for is answered by a
    route of its caller, or not at all.

    Raises:
        HtmlRenderError: It could not be installed or started.
    """
    from playwright.async_api import async_playwright  # noqa: PLC0415 - lazy (install)

    from clio_agent.gact.browser import driver  # noqa: PLC0415
    from clio_agent.gact.browser.settings import BrowserError  # noqa: PLC0415

    try:
        await asyncio.to_thread(driver.ensure_node)
    except BrowserError as exc:
        raise HtmlRenderError(exc.reason, exc.message) from exc
    options = {**await asyncio.to_thread(launch_options), "args": _OFFLINE}
    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch(chromium_sandbox=True, **options)
        except Exception as exc:  # noqa: BLE001 - classified into a typed refusal
            check_unsandboxed(exc)
            browser = await pw.chromium.launch(chromium_sandbox=False, **options)
        try:
            yield browser
        finally:
            await browser.close()
