"""External credential readers (``gh auth token`` and policy-gated environment variables)."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from clio_schemas.vault import (
    ApiKey,
    Bearer,
    Credential,
    ExternalOrigin,
    KeyPair,
    Secret,
    Upkeep,
)

from ..catalog import KindSpec, ProviderSpec
from . import SignInFlow, SignInStep

__all__ = [
    "ExternalSignInFlow",
    "read_external_credential",
]

GhRunner = Callable[[list[str]], tuple[int, str]]


def _default_gh_runner(args: list[str]) -> tuple[int, str]:
    from clio_agent.runtime.github_cli import without_bus_launch  # noqa: PLC0415

    try:
        proc = subprocess.run(
            args,
            env=without_bus_launch(os.environ),
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        return proc.returncode, (proc.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def _read_gh_cli(
    provider_id: str,
    kind: str,
    *,
    gh_runner: GhRunner | None = None,
) -> Credential | None:
    runner = gh_runner or _default_gh_runner
    code, token = runner(["gh", "auth", "token"])
    if code != 0 or not token:
        return None
    account = "default"
    u_code, login = runner(["gh", "api", "user", "--jq", ".login"])
    if u_code == 0 and login and " " not in login and "\n" not in login:
        account = login
    return Credential(
        id=f"{provider_id}/{account}",
        provider=provider_id,
        kind=kind,
        account=account,
        secret=Bearer(token=token),
        upkeep=Upkeep.NOTHING,
        origin=ExternalOrigin(name="gh_cli"),
        updated_at=datetime.now(UTC),
    )


def _env_names_for_kind(kind_spec: KindSpec) -> tuple[str, ...]:
    names: list[str] = list(kind_spec.env_names)
    if kind_spec.external and kind_spec.external.startswith("env:"):
        raw = kind_spec.external[4:]
        for part in raw.split(","):
            key = part.strip()
            if key and key not in names:
                names.append(key)
    return tuple(names)


def read_external_credential(
    provider_spec: ProviderSpec,
    kind_spec: KindSpec,
    *,
    env: Mapping[str, str] | None = None,
    allow_env: bool = True,
    gh_runner: GhRunner | None = None,
) -> Credential | None:
    """Read a live external credential from ``gh`` CLI or environment variables.

    Returns ``None`` when no external credential is available or env seeding is disabled.
    """
    source_env = os.environ if env is None else env

    if kind_spec.external == "gh_cli":
        cred = _read_gh_cli(provider_spec.id, kind_spec.kind, gh_runner=gh_runner)
        if cred is not None:
            return cred

    if not allow_env:
        return None

    if kind_spec.kind == "key_pair":
        ak = (source_env.get("AWS_ACCESS_KEY_ID") or "").strip()
        sk = (source_env.get("AWS_SECRET_ACCESS_KEY") or "").strip()
        if ak and sk:
            st = (source_env.get("AWS_SESSION_TOKEN") or "").strip() or None
            reg = (
                source_env.get("AWS_REGION") or source_env.get("AWS_DEFAULT_REGION") or ""
            ).strip() or None
            return Credential(
                id=f"{provider_spec.id}/default",
                provider=provider_spec.id,
                kind=kind_spec.kind,
                account="default",
                secret=KeyPair(
                    access_key_id=ak,
                    secret_access_key=sk,
                    session_token=st,
                    region=reg,
                ),
                upkeep=Upkeep.NOTHING,
                origin=ExternalOrigin(name="env:AWS_ACCESS_KEY_ID"),
                updated_at=datetime.now(UTC),
            )
        return None

    for var_name in _env_names_for_kind(kind_spec):
        val = (source_env.get(var_name) or "").strip()
        if not val:
            continue
        secret: Secret
        if kind_spec.kind in {"api_key", "admin_key", "management_key"}:
            secret = ApiKey(key=val)
        else:
            secret = Bearer(token=val)
        return Credential(
            id=f"{provider_spec.id}/default",
            provider=provider_spec.id,
            kind=kind_spec.kind,
            account="default",
            secret=secret,
            upkeep=Upkeep.NOTHING,
            origin=ExternalOrigin(name=f"env:{var_name}"),
            updated_at=datetime.now(UTC),
        )
    return None


class ExternalSignInFlow(SignInFlow):
    """Sign-in flow that reads an external credential (``gh_cli`` or env) and imports it."""

    def __init__(
        self,
        *,
        provider_spec: ProviderSpec,
        kind_spec: KindSpec,
        env: Mapping[str, str] | None = None,
        allow_env: bool = True,
        gh_runner: GhRunner | None = None,
        on_complete: Callable[[Credential], None] | None = None,
    ) -> None:
        super().__init__(
            provider=provider_spec.id,
            kind=kind_spec.kind,
            on_complete=on_complete,
        )
        self._provider_spec = provider_spec
        self._kind_spec = kind_spec
        self._env = env
        self._allow_env = allow_env
        self._gh_runner = gh_runner

    def start(self) -> SignInStep:
        cred = read_external_credential(
            self._provider_spec,
            self._kind_spec,
            env=self._env,
            allow_env=self._allow_env,
            gh_runner=self._gh_runner,
        )
        if cred is not None:
            saved = self._finish(cred)
            return SignInStep(
                kind="done",
                instructions=f"Connected {self._provider_spec.title} from {saved.origin.kind}.",
                credential=saved,
            )
        hint = (
            "Run 'gh auth login' on this computer and try again."
            if self._kind_spec.external == "gh_cli"
            else f"Configure an external credential for {self._provider_spec.title} and try again."
        )
        return SignInStep(kind="paste", instructions=hint)
