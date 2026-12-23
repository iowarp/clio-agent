"""How a page is drawn for the person: as a website, or as content opened for them.

Every page has a presentation. In ``browser`` presentation the Browser tab draws the page
inside the browser's frame row: Back, Forward, Reload, the address, and the rest. In ``app``
presentation the page is content the person reads and operates (an HTML file, an app a
local server serves), and the frame row draws the page's label in place of the address.
The host gate, the live view, comments and region capture are the same in both.

A page keeps ``app`` presentation only while it is what was opened for the person. A
main-frame navigation to another origin, or for a ``file:`` page to another file, switches
it to ``browser`` presentation, and it stays there: the person always sees the address of
a page that is no longer what was opened. The person can switch a page to ``browser``
presentation themselves (:func:`show_address`); nothing switches a page back.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from clio_agent.gact.browser.settings import BrowserError
from clio_agent.runtime import trace

if TYPE_CHECKING:
    from clio_agent.gact.browser.service import BrowserService, PageRecord

__all__ = ["APP", "BROWSER", "PRESENTATIONS", "choose", "navigated", "present", "show_address"]

BROWSER = "browser"
APP = "app"
PRESENTATIONS: tuple[str, ...] = (BROWSER, APP)
#: The page Chromium shows in place of one it could not load; the page is still on the
#: address it asked for (``PageRecord.main_url``).
_ERROR_PAGE = "chrome-error:"


def place(url: str) -> str:
    """What ``url`` is a page of: its origin, or for a local file the file itself.

    Two addresses with the same place are the same content to the person (another path of
    one local server, the same file with another fragment). An address that is neither a
    web page nor a file has no place.
    """
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme in ("http", "https"):
        return f"{scheme}://{parts.netloc.lower()}"
    if scheme == "file":
        return f"file://{parts.netloc.lower()}{parts.path}"
    return ""


def choose(requested: str | None, url: str | None) -> str:
    """The presentation a page opens in: the one asked for, else by what ``url`` is.

    A local file is content, so it opens in ``app`` presentation; a web address, and a
    page opened with no address, open in ``browser`` presentation.
    """
    if requested:
        if requested not in PRESENTATIONS:
            raise BrowserError(
                "browser_argument_invalid", f"presentation is one of {', '.join(PRESENTATIONS)}"
            )
        return requested
    return APP if urlsplit(url or "").scheme.lower() == "file" else BROWSER


def present(record: PageRecord, presentation: str, url: str | None) -> None:
    """Give ``record`` its presentation for the address it is about to load.

    ``app`` presentation needs a place to belong to, so a page opened with no web or file
    address is in ``browser`` presentation whatever was asked.
    """
    home = place(url or "")
    record.launch_url = str(url or "")
    record.presentation = APP if presentation == APP and home else BROWSER
    record.presented_place = home if record.presentation == APP else ""


def navigated(service: BrowserService, record: PageRecord, url: str) -> None:
    """The page's main frame is now on ``url``: a page that left its place shows its address."""
    if url == "about:blank":
        return  # about:blank is the new tab a page starts as, before its address loads
    effective = record.main_url if url.startswith(_ERROR_PAGE) else url
    if record.launch_url and place(effective) != place(record.launch_url):
        record.launch_url = ""
    if record.presentation != APP:
        return
    if place(effective) == record.presented_place:
        return
    _switch(service, record, reason="navigated")


def show_address(service: BrowserService, record: PageRecord) -> None:
    """The person asked to see the page's address: it is drawn as a website from now on."""
    if record.presentation == APP:
        _switch(service, record, reason="person")


def _switch(service: BrowserService, record: PageRecord, *, reason: str) -> None:
    from clio_agent.gact.browser.service import PAGE_UPDATED  # noqa: PLC0415

    record.presentation = BROWSER
    record.presented_place = ""
    trace.event("BROWSER", "browser_page_address_shown page=%s reason=%s", record.id, reason)
    service.publish(PAGE_UPDATED, record)
