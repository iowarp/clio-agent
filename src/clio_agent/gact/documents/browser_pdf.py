"""Print a Markdown or HTML file to PDF with the browser CLIO manages.

A short-lived Chromium loads the document from an address that exists nowhere and is answered
here: the document itself, and the pictures, styles, fonts and scripts it names in its own
workspace. Every other request is refused, and Chromium resolves no name and has no way out, so
printing a page never reaches the network and never reads a file the document did not name.
What was left out is returned, for whoever shows the PDF to say.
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
from clio_agent.runtime.document_helper_contract import Omission, OmissionPlace
from clio_agent.runtime.document_stack.process import DocumentCancelled, stopped

__all__ = ["CONVERTER", "SUFFIXES", "TIME_LIMIT_S", "offline_browser", "print_pdf"]

logger = logging.getLogger(__name__)

MARKDOWN = frozenset({".md", ".markdown"})
SUFFIXES = MARKDOWN | {".html", ".htm"}
CONVERTER = "chromium"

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

_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>{title}</title><style>
@page {{ margin: 20mm 18mm; }}
body {{ font: 11pt/1.5 system-ui, "Liberation Sans", Arial, sans-serif; color: #1a1a1a; margin: 0;
  overflow-wrap: break-word; }}
h1, h2, h3, h4 {{ line-height: 1.25; break-after: avoid; }}
h1 {{ font-size: 20pt; }} h2 {{ font-size: 15pt; }} h3 {{ font-size: 12.5pt; }}
img, svg {{ max-width: 100%; }}
code, pre {{ font-family: ui-monospace, "Liberation Mono", Menlo, Consolas, monospace;
  font-size: 9.5pt; }}
pre {{ background: #f5f5f4; border: 1px solid #e2e2e0; padding: 8pt; white-space: pre-wrap; }}
table {{ border-collapse: collapse; margin: 8pt 0; }}
th, td {{ border: 1px solid #c9c9c6; padding: 4pt 7pt; text-align: left; vertical-align: top; }}
th {{ background: #f0f0ee; }} tr, pre, img {{ break-inside: avoid; }}
blockquote {{ margin: 8pt 0; padding-left: 10pt; border-left: 3px solid #c9c9c6; color: #555; }}
</style></head><body>{body}</body></html>"""


@dataclass
class _Document:
    """One document being printed: where it lies, and what was refused to it.

    Attributes:
        markup: Its HTML.
        folder: The workspace it may name files of; its own folder outside a workspace.
        address: Its path in ``folder``, from which its links are read.
        refused: What it named and did not get, once each: the kind, the address, the reason.
    """

    markup: str
    folder: Path
    address: str
    refused: dict[str, tuple[str, str]] = field(default_factory=dict)

    @property
    def url(self) -> str:
        return f"{_ORIGIN}/{quote(self.address)}"

    async def answer(self, route: Any) -> None:
        """Answer one request of the page, or refuse it."""
        request = route.request
        if request.is_navigation_request() and request.url == self.url:
            await route.fulfill(body=self.markup, content_type="text/html; charset=utf-8")
            return
        kind = _KINDS.get(request.resource_type)
        found: Path | str = "a printed document only gets the files it names"
        if kind is not None:
            found = await asyncio.to_thread(self._companion, request.url)
        if isinstance(found, Path):
            guessed = mimetypes.guess_type(found.name)[0]
            await route.fulfill(path=found, content_type=guessed or "application/octet-stream")
            return
        self.refused.setdefault(request.url, (kind or "connection", found))
        await route.abort()

    def _companion(self, url: str) -> Path | str:
        """The file an address of the page names, or why there is none."""
        from clio_agent.runtime import read_rules  # noqa: PLC0415

        parts = urlsplit(url)
        if f"{parts.scheme}://{parts.netloc}" != _ORIGIN:
            return "it is on the network, which a document is printed without"
        path = (self.folder / unquote(parts.path).lstrip("/")).resolve()
        if not path.is_relative_to(self.folder):
            return "it is outside the document's workspace"
        if not path.is_file():
            return "there is no such file"
        if path.stat().st_size > _LARGEST_COMPANION:
            return "it is too large"
        if read_rules.read_decision(path, (self.folder,)).action != read_rules.ACTION_ALLOW:
            return "a read rule keeps CLIO from it"
        return path

    def omitted(self) -> tuple[Omission, ...]:
        """What is missing from the PDF, for the person who reads it."""
        return tuple(
            Omission(kind, f"{_shown(url)}: {why}", OmissionPlace.PAGE, ())
            for url, (kind, why) in self.refused.items()
        )


def _shown(url: str) -> str:
    named = unquote(url.removeprefix(f"{_ORIGIN}/"))
    return named if len(named) <= 200 else f"{named[:199]}…"


def print_pdf(
    source: Path,
    output: Path,
    *,
    original: Path | None = None,
    workspace: Path | None = None,
    then: Callable[[Any], Awaitable[None]] | None = None,
) -> tuple[Omission, ...]:
    """Print ``source`` to ``output`` and return what is missing from it.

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
        markup=_from_markdown(text, place.stem) if markdown else text,
        folder=folder,
        address=place.relative_to(folder).as_posix(),
    )
    output.write_bytes(_in_own_thread(document, scripts=not markdown, then=then))
    if document.refused:
        logger.info("printed without parts source=%s refused=%s", place.name, document.refused)
    return document.omitted()


def _from_markdown(text: str, title: str) -> str:
    from markdown_it import MarkdownIt  # noqa: PLC0415 - only for a Markdown file

    parser = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])
    return _PAGE.format(title=html.escape(title), body=parser.render(text))


def _in_own_thread(
    document: _Document, *, scripts: bool, then: Callable[[Any], Awaitable[None]] | None
) -> bytes:
    """Run the browser on a loop of its own, whatever loop the caller is on."""
    from clio_agent.runtime.fresh_loop import run_in_new_loop  # noqa: PLC0415

    made: list[bytes] = []
    failed: list[BaseException] = []

    def work() -> None:
        try:
            made.append(run_in_new_loop(_watched(document, scripts=scripts, then=then)))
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


async def _watched(
    document: _Document, *, scripts: bool, then: Callable[[Any], Awaitable[None]] | None
) -> bytes:
    """Print it, and end the browser when the person stops or the time is over."""
    task = asyncio.create_task(_print(document, scripts=scripts, then=then))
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


async def _print(
    document: _Document, *, scripts: bool, then: Callable[[Any], Awaitable[None]] | None
) -> bytes:
    async with offline_browser() as browser:
        context = await browser.new_context(java_script_enabled=scripts, service_workers="block")
        await context.route("**/*", document.answer)
        page = await context.new_page()
        try:
            await page.goto(document.url, wait_until="load", timeout=TIME_LIMIT_S * 1000)
            await page.wait_for_timeout(_SETTLE_MS)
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
