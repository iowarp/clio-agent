"""A2A (Agent-to-Agent) implementation of :class:`ExternalAgent`.

Discovers the remote Agent Card (``/.well-known/agent-card.json``, with fallback
to ``/.well-known/agent.json``) and always surfaces its name, skills, and
capabilities read-only. When the card declares
``urn:iowarp:clio:agent-settings:v1`` and both sides opt in via the
``X-A2A-Extensions`` header, also supports ``settings/list``, ``settings/set``,
and ``settings/updated`` full-list replacements through the same shared settings
component as ACP. Only a peer requesting input or authentication receives the
next message with a task ID. A task whose outcome is unknown stays addressable
by ID in ``a2a_uncertain_tasks`` without becoming a continuation target.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin
from uuid import uuid4

import httpx

from clio_agent.gact.external_agents import address
from clio_agent.gact.external_agents.settings import (
    parse_agent_card_summary,
    replace_settings_state,
    validate_setting_value,
)
from clio_agent.gact.external_agents.types import (
    A2A_SETTINGS_EXTENSION_URI,
    EventCallback,
    ExternalAgent,
    ExternalAgentAvailability,
    ExternalAgentDeclaration,
    ExternalAgentError,
    ExternalAgentSettingsState,
    ExternalAgentTurnOutcome,
    ExternalAgentTurnStatus,
    PermissionCallback,
    SettingsCallback,
    as_mapping,
)
from clio_agent.gact.off_loop import join_cleanup

logger = logging.getLogger(__name__)

_CARD_PATHS = ("/.well-known/agent-card.json", "/.well-known/agent.json")
_HTTP_TIMEOUT_S = 30.0
_STREAM_TIMEOUT_S = 3600.0


def _settings_list(result: Mapping[str, Any]) -> list[Any]:
    """Only an explicit array, including [], can replace the confirmed settings."""
    options = result.get("settings", result.get("configOptions"))
    if not isinstance(options, list):
        raise ExternalAgentError(
            "The connected agent did not return a valid settings list.",
            reason="a2a_settings_invalid",
        )
    return options


@dataclass
class _A2aSession:
    session_id: str
    context_id: str
    endpoint_url: str
    agent_card: dict[str, Any]
    supports_streaming: bool
    supports_settings_ext: bool
    settings: ExternalAgentSettingsState
    settings_pending: bool = False
    active_task_id: str = ""
    uncertain_tasks: dict[str, str] = field(default_factory=dict)
    on_settings: SettingsCallback | None = None
    turn_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    settings_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    cancel_tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    exchange: asyncio.Task[ExternalAgentTurnOutcome] | None = None


def _extract_parts_text(parts: Any) -> str:
    """Extract text content from an A2A message or artifact ``parts`` sequence."""
    if not isinstance(parts, Sequence) or isinstance(parts, (str, bytes)):
        return ""
    chunks: list[str] = []
    for part in parts:
        p = as_mapping(part)
        if p.get("kind") == "text" or p.get("type") == "text" or "text" in p:
            raw = p.get("text")
            if isinstance(raw, str) and raw:
                chunks.append(raw)
    return "\n".join(chunks)


class _A2aStreamAccumulator:
    """Accumulates A2A SSE frames while honoring append/replace and snapshot dedup.

    Handles direct ``message`` frames, ``status-update`` messages, singular
    ``artifact-update`` chunks (``append=True`` incremental append vs
    ``append=False``/omitted initial or replacement chunk), and plural
    ``artifacts`` on final ``Task`` snapshots without duplicating streamed text.
    """

    def __init__(self) -> None:
        self._artifact_order: list[str] = []
        self._artifacts: dict[str, str] = {}
        self._streamed_artifacts: dict[str, str] = {}
        self._message_chunks: list[str] = []
        self._seen_message_ids: set[str] = set()
        self._last_status_text: str = ""
        self._has_emitted_any: bool = False

    def _artifacts_text(self) -> str:
        return "\n".join(
            self._artifacts[key] for key in self._artifact_order if self._artifacts[key]
        )

    def _emit_delta(self, text: str, *, separate_block: bool = False) -> list[str]:
        if not text:
            return []
        prefix = "\n" if (separate_block and self._has_emitted_any) else ""
        self._has_emitted_any = True
        return [f"{prefix}{text}"]

    def _artifact_key(self, art: Mapping[str, Any], *, append: bool) -> str:
        raw_id = str(art.get("artifactId") or art.get("id") or art.get("name") or "").strip()
        if raw_id:
            return raw_id
        if append and self._artifact_order:
            return self._artifact_order[-1]
        return "__default__"

    def _ensure_artifact(self, art_id: str) -> None:
        if art_id not in self._artifacts:
            self._artifact_order.append(art_id)
            self._artifacts[art_id] = ""
            self._streamed_artifacts[art_id] = ""

    def ingest(self, result: Mapping[str, Any]) -> list[str]:
        """Process one SSE ``result`` object and return live text deltas to emit."""
        deltas: list[str] = []
        kind = str(result.get("kind") or "").lower()

        # 1. Direct Message frame (top-level parts).
        direct_text = _extract_parts_text(result.get("parts"))
        if direct_text:
            msg_id = str(result.get("messageId") or "").strip()
            if not msg_id or msg_id not in self._seen_message_ids:
                if msg_id:
                    self._seen_message_ids.add(msg_id)
                separate = bool(self._has_emitted_any and not self._message_chunks)
                self._message_chunks.append(direct_text)
                deltas.extend(self._emit_delta(direct_text, separate_block=separate))

        # 2. Singular artifact-update frame (`result["artifact"]`).
        singular_art = as_mapping(result.get("artifact"))
        if singular_art:
            append = bool(result.get("append", False))
            art_id = self._artifact_key(singular_art, append=append)
            self._ensure_artifact(art_id)
            text = _extract_parts_text(singular_art.get("parts"))
            if append:
                self._artifacts[art_id] += text
                emitted = self._streamed_artifacts[art_id]
                current = self._artifacts[art_id]
                if current.startswith(emitted):
                    delta = current[len(emitted) :]
                    if delta:
                        separate = not emitted
                        self._streamed_artifacts[art_id] = current
                        deltas.extend(self._emit_delta(delta, separate_block=separate))
            else:
                # Replacement (or initial) chunk: hold buffered until append=True or
                # stream completion so a later replacement never pollutes the ledger.
                self._artifacts[art_id] = text
                emitted = self._streamed_artifacts[art_id]
                if emitted and text.startswith(emitted):
                    delta = text[len(emitted) :]
                    if delta:
                        self._streamed_artifacts[art_id] = text
                        deltas.extend(self._emit_delta(delta))

        # 3. Plural artifacts on a Task snapshot (`result["artifacts"]`).
        raw_artifacts = result.get("artifacts")
        if isinstance(raw_artifacts, Sequence) and not isinstance(raw_artifacts, (str, bytes)):
            for idx, raw_art in enumerate(raw_artifacts):
                art = as_mapping(raw_art)
                text = _extract_parts_text(art.get("parts"))
                raw_id = str(
                    art.get("artifactId") or art.get("id") or art.get("name") or ""
                ).strip()
                if not raw_id and text and text in self._artifacts.values():
                    continue
                if (
                    raw_id
                    and raw_id not in self._artifacts
                    and "__default__" in self._artifacts
                    and text
                    and self._artifacts["__default__"] == text
                ):
                    continue
                if raw_id:
                    art_id = raw_id
                elif idx == 0 and "__default__" in self._artifacts:
                    art_id = "__default__"
                else:
                    art_id = f"__snapshot_{idx}"
                self._ensure_artifact(art_id)
                self._artifacts[art_id] = text
                emitted = self._streamed_artifacts[art_id]
                if emitted and text.startswith(emitted):
                    delta = text[len(emitted) :]
                    if delta:
                        self._streamed_artifacts[art_id] = text
                        deltas.extend(self._emit_delta(delta))

        # 4. TaskStatus message (`result["status"]["message"]`).
        status_obj = as_mapping(result.get("status"))
        status_msg = as_mapping(status_obj.get("message"))
        status_text = _extract_parts_text(status_msg.get("parts"))
        if status_text:
            msg_id = str(status_msg.get("messageId") or "").strip()
            is_snapshot_or_final = (
                kind == "task"
                or "artifacts" in result
                or result.get("final") is True
                or str(status_obj.get("state") or "").lower() in {"completed", "done"}
            )
            duplicate = bool(msg_id and msg_id in self._seen_message_ids)
            if not duplicate and is_snapshot_or_final:
                if status_text == self._last_status_text:
                    duplicate = True
                elif self._artifacts and status_text == self._artifacts_text():
                    duplicate = True
                elif self._message_chunks and status_text == "".join(self._message_chunks):
                    duplicate = True
            if not duplicate:
                if msg_id:
                    self._seen_message_ids.add(msg_id)
                self._last_status_text = status_text
                separate = bool(self._has_emitted_any and not self._message_chunks)
                self._message_chunks.append(status_text)
                deltas.extend(self._emit_delta(status_text, separate_block=separate))

        return deltas

    def flush_unemitted(self) -> list[str]:
        """Emit finalized buffered artifacts once the stream closes."""
        art_joined = self._artifacts_text()
        msg_text = "".join(self._message_chunks)
        if art_joined and msg_text and art_joined == msg_text:
            for key in self._artifact_order:
                self._streamed_artifacts[key] = self._artifacts[key]
            return []
        deltas: list[str] = []
        for key in self._artifact_order:
            text = self._artifacts[key]
            emitted = self._streamed_artifacts[key]
            if not text or emitted:
                continue
            self._streamed_artifacts[key] = text
            deltas.extend(self._emit_delta(text, separate_block=True))
        return deltas

    def reply_text(self) -> str:
        """Return the final deduplicated reply text across messages and artifacts."""
        msg_text = "".join(self._message_chunks)
        art_joined = self._artifacts_text()
        if msg_text and art_joined:
            if msg_text == art_joined:
                return art_joined
            return f"{msg_text}\n{art_joined}"
        return art_joined or msg_text


def _extract_a2a_text(message_or_task: Mapping[str, Any]) -> str:
    """Extract text from a non-streaming A2A Message, Task, or artifact payload."""
    sections: list[str] = []
    direct = _extract_parts_text(message_or_task.get("parts"))
    if direct:
        sections.append(direct)
    status_msg = as_mapping(as_mapping(message_or_task.get("status")).get("message"))
    status_text = _extract_parts_text(status_msg.get("parts"))
    artifact_texts: list[str] = []
    singular = as_mapping(message_or_task.get("artifact"))
    if singular:
        text = _extract_parts_text(singular.get("parts"))
        if text:
            artifact_texts.append(text)
    artifacts = message_or_task.get("artifacts")
    if isinstance(artifacts, Sequence) and not isinstance(artifacts, (str, bytes)):
        for art in artifacts:
            text = _extract_parts_text(as_mapping(art).get("parts"))
            if text:
                artifact_texts.append(text)
    if status_text and (not artifact_texts or status_text != "\n".join(artifact_texts)):
        sections.append(status_text)
    sections.extend(artifact_texts)
    return "\n".join(sections)


class A2aExternalAgent(ExternalAgent):
    """External agent speaking A2A JSON-RPC/SSE over HTTP(S)."""

    protocol = "a2a"

    def __init__(self, declaration: ExternalAgentDeclaration) -> None:
        super().__init__(declaration)
        self._sessions: dict[str, _A2aSession] = {}
        self._closing_sessions: dict[int, tuple[_A2aSession, int]] = {}
        self._cached_card: dict[str, Any] | None = None

    def _base_headers(self, *, opt_in_settings: bool = False) -> dict[str, str]:
        headers = {
            "accept": "application/json",
            "content-type": "application/json",
            **self.declaration.headers,
        }
        if opt_in_settings:
            existing = headers.get("X-A2A-Extensions", "")
            parts = [p.strip() for p in existing.split(",") if p.strip()]
            if A2A_SETTINGS_EXTENSION_URI not in parts:
                parts.append(A2A_SETTINGS_EXTENSION_URI)
            headers["X-A2A-Extensions"] = ", ".join(parts)
        return headers

    async def _discover_agent_card(self, *, refresh: bool = False) -> dict[str, Any]:
        if self.declaration.binding_error:
            raise ExternalAgentError(self.declaration.binding_error, reason="a2a_auth_unavailable")
        if self._cached_card is not None and not refresh:
            return dict(self._cached_card)
        base = self.declaration.url.strip().rstrip("/")
        if not base:
            raise ExternalAgentError(
                f"A2A agent {self.declaration.id!r} has no configured URL",
                reason="a2a_url_missing",
            )
        last_error = ""
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT_S) as client:
            urls = (
                [base]
                if base.endswith(".json")
                else [urljoin(base + "/", path.lstrip("/")) for path in _CARD_PATHS]
            )
            for url in urls:
                try:
                    resp = await client.get(url, headers=self._base_headers())
                except httpx.HTTPError as exc:
                    last_error = str(exc)
                    continue
                if resp.status_code == 404:
                    last_error = f"HTTP 404 at {url}"
                    continue
                if not resp.is_success:
                    last_error = f"HTTP {resp.status_code} at {url}"
                    continue
                try:
                    raw = resp.json()
                except ValueError as exc:
                    last_error = f"invalid JSON at {url}: {exc}"
                    continue
                if isinstance(raw, Mapping):
                    card = parse_agent_card_summary(raw)
                    try:
                        endpoint = httpx.URL(card["url"])
                        origin = httpx.URL(base)
                    except httpx.InvalidURL as exc:
                        raise ExternalAgentError(
                            "Invalid A2A endpoint", reason="a2a_invalid_endpoint"
                        ) from exc
                    if (
                        endpoint.copy_with(path="/") != origin.copy_with(path="/")
                        or endpoint.userinfo
                        or endpoint.query
                        or endpoint.fragment
                    ):
                        raise ExternalAgentError(
                            "A2A endpoint must match the bound origin",
                            reason="a2a_invalid_endpoint",
                        )
                    missing = set(self.declaration.skills) - {s["id"] for s in card["skills"]}
                    if missing:
                        raise ExternalAgentError(
                            f"Missing required skills: {', '.join(sorted(missing))}",
                            reason="a2a_skills_missing",
                        )
                    self._cached_card = card
                    return dict(card)
        raise ExternalAgentError(
            f"Could not fetch A2A Agent Card for {self.declaration.id!r}: {last_error}",
            reason="a2a_card_unavailable",
            url=base,
        )

    def _card_supports_settings(self, card: Mapping[str, Any]) -> bool:
        caps = as_mapping(card.get("capabilities"))
        exts = caps.get("extensions")
        if not isinstance(exts, Sequence) or isinstance(exts, (str, bytes)):
            return False
        return any(
            str(as_mapping(item).get("uri") or "").strip() == A2A_SETTINGS_EXTENSION_URI
            for item in exts
        )

    async def _rpc(
        self,
        url: str,
        method: str,
        params: dict[str, Any],
        *,
        opt_in_settings: bool = False,
        timeout: float = _HTTP_TIMEOUT_S,
    ) -> Any:
        payload = {
            "jsonrpc": "2.0",
            "id": uuid4().hex,
            "method": method,
            "params": params,
        }
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    url,
                    json=payload,
                    headers=self._base_headers(opt_in_settings=opt_in_settings),
                )
        except httpx.HTTPError as exc:
            raise ExternalAgentError(
                f"A2A request {method} failed: {exc}",
                reason="a2a_unreachable",
                method=method,
            ) from exc
        if not resp.is_success:
            raise ExternalAgentError(
                f"A2A endpoint answered HTTP {resp.status_code} for {method}",
                reason="a2a_http_error",
                status_code=resp.status_code,
                method=method,
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise ExternalAgentError(
                f"A2A endpoint returned non-JSON for {method}",
                reason="a2a_invalid_json",
                method=method,
            ) from exc
        if not isinstance(data, Mapping) or data.get("id") != payload["id"]:
            raise ExternalAgentError("Mismatched A2A response", reason="a2a_invalid_response")
        if data.get("error") is not None:
            err = as_mapping(data.get("error"))
            raise ExternalAgentError(
                str(err.get("message") or f"A2A error in {method}"),
                reason="a2a_rpc_error",
                code=err.get("code"),
                data=err.get("data"),
            )
        return data.get("result")

    async def check_availability(self) -> ExternalAgentAvailability:
        if not self.declaration.url.strip():
            return ExternalAgentAvailability(
                available=False,
                reason="a2a_url_missing",
                message=address.unset(self.declaration.id),
                route="unavailable",
            )
        try:
            card = await self._discover_agent_card()
        except ExternalAgentError as exc:
            return ExternalAgentAvailability(
                available=False,
                reason=exc.reason,
                message=str(exc),
                route="unavailable",
            )
        return ExternalAgentAvailability(
            available=True,
            route="remote",
            details={
                "name": card.get("name") or self.declaration.title,
                "url": card.get("url") or self.declaration.url,
                "settings_extension": self._card_supports_settings(card),
            },
        )

    async def start_session(
        self,
        session_id: str,
        *,
        cwd: str,
        instance_home: str,
        proxy_url: str | None = None,
        proxy_token: str | None = None,
        proxy_token_env: str = "CLIO_MODEL_PROXY_TOKEN",
        model_id: str = "",
        model_protocol: str = "openai-chat-completions",
        model_metadata: Mapping[str, Any] | None = None,
        mcp_servers: Sequence[Mapping[str, Any]] = (),
        resume_remote_id: str = "",
        metadata: Mapping[str, Any] | None = None,
        on_settings: SettingsCallback | None = None,
        require_settings: bool = False,
    ) -> ExternalAgentSettingsState:
        existing = self._sessions.get(session_id)
        if existing is not None:
            if on_settings is not None:
                existing.on_settings = on_settings
            return existing.settings

        card = await self._discover_agent_card()
        endpoint = str(card.get("url") or self.declaration.url).strip()
        context_id = str(
            as_mapping(metadata).get("a2a_context_id") or resume_remote_id or f"ctx_{session_id}"
        )
        supports_ext = self._card_supports_settings(card)
        supports_streaming = bool(as_mapping(card.get("capabilities")).get("streaming"))

        raw_options: Any = ()
        settings_pending = False
        if supports_ext:
            try:
                res = as_mapping(
                    await self._rpc(
                        endpoint,
                        "settings/list",
                        {"contextId": context_id},
                        opt_in_settings=True,
                    )
                )
                raw_options = _settings_list(res)
            except ExternalAgentError as exc:
                if require_settings:
                    raise
                settings_pending = True
                logger.warning(
                    "a2a_settings_list_failed agent=%s session=%s reason=%s",
                    self.declaration.id,
                    session_id,
                    exc.reason,
                )
            else:
                self._check_settings_context(res, context_id)

        settings_state = replace_settings_state(
            protocol="a2a",
            agent_id=self.declaration.id,
            session_id=session_id,
            raw_options=raw_options,
            agent_card=card,
            editable=supports_ext,
            extension_uri=A2A_SETTINGS_EXTENSION_URI if supports_ext else "",
        )
        saved = as_mapping(metadata)
        uncertain = saved.get("a2a_uncertain_tasks", {})
        if not isinstance(uncertain, Mapping) or not all(
            isinstance(key, str) and key and isinstance(value, str) and value
            for key, value in uncertain.items()
        ):
            raise ExternalAgentError("Invalid saved A2A task identities", reason="a2a_invalid_task")
        rec = _A2aSession(
            session_id=session_id,
            context_id=context_id,
            endpoint_url=endpoint,
            agent_card=card,
            supports_streaming=supports_streaming,
            supports_settings_ext=supports_ext,
            settings=settings_state,
            settings_pending=settings_pending,
            on_settings=on_settings,
            active_task_id=str(saved.get("a2a_active_task_id") or "").strip(),
            uncertain_tasks=dict(uncertain),
        )
        if rec.active_task_id and saved.get("a2a_task_waiting") is not True:
            # An in-flight snapshot or older binding may refer to a working task.
            await self._verify_saved_task(rec)
        self._sessions[session_id] = rec
        if on_settings is not None and (not settings_pending or "settings" not in saved):
            on_settings(settings_state)
        return settings_state

    async def _verify_saved_task(self, rec: _A2aSession) -> None:
        """Only a matching remote pause authorizes continuation of an unmarked binding."""
        try:
            result = as_mapping(
                await self._rpc(
                    rec.endpoint_url,
                    "tasks/get",
                    {"id": rec.active_task_id},
                    opt_in_settings=rec.supports_settings_ext,
                )
            )
            self._retain_task(rec, result)
        except ExternalAgentError as exc:
            logger.warning(
                "a2a_task_state_unconfirmed session=%s reason=%s", rec.session_id, exc.reason
            )
            self._mark_uncertain(rec)
            return
        self._settle_task(rec, str(as_mapping(result.get("status")).get("state") or ""))

    def has_live_session(self, session_id: str) -> bool:
        return session_id in self._sessions

    def settings_pending(self, session_id: str) -> bool:
        """An optional startup probe failed, so no settings snapshot is confirmed yet."""
        return self._require_session(session_id).settings_pending

    def remote_session_id(self, session_id: str) -> str:
        rec = self._sessions.get(session_id)
        return rec.context_id if rec is not None else ""

    def session_metadata(self, session_id: str) -> dict[str, Any]:
        rec = self._sessions.get(session_id)
        if rec is None:
            return {}
        return {
            "a2a_context_id": rec.context_id,
            "remote_session_id": rec.context_id,
            "a2a_active_task_id": rec.active_task_id,
            "a2a_task_waiting": bool(rec.active_task_id) and rec.exchange is None,
            "a2a_uncertain_tasks": dict(rec.uncertain_tasks),
        }

    def _require_session(self, session_id: str) -> _A2aSession:
        rec = self._sessions.get(session_id)
        if rec is None:
            raise ExternalAgentError(
                f"A2A session {session_id!r} is not started",
                reason="session_not_running",
                session_id=session_id,
            )
        return rec

    def _extract_text(self, message_or_task: Mapping[str, Any]) -> str:
        return _extract_a2a_text(message_or_task)

    def _check_settings_context(
        self, result: Mapping[str, Any] | None, requested: str, rec: _A2aSession | None = None
    ) -> None:
        """An omitted context echoes the request, not a later turn's context."""
        if rec is not None:
            self._check_session(rec)
        if (result is not None and result.get("contextId", requested) != requested) or (
            rec is not None and rec.context_id != requested
        ):
            raise ExternalAgentError(
                "A2A settings response does not match the active context.",
                reason="a2a_settings_context_invalid",
            )

    def _apply_settings_update(
        self,
        rec: _A2aSession,
        raw_options: list[Any],
        on_settings: SettingsCallback | None,
        *,
        skip_unchanged: bool = False,
        context_id: str = "",
    ) -> None:
        if not rec.supports_settings_ext:
            logger.debug(
                "a2a_settings_update_ignored_no_opt_in agent=%s session=%s",
                self.declaration.id,
                rec.session_id,
            )
            return
        if not context_id or context_id != rec.context_id:
            logger.warning(
                "a2a_settings_update_context_invalid agent=%s session=%s expected=%s got=%s",
                self.declaration.id,
                rec.session_id,
                rec.context_id,
                context_id,
            )
            return
        new_state = replace_settings_state(
            protocol="a2a",
            agent_id=self.declaration.id,
            session_id=rec.session_id,
            raw_options=raw_options,
            agent_card=rec.agent_card,
            editable=rec.supports_settings_ext,
            extension_uri=A2A_SETTINGS_EXTENSION_URI if rec.supports_settings_ext else "",
        )
        if skip_unchanged and rec.settings.settings == new_state.settings:
            return
        rec.settings_pending = False
        rec.settings = new_state
        cb = on_settings or rec.on_settings
        if cb is not None:
            cb(new_state)

    def _apply_settings_notification(
        self,
        rec: _A2aSession,
        update: Mapping[str, Any],
        on_settings: SettingsCallback | None,
        *,
        context_id: str,
    ) -> None:
        """An invalid optional notification must not interrupt the conversation."""
        try:
            options = _settings_list(update)
        except ExternalAgentError as exc:
            logger.warning(
                "a2a_settings_update_ignored agent=%s session=%s reason=%s",
                self.declaration.id,
                rec.session_id,
                exc.reason,
            )
            return
        self._apply_settings_update(rec, options, on_settings, context_id=context_id)

    def _settle_task(self, rec: _A2aSession, state: str) -> tuple[ExternalAgentTurnStatus, str]:
        """Keep a continuation only for an explicit pause, not for loss of visibility."""
        normalized = state.strip().lower().replace("_", "-")
        if normalized == "input-required":
            return "waiting", "input_required"
        if normalized == "auth-required":
            return "waiting", "auth_required"
        if normalized in ("completed", "done"):
            rec.active_task_id = ""
            return "completed", "end_turn"
        if normalized in ("canceled", "cancelled"):
            rec.active_task_id = ""
            return "cancelled", "cancelled"
        if normalized in ("failed", "rejected"):
            rec.active_task_id = ""
            return "failed", normalized
        self._mark_uncertain(rec)
        return "failed", f"incomplete_{normalized or 'empty'}"

    @staticmethod
    def _mark_uncertain(rec: _A2aSession) -> None:
        if rec.active_task_id:
            rec.uncertain_tasks[rec.active_task_id] = rec.context_id
            rec.active_task_id = ""

    async def run_turn(
        self,
        session_id: str,
        prompt: str,
        *,
        turn_id: str,
        on_event: EventCallback | None = None,
        on_settings: SettingsCallback | None = None,
        on_permission: PermissionCallback | None = None,
    ) -> ExternalAgentTurnOutcome:
        del on_permission
        rec = self._require_session(session_id)

        async def exchange() -> ExternalAgentTurnOutcome:
            msg_payload: dict[str, Any] = {
                "kind": "message",
                "messageId": turn_id,
                "contextId": rec.context_id,
                "role": "user",
                "parts": [{"kind": "text", "text": prompt}],
            }
            if rec.active_task_id:
                # Continue a paused input-required / auth-required A2A task in-place.
                msg_payload["taskId"] = rec.active_task_id
            message_params = {"message": msg_payload}
            if rec.supports_streaming:
                return await self._run_streaming_turn(
                    rec, message_params, turn_id=turn_id, on_event=on_event, on_settings=on_settings
                )
            try:
                result = as_mapping(
                    await self._rpc(
                        rec.endpoint_url,
                        "message/send",
                        message_params,
                        opt_in_settings=rec.supports_settings_ext,
                        timeout=_STREAM_TIMEOUT_S,
                    )
                )
                deadline = asyncio.get_running_loop().time() + _STREAM_TIMEOUT_S
                while as_mapping(result.get("status")).get("state") in ("submitted", "working"):
                    self._retain_task(rec, result)
                    active_id = rec.active_task_id
                    if asyncio.get_running_loop().time() >= deadline:
                        raise ExternalAgentError(
                            "Timed out waiting for the remote task", reason="a2a_task_timeout"
                        )
                    await asyncio.sleep(1)
                    if not rec.active_task_id:
                        return ExternalAgentTurnOutcome(status="cancelled", stop_reason="cancelled")
                    result = as_mapping(
                        await self._rpc(
                            rec.endpoint_url,
                            "tasks/get",
                            {"id": active_id},
                            opt_in_settings=rec.supports_settings_ext,
                        )
                    )
                    if not rec.active_task_id:
                        return ExternalAgentTurnOutcome(status="cancelled", stop_reason="cancelled")
                if "status" in result:
                    self._retain_task(rec, result)
            except ExternalAgentError as exc:
                return ExternalAgentTurnOutcome(
                    status="failed",
                    stop_reason=exc.reason,
                    error=exc.to_error_dict(),
                )
            result_ctx = str(result.get("contextId") or "")
            if result_ctx:
                rec.context_id = result_ctx
            ext_meta = as_mapping(
                as_mapping(result.get("metadata")).get(A2A_SETTINGS_EXTENSION_URI)
            )
            if ext_meta and ("settings" in ext_meta or "configOptions" in ext_meta):
                self._apply_settings_notification(
                    rec,
                    ext_meta,
                    on_settings,
                    context_id=str(ext_meta.get("contextId") or result_ctx),
                )
            is_direct_message = str(result.get("kind") or "").lower() == "message" or (
                str(result.get("role") or "").lower() == "agent" and "status" not in result
            )
            state_str = (
                "completed"
                if is_direct_message
                else str(as_mapping(result.get("status")).get("state") or "")
            )
            status, stop_reason = self._settle_task(rec, state_str)
            reply = self._extract_text(result)
            if reply and on_event is not None:
                on_event({"type": "text_delta", "turn_id": turn_id, "text": reply})
            err = (
                {
                    "error": f"a2a_{stop_reason}",
                    "message": reply or f"A2A task ended in state {state_str or 'unknown'!r}",
                    "recoverable": True,
                }
                if status == "failed"
                else None
            )
            parts = ({"type": "text", "text": reply},) if reply else ()
            return ExternalAgentTurnOutcome(
                status=status,
                stop_reason=stop_reason,
                reply_text=reply,
                parts=parts,
                error=err,
                raw=dict(result),
            )

        async with rec.turn_lock:
            self._check_session(rec)
            # Retirement owns the HTTP exchange, not the caller settling the assignment.
            rec.exchange = asyncio.create_task(exchange())
            outcome = None
            try:
                outcome = await rec.exchange
            except asyncio.CancelledError:
                self._check_session(rec)
                try:
                    await self.cancel(session_id)
                except asyncio.CancelledError:
                    self._check_session(rec)
                    raise
                self._check_session(rec)
                outcome = ExternalAgentTurnOutcome(status="cancelled", stop_reason="cancelled")
            finally:
                rec.exchange = None
                if outcome is None:
                    self._mark_uncertain(rec)
            self._check_session(rec)
            # Transport failures and unconfirmed Stop leave remote work addressable,
            # but are not a request for the next message.
            if outcome.status != "waiting" and rec.active_task_id:
                if outcome.error is not None:
                    outcome.error.setdefault("details", {}).update(
                        a2a_task_id=rec.active_task_id,
                        a2a_context_id=rec.context_id,
                        remote_state="unknown",
                    )
                self._mark_uncertain(rec)
            return outcome

    def _check_session(self, rec: _A2aSession) -> None:
        if self._sessions.get(rec.session_id) is not rec:
            raise ExternalAgentError(
                "The A2A session was retired during the request.",
                reason="external_agent_plugin_changed",
            )

    @staticmethod
    def _retain_task(rec: _A2aSession, result: Mapping[str, Any]) -> None:
        """Only the initial reply can assign a new remote task and context."""
        task = result.get("taskId") or result.get("id")
        context = result.get("contextId")
        if (
            not isinstance(task, str)
            or not task
            or not isinstance(context, str)
            or not context
            or task in rec.uncertain_tasks
            or (rec.active_task_id and (rec.active_task_id, rec.context_id) != (task, context))
        ):
            raise ExternalAgentError(
                "Missing or changed A2A task identity", reason="a2a_invalid_task"
            )
        rec.active_task_id, rec.context_id = task, context

    async def _run_streaming_turn(
        self,
        rec: _A2aSession,
        params: dict[str, Any],
        *,
        turn_id: str,
        on_event: EventCallback | None,
        on_settings: SettingsCallback | None,
    ) -> ExternalAgentTurnOutcome:
        payload = {
            "jsonrpc": "2.0",
            "id": uuid4().hex,
            "method": "message/stream",
            "params": params,
        }
        headers = self._base_headers(opt_in_settings=rec.supports_settings_ext)
        headers["accept"] = "text/event-stream"
        acc = _A2aStreamAccumulator()
        final_state = ""
        saw_result = False
        saw_direct_message = False
        last_raw: dict[str, Any] = {}
        try:
            async with (
                httpx.AsyncClient(timeout=_STREAM_TIMEOUT_S) as client,
                client.stream("POST", rec.endpoint_url, json=payload, headers=headers) as resp,
            ):
                if not resp.is_success:
                    raise ExternalAgentError(
                        f"A2A stream returned HTTP {resp.status_code}",
                        reason="a2a_http_error",
                        status_code=resp.status_code,
                    )
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        continue
                    try:
                        frame = json.loads(data_str)
                    except ValueError:
                        continue
                    if not isinstance(frame, Mapping):
                        continue
                    if frame.get("error") is not None:
                        err_obj = as_mapping(frame.get("error"))
                        raise ExternalAgentError(
                            str(err_obj.get("message") or frame.get("error") or "A2A stream error"),
                            reason="a2a_stream_rpc_error",
                            code=err_obj.get("code"),
                        )
                    if frame.get("method") == "settings/updated":
                        upd = as_mapping(frame.get("params"))
                        self._apply_settings_notification(
                            rec,
                            upd,
                            on_settings,
                            context_id=str(upd.get("contextId") or ""),
                        )
                        continue
                    result = as_mapping(frame.get("result"))
                    if not result:
                        continue
                    saw_result = True
                    last_raw = dict(result)
                    if "taskId" in result or "status" in result:
                        self._retain_task(rec, result)
                    result_ctx = str(result.get("contextId") or "")
                    if result_ctx:
                        rec.context_id = result_ctx
                    ext_meta = as_mapping(
                        as_mapping(result.get("metadata")).get(A2A_SETTINGS_EXTENSION_URI)
                    )
                    if ext_meta and ("settings" in ext_meta or "configOptions" in ext_meta):
                        self._apply_settings_notification(
                            rec,
                            ext_meta,
                            on_settings,
                            context_id=str(ext_meta.get("contextId") or result_ctx),
                        )
                    for delta in acc.ingest(result):
                        if on_event is not None:
                            on_event({"type": "text_delta", "turn_id": turn_id, "text": delta})
                    if str(result.get("kind") or "").lower() == "message" or (
                        str(result.get("role") or "").lower() == "agent" and "status" not in result
                    ):
                        saw_direct_message = True
                    status_obj = as_mapping(result.get("status"))
                    if status_obj.get("state"):
                        final_state = str(status_obj["state"])
        except (httpx.HTTPError, ExternalAgentError) as exc:
            err_dict: dict[str, Any] = (
                exc.to_error_dict()
                if isinstance(exc, ExternalAgentError)
                else {"error": "a2a_stream_error", "message": str(exc), "recoverable": True}
            )
            return ExternalAgentTurnOutcome(
                status="failed",
                stop_reason=err_dict["error"],
                reply_text=acc.reply_text(),
                error=err_dict,
            )

        for delta in acc.flush_unemitted():
            if on_event is not None:
                on_event({"type": "text_delta", "turn_id": turn_id, "text": delta})
        reply = acc.reply_text()
        if not saw_result:
            return ExternalAgentTurnOutcome(
                status="failed",
                stop_reason="a2a_empty_stream",
                reply_text=reply,
                error={
                    "error": "a2a_empty_stream",
                    "message": "A2A stream closed without delivering a result event",
                    "recoverable": True,
                },
            )
        effective_state = final_state or ("completed" if saw_direct_message else "")
        status, stop_reason = self._settle_task(rec, effective_state)
        err = (
            {
                "error": f"a2a_{stop_reason}",
                "message": reply or f"A2A task ended in state {effective_state or 'unknown'!r}",
                "recoverable": True,
            }
            if status == "failed"
            else None
        )
        parts = ({"type": "text", "text": reply},) if reply else ()
        return ExternalAgentTurnOutcome(
            status=status,
            stop_reason=stop_reason,
            reply_text=reply,
            parts=parts,
            error=err,
            raw=last_raw or None,
        )

    async def steer(self, session_id: str, text: str) -> dict[str, Any]:
        del session_id, text
        return {"accepted": False, "reason": "a2a_steer_unsupported"}

    async def cancel(self, session_id: str, *, task_id: str | None = None) -> dict[str, Any]:
        rec = self._sessions.get(session_id)
        if rec is None:
            return {"cancelled": False, "reason": "no_active_task"}
        if task_id is not None:
            if task_id not in rec.uncertain_tasks:
                return {"cancelled": False, "reason": "a2a_unknown_task"}
            context_id = rec.uncertain_tasks[task_id]
        elif rec.active_task_id:
            task_id, context_id = rec.active_task_id, rec.context_id
        else:
            return {"cancelled": False, "reason": "no_active_task"}
        rpc_task = asyncio.create_task(
            self._rpc(
                rec.endpoint_url,
                "tasks/cancel",
                {"id": task_id},
                opt_in_settings=rec.supports_settings_ext,
            )
        )
        rec.cancel_tasks.add(rpc_task)
        try:
            result = as_mapping(await rpc_task)
            if (
                result.get("id") != task_id
                or result.get("contextId") != context_id
                or as_mapping(result.get("status")).get("state") != "canceled"
            ):
                return {"cancelled": False, "reason": "a2a_cancellation_unconfirmed"}
            if (rec.active_task_id, rec.context_id) == (task_id, context_id):
                rec.active_task_id = ""
            if rec.uncertain_tasks.get(task_id) == context_id:
                del rec.uncertain_tasks[task_id]
            return {"cancelled": True, "task_id": task_id}
        except asyncio.CancelledError:
            if self._sessions.get(session_id) is not rec:
                return {"cancelled": False, "reason": "external_agent_plugin_changed"}
            raise
        except ExternalAgentError as exc:
            return {"cancelled": False, "reason": exc.reason, "message": str(exc)}
        finally:
            rec.cancel_tasks.discard(rpc_task)

    async def list_settings(self, session_id: str) -> ExternalAgentSettingsState:
        rec = self._sessions.get(session_id)
        if rec is not None:
            if rec.supports_settings_ext:
                context_id, before = rec.context_id, rec.settings
                res = as_mapping(
                    await self._rpc(
                        rec.endpoint_url,
                        "settings/list",
                        {"contextId": context_id},
                        opt_in_settings=True,
                    )
                )
                self._check_settings_context(res, context_id, rec)
                # An edit or peer notification can supersede this in-flight read.
                if rec.settings is before:
                    self._apply_settings_update(
                        rec,
                        _settings_list(res),
                        None,
                        context_id=context_id,
                        skip_unchanged=not rec.settings_pending,
                    )
            return rec.settings
        card = await self._discover_agent_card()
        supports_ext = self._card_supports_settings(card)
        return replace_settings_state(
            protocol="a2a",
            agent_id=self.declaration.id,
            session_id=session_id,
            raw_options=(),
            agent_card=card,
            editable=bool(supports_ext and session_id),
            extension_uri=A2A_SETTINGS_EXTENSION_URI if supports_ext else "",
        )

    async def set_setting(
        self, session_id: str, config_id: str, value: str | bool
    ) -> ExternalAgentSettingsState:
        rec = self._require_session(session_id)
        if not rec.supports_settings_ext:
            raise ExternalAgentError(
                f"A2A agent {self.declaration.id!r} does not advertise {A2A_SETTINGS_EXTENSION_URI}",
                reason="a2a_settings_unsupported",
            )
        context_id = rec.context_id
        # Replies replace the entire list, even when edits target different options.
        async with rec.settings_lock:
            self._check_settings_context(None, context_id, rec)
            return await self._set_setting(rec, config_id, value)

    async def _set_setting(
        self, rec: _A2aSession, config_id: str, value: str | bool
    ) -> ExternalAgentSettingsState:
        _setting, clean_value = validate_setting_value(rec.settings, config_id, value)
        context_id = rec.context_id
        res = as_mapping(
            await self._rpc(
                rec.endpoint_url,
                "settings/set",
                {
                    "contextId": context_id,
                    "configId": config_id,
                    "value": clean_value,
                },
                opt_in_settings=True,
            )
        )
        self._check_settings_context(res, context_id, rec)
        if "settings" in res or "configOptions" in res:
            raw_options = _settings_list(res)
        else:
            raw_options = [
                {**item.to_dict(), "currentValue": clean_value}
                if item.id == config_id
                else item.to_dict()
                for item in rec.settings.settings
            ]
        self._apply_settings_update(rec, raw_options, None, context_id=context_id)
        return rec.settings

    async def close_session(
        self,
        session_id: str,
        *,
        cleanup_home: bool = True,
        instance_home: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        del cleanup_home, instance_home, metadata
        rec = self._sessions.pop(session_id, None)
        if rec is not None:
            await join_cleanup(self._stop_exchanges([rec]))

    async def aclose(self) -> None:
        sessions_by_id: dict[int, _A2aSession] = {id(rec): rec for rec in self._sessions.values()}
        self._sessions.clear()
        for key, (rec, _) in list(self._closing_sessions.items()):
            sessions_by_id.setdefault(key, rec)
        if sessions_by_id:
            await join_cleanup(self._stop_exchanges(list(sessions_by_id.values())))

    async def _stop_exchanges(self, sessions: Sequence[_A2aSession]) -> None:
        for rec in sessions:
            key = id(rec)
            _, count = self._closing_sessions.get(key, (rec, 0))
            self._closing_sessions[key] = (rec, count + 1)
        try:
            tasks = [
                task
                for rec in sessions
                for task in (rec.exchange, *list(rec.cancel_tasks))
                if task is not None and not task.done()
            ]
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.wait(tasks)  # callers own each result or exception
        finally:
            for rec in sessions:
                key = id(rec)
                current = self._closing_sessions.get(key)
                if current is not None:
                    if current[1] <= 1:
                        self._closing_sessions.pop(key, None)
                    else:
                        self._closing_sessions[key] = (current[0], current[1] - 1)
