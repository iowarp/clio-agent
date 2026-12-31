"""Pinned official GitHub CLI, installed privately without installer payload growth."""

from __future__ import annotations

import hashlib
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
import zipfile
from collections.abc import Mapping
from pathlib import Path

# httpx imports its transport (httpcore, anyio) on the first Client; the installer's worker
# threads doing that at once deadlock on import (_DeadlockError), so load it here.
import httpcore  # noqa: F401
import httpx

from clio_agent import paths
from clio_agent.runtime.certificates import tls_context
from clio_agent.runtime.release_assets import Assets, ReleaseAsset, host

VERSION = "2.102.0"
# Official cli/cli release asset digests and sizes, pinned with the version.
ASSETS: Assets = {
    ("win32", "amd64"): ReleaseAsset(
        "windows_amd64.zip",
        "ae64e556ecc240b200f7eba60d550e4bb60d78e860e69dd88c449405b86067f4",
        15_512_013,
    ),
    ("win32", "arm64"): ReleaseAsset(
        "windows_arm64.zip",
        "5dcf12aa8525eabd0c46ec414f323ab6cf65229fc2cd46543cc705001bbaf223",
        13_907_525,
    ),
    ("linux", "amd64"): ReleaseAsset(
        "linux_amd64.tar.gz",
        "bb766f710eef8ede859c18578c72c327597cd4c8a85b06001b1f3843c6019386",
        15_319_960,
    ),
    ("linux", "arm64"): ReleaseAsset(
        "linux_arm64.tar.gz",
        "7862c86c72f43df3a2d93ddde6f473285b4e2af61b494849846827e513ef6484",
        13_917_794,
    ),
    ("darwin", "amd64"): ReleaseAsset(
        "macOS_amd64.zip",
        "b245f24eb2bf5f75b426b4c26da3651a107f8d5b6f4fddfbfccc5679041378b3",
        15_995_994,
    ),
    ("darwin", "arm64"): ReleaseAsset(
        "macOS_arm64.zip",
        "da922c20d1792e5b2cbf375593d7a658acf034c12c84e007e71c76ef959c337e",
        14_359_983,
    ),
}
_LOCK = threading.RLock()
_MAX_BYTES = 64 * 1024 * 1024


def _binary(archive: bytes, name: str) -> bytes:
    """Read only the expected executable; never extract archive paths or links."""
    expected = "gh.exe" if name.startswith("windows") else "gh"
    if name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(archive)) as zip_package:
            zip_members = [
                m
                for m in zip_package.infolist()
                if m.filename.endswith("/bin/" + expected) or m.filename == "bin/" + expected
            ]
            if len(zip_members) != 1 or zip_members[0].file_size > _MAX_BYTES:
                raise ValueError("GitHub CLI archive has no unique bounded executable")
            return zip_package.read(zip_members[0])
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar_package:
        tar_members = [
            m for m in tar_package.getmembers() if m.name.endswith("/bin/gh") and m.isfile()
        ]
        if len(tar_members) != 1 or tar_members[0].size > _MAX_BYTES:
            raise ValueError("GitHub CLI archive has no unique bounded executable")
        stream = tar_package.extractfile(tar_members[0])
        if stream is None:
            raise ValueError("GitHub CLI executable could not be read")
        return stream.read()


def _installation(cache_root: Path | None) -> tuple[str, str, Path]:
    try:
        suffix, digest, _ = ASSETS[host()]
    except KeyError as exc:
        raise RuntimeError(f"Managed GitHub CLI is unavailable on {'/'.join(host())}") from exc
    root = (
        (cache_root or paths.user_cache_dir() / "github-cli")
        / VERSION
        / suffix.removesuffix(".tar.gz").removesuffix(".zip")
    )
    executable = root / ("gh.exe" if sys.platform == "win32" else "gh")
    return suffix, digest, executable


def installed_github_cli(*, cache_root: Path | None = None) -> Path | None:
    """Find an already verified managed CLI without downloading or changing its account."""
    try:
        _, _, executable = _installation(cache_root)
    except RuntimeError:
        return None
    receipt = executable.parent / "executable.sha256"
    with _LOCK:
        try:
            if not executable.is_file() or not receipt.is_file():
                return None
            if not 0 < executable.stat().st_size <= _MAX_BYTES:
                return None
            expected = receipt.read_text(encoding="utf-8").strip()
            if hashlib.sha256(executable.read_bytes()).hexdigest() == expected:
                return executable
        except (OSError, UnicodeError):
            # An absent/unreadable cache must not prevent unrelated shell commands.
            return None
    return None


def ensure_github_cli(*, cache_root: Path | None = None) -> Path:
    """Install the pinned CLI from verified official bytes, or reuse those bytes."""
    import logging  # noqa: PLC0415

    from clio_agent.runtime.install_lock import tool_install_lock  # noqa: PLC0415

    suffix, digest, executable = _installation(cache_root)
    root = executable.parent
    receipt = root / "executable.sha256"
    with tool_install_lock(root, thread_lock=_LOCK):
        if installed_github_cli(cache_root=cache_root) is not None:
            return executable
        name = f"gh_{VERSION}_{suffix}"
        url = f"https://github.com/cli/cli/releases/download/v{VERSION}/{name}"
        logging.getLogger(__name__).info(
            "tool_install_download tool=github_cli version=%s url=%s", VERSION, url
        )
        with httpx.Client(follow_redirects=True, timeout=120, verify=tls_context()) as client:
            with client.stream("GET", url) as response:
                response.raise_for_status()
                chunks = bytearray()
                for chunk in response.iter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > _MAX_BYTES:
                        raise ValueError("GitHub CLI download exceeds its size limit")
        if hashlib.sha256(chunks).hexdigest() != digest:
            raise ValueError("GitHub CLI download failed its pinned SHA-256 check")
        binary = _binary(bytes(chunks), suffix)
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as temporary:
            temporary.write(binary)
            staged = Path(temporary.name)
        try:
            staged.chmod(0o700)
            os.replace(staged, executable)
        finally:
            staged.unlink(missing_ok=True)
        receipt.write_text(hashlib.sha256(binary).hexdigest() + "\n", encoding="utf-8")
        return executable


def without_bus_launch(source: Mapping[str, str]) -> dict[str, str]:
    """``source`` for a ``gh`` that must not start a session bus.

    ``gh`` looks for its token in the desktop's keyring. On Linux without a session bus it
    starts one with ``dbus-launch``, and that ``dbus-daemon`` outlives ``gh`` and CLIO. A bus
    that already runs is still used: by its address, or where ``gh`` itself finds one.
    """
    environment = dict(source)
    if not sys.platform.startswith("linux") or environment.get("DBUS_SESSION_BUS_ADDRESS"):
        return environment
    runtime = Path(environment.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    if (bus := runtime / "bus").exists():
        environment["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"
    else:
        environment["DBUS_SESSION_BUS_ADDRESS"] = "disabled:"
    return environment


def run_github_cli(
    arguments: list[str], *, token: str, config_root: Path
) -> subprocess.CompletedProcess[str]:
    """Invoke verified gh with one private account grant and no host CLI credentials."""
    config_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    environment = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "GITHUB_"))}
    environment.update(
        {
            "GH_CONFIG_DIR": str(config_root),
            "GH_HOST": "github.com",
            "GH_PROMPT_DISABLED": "1",
            "GH_NO_UPDATE_NOTIFIER": "1",
            "GH_PAGER": "cat",
            "NO_COLOR": "1",
        }
    )
    if token:
        environment["GH_TOKEN"] = token
    completed = subprocess.run(
        [str(ensure_github_cli()), *arguments],
        env=without_bus_launch(environment),
        cwd=config_root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    # A provider error must never turn a grant into transcript content.
    if token:
        completed.stdout = completed.stdout.replace(token, "[redacted]")
        completed.stderr = completed.stderr.replace(token, "[redacted]")
    return completed


if __name__ == "__main__":
    print(ensure_github_cli())
