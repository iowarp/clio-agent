"""The environment variables a command or script the model writes may see.

A shell command and a ``run_code`` script start from the server's environment. By default
they see all of it but the credentials in it that are CLIO's own or a model provider's
(:func:`is_credential`), and a script not the cloud keys CLIO's sources use (``AWS_*``). A
run may say instead which variables it needs (``sandbox.env``,
:mod:`clio_agent.gact.run_sandbox`): it then sees those and :data:`BASELINE`, nothing else.

What CLIO itself adds for the command (its Python, uv, scratch folder, proxy) comes on top
and is not part of the choice.
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Mapping, Sequence
from functools import cache

#: What a program needs to start and find its files, whatever a run lists: the search path,
#: the account and its folders, language, terminal, temp, and the machine's own proxy and
#: certificates. None of it names a service's credentials.
BASELINE: tuple[str, ...] = (
    *("PATH", "HOME", "USER", "LOGNAME", "SHELL", "PWD", "HOSTNAME"),
    *("LANG", "LANGUAGE", "LC_*", "TZ", "TERM", "COLORTERM", "NO_COLOR"),
    *("TMPDIR", "TEMP", "TMP", "XDG_*"),
    *("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"),
    *("http_proxy", "https_proxy", "all_proxy", "no_proxy"),
    *("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"),
    *("NODE_EXTRA_CA_CERTS", "GIT_SSL_CAINFO"),
    # Windows: without these a program does not start or finds no profile.
    *("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "PSMODULEPATH", "OS"),
    *("USERNAME", "USERPROFILE", "USERDOMAIN", "HOMEDRIVE", "HOMEPATH", "COMPUTERNAME"),
    *("APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "ALLUSERSPROFILE", "PUBLIC"),
    *("PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES"),
    *("NUMBER_OF_PROCESSORS", "PROCESSOR_*"),
)

#: CLIO's own credentials: never shown to a command, whatever a run lists. The model's
#: shell is not the authenticated human control channel, and ``CLIO_SECRET_*`` is meant
#: for plugin servers, ``CLIO_CRED_*`` for model accounts.
_OWN = ("CLIO_AUTH_TOKEN", "CLIO_GACT_BEARER_TOKEN", "CLIO_SECRET_*", "CLIO_CRED_*")

#: A variable's name, or a pattern with ``*``.
_NAME = re.compile(r"[A-Za-z_*][A-Za-z0-9_*()]*")


def _matches(name: str, patterns: Sequence[str]) -> bool:
    if os.name == "nt":  # its variable names have no case
        name, patterns = name.upper(), [pattern.upper() for pattern in patterns]
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


@cache
def _provider_keys() -> tuple[str, ...]:
    """The variables that hold a model provider's key."""

    from clio_agent.providers.catalog import as_cloud_api_key_env  # noqa: PLC0415

    # The catalog names no variable for Argonne, whose tokens are read under these two.
    argonne = ("CLIO_ARGONNE_TOKEN", "ALCF_INFERENCE_TOKEN")
    # GitHub's, which Copilot takes too. CLIO adds it to what gh and Git send, outside.
    github = ("GH_TOKEN", "GITHUB_TOKEN", "COPILOT_GITHUB_TOKEN")
    keys = sorted(set(as_cloud_api_key_env().values()))
    return ("CLIO_LM_API_KEY", *keys, *argonne, *github)


def is_credential(name: str) -> bool:
    """Whether ``name`` holds one of CLIO's own credentials or a model provider's key."""

    return _matches(name, (*_OWN, *_provider_keys()))


def without_own(source: Mapping[str, str]) -> dict[str, str]:
    """``source`` without the credentials of CLIO's own (``CLIO_SECRET_*`` and the like)."""

    return {key: value for key, value in source.items() if not _matches(key, _OWN)}


def check_name(name: object) -> str:
    """``name`` as an entry of a run's list.

    Raises:
        ValueError: It is no variable name, would show everything, or is a credential of
            CLIO's own.
    """

    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError(f"{name!r} is not the name of an environment variable (or one with *)")
    if not name.strip("*"):
        raise ValueError("'*' would show a command everything; name the variables it needs")
    if _matches(name, _OWN):
        raise ValueError(f"{name} holds a credential of CLIO's own, which no command may see")
    return name


def command_environ(
    listed: Sequence[str] | None, *, script: bool = False, source: Mapping[str, str] | None = None
) -> dict[str, str]:
    """The server's variables a command may see.

    Args:
        listed: The variables the run lists, or ``None`` for the default.
        script: The command is a ``run_code`` kernel.
        source: The environment to choose from. Default: this process's.
    """

    from clio_agent.arc.clio_core_indexer import environ_for_model  # noqa: PLC0415

    environ = dict(source) if source is not None else environ_for_model()
    if listed is None:
        cloud = ("AWS_*",) if script else ()
        return {k: v for k, v in environ.items() if not (is_credential(k) or _matches(k, cloud))}
    # A provider's key passes when the run names it; a pattern never picks one up.
    exact = [name for name in listed if "*" not in name]
    patterns = (*BASELINE, *listed)
    return {
        k: v
        for k, v in environ.items()
        if _matches(k, patterns)
        and not _matches(k, _OWN)
        and (not is_credential(k) or _matches(k, exact))
    }


__all__ = ["BASELINE", "check_name", "command_environ", "is_credential", "without_own"]
