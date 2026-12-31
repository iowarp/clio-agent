"""llama.cpp dialect adapter (model-capabilities brief Part 6, llama.cpp section).

llama.cpp has no dedicated LiteLLM provider and no official Python client, so
this is a handful of plain HTTP reads mapped onto :class:`DeploymentCapabilities`
/ :class:`EndpointCapabilities` fields. Two server shapes exist:

* **Single-model mode**: one process serves one loaded model. ``GET /props``
  (no query) is always safe to call.
* **Router mode**: one process fronts several model processes. ``GET /models``
  (NOT ``/v1/models``) lists them with ``architecture.input_modalities`` and a
  ``status.args`` array -- the exact CLI flags that model process was launched
  with. ``GET /props?model=<id>`` is only safe to call for an ALREADY LOADED
  model (an unloaded one would be loaded as a side effect of asking).

Every field below is dialect knowledge (which fields llama.cpp's ``/props``
happens to expose, how its router spells a launch flag) -- never a fact about
any one model. ``chat_template_caps`` is stored VERBATIM on
``DeploymentCapabilities.template_caps`` (P4a's :mod:`clio_agent.providers.
capabilities.combine` already reads ``supports_reasoning_effort`` /
``supports_preserve_reasoning`` straight out of it); this module only derives
``tools_enabled`` from it, per the brief ("clio-coder ignores these; use
them").
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from clio_agent.providers.capabilities.link import deployment_model_key_fact
from clio_agent.providers.capabilities.model_facts import ParameterCount, positive_int
from clio_agent.providers.capabilities.records import (
    DeploymentCapabilities,
    EndpointCapabilities,
    Fact,
    ModelCapabilities,
    unknown,
)

DIALECT = "llama_cpp"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _positive_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


# --------------------------------------------------------------------------- props (/props)


def fingerprint_from_build_info(build_info: Any) -> str:
    """The endpoint invalidation key (brief 5.6): llama.cpp's ``/props`` ``build_info``.

    A change here (a server restart on a new build) means the SOFTWARE changed,
    so every deployment fact recorded against the old process must be dropped
    too (:func:`clio_agent.providers.capabilities.invalidation.invalidate_endpoint`
    already does that once given this string).
    """
    text = str(build_info or "").strip()
    return f"llama_cpp:build_info={text}" if text else ""


def deployment_fingerprint_from_model_path(model_path: Any) -> str:
    """The deployment invalidation key (brief 5.6): single-model mode's loaded ``model_path``."""
    text = str(model_path or "").strip()
    return f"llama_cpp:model_path={text}" if text else ""


def parse_props(
    payload: Mapping[str, Any],
    *,
    provider_id: str,
    api_base: str,
    model_id: str,
    observed_at: str | None = None,
) -> DeploymentCapabilities:
    """Build one :class:`DeploymentCapabilities` from a ``GET /props`` response.

    Covers ``default_generation_settings.n_ctx`` (served context, per slot),
    ``total_slots``, ``modalities.vision``, ``chat_template_caps`` (verbatim +
    the derived ``tools_enabled``) and ``model_path`` (feeds the model link and
    this deployment's own fingerprint).
    """
    observed_at = observed_at or _now_iso()
    settings = payload.get("default_generation_settings")
    n_ctx = _positive_int(settings.get("n_ctx")) if isinstance(settings, Mapping) else None
    total_slots = _positive_int(payload.get("total_slots"))

    modalities_raw = payload.get("modalities")
    vision = modalities_raw.get("vision") if isinstance(modalities_raw, Mapping) else None
    modalities_known = isinstance(vision, bool)
    modalities_value = frozenset({"text", "image"}) if vision else frozenset({"text"})

    template_caps = payload.get("chat_template_caps")
    template_caps_known = isinstance(template_caps, Mapping)
    caps_dict: dict[str, bool] = (
        {k: bool(v) for k, v in template_caps.items() if isinstance(v, bool)}
        if isinstance(template_caps, Mapping)
        else {}
    )
    tools_enabled = (
        bool(caps_dict.get("supports_tools") or caps_dict.get("supports_tool_calls"))
        if template_caps_known
        else None
    )

    model_path = payload.get("model_path")
    model_key_fact = deployment_model_key_fact(
        model_id,
        observed_at=observed_at,
        gguf_filename=os.path.basename(str(model_path)) if model_path else None,
    )

    return DeploymentCapabilities(
        provider_id=provider_id,
        api_base=api_base,
        model_id=model_id,
        model_key=model_key_fact,
        context_served=(
            Fact(
                n_ctx,
                "server_report",
                observed_at,
                "llama.cpp /props default_generation_settings.n_ctx",
            )
            if n_ctx is not None
            else unknown()
        ),
        slots=(
            Fact(total_slots, "server_report", observed_at, "llama.cpp /props total_slots")
            if total_slots is not None
            else unknown()
        ),
        modalities_enabled=(
            Fact(
                modalities_value, "server_report", observed_at, "llama.cpp /props modalities.vision"
            )
            if modalities_known
            else unknown()
        ),
        tools_enabled=(
            Fact(
                tools_enabled,
                "server_report",
                observed_at,
                "llama.cpp /props chat_template_caps.{supports_tools,supports_tool_calls}",
            )
            if tools_enabled is not None
            else unknown()
        ),
        template_caps=(
            Fact(caps_dict, "server_report", observed_at, "llama.cpp /props chat_template_caps")
            if template_caps_known
            else unknown()
        ),
        fingerprint=deployment_fingerprint_from_model_path(model_path),
    )


def parse_v1_models_context_max(payload: Any, model_id: str) -> Fact[int]:
    """``GET /v1/models`` -> the model's own ceiling (brief: ``meta.n_ctx_train``).

    A **model** fact (``source="server_report"``), never a deployment fact --
    this is the model's own published training context, not what any one
    server is currently serving it at.
    """
    rows = payload.get("data") if isinstance(payload, Mapping) else payload
    if not isinstance(rows, list):
        return unknown("llama.cpp /v1/models: unexpected payload shape")
    observed_at = _now_iso()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        if model_id and row.get("id") != model_id:
            continue
        meta = row.get("meta")
        n_ctx_train = _positive_int(meta.get("n_ctx_train")) if isinstance(meta, Mapping) else None
        if n_ctx_train is not None:
            return Fact(
                n_ctx_train, "server_report", observed_at, "llama.cpp /v1/models meta.n_ctx_train"
            )
    return unknown("llama.cpp /v1/models: no matching row or no meta.n_ctx_train")


def parse_v1_models_parameters(v1_models_payload: Any, model_id: str) -> Fact[ParameterCount]:
    """``meta.n_params`` from ``GET /v1/models``: every weight stored in the GGUF, or unknown.

    That is llama.cpp's definition, and it is exact for the file. It is not
    always the model's own count: a GGUF may store a tied embedding matrix a
    second time as the output head (Qwen2.5-0.5B-Instruct's official GGUF:
    630167424 stored, 494032768 in the model, the difference being exactly
    ``n_vocab * n_embd``). The count is therefore recorded with ``scope="file"``
    and the embedding size, so the model's own count wins where one is known
    (:func:`clio_agent.providers.capabilities.model_sources.resolve_model_capabilities`).
    """
    rows = v1_models_payload.get("data") if isinstance(v1_models_payload, dict) else None
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or (model_id and row.get("id") != model_id):
            continue
        meta = row.get("meta")
        total = positive_int(meta.get("n_params")) if isinstance(meta, dict) else None
        if total is not None and isinstance(meta, dict):
            vocab, embd = positive_int(meta.get("n_vocab")), positive_int(meta.get("n_embd"))
            return Fact(
                ParameterCount(
                    total=total,
                    scope="file",
                    embedding_elements=vocab * embd if vocab and embd else None,
                ),
                "server_report",
                _now_iso(),
                f"llama.cpp /v1/models meta.n_params={total}, every weight stored in this GGUF",
            )
    return unknown()


def parse_props_thinking(payload: Mapping[str, Any] | None) -> Fact[Any]:
    """The thinking mechanism of the chat template the server loaded (``/props`` ``chat_template``).

    A GGUF carries its own template; llama.cpp serves it verbatim. Scanning it
    is the only model-level thinking fact for a deployment served from a local
    file, whose name is neither a Hub repo id nor a snapshot directory (F035).
    """
    from clio_agent.providers.capabilities.hf_repo import scan_chat_template  # noqa: PLC0415

    template = payload.get("chat_template") if isinstance(payload, Mapping) else None
    if not isinstance(template, str) or not template.strip():
        return unknown()
    return Fact(
        scan_chat_template(template),
        "server_report",
        _now_iso(),
        "llama.cpp /props chat_template: template_scan",
    )


def build_model_capabilities(
    model_key: str,
    v1_models_payload: Any,
    model_id: str,
    props: Mapping[str, Any] | None = None,
) -> ModelCapabilities:
    """The model-record side of ``GET /v1/models`` (``meta.n_ctx_train``, ``meta.n_params``).

    With the ``/props`` payload, also the loaded template's thinking mechanism.
    """
    return ModelCapabilities(
        model_key=model_key,
        context_max=parse_v1_models_context_max(v1_models_payload, model_id),
        parameters=parse_v1_models_parameters(v1_models_payload, model_id),
        thinking=parse_props_thinking(props),
    )


# --------------------------------------------------------------------------- fetch (plain HTTP)


async def fetch_props(
    client: Any, root: str, *, model_id: str = "", loaded: bool = True
) -> dict[str, Any] | None:
    """``GET /props`` (single mode, no query) or ``GET /props?model=<id>`` (router mode).

    The router-mode query form is only safe for an ALREADY LOADED model (brief:
    asking for an unloaded one loads it as a side effect), so callers pass
    ``model_id`` there only when they already know ``loaded=True``; the default
    (no ``model_id``) is always the safe, unqualified single-mode form.
    """
    url = f"{root}/props"
    if model_id and loaded:
        url = f"{root}/props?model={model_id}"
    try:
        response = await client.get(url)
        if response.status_code >= 400:
            return None
        payload = response.json()
    except Exception:  # noqa: BLE001 - /props is best-effort; the enrich cascade fills the gap
        return None
    return payload if isinstance(payload, dict) else None


# --------------------------------------------------------------------------- router mode (/models)


# --------------------------------------------------------------------------- endpoint


def build_endpoint_capabilities(
    provider_id: str, api_base: str, model_id: str, *, build_info: Any, multi_model: bool = False
) -> EndpointCapabilities:
    """Build this endpoint's :class:`EndpointCapabilities` (brief 5.2 + 5.6).

    Delegates the accepted-parameter / thinking-control resolution to
    :func:`clio_agent.providers.capabilities.endpoint.build_endpoint_capabilities`
    (the shared LiteLLM + supplement-table logic every dialect uses); this
    function's own job is only to plug in llama.cpp's own fingerprint/version
    (``build_info``), which no generic code can know.
    """
    from clio_agent.providers.capabilities import endpoint as capability_endpoint  # noqa: PLC0415

    observed_at = _now_iso()
    build_info_text = str(build_info or "").strip()
    return capability_endpoint.build_endpoint_capabilities(
        provider_id,
        api_base,
        DIALECT,
        model_id,
        custom_llm_provider="openai",  # llama.cpp has no dedicated litellm provider
        multi_model=multi_model,
        server_version=(
            Fact(build_info_text, "server_report", observed_at, "llama.cpp /props build_info")
            if build_info_text
            else None
        ),
        fingerprint=fingerprint_from_build_info(build_info),
    )


__all__ = [
    "DIALECT",
    "build_endpoint_capabilities",
    "build_model_capabilities",
    "deployment_fingerprint_from_model_path",
    "fetch_props",
    "fingerprint_from_build_info",
    "parse_props",
    "parse_v1_models_context_max",
]
