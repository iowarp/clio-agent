"""Structured SDK errors mirroring the GACT §14 error taxonomy.

Every non-2xx HTTP response is raised as a :class:`ClioAPIError`
subclass chosen from the envelope's taxonomy tag (SPEC §14.2), with
the raw envelope fields attached. Transport-level failures raise
:class:`ClioConnectionError` instead.

Mapping rules encoded here (SPEC §6.0):

* The discriminator key is ``error``; v0.1 backends called it
  ``code`` — both are read.
* Legacy tolerance: clio still emits ``internal_error`` on some 404s
  and 422s. When the tag is unclassifiable (``internal_error`` /
  ``request_error`` / unknown), the HTTP status code decides the
  class instead.

Example:
    >>> try:
    ...     client.sessions.get("sess_missing")
    ... except NotFoundError as exc:
    ...     print(exc.status_code, exc.error, exc.recoverable)
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx

from clio_agent.client.types import ErrorInfo

if TYPE_CHECKING:
    from clio_agent.client.results import RunResult


class ClioSDKError(Exception):
    """Base class for every error the SDK raises on purpose."""


class ClioConnectionError(ClioSDKError):
    """The backend could not be reached (or the stream dropped and the
    reconnect budget was exhausted)."""


class ClioAPIError(ClioSDKError):
    """A GACT endpoint answered with an error envelope (SPEC §6.0/§14)."""

    def __init__(self, status_code: int, info: ErrorInfo) -> None:
        super().__init__(f"[{status_code}] {info.error}: {info.message}")
        self.status_code = status_code
        self.info = info

    @property
    def error(self) -> str:
        """Machine-readable taxonomy tag (open set — SPEC §14.2)."""

        return self.info.error

    @property
    def details(self) -> dict[str, Any]:
        return self.info.details

    @property
    def recoverable(self) -> bool:
        return self.info.recoverable

    @property
    def retry_after_s(self) -> int | None:
        return self.info.retry_after_s


class NotFoundError(ClioAPIError):
    """404 — resource missing (canonical tag ``not_found``)."""


class InvalidRequestError(ClioAPIError):
    """400/422 — ``validation_error`` / ``bad_request``."""


class ConflictError(ClioAPIError):
    """409 — state conflict (e.g. rollback while running)."""


class PermissionDeniedError(ClioAPIError):
    """401/403 (and the 409 ``permission_error`` on undeletable
    resources) — policy or scope rejected the request."""


class UnsupportedError(ClioAPIError):
    """405/501 — ``unsupported`` / ``not_implemented``."""


class ServiceUnavailableError(ClioAPIError):
    """503 readiness family — ``agent_not_available``,
    ``provider_configuring``, ``arc_unavailable``, …"""


class InternalServerError(ClioAPIError):
    """5xx unclassified backend failure."""


class ModelCannotSeeImages(UnsupportedError):
    """Images were sent to a model that takes none; the server refused before the turn."""

    def __init__(self, status_code: int, info: ErrorInfo) -> None:
        provider = str(info.details.get("provider") or "")
        model = str(info.details.get("model") or "")
        name = "/".join(part for part in (provider, model) if part) or "The run's model"
        message = (
            f"{name} takes no images, so the run was not started. Choose a model that reads "
            "images (model=...), or leave the images out."
        )
        super().__init__(status_code, info.model_copy(update={"message": message}))


# --------------------------------------------------------------------------- #
# errors of a run a script drives
# --------------------------------------------------------------------------- #


#: The statuses of a run that has not failed: its agent, an external one, waits for this.
_WAITS_FOR: dict[str, str] = {
    "input_required": "for an answer",
    "auth_required": "for a sign-in",
}


class RunFailed(ClioSDKError):
    """A run did not complete (from ``result.raise_for_status()``).

    Attributes:
        result: The run's :class:`~clio_agent.client.results.RunResult`.
    """

    def __init__(self, result: RunResult) -> None:
        self.result = result
        detail = "."
        if result.error is not None:
            detail = f" ({result.error.code}): {result.error.message}"
        elif waits := _WAITS_FOR.get(result.status):
            detail = (
                f": the agent is waiting {waits}. Its question is in result.text. Continue the "
                "same session to answer: chat.run(...), or session(id=...) with the id below."
            )
        where = f" Session: {result.session_id}." if result.session_id else ""
        super().__init__(f"The run ended {result.status}{detail}{where}")


class RunInFlight(ClioSDKError):
    """A second run was asked of a session whose run has not ended."""


class NothingRunning(ClioSDKError):
    """``steer()`` was called on a session that is not running a turn."""


class SteeringRefused(ClioSDKError):
    """An external agent did not take a message while it worked; ``reason`` is why.

    ``a2a_steer_unsupported`` and ``steering_unsupported``: it never takes one.
    """

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class RetryRefused(ClioSDKError):
    """The server recorded a retry but did not run it; ``reason`` is its typed reason."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class UploadFailed(ClioSDKError):
    """A file given to a run could not be made ready on the server.

    Attributes:
        path: The file on this machine.
        state: The server's state for it (``failed``, ``quarantined``, ``uploading``).
    """

    def __init__(self, path: str, state: str, message: str) -> None:
        super().__init__(message)
        self.path = path
        self.state = state


class ResultUnavailable(ClioSDKError):
    """Part of a result can not be read: the client is closed, the task is still running,
    or the server keeps the value in a file instead of returning it."""


# Tag → class. Open set: unknown tags fall through to the status map.
_TAG_MAP: dict[str, type[ClioAPIError]] = {
    "not_found": NotFoundError,
    "validation_error": InvalidRequestError,
    "bad_request": InvalidRequestError,
    "conflict": ConflictError,
    "permission_error": PermissionDeniedError,
    "unsupported": UnsupportedError,
    "not_implemented": UnsupportedError,
    "agent_not_available": ServiceUnavailableError,
    "provider_configuring": ServiceUnavailableError,
    "arc_unavailable": ServiceUnavailableError,
    "compaction_unavailable": ServiceUnavailableError,
    "dependency_missing": ServiceUnavailableError,
    "upstream_unavailable": ServiceUnavailableError,
    "agent_unavailable": ServiceUnavailableError,
    "unsupported_multimodal_image": ModelCannotSeeImages,
    "unsupported_resource_modality": ModelCannotSeeImages,
    "upstream_error": InternalServerError,
    "memory_update_failed": InternalServerError,
}

# Tags that carry no classification signal — the status decides.
_UNCLASSIFIED_TAGS = frozenset({"", "internal_error", "request_error"})

_STATUS_MAP: dict[int, type[ClioAPIError]] = {
    400: InvalidRequestError,
    401: PermissionDeniedError,
    403: PermissionDeniedError,
    404: NotFoundError,
    405: UnsupportedError,
    409: ConflictError,
    422: InvalidRequestError,
    429: ServiceUnavailableError,
    501: UnsupportedError,
    503: ServiceUnavailableError,
}


def _parse_error_info(response: httpx.Response) -> ErrorInfo:
    """Extract the §6.0 envelope; degrade honestly when absent."""

    try:
        body = response.json()
    except ValueError:
        body = None
    inner = body.get("error") if isinstance(body, dict) else None
    if isinstance(inner, dict):
        # v0.1 backends used `code` as the discriminator (SPEC §6.0).
        if "error" not in inner and "code" in inner:
            inner = {**inner, "error": inner["code"]}
        return ErrorInfo.model_validate(inner)
    # Not an envelope. Do not invent taxonomy: report the raw body under
    # an explicit non-taxonomy tag so callers can see what happened.
    return ErrorInfo(
        error="",
        message=response.text[:2000],
        details={"non_envelope_body": True},
        recoverable=False,
    )


def error_from_response(response: httpx.Response) -> ClioAPIError:
    """Build the typed error for a non-2xx response.

    Tag-first, status-fallback: the taxonomy tag picks the class when
    it is classifiable; the legacy ``internal_error``-on-404/422
    emissions (SPEC §6.0 drift note) fall back to the HTTP status.
    """

    info = _parse_error_info(response)
    cls = _TAG_MAP.get(info.error)
    if cls is None or info.error in _UNCLASSIFIED_TAGS:
        cls = _STATUS_MAP.get(
            response.status_code,
            InternalServerError if response.status_code >= 500 else ClioAPIError,
        )
    return cls(response.status_code, info)
