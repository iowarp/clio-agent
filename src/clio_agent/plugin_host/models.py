"""``host.models``: a request to the model of one of the plugin's roles.

The model is the one the person gave the role, else what the plugin suggests, else the
conversation's own, chosen as a subagent's model is. A suggestion on another account asks
before it spends there. What a request took is added to the conversation's use and recorded
with the plugin and the role (``plugin.model.completed``).
"""

from __future__ import annotations

from typing import Any

from clio.host import Completed, CompletionRequest, HostError, HostReason, ModelUsage
from clio.model import Requires
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.plugin_host._caller import called_by
from clio_agent.plugin_host._scope import HostScope
from clio_agent.plugin_host.settings import role_model
from clio_agent.plugins.declaration import RoleKind, RolePart

#: The semantic event of a request a plugin made.
EVENT_TYPE = "plugin.model.completed"


class HostModels:
    """:class:`clio.host.Models` over the fleet's model choice."""

    def __init__(self, scope: HostScope) -> None:
        self._scope = scope

    async def complete(self, role: str, request: str | CompletionRequest) -> Completed:
        """:meth:`clio.host.Models.complete`."""

        self._scope.require_conversation()
        declared = self._scope.declaration
        parts = declared.of(RolePart) if declared is not None else ()
        part = next((part for part in parts if part.name == role), None)
        if part is None:
            raise HostError(HostReason.role_unknown, f"the plugin's class lists no role {role!r}")
        asked = CompletionRequest(request) if isinstance(request, str) else request
        if not asked.text.strip():
            raise HostError(HostReason.invalid, "a request needs its text")
        if part.role is RoleKind.classifier and len(asked.labels) < 2:
            raise HostError(HostReason.invalid, f"{role} is a classifier: give it its labels")
        provider, model = await self._chosen(part)
        text, usage = await run_off_loop(self._ask, role, provider, model, asked)
        name = f"{provider}/{model}"
        if not asked.labels:
            return Completed(text=text, model=name, usage=usage)
        said = text.strip().strip("\"'`.").casefold()
        label = next((label for label in asked.labels if label.casefold() == said), "")
        if not label:
            raise HostError(
                HostReason.model_failed,
                f"{name} answered {text.strip()[:80]!r}, which is none of the labels",
            )
        return Completed(text=text, label=label, model=name, usage=usage)

    async def _chosen(self, part: RolePart) -> tuple[str, str]:
        from clio_agent.gact.fleet.child_model import caller_model, fleet_entries  # noqa: PLC0415
        from clio_agent.gact.fleet.guard import guard_spending  # noqa: PLC0415
        from clio_agent.gact.fleet.selection import (  # noqa: PLC0415
            ModelSelectionRefused,
            choose_model,
        )

        app, plugin = self._scope.app, self._scope.plugin

        def choose() -> dict[str, Any]:
            person = role_model(plugin, part.name)
            chain = [{**part.prefers, "source": plugin}] if part.prefers else []
            choice = choose_model(
                fleet_entries(app, needed=bool(person or chain)),
                explicit="",
                prefers_chain=chain,
                requires=Requires(),
                attribution={},
                inherited=caller_model(app, self._scope.session()),
                setting=person,
                session_id=self._scope.session_id,
                app=app,
            )
            return {"source": choice.source, "ran": choice.ran}

        try:
            choice = await run_off_loop(choose)
        except ModelSelectionRefused as exc:
            raise HostError(HostReason.model_unavailable, str(exc)) from exc
        refused = await guard_spending(app, self._scope.session_id, choice)
        if refused is not None:
            raise HostError(HostReason.model_unavailable, str(refused["error"]))
        ran = choice["ran"]
        if not ran.get("provider_id") or not ran.get("model_id"):
            raise HostError(HostReason.model_unavailable, "no model is set for this conversation")
        return ran["provider_id"], ran["model_id"]

    def _ask(
        self, role: str, provider: str, model: str, asked: CompletionRequest
    ) -> tuple[str, ModelUsage]:
        from dspy.lm15 import Config, Message, Request  # noqa: PLC0415

        from clio_agent.gact import context  # noqa: PLC0415
        from clio_agent.gact.compaction_summarizer import (  # noqa: PLC0415
            _generation,
            raise_if_stopped,
            reply_text,
        )
        from clio_agent.gact.fleet_settings import model_route  # noqa: PLC0415
        from clio_agent.providers.stateful_common import outside_stateful_scope  # noqa: PLC0415
        from clio_agent.runtime.turn_lm_ledger import close_ledger, open_ledger  # noqa: PLC0415

        system = asked.instructions
        if asked.labels:
            only = "Answer with exactly one of these labels and nothing else: "
            system = f"{system}\n\n{only}{', '.join(asked.labels)}".strip()
        tokens = [
            context.set_app(self._scope.app),
            context.set_session_id(self._scope.session_id),
        ]
        # The call is the plugin's: it is not among the turn's own, whose last one says how
        # full the conversation's context is.
        ledger = open_ledger()
        try:
            lm, _ = model_route(provider, model, role)
            config = _generation(lm) or Config()
            if asked.max_tokens is not None:
                from dataclasses import replace  # noqa: PLC0415

                config = replace(config, max_tokens=asked.max_tokens)
            request = Request(
                model=str(getattr(lm, "model", "") or model),
                system=system or None,
                messages=(Message.user(asked.text),),
                config=config,
            )
            with outside_stateful_scope(), called_by(self._scope.plugin):
                response = lm(request)
        except HostError:
            raise
        except Exception as exc:
            raise_if_stopped(exc)
            raise HostError(
                HostReason.model_failed, f"{provider}/{model}: {type(exc).__name__}: {exc}"
            ) from exc
        finally:
            close_ledger(ledger)
            for token in reversed(tokens):
                context.reset(token)
        counted = getattr(response, "usage", None)
        usage = ModelUsage(
            input_tokens=int(getattr(counted, "input_tokens", 0) or 0),
            output_tokens=int(getattr(counted, "output_tokens", 0) or 0),
            cached_tokens=int(getattr(counted, "cache_read_tokens", 0) or 0),
        )
        self._record(role, f"{provider}/{model}", usage)
        return reply_text(response), usage

    def _record(self, role: str, model: str, usage: ModelUsage) -> None:
        from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

        scope = self._scope
        scope.state.sessions.update(
            scope.session_id,
            add_tokens_input=usage.input_tokens,
            add_tokens_output=usage.output_tokens,
        )
        _emit_semantic_event(
            scope.app,
            scope.session_id,
            EVENT_TYPE,
            turn_id=scope.turn,
            status="completed",
            summary=f"{scope.plugin} asked {model} for its {role}.",
            actor={"role": "plugin", "plugin": scope.plugin},
            subject={"model": model, "role": role, "call": scope.call},
            payload={
                "plugin": scope.plugin,
                "role": role,
                "model": model,
                "call": scope.call,
                "usage": {
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "cache_read_tokens": usage.cached_tokens,
                },
            },
        )


__all__ = ["EVENT_TYPE", "HostModels"]
