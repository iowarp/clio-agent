"""Detached marketplace updates: floor checks, branch tracking, compatibility, and lookback."""

from __future__ import annotations

import contextlib
import json
import logging
import re
import ssl
import urllib.error
import urllib.request
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from filelock import FileLock
from filelock import Timeout as FileLockTimeout

from clio_agent.plugins.marketplace import CLAUDE_INDEX, NATIVE_INDEX
from clio_agent.plugins.package_files import source_stamp
from clio_agent.plugins.sources import (
    _GITHUB_HTTPS,
    _PROTOCOLS,
    GitMissingError,
    SourceError,
    _check_revision,
    _git,
    cache_key,
    current_github_token,
    fetch_cache_names,
    git_with_optional_github_auth,
    is_local,
    normalize_git_url,
)

if TYPE_CHECKING:
    from clio_agent.plugins.store import PluginStore

logger = logging.getLogger(__name__)

#: Maximum number of first-parent commits to inspect when the branch tip requires a newer CLIO.
MAX_COMPAT_LOOKBACK = 20

_VERSION_RE = re.compile(
    r"^\s*v?(\d+(?:\.\d+){0,3})(?:[-.]?(a|alpha|b|beta|rc|dev)\.?(\d*))?(?:\+.*)?\s*$",
    re.IGNORECASE,
)
_PRE_RANK = {"dev": -1, "a": 0, "alpha": 0, "b": 1, "beta": 1, "rc": 2}
_HEX_SHA = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")


@dataclass(frozen=True)
class UpdateCandidate:
    """Result of checking a branch's remote tip and compatibility lookback."""

    status: str  # "update_available" | "incompatible" | "below_floor" | "up_to_date" | "error"
    candidate_commit: str = ""
    remote_commit: str = ""
    min_clio_version: str = ""
    required_clio_version: str = ""
    reason: str = ""
    error: str = ""
    lookback_checked: int = 0


def current_clio_version() -> str:
    """The running CLIO version string (e.g. ``0.9.7.3``)."""

    from clio_agent import __version__  # noqa: PLC0415

    return str(__version__ or "0.0.0")


def parse_clio_version(value: str) -> tuple[tuple[int, int, int, int], int, int]:
    """Parse a 1- to 4-part dotted CLIO version (with optional prerelease) into a comparable tuple."""
    text = str(value or "").strip()
    match = _VERSION_RE.match(text)
    if match is None:
        raise ValueError(f"invalid CLIO version: {value!r}")
    nums = [int(part) for part in match.group(1).split(".")]
    while len(nums) < 4:
        nums.append(0)
    pre_kind = (match.group(2) or "").lower()
    pre_rank = _PRE_RANK[pre_kind] if pre_kind else 3
    pre_num = int(match.group(3) or 0) if pre_kind else 0
    return (nums[0], nums[1], nums[2], nums[3]), pre_rank, pre_num


def clio_version_compatible(min_version: str, running_version: str | None = None) -> bool:
    """Return whether ``running_version`` satisfies ``min_version``."""

    required = str(min_version or "").strip()
    if not required:
        return True
    running = running_version if running_version is not None else current_clio_version()
    try:
        return parse_clio_version(running) >= parse_clio_version(required)
    except ValueError as exc:
        logger.warning(
            "marketplace min_clio_version unreadable reason=min_clio_version_invalid "
            "min_clio_version=%r running=%r error=%s",
            required,
            running,
            exc,
        )
        return True


def extract_min_clio_version(data: Mapping[str, Any]) -> str:
    """Extract ``min_clio_version`` from a parsed marketplace manifest."""

    raw = data.get("min_clio_version")
    if not raw and isinstance(data.get("metadata"), Mapping):
        raw = data["metadata"].get("min_clio_version")
    return str(raw or "").strip()


def read_manifest_min_clio_version(root: Path) -> str:
    """Read ``min_clio_version`` from an on-disk marketplace snapshot or checkout."""

    for rel in (NATIVE_INDEX, CLAUDE_INDEX):
        path = root / rel
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return ""
            if isinstance(data, Mapping):
                return extract_min_clio_version(data)
    return ""


def _git_commit_exists(repo: Path, commit: str) -> bool:
    """Return whether ``commit`` resolves to a commit object in ``repo``."""

    if not commit or not (repo / ".git").exists():
        return False
    from clio_agent.runtime.git_executable import GitUnavailableError, run_git  # noqa: PLC0415

    try:
        proc = run_git(
            ["cat-file", "-e", f"{commit}^{{commit}}"],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (GitUnavailableError, OSError):
        return False
    return proc.returncode == 0


def _git_is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool | None:
    """Return True/False if git knows ancestry in ``repo``, else None."""

    if not (repo / ".git").exists():
        return None
    from clio_agent.runtime.git_executable import GitUnavailableError, run_git  # noqa: PLC0415

    try:
        proc = run_git(
            ["merge-base", "--is-ancestor", ancestor, descendant],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (GitUnavailableError, OSError):
        return None
    if proc.returncode == 0:
        return True
    # A shallow boundary can hide ancestry, so only trust negative answers on complete history.
    if (repo / ".git" / "shallow").is_file():
        return None
    if proc.returncode == 1:
        return False
    # Exit 128 when descendant exists in a complete graph means ancestor is absent from its history.
    if proc.returncode == 128 and _git_commit_exists(repo, descendant):
        return False
    return None


def _effective_floor_commit(entry: Mapping[str, Any]) -> str:
    """Return the enforced floor commit for ``entry``, or empty when the user overrode ``ref``."""

    if bool(entry.get("custom_ref")):
        return ""
    return str(entry.get("floor_commit") or "").strip()


def _github_compare_is_ancestor(
    url: str,
    ancestor: str,
    descendant: str,
    *,
    timeout: int = 15,
) -> bool | None:
    """Fast-path ancestry check via GitHub's compare API; returns None to fall back to git."""

    gh = _github_owner_repo(url)
    if gh is None:
        return None
    owner, repo = gh
    compare_url = f"https://api.github.com/repos/{owner}/{repo}/compare/{ancestor}...{descendant}"
    try:
        data = _https_get_json(compare_url, timeout=timeout)
    except (urllib.error.URLError, OSError, ValueError):
        return None
    status = str(data.get("status") or "").strip().lower()
    if status in ("ahead", "identical"):
        return True
    if status in ("behind", "diverged"):
        return False
    return None


def _ensure_ancestry_repo(
    repo: Path,
    url: str,
    ref: str,
    *,
    descendant: str,
    timeout: int = 90,
) -> Path:
    """Ensure ``repo`` holds complete commit ancestry for ``descendant`` under ``_locked_check_repo``."""

    repo.mkdir(parents=True, exist_ok=True)
    git_dir = repo / ".git"
    if not git_dir.exists():
        _git(["init", "-q"], cwd=repo, timeout=30)
        _git(["remote", "add", "--", "origin", url], cwd=repo, timeout=15)
    elif not (git_dir / "HEAD").is_file():
        raise SourceError(f"{url}: check repository {repo} is incomplete or corrupt")
    else:
        try:
            current_url = _git(["remote", "get-url", "origin"], cwd=repo, timeout=15)
        except SourceError as exc:
            if "no such remote" in str(exc).lower():
                _git(["remote", "add", "--", "origin", url], cwd=repo, timeout=15)
            else:
                raise
        else:
            if current_url != url:
                _git(["remote", "set-url", "--", "origin", url], cwd=repo, timeout=15)

    shallow = (git_dir / "shallow").is_file()
    if not shallow and _git_commit_exists(repo, descendant):
        return repo

    def _fetch_target(target: str) -> None:
        unshallow = ["--unshallow"] if (git_dir / "shallow").is_file() else []
        use_filter = url.startswith(("https://", "http://", "ssh://", "git://", "git@"))
        if use_filter:
            try:
                git_with_optional_github_auth(
                    [
                        *_PROTOCOLS,
                        "fetch",
                        "-q",
                        "--no-tags",
                        "--filter=blob:none",
                        *unshallow,
                        "--",
                        "origin",
                        target,
                    ],
                    url,
                    cwd=repo,
                    timeout=timeout,
                )
                return
            except SourceError:
                pass
        git_with_optional_github_auth(
            [*_PROTOCOLS, "fetch", "-q", "--no-tags", *unshallow, "--", "origin", target],
            url,
            cwd=repo,
            timeout=timeout,
        )

    _fetch_target(ref or "HEAD")
    if descendant and not _git_commit_exists(repo, descendant):
        _fetch_target(descendant)
    return repo


def _is_commit_ancestor(
    url: str,
    ref: str,
    *,
    ancestor: str,
    descendant: str,
    cache: Path,
    timeout: int = 90,
) -> bool | None:
    """Return whether ``ancestor`` is an ancestor of ``descendant``, or None when unverifiable."""

    if not ancestor or ancestor == descendant:
        return True
    if not descendant:
        return None
    norm = normalize_git_url(url)
    gh_result = _github_compare_is_ancestor(norm, ancestor, descendant)
    if gh_result is not None:
        return gh_result
    try:
        with _locked_check_repo(cache, norm, ref) as repo:
            _ensure_ancestry_repo(repo, norm, ref, descendant=descendant, timeout=timeout)
            return _git_is_ancestor(repo, ancestor, descendant)
    except (SourceError, GitMissingError, OSError) as exc:
        logger.warning(
            "marketplace floor ancestry check failed reason=floor_ancestry_check_failed "
            "url=%s ref=%s ancestor=%s descendant=%s error=%s",
            norm,
            ref,
            ancestor,
            descendant,
            exc,
        )
        return None


def _copy_verified_floor_commits(raw: Any) -> dict[str, list[str]]:
    """Normalize a persisted ``{floor_commit: [verified_descendant_commits]}`` map."""

    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, list[str]] = {}
    for floor_sha, commits in raw.items():
        if not isinstance(floor_sha, str) or not floor_sha or not isinstance(commits, list):
            continue
        cleaned = list(dict.fromkeys(str(c) for c in commits if isinstance(c, str) and c))
        if cleaned:
            out[floor_sha] = cleaned
    return out


def should_install_default_floor(
    installed: Mapping[str, Any] | None,
    *,
    source: str,
    pin_commit: str,
    default_branch: str,
    cache: Path,
) -> tuple[bool, str]:
    """Return ``(should_install, reason)`` for the shipped default pin; never downgrades."""
    if not installed:
        return True, "not_installed"
    norm_source = normalize_git_url(source)
    if (
        str(installed.get("source") or "") != source
        and str(installed.get("url") or "") != norm_source
    ):
        return True, "source_changed"
    installed_commit = str(installed.get("commit") or "")
    if installed_commit == pin_commit:
        return False, "at_floor"
    if not installed_commit:
        return True, "missing_commit"

    installed_ref = str(installed.get("ref") or "").strip()
    if bool(installed.get("custom_ref")) or (installed_ref and installed_ref != default_branch):
        return False, "custom_ref"
    if bool(installed.get("pinned")) and installed_ref:
        return False, "pinned"

    verified = _copy_verified_floor_commits(installed.get("verified_floor_commits"))
    if installed_commit in verified.get(pin_commit, ()):
        return False, "verified_past_floor"

    candidate_repos = [cache / name for name in fetch_cache_names(dict(installed))]
    candidate_repos.append(
        cache / f".check-{cache_key(norm_source, installed_ref or default_branch)}"
    )
    for repo in candidate_repos:
        if not repo.is_dir():
            continue
        if _git_is_ancestor(repo, pin_commit, installed_commit) is True:
            return False, "ahead_of_new_floor"
        if _git_is_ancestor(repo, installed_commit, pin_commit) is True:
            return True, "older_than_new_floor"

    seen = {str(c) for c in (installed.get("seen_commits") or []) if c}
    floor = str(installed.get("floor_commit") or "")
    if pin_commit in seen or floor == pin_commit:
        ancestry = _is_commit_ancestor(
            norm_source,
            installed_ref or default_branch,
            ancestor=pin_commit,
            descendant=installed_commit,
            cache=cache,
            timeout=15,
        )
        if ancestry is False:
            return True, "below_recorded_floor"
        if ancestry is True:
            return False, "ahead_of_new_floor"
        return False, "past_floor_recorded"
    if floor and installed_commit == floor:
        return True, "older_than_new_floor"

    if (
        _is_commit_ancestor(
            norm_source,
            installed_ref or default_branch,
            ancestor=pin_commit,
            descendant=installed_commit,
            cache=cache,
            timeout=15,
        )
        is True
    ):
        return False, "ahead_of_new_floor"
    if (
        _is_commit_ancestor(
            norm_source,
            installed_ref or default_branch,
            ancestor=installed_commit,
            descendant=pin_commit,
            cache=cache,
            timeout=15,
        )
        is True
    ):
        return True, "older_than_new_floor"

    return False, "ancestry_unknown_keep_installed"


def _https_get_json(url: str, *, timeout: int = 15) -> dict[str, Any]:
    import truststore  # noqa: PLC0415

    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    base_headers = {"User-Agent": "clio-agent", "Accept": "application/vnd.github+json"}

    def _fetch(headers: dict[str, str]) -> dict[str, Any]:
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:  # noqa: S310
            data = json.loads(response.read().decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("unexpected JSON response")
        return data

    try:
        return _fetch(base_headers)
    except urllib.error.HTTPError as exc:
        token = current_github_token()
        if (
            exc.code in (401, 403, 404)
            and token
            and url.startswith(("https://api.github.com/", "https://raw.githubusercontent.com/"))
        ):
            return _fetch({**base_headers, "Authorization": f"Bearer {token}"})
        raise


def _github_owner_repo(url: str) -> tuple[str, str] | None:
    match = _GITHUB_HTTPS.fullmatch(url)
    if match is None:
        return None
    return match.group(1), match.group(2)


def _pick_ls_remote_sha(output: str, *, preferred_refs: tuple[str, ...] = ()) -> str:
    """Pick the commit SHA from ``git ls-remote`` output, preferring peeled ``^{}`` tags.

    When ``preferred_refs`` is given and the output contains named refs, only exact
    refname matches are accepted so ``git ls-remote`` suffix matches (such as
    ``refs/heads/team/release`` for bare ``release``) cannot shadow a missing ref.
    A single-token SHA line with no refname is still accepted for minimal fixtures.
    """
    by_ref: dict[str, str] = {}
    bare_sha = ""
    peeled = ""
    direct = ""
    for line in output.splitlines():
        parts = line.split()
        if not parts or not _HEX_SHA.fullmatch(parts[0]):
            continue
        sha = parts[0]
        if len(parts) >= 2:
            refname = parts[1]
            by_ref.setdefault(refname, sha)
            if refname.endswith("^{}") and not peeled:
                peeled = sha
            elif not direct:
                direct = sha
        elif not bare_sha:
            bare_sha = sha
    if preferred_refs:
        for refname in preferred_refs:
            if refname in by_ref:
                return by_ref[refname]
        return "" if by_ref else bare_sha
    return peeled or direct or bare_sha


def ls_remote_head(url: str, ref: str = "", *, timeout: int = 15) -> tuple[str, str, str]:
    """Resolve the remote head commit of ``ref`` (or ``HEAD``) without cloning.

    Returns ``(commit_sha, error_code, error_message)``.
    """

    norm = normalize_git_url(url)
    if not ref:
        primary_refs = ["HEAD"]
        primary_preferred: tuple[str, ...] = ("HEAD",)
    elif ref.startswith("refs/"):
        primary_refs = [ref, f"{ref}^{{}}"]
        primary_preferred = (f"{ref}^{{}}", ref)
    else:
        primary_refs = [f"refs/heads/{ref}"]
        primary_preferred = (f"refs/heads/{ref}",)
    try:
        output = git_with_optional_github_auth(
            [*_PROTOCOLS, "ls-remote", "--", norm, *primary_refs], norm, timeout=timeout
        )
    except GitMissingError:
        gh = _github_owner_repo(norm)
        if gh is None:
            return "", "git_unavailable", "git is not installed on this host"
        owner, repo = gh
        api_ref = ref or "HEAD"
        try:
            data = _https_get_json(
                f"https://api.github.com/repos/{owner}/{repo}/commits/{api_ref}",
                timeout=timeout,
            )
            sha = str(data.get("sha") or "").strip()
            if _HEX_SHA.fullmatch(sha):
                return sha, "", ""
            return "", "ref_not_found", f"Branch {ref or 'HEAD'!r} did not resolve to a commit"
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return "", "remote_unreachable", str(exc)
    except SourceError as exc:
        return "", "remote_unreachable", str(exc)

    sha = _pick_ls_remote_sha(output, preferred_refs=primary_preferred)
    if sha:
        return sha, "", ""
    if ref and not ref.startswith("refs/"):
        fallback_refs = [f"refs/tags/{ref}", f"refs/tags/{ref}^{{}}", ref, f"{ref}^{{}}"]
        fallback_preferred = (f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}", f"{ref}^{{}}", ref)
        try:
            output = git_with_optional_github_auth(
                [*_PROTOCOLS, "ls-remote", "--", norm, *fallback_refs], norm, timeout=timeout
            )
        except SourceError as exc:
            return "", "remote_unreachable", str(exc)
        sha = _pick_ls_remote_sha(output, preferred_refs=fallback_preferred)
        if sha:
            return sha, "", ""
    return "", "ref_not_found", f"Ref {ref or 'HEAD'!r} not found on remote"


def _fetch_github_manifest_min_version(url: str, commit: str) -> str | None:
    """Fast-path read of ``min_clio_version`` from raw.githubusercontent.com; None on fallback."""
    gh = _github_owner_repo(url)
    if gh is None:
        return None
    owner, repo = gh
    for rel in (NATIVE_INDEX.as_posix(), CLAUDE_INDEX.as_posix()):
        raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{commit}/{rel}"
        try:
            return extract_min_clio_version(_https_get_json(raw_url, timeout=10))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                continue
            return None
        except (urllib.error.URLError, OSError, ValueError):
            return None
    return ""


def _snapshot_exists(entry: Mapping[str, Any]) -> bool:
    """Return whether ``entry`` names a non-empty snapshot directory that exists on disk."""
    raw = str(entry.get("snapshot") or "").strip()
    return bool(raw) and Path(raw).is_dir()


@contextlib.contextmanager
def _locked_check_repo(cache: Path, url: str, ref: str) -> Iterator[Path]:
    """Serialize access to one ``(url, ref)`` check repository without destructive resets."""
    key = cache_key(url, ref or "HEAD")
    cache.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(cache / f".check-{key}.lock"), timeout=30)
    try:
        with lock:
            yield cache / f".check-{key}"
    except FileLockTimeout as exc:
        raise SourceError(f"{url}: check repository busy (lock timeout)") from exc


def _ensure_check_repo(repo: Path, url: str, ref: str, *, depth: int) -> Path:
    """Maintain a lightweight shallow git repo at ``repo`` for manifest/lookback reads.

    Must be called under :func:`_locked_check_repo`. Never destructively resets an
    existing directory on transient fetch or lock errors: callers fail closed instead.
    """
    repo.mkdir(parents=True, exist_ok=True)
    git_dir = repo / ".git"
    if not git_dir.exists():
        _git(["init", "-q"], cwd=repo, timeout=30)
        _git(["remote", "add", "--", "origin", url], cwd=repo, timeout=15)
    elif not (git_dir / "HEAD").is_file():
        raise SourceError(f"{url}: check repository {repo} is incomplete or corrupt")
    else:
        try:
            current_url = _git(["remote", "get-url", "origin"], cwd=repo, timeout=15)
        except SourceError as exc:
            if "no such remote" in str(exc).lower():
                _git(["remote", "add", "--", "origin", url], cwd=repo, timeout=15)
            else:
                raise
        else:
            if current_url != url:
                _git(["remote", "set-url", "--", "origin", url], cwd=repo, timeout=15)
    git_with_optional_github_auth(
        [*_PROTOCOLS, "fetch", "-q", "--depth", str(depth), "--", "origin", ref or "HEAD"],
        url,
        cwd=repo,
        timeout=60,
    )
    return repo


def _git_show_min_clio_version(repo: Path, commit: str) -> str:
    """Read ``min_clio_version`` at ``commit`` from ``repo`` without checking out files."""
    for rel in (NATIVE_INDEX.as_posix(), CLAUDE_INDEX.as_posix()):
        try:
            data = json.loads(_git(["show", f"{commit}:{rel}"], cwd=repo, timeout=15))
        except (SourceError, ValueError):
            continue
        if isinstance(data, Mapping):
            return extract_min_clio_version(data)
    return ""


def resolve_compatible_commit(
    *,
    url: str,
    ref: str,
    installed_commit: str,
    remote_commit: str,
    cache: Path,
    running_version: str | None = None,
    max_lookback: int = MAX_COMPAT_LOOKBACK,
    floor_commit: str = "",
) -> UpdateCandidate:
    """Determine whether ``remote_commit`` (or a recent ancestor) is compatible with CLIO.

    Walks back at most ``max_lookback`` first-parent commits when the branch tip
    declares a ``min_clio_version`` newer than ``running_version``. When
    ``floor_commit`` is given, candidates that do not descend from ``floor_commit``
    are refused (fail-closed if ancestry cannot be verified).
    """

    running = running_version if running_version is not None else current_clio_version()
    if remote_commit == installed_commit:
        return UpdateCandidate(
            status="up_to_date",
            candidate_commit=installed_commit,
            remote_commit=remote_commit,
        )

    if floor_commit:
        ancestry = _is_commit_ancestor(
            url,
            ref,
            ancestor=floor_commit,
            descendant=remote_commit,
            cache=cache,
        )
        if ancestry is False:
            return UpdateCandidate(
                status="below_floor",
                candidate_commit="",
                remote_commit=remote_commit,
                reason="below_shipped_floor",
                lookback_checked=0,
            )
        if ancestry is None:
            return UpdateCandidate(
                status="error",
                candidate_commit="",
                remote_commit=remote_commit,
                reason="floor_check_failed",
                error=(
                    f"Could not verify whether {remote_commit[:12]} includes "
                    f"shipped floor {floor_commit[:12]}"
                ),
                lookback_checked=0,
            )

    tip_min = _fetch_github_manifest_min_version(url, remote_commit)
    if tip_min is None:
        try:
            with _locked_check_repo(cache, url, ref) as repo:
                _ensure_check_repo(repo, url, ref, depth=1)
                tip_min = _git_show_min_clio_version(repo, "FETCH_HEAD")
        except (SourceError, GitMissingError) as exc:
            logger.warning(
                "marketplace manifest compatibility check failed reason=manifest_check_failed "
                "url=%s ref=%s commit=%s error=%s",
                url,
                ref,
                remote_commit,
                exc,
            )
            return UpdateCandidate(
                status="error",
                candidate_commit="",
                remote_commit=remote_commit,
                reason="manifest_check_failed",
                error=str(exc),
                lookback_checked=0,
            )

    if clio_version_compatible(tip_min, running):
        return UpdateCandidate(
            status="update_available",
            candidate_commit=remote_commit,
            remote_commit=remote_commit,
            min_clio_version=tip_min,
            lookback_checked=1,
        )

    # Tip requires a newer CLIO: look back up to max_lookback first-parent commits.
    checked = 1
    try:
        with _locked_check_repo(cache, url, ref) as repo:
            _ensure_check_repo(repo, url, ref, depth=max_lookback)
            rev_out = _git(
                ["rev-list", "--first-parent", "-n", str(max_lookback), "FETCH_HEAD"],
                cwd=repo,
                timeout=15,
            )
            commits = [line.strip() for line in rev_out.splitlines() if line.strip()]
            for sha in commits[1:]:
                if sha == installed_commit:
                    break
                if floor_commit and sha != floor_commit:
                    anc = _git_is_ancestor(repo, floor_commit, sha)
                    if anc is None:
                        _ensure_ancestry_repo(repo, url, ref, descendant=sha)
                        anc = _git_is_ancestor(repo, floor_commit, sha)
                    if anc is not True:
                        break
                checked += 1
                min_ver = _git_show_min_clio_version(repo, sha)
                if clio_version_compatible(min_ver, running):
                    return UpdateCandidate(
                        status="update_available",
                        candidate_commit=sha,
                        remote_commit=remote_commit,
                        min_clio_version=min_ver,
                        required_clio_version=tip_min,
                        reason="tip_requires_newer_clio",
                        lookback_checked=checked,
                    )
                if floor_commit and sha == floor_commit:
                    break
    except (SourceError, GitMissingError) as exc:
        logger.info(
            "marketplace compatibility lookback unavailable url=%s ref=%s error=%s",
            url,
            ref,
            exc,
        )

    return UpdateCandidate(
        status="incompatible",
        candidate_commit="",
        remote_commit=remote_commit,
        min_clio_version="",
        required_clio_version=tip_min,
        reason="clio_version_too_old",
        lookback_checked=checked,
    )


def _below_floor_message(
    ref: str,
    remote_commit: str,
    floor_commit: str,
    installed_commit: str,
) -> str:
    return (
        f"Remote {ref or 'HEAD'} ({remote_commit[:12]}) does not include "
        f"shipped floor {floor_commit[:12]}; keeping {installed_commit[:12]}."
    )


def check_marketplace_update(
    name: str,
    entry: Mapping[str, Any],
    *,
    cache: Path,
    running_version: str | None = None,
) -> dict[str, Any]:
    """Check one installed marketplace for remote updates without modifying state."""

    source = str(entry.get("url") or entry.get("source") or "")
    ref = str(entry.get("ref") or "")
    installed_commit = str(entry.get("commit") or "")
    floor_commit = _effective_floor_commit(entry)
    pinned = bool(entry.get("pinned"))
    installed_min = str(entry.get("min_clio_version") or "")

    base: dict[str, Any] = {
        "name": name,
        "ref": ref,
        "pinned": pinned,
        "installed_commit": installed_commit,
        "remote_commit": "",
        "candidate_commit": "",
        "min_clio_version": installed_min,
        "required_clio_version": "",
        "update_available": False,
        "reason": "",
        "error": "",
        "message": "",
    }

    if name == "private-local" or not source or is_local(source):
        return {**base, "status": "local"}
    if pinned:
        return {**base, "status": "pinned", "remote_commit": installed_commit}

    remote_commit, err_code, err_msg = ls_remote_head(source, ref)
    if err_code:
        return {
            **base,
            "status": "error",
            "reason": err_code,
            "error": err_msg,
            "message": err_msg,
        }
    if remote_commit == installed_commit:
        return {**base, "status": "up_to_date", "remote_commit": remote_commit}

    candidate = resolve_compatible_commit(
        url=normalize_git_url(source),
        ref=ref,
        installed_commit=installed_commit,
        remote_commit=remote_commit,
        cache=cache,
        running_version=running_version,
        floor_commit=floor_commit,
    )
    if candidate.status == "below_floor":
        return {
            **base,
            "status": "up_to_date",
            "update_available": False,
            "remote_commit": candidate.remote_commit,
            "candidate_commit": "",
            "reason": candidate.reason,
            "message": _below_floor_message(
                ref, candidate.remote_commit, floor_commit, installed_commit
            ),
        }
    msg = ""
    if candidate.status == "incompatible" and candidate.required_clio_version:
        msg = f"Requires CLIO {candidate.required_clio_version}"
    elif candidate.status == "error":
        msg = candidate.error or "Could not verify remote marketplace compatibility"
    return {
        **base,
        "status": candidate.status,
        "update_available": candidate.status == "update_available",
        "remote_commit": candidate.remote_commit,
        "candidate_commit": candidate.candidate_commit,
        "min_clio_version": candidate.min_clio_version
        or candidate.required_clio_version
        or installed_min,
        "required_clio_version": candidate.required_clio_version,
        "reason": candidate.reason,
        "error": candidate.error if candidate.status == "error" else "",
        "message": msg,
    }


def check_all_updates(
    store: "PluginStore",
    *,
    name: str = "",
    running_version: str | None = None,
) -> dict[str, Any]:
    """Check all (or one) installed marketplaces in parallel."""

    running = running_version if running_version is not None else current_clio_version()
    markets = store.marketplaces()
    if name:
        if name not in markets:
            from clio_agent.plugins.store import StoreError  # noqa: PLC0415

            raise StoreError("marketplace_not_installed", f"marketplace {name!r} is not installed")
        targets = [(name, markets[name])]
    else:
        targets = sorted(markets.items())

    cache = store.root / "sources"
    results: list[dict[str, Any]] = []
    if targets:
        workers = min(6, len(targets))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="clio-mkt-check") as pool:
            futures = [
                pool.submit(
                    check_marketplace_update,
                    mkt_name,
                    entry,
                    cache=cache,
                    running_version=running,
                )
                for mkt_name, entry in targets
            ]
            results = [future.result() for future in futures]

    updates_available = sum(1 for row in results if row.get("status") == "update_available")
    return {
        "clio_version": running,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "updates_available": updates_available,
        "marketplaces": results,
    }


def marketplace_row_dict(name: str, entry: Mapping[str, Any]) -> dict[str, Any]:
    """Serialize one marketplace entry for ``GET/PATCH /v1/plugins/marketplaces``."""

    return {
        "name": name,
        "source": entry.get("source", ""),
        "ref": entry.get("ref", ""),
        "commit": entry.get("commit", ""),
        "floor_commit": entry.get("floor_commit", ""),
        "pinned": bool(entry.get("pinned")),
        "min_clio_version": entry.get("min_clio_version", ""),
        "format": entry.get("format", ""),
        "trusted": bool(entry.get("trusted")),
        "agents_pending_trust": bool(entry.get("agents_pending_trust")),
        "trust_reason": entry.get("trust_reason", ""),
        "default": bool(entry.get("default")),
        "parent": entry.get("parent", ""),
        "installed_at": entry.get("installed_at", ""),
        "diagnostics": entry.get("diagnostics") or [],
    }


def build_marketplace_entry(
    fetched: Any,
    probe: Any,
    previous: Mapping[str, Any],
    *,
    market: str,
    source: str,
    ref: str,
    commit: str,
    tracking: tuple[bool | None, str],
    snapshot: Path,
    source_stamp: str,
    default: bool,
    parent: str,
    cache_name: str,
) -> dict[str, Any]:
    """Build the persisted marketplace metadata row for ``PluginStore``."""

    pinned, floor_commit = tracking
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    seen = list(
        dict.fromkeys(
            [
                *(previous.get("seen_commits") or []),
                *[c for c in (previous.get("commit"), fetched.commit, floor_commit) if c],
            ]
        )
    )
    return {
        "id": market,
        "source": fetched.url if fetched.local else source,
        "url": fetched.url,
        "ref": ref,
        "commit": fetched.commit,
        "commit_reason": fetched.commit_reason,
        "pinned": bool(commit) if pinned is None else pinned,
        "floor_commit": floor_commit or previous.get("floor_commit", ""),
        "verified_floor_commits": _copy_verified_floor_commits(
            previous.get("verified_floor_commits")
        ),
        "custom_ref": False if default else bool(previous.get("custom_ref")),
        "seen_commits": seen,
        "min_clio_version": probe.min_clio_version,
        "snapshot": str(snapshot),
        "source_stamp": source_stamp,
        "format": probe.format,
        "description": probe.description,
        "default": default or bool(previous.get("default")),
        "parent": parent or previous.get("parent", ""),
        "trusted": default or bool(previous.get("trusted")),
        "trust_reason": "default_marketplace" if default else previous.get("trust_reason", ""),
        "trusted_digests": dict(previous.get("trusted_digests") or {}),
        "installed_at": previous.get("installed_at") or now,
        "updated_at": now,
        "diagnostics": [],
        "federated": [],
        "fetch_cache": [cache_name] if cache_name else [],
    }


def record_floor_verified(
    store: "PluginStore",
    market: str,
    *,
    floor_commit: str,
    commit: str,
) -> None:
    """Persist that ``commit`` was verified to descend from ``floor_commit``."""

    if not floor_commit or not commit:
        return
    with store.lock:
        state = store.read_state()
        entry = state["marketplaces"].get(market)
        if entry is None:
            return
        verified = _copy_verified_floor_commits(entry.get("verified_floor_commits"))
        existing = verified.get(floor_commit, [])
        if commit not in existing:
            verified[floor_commit] = [*existing, commit]
            entry["verified_floor_commits"] = verified
            store._write_state(state)


def record_floor_seen(
    store: "PluginStore",
    market: str,
    floor_commit: str,
    *,
    default_branch: str = "",
    verified_commit: str = "",
) -> None:
    """Record ``floor_commit`` in ``seen_commits`` and backfill default branch tracking."""

    with store.lock:
        state = store.read_state()
        entry = state["marketplaces"].get(market)
        if entry is None:
            return
        changed = False
        seen = list(entry.get("seen_commits") or [])
        if floor_commit and floor_commit not in seen:
            seen.append(floor_commit)
            entry["seen_commits"] = seen
            changed = True
        if floor_commit and entry.get("floor_commit") != floor_commit:
            entry["floor_commit"] = floor_commit
            changed = True
        if floor_commit and verified_commit:
            verified = _copy_verified_floor_commits(entry.get("verified_floor_commits"))
            existing = verified.get(floor_commit, [])
            if verified_commit not in existing:
                verified[floor_commit] = [*existing, verified_commit]
                entry["verified_floor_commits"] = verified
                changed = True
        # Migrate legacy default installs that were marked pinned=True with no ref.
        if default_branch and entry.get("default") and not entry.get("ref") and entry.get("pinned"):
            entry["ref"] = default_branch
            entry["pinned"] = False
            changed = True
        if changed:
            store._write_state(state)


def configure_marketplace(
    store: "PluginStore",
    market: str,
    *,
    ref: str | None = None,
    pinned: bool | None = None,
) -> dict[str, Any]:
    """Update a marketplace's followed branch (``ref``) and/or ``pinned`` flag."""

    from clio_agent.plugins.store import StoreError  # noqa: PLC0415

    with store.lock:
        state = store.read_state()
        entry = state["marketplaces"].get(market)
        if entry is None:
            raise StoreError(
                "marketplace_not_installed", f"marketplace {market!r} is not installed"
            )
        source = str(entry.get("url") or entry.get("source") or "")
        if ref is not None:
            clean_ref = ref.strip()
            if clean_ref:
                try:
                    _check_revision(source or market, clean_ref, "")
                except SourceError as exc:
                    raise StoreError("invalid_ref", str(exc)) from exc
            if clean_ref != str(entry.get("ref") or ""):
                from clio_agent.plugins.service import DEFAULT_MARKETPLACE_BRANCH  # noqa: PLC0415

                if entry.get("default") and clean_ref == DEFAULT_MARKETPLACE_BRANCH:
                    entry["custom_ref"] = False
                else:
                    entry["custom_ref"] = bool(clean_ref)
            entry["ref"] = clean_ref
            if pinned is None:
                entry["pinned"] = False
        if pinned is not None:
            entry["pinned"] = bool(pinned)
        store._write_state(state)
        return marketplace_row_dict(market, entry)


def update_marketplace_checked(
    store: "PluginStore",
    market: str,
    *,
    running_version: str | None = None,
) -> dict[str, Any]:
    """Update ``market`` while respecting ``pinned``, branch tracking, and ``min_clio_version``."""

    from clio_agent.plugins.store import StoreError  # noqa: PLC0415

    entry = store.marketplaces().get(market)
    if entry is None:
        raise StoreError("marketplace_not_installed", f"marketplace {market!r} is not installed")

    source = str(entry.get("url") or entry.get("source") or "")
    ref = str(entry.get("ref") or "")
    installed_commit = str(entry.get("commit") or "")
    pinned = bool(entry.get("pinned"))

    if pinned:
        pin_msg = (
            f"Marketplace {market!r} is pinned to {installed_commit[:12]}."
            if installed_commit
            else f"Marketplace {market!r} is pinned."
        )
        if _snapshot_exists(entry):
            return _unchanged_summary(
                store,
                market,
                entry,
                commit=installed_commit,
                remote_commit=installed_commit,
                updated=False,
                up_to_date=True,
                held_reason="pinned",
                message=pin_msg,
            )
        summary = store.install(
            source,
            ref=ref,
            commit=installed_commit,
            name=market,
            parent=str(entry.get("parent") or ""),
            pinned=True,
        )
        restored_commit = str(store.marketplaces().get(market, {}).get("commit") or "")
        restore_msg = (
            f"Restored missing snapshot for pinned marketplace {market!r} at {restored_commit[:12]}."
            if restored_commit
            else f"Restored missing snapshot for pinned marketplace {market!r}."
        )
        summary["updated"] = False
        summary["restored"] = True
        summary["up_to_date"] = True
        summary["pinned"] = True
        summary["held_reason"] = "pinned"
        summary["message"] = restore_msg
        summary["commit"] = restored_commit
        summary["remote_commit"] = restored_commit
        return summary

    if is_local(source):
        local_path = Path(source).expanduser()
        current_stamp = source_stamp(local_path.resolve()) if local_path.exists() else ""
        recorded_stamp = str(entry.get("source_stamp") or "")
        snapshot_present = _snapshot_exists(entry)
        stamp_unchanged = bool(current_stamp and recorded_stamp and current_stamp == recorded_stamp)
        if stamp_unchanged and snapshot_present:
            return _unchanged_summary(
                store,
                market,
                entry,
                commit=installed_commit,
                remote_commit=installed_commit,
                updated=False,
                up_to_date=True,
            )
        summary = store.install(
            source,
            ref=ref,
            commit="",
            name=market,
            parent=str(entry.get("parent") or ""),
            pinned=False,
        )
        if stamp_unchanged and not snapshot_present:
            summary["updated"] = False
            summary["restored"] = True
            summary["up_to_date"] = True
            summary["message"] = f"Restored missing snapshot for local marketplace {market!r}."
        else:
            summary["updated"] = True
            summary["up_to_date"] = False
        summary["pinned"] = False
        summary["commit"] = str(store.marketplaces().get(market, {}).get("commit") or "")
        return summary

    running = running_version if running_version is not None else current_clio_version()
    remote_commit, err_code, err_msg = ls_remote_head(source, ref)
    if err_code:
        raise StoreError("source_unavailable", err_msg)

    if remote_commit == installed_commit:
        if _snapshot_exists(entry):
            return _unchanged_summary(
                store,
                market,
                entry,
                commit=installed_commit,
                remote_commit=remote_commit,
                updated=False,
                up_to_date=True,
            )
        summary = store.install(
            source,
            ref=ref,
            commit=installed_commit,
            name=market,
            parent=str(entry.get("parent") or ""),
            pinned=False,
        )
        restored_commit = str(
            store.marketplaces().get(market, {}).get("commit") or installed_commit
        )
        summary["updated"] = False
        summary["restored"] = True
        summary["up_to_date"] = True
        summary["pinned"] = False
        summary["commit"] = restored_commit
        summary["remote_commit"] = remote_commit
        summary["message"] = (
            f"Restored missing snapshot for marketplace {market!r} at {restored_commit[:12]}."
            if restored_commit
            else f"Restored missing snapshot for marketplace {market!r}."
        )
        return summary

    floor_commit = _effective_floor_commit(entry)
    candidate = resolve_compatible_commit(
        url=normalize_git_url(source),
        ref=ref,
        installed_commit=installed_commit,
        remote_commit=remote_commit,
        cache=store.root / "sources",
        running_version=running,
        floor_commit=floor_commit,
    )

    if candidate.status == "error":
        raise StoreError(
            "source_unavailable",
            candidate.error
            or f"Could not verify compatibility of {remote_commit[:12]} for marketplace {market!r}",
        )

    if candidate.status == "below_floor":
        below_msg = _below_floor_message(ref, remote_commit, floor_commit, installed_commit)
        if _snapshot_exists(entry):
            return _unchanged_summary(
                store,
                market,
                entry,
                commit=installed_commit,
                remote_commit=remote_commit,
                updated=False,
                up_to_date=True,
                held_reason="below_shipped_floor",
                message=below_msg,
            )
        summary = store.install(
            source,
            ref=ref,
            commit=installed_commit,
            name=market,
            parent=str(entry.get("parent") or ""),
            pinned=False,
        )
        restored_commit = str(
            store.marketplaces().get(market, {}).get("commit") or installed_commit
        )
        summary["updated"] = False
        summary["restored"] = True
        summary["up_to_date"] = True
        summary["pinned"] = False
        summary["held_reason"] = "below_shipped_floor"
        summary["commit"] = restored_commit
        summary["remote_commit"] = remote_commit
        summary["message"] = (
            f"Restored missing snapshot for marketplace {market!r} at {restored_commit[:12]}; "
            + below_msg
        )
        return summary

    if candidate.status == "incompatible":
        return _unchanged_summary(
            store,
            market,
            entry,
            commit=installed_commit,
            remote_commit=remote_commit,
            updated=False,
            up_to_date=False,
            held_reason="clio_version_too_old",
            required_clio_version=candidate.required_clio_version,
            clio_version=running,
            message=(
                f"Update to {remote_commit[:12]} requires CLIO "
                f"{candidate.required_clio_version} (running {running}); "
                f"keeping {installed_commit[:12]}."
            ),
        )

    summary = store.install(
        source,
        ref=ref,
        commit=candidate.candidate_commit,
        name=market,
        parent=str(entry.get("parent") or ""),
        pinned=False,
    )
    if floor_commit and candidate.candidate_commit:
        record_floor_verified(
            store,
            market,
            floor_commit=floor_commit,
            commit=candidate.candidate_commit,
        )
    summary["updated"] = True
    summary["up_to_date"] = False
    summary["pinned"] = False
    summary["commit"] = candidate.candidate_commit
    summary["remote_commit"] = remote_commit
    if candidate.required_clio_version:
        summary["held_reason"] = candidate.reason
        summary["required_clio_version"] = candidate.required_clio_version
        summary["clio_version"] = running
    return summary


def _unchanged_summary(
    store: "PluginStore",
    market: str,
    entry: Mapping[str, Any],
    *,
    commit: str,
    remote_commit: str,
    updated: bool,
    up_to_date: bool,
    held_reason: str = "",
    required_clio_version: str = "",
    clio_version: str = "",
    message: str = "",
) -> dict[str, Any]:
    state = store.read_state()
    prefix = f"{market}/"
    result: dict[str, Any] = {
        "marketplace": market,
        "format": str(entry.get("format") or ""),
        "trusted": bool(entry.get("trusted")),
        "plugins": [k.split("/", 1)[1] for k in state["plugins"] if k.startswith(prefix)],
        "pending_trust": [k.split("/", 1)[1] for k in state["pending"] if k.startswith(prefix)],
        "agents": [k.split("/", 1)[1] for k in state["agents"] if k.startswith(prefix)],
        "diagnostics": list(entry.get("diagnostics") or []),
        "updated": updated,
        "up_to_date": up_to_date,
        "pinned": bool(entry.get("pinned")),
        "commit": commit,
        "remote_commit": remote_commit,
    }
    if held_reason:
        result.update(
            {
                "held_reason": held_reason,
                "required_clio_version": required_clio_version,
                "clio_version": clio_version,
                "message": message,
            }
        )
    return result
