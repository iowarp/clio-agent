"""Publish a terminal HTTP service into one session-owned Chromium page."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Literal, TypedDict
from urllib.parse import urlsplit

import httpx

from clio_agent import conf
from clio_agent.gact.acp.turn_ledger import publish_code_event
from clio_agent.gact.browser import picker
from clio_agent.gact.browser.preview_forward import PreviewForward
from clio_agent.gact.browser.service import BrowserService, PageRecord, Profile, service
from clio_agent.gact.browser.settings import BrowserError, action_timeout_s, errors
from clio_agent.gact.mcp_app_service_dial import OwnedSocketTransport

if TYPE_CHECKING:
    from playwright.async_api import Page, Route

    from clio_agent.gact.code_terminal import CodeTerminal

logger = logging.getLogger(__name__)
_REQUEST_TIMEOUT_S = 15.0
_DROP = {"connection", "transfer-encoding", "keep-alive", "content-length", "proxy-authorization"}
_SANDBOX = (
    "sandbox allow-forms allow-same-origin allow-scripts; worker-src 'none'; object-src 'none'"
)


class PublishedPreview(TypedDict):
    port: int
    page: dict[str, Any]


RetireReason = Literal["requested", "shell_closed", "page_closed"]


async def isolated_page(profile: Profile) -> Page:
    """Keep terminal content offline, away from persistent browser sign-ins and downloads."""
    browser = profile.context.browser
    if browser is None or profile.browser is not None or not profile.sandboxed:
        raise BrowserError(
            "preview_requires_managed_browser", "Use the managed, sandboxed browser."
        )
    page = await browser.new_page(offline=True, service_workers="block", accept_downloads=False)
    try:
        await picker.install(page.context)
        await page.context.route("**/*", lambda route: route.abort("blockedbyclient"))
        await page.context.route_web_socket(
            "**/*", lambda ws: ws.close(code=1008, reason="Preview supports HTTP only")
        )
    except BaseException:
        await page.close()
        raise
    return page


class Preview:
    """The forward and its page live on the shared Browser's event loop."""

    def __init__(
        self,
        forward: PreviewForward,
        svc: BrowserService,
        record: PageRecord,
        *,
        max_bytes: int,
    ) -> None:
        self.forward, self.svc, self.record = forward, svc, record
        self.max_bytes = max_bytes
        self.origin = f"http://port-{forward.port}.preview.invalid"
        self.client = httpx.AsyncClient(
            transport=OwnedSocketTransport(forward.connect),
            trust_env=False,
            timeout=_REQUEST_TIMEOUT_S,
        )

    async def serve(self, route: Route) -> None:
        """Only this page intercepts its otherwise unresolvable preview origin."""
        req = route.request
        target = urlsplit(req.url)
        path = target.path + ("?" + target.query if target.query else "")
        headers = {
            k: v
            for k, v in (await req.all_headers()).items()
            if k not in _DROP | {"host", "authorization", "cookie", "referer"}
        }
        try:
            async with self.client.stream(
                req.method,
                f"http://127.0.0.1:{self.forward.port}{path}",
                headers=headers,
                content=req.post_data_buffer,
            ) as response:
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    if len(body) + len(chunk) > self.max_bytes:
                        raise BrowserError(
                            "preview_response_too_large", f"Preview exceeds {self.max_bytes} bytes."
                        )
                    body.extend(chunk)
                headers = {
                    k: v
                    for k, v in response.headers.items()
                    if k not in _DROP | {"content-encoding", "set-cookie"}
                }
                # Multiple CSP policies are intersected; never replace the site's restrictions.
                headers["content-security-policy"] = ", ".join(
                    filter(None, [headers.get("content-security-policy"), _SANDBOX])
                )
                await route.fulfill(
                    status=response.status_code,
                    headers=headers,
                    body=bytes(body),
                )
        except (httpx.HTTPError, BrowserError) as exc:
            logger.warning("preview_request_failed page=%s error=%s", self.record.id, exc)
            await route.fulfill(
                status=502, content_type="text/plain", body=f"Preview failed: {exc}"
            )

    async def close(self) -> None:
        await self.forward.close()
        await self.client.aclose()
        if not self.record.closed:
            await self.record.page.close()

    @classmethod
    async def open(cls, svc: BrowserService, sid: str, pid: int, port: int) -> Preview:
        max_bytes = conf.resolve(
            "code.preview.max_bytes",
            env="CLIO_CODE_PREVIEW_MAX_BYTES",
            default=32 * 1024 * 1024,
            cast=conf.as_int,
        )
        if max_bytes < 1:
            raise ValueError(f"code.preview.max_bytes must be a positive integer, not {max_bytes}")
        navigation_ms = (action_timeout_s() or 0) * 1000
        forward = await PreviewForward.publish(pid, port)
        try:
            record = await svc.open(sid, f"Port {port}", preview_port=port)
        except BaseException:
            await forward.close()
            raise
        preview = cls(forward, svc, record, max_bytes=max_bytes)
        try:
            await record.page.route(f"{preview.origin}/**", preview.serve)
            response = await record.page.goto(
                preview.origin, wait_until="commit", timeout=navigation_ms
            )
            if response is None or response.status == 502:
                raise BrowserError("preview_open_failed", "The terminal service did not answer.")
        except BaseException:
            await preview.close()
            raise
        return preview


class TerminalPreviews:
    """Publications belong to one shell generation, not merely its reusable session ID."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._ports: dict[int, Preview] = {}
        self._retired = False

    async def publish(self, app: Any, term: CodeTerminal, port: int) -> PublishedPreview:
        async with self._lock:
            if self._retired or not term.running or term.process.returncode is not None:
                raise BrowserError("terminal_exited", "Open the session terminal first.")
            if not term.info()["confined"]:
                raise BrowserError("preview_requires_fence", "The terminal has no active fence.")
            if port in self._ports and not self._ports[port].record.closed:
                preview = self._ports[port]
            else:
                if port in self._ports:
                    await self._remove(port, "page_closed")
                svc = service()
                svc.app = app
                try:
                    preview = await asyncio.wrap_future(
                        svc.submit(Preview.open(svc, term.session_id, term.process.pid, port))
                    )
                except errors(OSError) as exc:
                    raise BrowserError("preview_open_failed", str(exc)) from exc
                self._ports[port] = preview
                self._event(preview, "published", "requested")
                owner = asyncio.get_running_loop()
                await asyncio.wrap_future(svc.submit(self._observe_page(preview, port, owner)))
            return {"port": port, "page": preview.svc.state(preview.record)}

    async def _observe_page(
        self, preview: Preview, port: int, owner: asyncio.AbstractEventLoop
    ) -> None:
        async def closed() -> None:
            async with self._lock:
                if self._ports.get(port) is preview:
                    await self._remove(port, "page_closed")

        def notify(*_: Any) -> None:
            asyncio.run_coroutine_threadsafe(closed(), owner)

        preview.record.page.once("close", notify)
        if preview.record.closed:
            notify()

    @staticmethod
    def _event(
        preview: Preview, state: Literal["published", "unpublished"], reason: RetireReason
    ) -> None:
        record = preview.record
        publish_code_event(
            preview.svc.app,
            record.session_id,
            f"code.preview.{state}",
            {"port": preview.forward.port, "page_id": record.id, "reason": reason},
        )

    async def _remove(self, port: int, reason: RetireReason) -> None:
        preview = self._ports.pop(port)
        await asyncio.wrap_future(preview.svc.submit(preview.close()))
        self._event(preview, "unpublished", reason)

    async def unpublish(self, port: int) -> None:
        async with self._lock:
            if port not in self._ports:
                raise BrowserError("preview_not_published", "This port is not published.")
            await self._remove(port, "requested")

    async def retire(self) -> None:
        async with self._lock:
            self._retired = True
            for port in list(self._ports):
                await self._remove(port, "shell_closed")
