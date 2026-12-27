"""Fetch plugin sources: local folders and git repositories pinned by commit.

A source is a local path, a git URL (``https://...git``, ``github:owner/repo``)
with an optional ref, or a git URL pinned to a commit. A source not written as a git
address is a folder even when it is not there, so a missing folder is reported as
missing rather than fetched with git. Pinned fetches are
content-addressed by ``(url, commit)`` so two marketplace entries that point
into the same commit (federated ``git-subdir`` entries) share one checkout.

Every value that reaches ``git`` comes from a marketplace file someone else wrote, so
none of it may be read as an option: a commit is hex, a ref passes
``git check-ref-format``, positional arguments follow ``--``, and a source a
marketplace *declares* (``declared=True``) must be a network URL. It never names a
folder on this machine, and ``file``/``ext`` transports are refused.

A pinned GitHub commit is fetched as GitHub's archive of that commit (:func:`_fetch_archive`),
one download whose header names the commit it holds, and cloned only when the archive
cannot be had. A machine with no usable git (a Mac without the Command Line Tools whose
install came from PyPI, a minimal Linux or Windows) fetches a GitHub ref the same way,
so the default marketplace installs during the install wherever git is missing.
"""

from __future__ import annotations

import base64
import contextlib
import contextvars
import hashlib
import logging
import os
import re
import shutil
import ssl
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import quote

from clio_agent.platform_paths import remove_tree, rename_extended, win_extended_path
from clio_agent.runtime.git_executable import GitUnavailableError, run_git

_GITHUB_VAULT_TOKEN: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "clio_plugin_source_github_token", default=None
)


def current_github_token() -> str | None:
    """Return the vaulted GitHub token bound to the current plugin fetch context, if any."""
    token = _GITHUB_VAULT_TOKEN.get()
    return token.strip() if isinstance(token, str) and token.strip() else None


@contextlib.contextmanager
def github_token_context(token: str | None) -> Iterator[None]:
    """Bind CLIO's vaulted GitHub token for private GitHub marketplace fetches in this scope."""
    cleaned = token.strip() if isinstance(token, str) and token.strip() else None
    reset = _GITHUB_VAULT_TOKEN.set(cleaned)
    try:
        yield
    finally:
        _GITHUB_VAULT_TOKEN.reset(reset)


class SourceError(RuntimeError):
    """A source could not be fetched. The message names the source and the cause."""


class GitMissingError(SourceError):
    """This machine has no usable git (the message says what to install)."""


logger = logging.getLogger(__name__)

#: Seconds a fetch's staging folder is left alone, in case that fetch is still running.
STAGING_GRACE_SECONDS = 600.0


@dataclass(frozen=True)
class FetchedSource:
    path: Path
    url: str
    commit: str
    local: bool
    #: Why ``commit`` is empty for a local source (typed, never silent).
    commit_reason: str = ""


def normalize_git_url(value: str) -> str:
    text = value.strip()
    if text.startswith("github:"):
        return f"https://github.com/{text.removeprefix('github:').strip('/')}.git"
    if text.count("/") == 1 and not text.startswith((".", "/", "~")) and ":" not in text:
        return f"https://github.com/{text}.git"
    return text


#: A source written as a git address: ``scheme://``, ``user@host:path`` or ``host.domain:path``.
_GIT_ADDRESS = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://|[\w.-]+@[\w.-]+:|[\w-]+(?:\.[\w-]+)+:")


def is_local(value: str) -> bool:
    """Whether ``value`` names a folder on this machine rather than a git repository.

    An existing path is local. A missing one is local too unless it is written as a git
    address (:data:`_GIT_ADDRESS`, ``github:owner/repo`` or ``owner/repo``), so a folder
    that is not there is reported as missing instead of being fetched with git.
    """
    text = value.strip()
    if Path(text).expanduser().exists():
        return True
    return not _GIT_ADDRESS.match(text) and normalize_git_url(text) == text


def cache_key(url: str, revision: str) -> str:
    """The fetch cache folder name of ``url`` at ``revision`` (a commit or a ref)."""
    return hashlib.sha256(f"{url}\0{revision}".encode()).hexdigest()[:20]


def fetch_cache_names(entry: dict[str, Any]) -> set[str]:
    """The fetch cache folders an installed marketplace ``entry``'s install filled (``fetch_cache``).

    An entry installed before that was recorded names only its own checkout, derived
    from its URL and revision the way :func:`fetch` keys it.
    """
    if "fetch_cache" in entry:
        return {str(name) for name in entry.get("fetch_cache") or []}
    url = str(entry.get("url") or "")
    if not url:
        return set()
    revision = entry.get("commit", "") if entry.get("pinned") else entry.get("ref", "")
    return {cache_key(url, str(revision or ""))}


_COMMIT = re.compile(r"[0-9a-f]{7,64}")
#: Transports a marketplace-declared source may use; ``file`` and ``ext`` never.
_DECLARED_URL = re.compile(r"(?:https|ssh|git)://[^\s]+|[\w.-]+@[\w.-]+:[^\s]+")
_PROTOCOLS = (
    "-c",
    "protocol.allow=never",
    "-c",
    "protocol.https.allow=always",
    "-c",
    "protocol.ssh.allow=always",
    "-c",
    "protocol.git.allow=always",
)
#: A GitHub https repository URL, the only kind fetched without git (``owner``, ``repo``).
_GITHUB_HTTPS = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?")
#: What ``git check-ref-format --allow-onelevel`` accepts, for a machine without git.
_REF = re.compile(r"(?!.*(?:\.\.|//|@\{|\.lock/|/\.))(?![/.])[A-Za-z0-9._/+-]+(?<![/.])(?<!\.lock)")
#: The largest repository archive a git-less fetch reads (a marketplace is about 1 MB).
ARCHIVE_MAX_BYTES = 256 * 1024 * 1024
#: An archive larger than this is held on disk beside the checkout while it unpacks.
_SPOOL_BYTES = 32 * 1024 * 1024

_GIT_SUBCOMMAND = re.compile(r"[A-Za-z][A-Za-z0-9-]*")
_MAX_GIT_ERROR_LINES = 12
_MAX_GIT_ERROR_CHARS = 1000
_PRIVATE_KEY_BLOCK = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)",
    re.S,
)
_GIT_EXTRAHEADER = re.compile(r"(?i)(\bhttp\.(?:[^\s=]+\.)?extraheader\s*=\s*)([^\r\n\"']+)")
_CREDENTIAL_HEADER = re.compile(
    r"(?i)\b((?:proxy-)?authorization|cookie|set-cookie|x-api-key|x-auth-token|private-token)"
    r"(\s*:\s*)([^\r\n\"']+)"
)
_AUTH_SCHEME = re.compile(r"(?i)\b(bearer|basic)\s+(?!\[redacted\])([A-Za-z0-9._~+/=-]{6,})")
_X_ACCESS_TOKEN = re.compile(r"(?i)\b(x-access-token:)([^\s\"'<>@]+)")
_HTTP_URL_USERINFO = re.compile(r"(?i)\b(https?://)([^/\s\"'<>]+)@")
_OTHER_URL_USERPASS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s:\"'<>]*:[^/\s\"'<>]+)@")
_URL_SECRET_PARAM = re.compile(
    r"(?i)([?&#;](?:access_token|refresh_token|id_token|auth_token|private_token|token|"
    r"api_key|apikey|key|secret|client_secret|password|passwd|passphrase|sig|signature|"
    r"code|credential|credentials|auth|authorization|pat|x-amz-credential|x-amz-signature|"
    r"x-amz-security-token)=)([^&#\s\"'<>]+)"
)
_KNOWN_TOKEN_SHAPES = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_-]{20,}"
    r"|sk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r")"
)
_REDACTED = "[redacted]"


def _git_operation_label(args: Sequence[str]) -> str:
    """Return the git verb from ``args``, skipping leading ``-c`` pairs and options."""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            break
        if arg == "-c":
            i += 2
            continue
        if arg.startswith("-"):
            i += 1
            continue
        return arg if _GIT_SUBCOMMAND.fullmatch(arg) else ""
    return ""


def _active_git_secrets(env_extra: Mapping[str, str] | None = None) -> list[str]:
    """Collect active credential values that must never appear in git error messages."""
    secrets: list[str] = []
    token = current_github_token()
    if token:
        secrets.append(token)
        secrets.append(base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii"))
    if env_extra:
        for key, value in env_extra.items():
            if not value:
                continue
            upper = key.upper()
            if upper.startswith("GIT_CONFIG_VALUE_") or any(
                marker in upper
                for marker in ("TOKEN", "SECRET", "PASSWORD", "AUTH", "CREDENTIAL", "KEY")
            ):
                secrets.append(value)
                for part in value.split():
                    if len(part) >= 8 and part.lower() not in {"authorization:", "basic", "bearer"}:
                        secrets.append(part)
    return sorted({s for s in secrets if s}, key=len, reverse=True)


def _redact_git_text(text: str, *, secrets: Iterable[str] = ()) -> str:
    """Remove credentials, auth headers, and URL secrets from git/source error text."""
    if not text:
        return ""
    cleaned = text
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, _REDACTED)
    cleaned = _PRIVATE_KEY_BLOCK.sub(_REDACTED, cleaned)
    cleaned = _GIT_EXTRAHEADER.sub(rf"\1{_REDACTED}", cleaned)
    cleaned = _CREDENTIAL_HEADER.sub(rf"\1\2{_REDACTED}", cleaned)
    cleaned = _AUTH_SCHEME.sub(rf"\1 {_REDACTED}", cleaned)
    cleaned = _X_ACCESS_TOKEN.sub(rf"\1{_REDACTED}", cleaned)
    cleaned = _HTTP_URL_USERINFO.sub(rf"\1{_REDACTED}@", cleaned)
    cleaned = _OTHER_URL_USERPASS.sub(rf"\1{_REDACTED}@", cleaned)
    cleaned = _URL_SECRET_PARAM.sub(rf"\1{_REDACTED}", cleaned)
    cleaned = _KNOWN_TOKEN_SHAPES.sub(_REDACTED, cleaned)
    return cleaned


def _format_git_error(stderr: str, stdout: str, *, secrets: Iterable[str] = ()) -> str:
    """Return bounded, redacted Git/SSH output in its original order and words."""
    raw = (stderr or "").strip() or (stdout or "").strip()
    if not raw:
        return ""
    redacted = _redact_git_text(raw.replace("\r\n", "\n"), secrets=secrets)
    lines: list[str] = []
    truncated = False
    for raw_line in redacted.split("\n"):
        if "\r" in raw_line:
            line = next((seg.strip() for seg in reversed(raw_line.split("\r")) if seg.strip()), "")
        else:
            line = raw_line.strip()
        if not line:
            continue
        if len(lines) >= _MAX_GIT_ERROR_LINES:
            truncated = True
            break
        lines.append(line)
    if not lines:
        return ""
    detail = "\n".join(lines)
    if len(detail) > _MAX_GIT_ERROR_CHARS:
        return f"{detail[: _MAX_GIT_ERROR_CHARS - 3].rstrip()}..."
    if truncated:
        return f"{detail}\n..."
    return detail


def _check_revision(source: str, ref: str, commit: str) -> None:
    safe_source = _redact_git_text(source)
    if commit and not _COMMIT.fullmatch(commit):
        raise SourceError(f"{safe_source}: commit {commit!r} is not a hexadecimal commit id")
    if ref.startswith("-"):
        raise SourceError(f"{safe_source}: ref {ref!r} is not a branch or tag name")
    if ref:
        try:
            _git(["check-ref-format", "--allow-onelevel", ref], timeout=10)
        except GitMissingError:
            if not _REF.fullmatch(ref):
                raise SourceError(
                    f"{safe_source}: ref {ref!r} is not a branch or tag name"
                ) from None
        except SourceError as exc:
            raise SourceError(f"{safe_source}: ref {ref!r} is not a branch or tag name") from exc


def _check_declared(url: str) -> None:
    if url.startswith("-") or not _DECLARED_URL.fullmatch(url):
        raise SourceError(
            f"{_redact_git_text(url)!r}: a marketplace may only point at an https, ssh or git URL, "
            "never a folder on this machine"
        )


def _github_git_env(token: str) -> dict[str, str]:
    """Pass a GitHub token strictly via ephemeral process env (never persisted to git config)."""
    encoded = base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")
    existing_count = 0
    try:
        existing_count = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
    except ValueError:
        existing_count = 0
    idx = max(0, existing_count)
    return {
        "GIT_CONFIG_COUNT": str(idx + 1),
        f"GIT_CONFIG_KEY_{idx}": "http.https://github.com/.extraheader",
        f"GIT_CONFIG_VALUE_{idx}": f"AUTHORIZATION: basic {encoded}",
    }


def _git(
    args: list[str],
    cwd: Path | None = None,
    timeout: int = 600,
    *,
    env_extra: dict[str, str] | None = None,
) -> str:
    operation = _git_operation_label(args)
    prefix = f"git {operation}" if operation else "git"
    if os.name == "nt":
        # A marketplace's deepest files can pass MAX_PATH below a long store root.
        args = ["-c", "core.longpaths=true", *args]
    child_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if env_extra:
        child_env.update(env_extra)
    try:
        completed = run_git(
            args,
            cwd=cwd,
            env=child_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except GitUnavailableError as exc:
        secrets = _active_git_secrets(env_extra)
        raise GitMissingError(
            f"{prefix} failed: {_redact_git_text(str(exc), secrets=secrets)}"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise SourceError(f"{prefix} timed out after {timeout}s") from exc
    except OSError as exc:
        secrets = _active_git_secrets(env_extra)
        raise SourceError(
            f"{prefix} failed: {_redact_git_text(str(exc), secrets=secrets)}"
        ) from exc
    if completed.returncode != 0:
        secrets = _active_git_secrets(env_extra)
        detail = _format_git_error(completed.stderr, completed.stdout, secrets=secrets)
        message = (
            f"{prefix} failed: {detail}"
            if detail
            else f"{prefix} failed (exit code {completed.returncode})"
        )
        raise SourceError(message)
    return completed.stdout.strip()


def git_with_optional_github_auth(
    args: list[str], url: str, *, cwd: Path | None = None, timeout: int = 600
) -> str:
    """Run ``_git`` unauthenticated first; retry with CLIO's vaulted GitHub token for private repos."""
    try:
        return _git(args, cwd=cwd, timeout=timeout)
    except GitMissingError:
        raise
    except SourceError:
        token = current_github_token()
        if not token or _GITHUB_HTTPS.fullmatch(url) is None:
            raise
        return _git(args, cwd=cwd, timeout=timeout, env_extra=_github_git_env(token))


def fetch(
    source: str, *, cache: Path, ref: str = "", commit: str = "", declared: bool = False
) -> FetchedSource:
    """Fetch ``source`` and return a local path holding exactly that revision.

    ``declared`` marks a source a marketplace file names (a git plugin or a
    federated marketplace) rather than one the person typed: it must be a network URL.
    """

    _check_revision(source, ref, commit)
    local = not declared and is_local(source)
    if declared:
        _check_declared(normalize_git_url(source))
    elif local and not Path(source).expanduser().exists():
        missing = Path(source).expanduser().resolve()
        raise SourceError(f"the marketplace folder {missing} doesn't exist")
    elif local and not commit:
        path = Path(source).expanduser().resolve()
        head = ""
        if (path / ".git").exists():
            try:
                head = _git(["rev-parse", "HEAD"], cwd=path, timeout=30)
            except SourceError as exc:
                # A local folder installs without a commit; say why it has none.
                logger.warning(
                    "plugin source commit unknown reason=local_git_head_unreadable path=%s error=%s",
                    path,
                    exc,
                )
                return FetchedSource(
                    path=path,
                    url=str(path),
                    commit="",
                    local=True,
                    commit_reason="local_git_head_unreadable",
                )
        return FetchedSource(
            path=path,
            url=str(path),
            commit=head,
            local=True,
            commit_reason="" if head else "local_folder_not_git",
        )
    url = str(Path(source).expanduser().resolve()) if local else normalize_git_url(source)
    if url.startswith("-"):
        raise SourceError(f"{url!r} is not a git URL")
    key = cache_key(url, commit or ref)
    target = cache / key
    if commit and ((target / ".git").exists() or _archive_marker(cache, key).is_file()):
        return FetchedSource(path=target, url=url, commit=commit, local=False)
    _sweep_staging(cache, key, older_than=STAGING_GRACE_SECONDS)
    staging = _new_staging(cache, key)
    try:
        wanted = commit or ref or "HEAD"
        # A pinned GitHub commit is one archive download, not a clone: the same tree,
        # checked against the pin from the archive's own header. Git fetches it when
        # the archive cannot be had.
        archive = github_archive_url(url, commit) if commit and not local else None
        head = ""
        archive_error: SourceError | None = None
        if archive is not None:
            try:
                head = _fetch_archive(archive, staging, url=url, reason="pinned_commit")
            except SourceError as exc:
                archive_error = exc
                logger.info("plugin source archive unavailable, cloning url=%s error=%s", url, exc)
                _discard(staging)
                staging = _new_staging(cache, key)
        if not head:
            try:
                _git(["init", "-q"], cwd=staging, timeout=60)
            except GitMissingError:
                if archive_error is not None:
                    raise archive_error from None
                archive = None if local else github_archive_url(url, wanted)
                if archive is None:
                    raise
                head = _fetch_archive(archive, staging, url=url, reason="git_unavailable")
            else:
                _git(["remote", "add", "--", "origin", url], cwd=staging, timeout=30)
                protocols = [] if local else list(_PROTOCOLS)
                git_with_optional_github_auth(
                    [*protocols, "fetch", "-q", "--depth", "1", "--", "origin", wanted],
                    url,
                    cwd=staging,
                )
                _git(["checkout", "-q", "--detach", "FETCH_HEAD", "--"], cwd=staging, timeout=120)
                head = _git(["rev-parse", "HEAD"], cwd=staging, timeout=30)
        unpacked = not (staging / ".git").exists()
        safe_url = _redact_git_text(url)
        if commit and not head.startswith(commit[:12]):
            raise SourceError(f"{safe_url}: fetched {head} but the pin is {commit}")
        try:
            # The marker goes first: a checkout half removed is never taken as fetched.
            _archive_marker(cache, key).unlink(missing_ok=True)
            remove_tree(target)
        except OSError as exc:
            raise SourceError(f"{safe_url}: cannot replace the previous checkout: {exc}") from exc
        try:
            rename_extended(staging, target)
        except OSError as exc:
            raise SourceError(f"{safe_url}: cannot move the checkout into {target}: {exc}") from exc
        if unpacked:
            try:
                _archive_marker(cache, key).write_text(head, encoding="utf-8")
            except OSError as exc:
                # Only the next install's cache hit is lost: it downloads the archive again.
                logger.warning("plugin source archive marker not written key=%s error=%s", key, exc)
    except BaseException:
        _discard(staging)
        raise
    return FetchedSource(path=target, url=url, commit=head, local=False)


def _new_staging(cache: Path, key: str) -> Path:
    # Each fetch stages in its own folder, so a leftover nothing could delete (an
    # earlier crash, a file another process held) never blocks the next fetch.
    staging = cache / f".{key}.partial-{uuid.uuid4().hex[:12]}"
    try:
        staging.mkdir(parents=True)
    except OSError as exc:
        raise SourceError(f"cannot create the fetch folder {staging}: {exc}") from exc
    return staging


def _archive_marker(cache: Path, key: str) -> Path:
    """Beside an unpacked archive checkout (it has no ``.git``): the commit it holds."""
    return cache / f".{key}.archive"


def github_archive_url(url: str, revision: str) -> str | None:
    """GitHub's tar.gz archive of ``url`` at ``revision``, or ``None`` for another host."""
    match = _GITHUB_HTTPS.fullmatch(url)
    if match is None:
        return None
    owner, repo = match.groups()
    return f"https://codeload.github.com/{owner}/{repo}/tar.gz/{quote(revision, safe='/')}"


class _Capped:
    """A response read through, refusing to read past ``limit`` bytes."""

    def __init__(self, stream: BinaryIO, limit: int) -> None:
        self._stream = stream
        self._limit = limit
        self.read_bytes = 0

    def read(self, size: int = -1) -> bytes:
        data = self._stream.read(size)
        self.read_bytes += len(data)
        if self.read_bytes > self._limit:
            raise SourceError(f"the archive is larger than {self._limit} bytes")
        return data


def _github_api_tarball_url(url: str, archive: str) -> str | None:
    match = _GITHUB_HTTPS.fullmatch(url)
    if match is None:
        return None
    owner, repo = match.groups()
    marker = f"/{owner}/{repo}/tar.gz/"
    idx = archive.find(marker)
    if idx < 0:
        return None
    revision = archive[idx + len(marker) :]
    return f"https://api.github.com/repos/{owner}/{repo}/tarball/{revision}"


def _open_archive(archive: str, *, github_token: str | None = None, repo_url: str = "") -> BinaryIO:
    import truststore  # noqa: PLC0415 - a dependency; only a git-less fetch needs it

    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    target = archive
    headers = {"User-Agent": "clio-agent"}
    if github_token:
        api_url = _github_api_tarball_url(repo_url, archive)
        if api_url:
            target = api_url
            headers["Authorization"] = f"Bearer {github_token}"
            headers["Accept"] = "application/vnd.github+json"
    request = urllib.request.Request(target, headers=headers)
    return urllib.request.urlopen(request, timeout=60, context=context)  # noqa: S310 - https


def _fetch_archive(archive: str, staging: Path, *, url: str, reason: str) -> str:
    """Unpack GitHub's ``archive`` into ``staging``; returns the commit it holds.

    The same tree a shallow clone checks out, without ``.git``: GitHub names the
    commit in the archive's global header, and ``fetch`` checks it against the pin.
    Members are unpacked with the ``data`` filter (no absolute paths, nothing outside
    ``staging``, no devices) below the archive's one top folder.
    """
    started = time.monotonic()

    def _open_with_optional_auth() -> BinaryIO:
        try:
            return _open_archive(archive)
        except urllib.error.HTTPError as exc:
            token = current_github_token()
            if exc.code in (401, 403, 404) and token and _GITHUB_HTTPS.fullmatch(url):
                return _open_archive(archive, github_token=token, repo_url=url)
            raise

    try:
        with (
            _open_with_optional_auth() as response,
            tempfile.SpooledTemporaryFile(_SPOOL_BYTES, dir=str(staging.parent)) as spool,
        ):
            capped = _Capped(response, ARCHIVE_MAX_BYTES)
            shutil.copyfileobj(capped, spool, 1024 * 1024)
            spool.seek(0)
            with tarfile.open(fileobj=spool, mode="r:gz") as bundle:
                _unpack(bundle, staging)
                head = str(bundle.pax_headers.get("comment", "")).strip()
    except (SourceError, OSError, tarfile.TarError, ValueError) as exc:
        secrets = _active_git_secrets()
        raise SourceError(
            f"{_redact_git_text(url, secrets=secrets)}: GitHub's archive failed: "
            f"{_redact_git_text(str(exc), secrets=secrets)}"
        ) from exc
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head):
        raise SourceError(f"{_redact_git_text(url)}: GitHub's archive names no commit")
    logger.info(
        "plugin source fetched without git reason=%s url=%s commit=%s bytes=%d seconds=%.1f",
        reason,
        _redact_git_text(url),
        head,
        capped.read_bytes,
        time.monotonic() - started,
    )
    return head


def _inner_members(bundle: tarfile.TarFile) -> Iterator[tarfile.TarInfo]:
    """The archive's members below its one ``<repo>-<commit>/`` top folder, renamed."""
    for member in bundle:
        _, _, inner = member.name.partition("/")
        if not inner:
            continue
        member.name = inner
        if member.islnk():
            member.linkname = member.linkname.partition("/")[2]
        yield member


def _plain_name(name: str) -> bool:
    """Whether ``name`` joins below a destination exactly as ``realpath`` resolves it there.

    True for a relative ``/``-separated name whose every part is an ordinary file name: no
    empty, ``.`` or ``..`` part, no drive, and nothing the platform reserves (on Windows a
    device name, a stream ``:``, a trailing dot or space, which ``realpath`` rewrites).
    Below a folder holding no link, such a name cannot leave it.
    """
    if not name or os.path.isabs(name) or os.path.splitdrive(name)[0]:
        return False
    if os.sep != "/" and os.sep in name:
        return False
    if any(part in ("", ".", "..") for part in name.split("/")):
        return False
    reserved = getattr(os.path, "isreserved", None)
    return not (callable(reserved) and reserved(name))


def _data_view(member: tarfile.TarInfo) -> tarfile.TarInfo:
    """``tarfile.data_filter``'s result for a regular file or folder with a plain name
    below a link-free destination: its containment check holds by construction, so only
    the attributes are rewritten (the same safe modes, no ownership)."""
    mode: int | None = member.mode
    if mode is not None:
        if member.isdir():
            mode = None
        else:
            mode &= 0o755
            if not mode & 0o100:
                mode &= ~0o111
            mode |= 0o600
    # uid/gid/uname/gname=None is valid at runtime (tarfile docs); the stubs type them int/str.
    return member.replace(mode=mode, uid=None, gid=None, uname=None, gname=None, deep=False)  # type: ignore[arg-type]


def _unpack(bundle: tarfile.TarFile, staging: Path) -> None:
    """``bundle.extractall(staging, filter="data")``, its regular files written in parallel.

    Every member passes the ``data`` filter before anything is written. Regular files go
    first, overlapped (each waits on the disk, which on a network or scanned file system is
    most of an unpack); links, directories and the directories' times follow through
    ``extractall`` itself, as a serial unpack leaves them.

    ``staging`` is new and empty, and no link is made in it before the regular files are
    written, so a plain-named file (:func:`_plain_name`) is filtered without the per-member
    ``realpath`` (a system call per path part, slow on Windows). So is a plain-named folder
    until the first link member: once a link may exist, a plain name can lead through it,
    and every later member is resolved by ``tarfile.data_filter`` itself.
    """
    destination = str(staging.absolute())
    files: dict[str, tuple[tarfile.TarInfo, tarfile.TarInfo]] = {}
    rest: list[tarfile.TarInfo] = []
    for member in _inner_members(bundle):
        if member.isreg():
            filtered = (
                _data_view(member)
                if _plain_name(member.name)
                else tarfile.data_filter(member, destination)
            )
            files[member.name] = (member, filtered)
        else:
            rest.append(member)
    if files:
        workers = min(8, max(2, os.cpu_count() or 2), len(files))
        slots = threading.BoundedSemaphore(workers * 4)

        def write(path: str, data: bytes, filtered: tarfile.TarInfo) -> None:
            try:
                with open(path, "wb") as out:
                    out.write(data)
                if filtered.mode is not None:
                    os.chmod(path, filtered.mode)
                if filtered.mtime is not None:
                    os.utime(path, (filtered.mtime, filtered.mtime))
            finally:
                slots.release()

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="clio-unpack") as pool:
            futures = []
            for member, filtered in files.values():
                path = win_extended_path(os.path.join(destination, filtered.name))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                source = bundle.extractfile(member)
                data = source.read() if source is not None else b""
                slots.acquire()
                futures.append(pool.submit(write, path, data, filtered))
            for future in futures:
                future.result()
    linked = False

    def resolve(member: tarfile.TarInfo, path: str) -> tarfile.TarInfo:
        nonlocal linked
        linked = linked or member.islnk() or member.issym()
        if not linked and member.isdir() and _plain_name(member.name):
            filtered = _data_view(member)
        else:
            filtered = tarfile.data_filter(member, path)
        # tarfile joins the name again when restoring directory times. Windows
        # extended paths require native separators even for that final pass.
        if os.sep != "/" and filtered.isdir():
            return filtered.replace(name=filtered.name.replace("/", os.sep), deep=False)
        return filtered

    bundle.extractall(win_extended_path(destination), members=rest, filter=resolve)


def _discard(staging: Path) -> None:
    try:
        remove_tree(staging)
    except OSError as exc:
        # Uniquely named, so it blocks nothing; the next fetch or an uninstall retries.
        logger.warning("plugin source staging left behind path=%s error=%s", staging, exc)


def _sweep_staging(cache: Path, key: str, *, older_than: float) -> None:
    """Delete ``key``'s staging folders left by a fetch that stopped (logged, never fatal).

    The un-suffixed ``.<key>.partial`` of earlier releases is never in use; a suffixed
    one younger than ``older_than`` seconds may be a fetch still running.
    """
    if not cache.is_dir():
        return
    now = time.time()
    for folder in cache.glob(f".{key}.partial*"):
        if folder.name != f".{key}.partial":
            try:
                if now - folder.stat().st_mtime < older_than:
                    continue
            except OSError:
                continue
        try:
            remove_tree(folder)
        except OSError as exc:
            logger.warning("stale plugin source staging kept path=%s error=%s", folder, exc)


def detach_cached(cache: Path, name: str) -> tuple[list[Path], list[str]]:
    """Atomically detach disposable cache ``cache/name`` for deletion outside ``store.lock``.

    Must be called while ``store.lock`` is held. Unlinks the archive marker first and
    renames ``cache/name`` (plus any stale staging folders) to uniquely named sibling
    tombstones so a concurrent reinstall cannot be deleted after the lock is released.
    If a rename fails with ``OSError`` (e.g. an open handle on Windows), falls back to
    synchronized removal while the lock is still held.

    Returns ``(detached_tombstones, failure_messages)`` so a failure on one target
    never drops cleanup or reporting responsibility for earlier or later targets.
    """
    if not name or name != Path(name).name or name.startswith("."):
        return [], []
    detached: list[Path] = []
    failures: list[str] = []
    marker = _archive_marker(cache, name)
    try:
        marker.unlink(missing_ok=True)
    except OSError as exc:
        failures.append(f"{marker}: {exc}")
    targets: list[Path] = []
    target = cache / name
    if target.exists():
        targets.append(target)
    if cache.is_dir():
        now = time.time()
        for folder in sorted(cache.glob(f".{name}.partial*")):
            if folder.name != f".{name}.partial":
                try:
                    if now - folder.stat().st_mtime < STAGING_GRACE_SECONDS:
                        continue
                except OSError:
                    continue
            targets.append(folder)
    for item in targets:
        trash = cache / f".{name}.trash-{uuid.uuid4().hex[:12]}"
        try:
            rename_extended(item, trash)
        except FileNotFoundError:
            continue
        except OSError:
            try:
                remove_tree(item)
            except OSError as exc:
                failures.append(f"{item}: {exc}")
        else:
            detached.append(trash)
    return detached, failures


def remove_cached(cache: Path, name: str) -> None:
    """Delete the fetched checkout ``cache/name`` and every staging folder of it.

    Raises:
        TreeRemovalError: a folder could not be deleted (it names the folder).
    """
    if not name or name != Path(name).name or name.startswith("."):
        return
    _archive_marker(cache, name).unlink(missing_ok=True)
    remove_tree(cache / name)
    if cache.is_dir():
        for folder in cache.glob(f".{name}.partial*"):
            remove_tree(folder)
