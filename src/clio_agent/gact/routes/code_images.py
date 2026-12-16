"""Images attached to a Code prompt, admitted as ACP image blocks."""

from __future__ import annotations

import base64
from typing import Any

from pydantic import BaseModel, Field

from clio_agent import conf
from clio_agent.gact.acp import resolve_engine
from clio_agent.gact.acp.engines import choose_engine
from clio_agent.gact.acp.turn_ledger import code_meta
from clio_agent.gact.modality_evidence import image_input_capability
from clio_agent.gact.routes.code_git import _error_http
from clio_agent.gact.types import ModelRef
from clio_agent.lm.factory import _max_request_images
from clio_agent.providers import native_attachment_bounds

IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


class CodePromptImage(BaseModel):
    resource_id: str = Field(min_length=1)


def admit_images(
    app: Any,
    session: Any,
    images: list[CodePromptImage],
    *,
    engine_id: str | None,
    provider_id: str | None,
    model_id: str | None,
) -> tuple[dict[str, Any], ...]:
    """Return the turn's ACP image blocks, or raise a typed 422 explaining refusal."""
    if not images:
        return ()
    limit = conf.resolve("code.max_images", env="CLIO_CODE_MAX_IMAGES", default=8, cast=conf.as_int)
    if limit < 1:
        raise ValueError(f"code.max_images must be a positive integer, not {limit}")
    provider_limit = _max_request_images()
    if provider_limit is not None:
        limit = min(limit, provider_limit)
    if len(images) > limit:
        raise _error_http(422, "too_many_images", f"a prompt takes at most {limit} images")
    wid, store = str(getattr(session, "workspace_id", "") or ""), app.state.resource_store
    max_bytes = native_attachment_bounds.image_max_bytes()
    if store.max_resource_bytes > 0:
        max_bytes = min(max_bytes, store.max_resource_bytes)
    records = [store.get(wid, i.resource_id) for i in images]
    for image, found in zip(images, records, strict=True):
        d = {"workspace_id": wid, "resource_id": image.resource_id}
        if found is None or found.state != "ready":
            raise _error_http(422, "image_not_ready", "an image is not an uploaded resource", d)
        if found.detected_mime not in IMAGE_TYPES:
            raise _error_http(
                422, "image_type_unsupported", "an image is not PNG, JPEG, GIF or WebP", d
            )
        if found.received_size > max_bytes:
            raise _error_http(
                422, "image_too_large", f"an image is larger than {max_bytes} bytes", d
            )
    try:
        native_attachment_bounds.check_total_bytes(sum(f.received_size for f in records))
    except native_attachment_bounds.NativeAttachmentTooLargeError as exc:
        raise _error_http(422, exc.reason, str(exc)) from exc
    code = code_meta(session)
    cur = dict(getattr(session, "model", None) or {})
    model = ModelRef(
        provider_id=provider_id or str(cur.get("provider_id") or ""),
        model_id=model_id or str(cur.get("model_id") or ""),
    )
    engine = resolve_engine(choose_engine(code, model.provider_id, engine_id or "")).spec
    if not engine.supports_images:
        msg = f"engine {engine.id!r} does not take images in a prompt"
        raise _error_http(422, "engine_images_unsupported", msg, {"engine_id": engine.id})
    takes_images, reason = image_input_capability(app, model) if model.model_id else (True, "")
    if not takes_images:
        msg = "The selected model has no evidenced image input; choose one that reads images."
        raise _error_http(
            422,
            "unsupported_multimodal_image",
            msg,
            {"provider": model.provider_id, "model": model.model_id, "reason": reason},
        )
    delivery = {"representation": "native", **({"evidence_source": reason} if reason else {})}
    return tuple(
        {
            "type": "image",
            "mimeType": f.detected_mime,
            "data": base64.b64encode(store.content_path(f).read_bytes()).decode("ascii"),
            "_meta": {
                "clio": {
                    "workspace_id": wid,
                    "resource_id": f.id,
                    "resource_revision": str(f.revision),
                    "name": f.name,
                    "delivery": delivery,
                }
            },
        }
        for f in records
    )
