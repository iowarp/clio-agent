"""DSPy's normal LM with shared admission around its public call boundary.

Keep forward/aforward unchanged so DSPy still owns canonical engine selection,
stream cleanup, accounting and ordinary retries. A single capacity recovery is
allowed after those retries only for an explicit max_parallel_requests refusal
before any output. Its cooldown is shared with every other caller on the account.
"""

from __future__ import annotations

import os
from datetime import timedelta
from typing import Any

import dspy
from clio_schemas.vault import ApiKey, Bearer, Credential
from dspy.clients.call_context import adapter_fallback_scope

from clio_agent.lm.admission import (
    RequestLease,
    capacity_cooldown,
    capacity_error,
    endpoint_key,
    queue_timeout,
    wait_notice,
)
from clio_agent.vault import get_vault

_VAULT_MIN_LIFE = timedelta(minutes=5)


def _is_auth_401(exc: BaseException) -> bool:
    if getattr(exc, "status_code", None) == 401 or getattr(exc, "status", None) == 401:
        return True
    return type(exc).__name__ in {"AuthenticationError", "HTTPStatusError"} and (
        getattr(exc, "status_code", None) == 401
        or getattr(getattr(exc, "response", None), "status_code", None) == 401
        or type(exc).__name__ == "AuthenticationError"
    )


class AdmittedLM(dspy.LM):
    """Bound calls across fresh LMs, copies, threads, event loops and models."""

    def _provider_credential_key(self, call_kwargs: dict[str, Any]) -> str:
        api_base = str(call_kwargs.get("api_base") or self.kwargs.get("api_base") or "").lower()
        if "inference-api.alcf.anl.gov" in api_base or "alcf" in api_base:
            return "argonne"
        cfg = getattr(self, "_clio_provider_config", None)
        if cfg is not None:
            pid = str(getattr(cfg, "provider_id", "") or getattr(cfg, "provider", "") or "").strip()
            if pid:
                return pid
        pid_attr = str(getattr(self, "_clio_provider_id", "") or "").strip()
        if pid_attr:
            return pid_attr
        model_name = str(getattr(self, "model", "") or "").lower()
        if "/" in model_name:
            return model_name.split("/", 1)[0]
        return ""

    def _resolve_vault_credential(self, call_kwargs: dict[str, Any]) -> Credential | None:
        """Resolve a fresh Vault credential for this LM call when applicable.

        On site vaults (``CLIO_VAULT_DIR`` set), for rotating providers (e.g.
        ``argonne``), or whenever the provider has an entry in the Vault, reads
        from :func:`get_vault` before every call so lease expiration, recall,
        and token rotation take effect immediately without rebuilding the LM.
        """
        if call_kwargs.get("api_key"):
            return None
        cred_key = self._provider_credential_key(call_kwargs)
        if not cred_key:
            return None

        vault = get_vault()
        is_site_vault = bool(os.environ.get("CLIO_VAULT_DIR", "").strip())
        if not is_site_vault and cred_key != "argonne" and not vault.list(provider=cred_key):
            return None

        cred = vault.get(cred_key, min_life=_VAULT_MIN_LIFE)
        token = ""
        if isinstance(cred.secret, ApiKey):
            token = cred.secret.key.strip()
        elif isinstance(cred.secret, Bearer):
            token = cred.secret.token.strip()
        if token:
            # Both call forms read client settings from the LM. An explicit
            # Request rejects api_key among its per-call generation options.
            self.kwargs["api_key"] = token
        return cred

    def __call__(self, prompt: Any = None, *, messages: Any = None, **kwargs: Any) -> Any:
        cred = self._resolve_vault_credential(kwargs)
        key = endpoint_key(self, kwargs)
        for attempt in range(2):
            lease = RequestLease(key)
            lease.acquire()
            try:
                with adapter_fallback_scope() as progress:
                    try:
                        return super().__call__(prompt, messages=messages, **kwargs)
                    except Exception as exc:
                        if cred is not None and _is_auth_401(exc):
                            get_vault().rejected(cred)
                        if not self._capacity_recovery(exc, lease, progress.emitted, attempt):
                            raise
            finally:
                lease.release()
        raise AssertionError("capacity recovery exhausted without a result or exception")

    async def acall(self, prompt: Any = None, *, messages: Any = None, **kwargs: Any) -> Any:
        cred = self._resolve_vault_credential(kwargs)
        key = endpoint_key(self, kwargs)
        for attempt in range(2):
            lease = RequestLease(key)
            await lease.aacquire()
            try:
                with adapter_fallback_scope() as progress:
                    try:
                        return await super().acall(prompt, messages=messages, **kwargs)
                    except Exception as exc:
                        if cred is not None and _is_auth_401(exc):
                            get_vault().rejected(cred)
                        if not self._capacity_recovery(exc, lease, progress.emitted, attempt):
                            raise
            finally:
                lease.release()
        raise AssertionError("capacity recovery exhausted without a result or exception")

    def _capacity_recovery(
        self, exc: BaseException, lease: RequestLease, emitted: bool, attempt: int
    ) -> bool:
        leaf = capacity_error(exc)
        if leaf is None:
            return False
        snapshot = lease.snapshot()
        leaf.clio_request_admission = snapshot  # type: ignore[attr-defined]
        delay = capacity_cooldown(lease.key, leaf)
        from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415

        stream_audit("lm.request.capacity_refused", **snapshot, retry_in_s=delay)
        # Respect an operator's explicit no-retry setting. Never replay emitted
        # text, thinking, or tool calls, nor retry a partially assembled response.
        recover = (
            attempt == 0
            and self.num_retries > 0
            and not emitted
            and getattr(leaf, "partial", None) is None
            and delay < queue_timeout()
        )
        if recover:
            wait_notice(
                f"The model service is at its concurrency limit. Waiting {delay:.0f} seconds"
                " before one automatic retry.",
                snapshot,
            )
            stream_audit("lm.request.capacity_wait", **snapshot, retry_in_s=delay)
        return recover
