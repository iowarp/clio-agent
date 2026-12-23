"""Which code this CLIO runs, so a remote CLIO it deploys runs the same (owner module).

A published release is named by its version: a remote installs that release from
PyPI. A CLIO built from any other commit (a source install, or a desktop built from a
branch) shares its version number with a release but not its code, so a remote must
install that commit from source instead.

The desktop's bundled runtime records its commit in ``runtime.json`` at build time
(``install/build-gact-runtime.sh``): ``{"source": {"commit": ..., "release": ...,
"repository": ...}}``, the repository set only by a GitHub Actions build.
A source install answers from its own git checkout.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from clio_agent.runtime.git_executable import GitUnavailableError, run_git

#: The checkout root when clio-agent runs from source (``src/clio_agent/gact/infrastructure``).
_CHECKOUT = Path(__file__).resolve().parents[4]


def controller_commit() -> str | None:
    """The commit this CLIO was built from, or None when it is a published release."""

    bundled = os.environ.get("GACT_BUNDLED_RUNTIME_DIR", "").strip()
    if bundled:
        return _bundled_commit(Path(bundled) / "runtime.json")
    if (_CHECKOUT / ".git").exists() and (_CHECKOUT / "pyproject.toml").is_file():
        return _checkout_commit(_CHECKOUT)
    return None


def controller_branch() -> str | None:
    """The current git branch when running from a checkout/worktree, else ``None``.

    Returns ``None`` for a bundled runtime or a detached ``HEAD``.
    """

    if os.environ.get("GACT_BUNDLED_RUNTIME_DIR", "").strip():
        return None
    if (_CHECKOUT / ".git").exists() and (_CHECKOUT / "pyproject.toml").is_file():
        branch = _git(_CHECKOUT, "rev-parse", "--abbrev-ref", "HEAD")
        return None if not branch or branch == "HEAD" else branch
    return None


def controller_repository() -> str | None:
    """The GitHub ``owner/repo`` holding this build's commit, or ``None`` when that is not known.

    A client compares a source build with its branch on GitHub; a commit GitHub has never
    seen only earns it a 404. So this names a repository only when the commit is published
    there: a bundled runtime that recorded the repository it was built from, or a checkout
    whose branch tracks a same-named GitHub branch that already contains ``HEAD``.
    """

    bundled = os.environ.get("GACT_BUNDLED_RUNTIME_DIR", "").strip()
    if bundled:
        return _bundled_repository(Path(bundled) / "runtime.json")
    if not ((_CHECKOUT / ".git").exists() and (_CHECKOUT / "pyproject.toml").is_file()):
        return None
    branch = controller_branch()
    upstream = _git(_CHECKOUT, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    remote, _, remote_branch = upstream.partition("/")
    if not branch or remote_branch != branch:
        return None
    if _git(_CHECKOUT, "rev-list", "--count", "@{u}..HEAD") != "0":
        return None  # commits not pushed yet
    return _github_repository(_git(_CHECKOUT, "remote", "get-url", remote))


def deployment_version(version: str) -> str:
    """The version a deployed CLIO is compared by: ``version``, plus ``+g<commit>`` from source.

    A source install shares its version number with a release, so the commit (as a PEP 440
    local label, the form the remote claim reports too) is what tells the two apart.
    """

    commit = controller_commit()
    return f"{version}+g{commit[:12]}" if commit else version


def _bundled_commit(manifest: Path) -> str | None:
    try:
        source = json.loads(manifest.read_text(encoding="utf-8")).get("source") or {}
    except (OSError, ValueError):
        return None  # a runtime built before it recorded its source: treat as a release
    commit = str(source.get("commit") or "")
    return None if source.get("release") or not commit else commit


def _bundled_repository(manifest: Path) -> str | None:
    try:
        source = json.loads(manifest.read_text(encoding="utf-8")).get("source") or {}
    except (OSError, ValueError):
        return None
    repository = str(source.get("repository") or "").strip()
    return repository if re.fullmatch(r"[\w.-]+/[\w.-]+", repository) else None


def _github_repository(url: str) -> str | None:
    match = re.fullmatch(
        r"(?:https://|ssh://git@|git@)github\.com[/:]([\w.-]+/[\w.-]+?)(?:\.git)?/?", url
    )
    return match.group(1) if match else None


def _git(checkout: Path, *args: str) -> str:
    try:
        result = run_git(
            ["-C", str(checkout), *args],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (GitUnavailableError, OSError, subprocess.TimeoutExpired):
        return ""  # no usable git: the checkout's commit is unknown, as for a release
    return result.stdout.strip() if result.returncode == 0 else ""


def _checkout_commit(checkout: Path) -> str | None:
    commit = _git(checkout, "rev-parse", "HEAD")
    if not commit:
        return None
    # A checkout exactly at a release tag runs that release.
    tag = _git(checkout, "describe", "--exact-match", "--tags", "HEAD")
    return None if tag.startswith("v") else commit
