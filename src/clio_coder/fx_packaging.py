"""Pinned, SHA-256-verified ``vercel-labs/fx`` release manifest, cache, and installer."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import logging
import os
import platform as std_platform
import shutil
import sys
import tarfile
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from clio_agent.runtime.certificates import tls_context
from clio_coder.types import CoderError

logger = logging.getLogger(__name__)

FX_RELEASE_VERSION = "0.0.21"
_FX_RELEASE_BASE = f"https://github.com/vercel-labs/fx/releases/download/v{FX_RELEASE_VERSION}"
_MAX_BINARY_BYTES = 64 * 1024 * 1024
_DOWNLOAD_TIMEOUT_S = 120.0
UNAVAILABLE_FOR_PLATFORM = "fx_release_unavailable_for_platform"
INSTALL_HINT = "python -m clio_coder.fx_packaging"


@dataclass(frozen=True)
class FxReleaseAsset:
    platform_key: str
    version: str
    url: str
    sha256: str
    binary_sha256: str
    binary_name: str = "fx"


_ASSETS = (
    (
        "linux-x86_64",
        "linux-x86_64",
        "60aed37d851e524c262187e4b7a3403ed6a85581f0dbf735a1f71b01467a22b1",
        "eb30e1246d8dd1b3a14441ae27c9c5584b9ff33d54a5ecfea904532090c35e9f",
    ),
    (
        "linux-arm64",
        "linux-aarch64",
        "4577b9ee7bdd052a4ff77301b7205ddf39fad1ad7060a1535e9a9b18ef015bfa",
        "58617842358381fc1aa2af323c61bb6b9cf5a4c4607618eab0e6a959a4f209b7",
    ),
    (
        "darwin-arm64",
        "macos-aarch64",
        "a1f799cb78d43198de20aa1eca492fdbcc9a291dbfa24b2a183a2f80fa81d3eb",
        "1e1110a90e22f8314dd547f3178cb7bcd554682ed69fdc6ea89e45c8c2547760",
    ),
    (
        "darwin-x86_64",
        "macos-x86_64",
        "5b839e25648152e8d434f834e93652a48e1c6ab0dd8be6ee838b6212f7097997",
        "d41db76c441e4f73282f521c5c98f2219d66df98a45abe00e31ce789128b6537",
    ),
)

FX_RELEASE_MANIFEST: dict[str, FxReleaseAsset] = {
    k: FxReleaseAsset(k, FX_RELEASE_VERSION, f"{_FX_RELEASE_BASE}/fx-{n}.tar.gz", a, b)
    for k, n, a, b in _ASSETS
}


def detect_platform_key(*, system: str | None = None, machine: str | None = None) -> str | None:
    os_key = {"darwin": "darwin", "linux": "linux"}.get(
        (std_platform.system() if system is None else system).strip().lower()
    )
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x86_64", "amd64": "x86_64"}.get(
        (std_platform.machine() if machine is None else machine).strip().lower()
    )
    return f"{os_key}-{arch}" if os_key and arch else None


_VERIFIED_LOCK = threading.Lock()
_VERIFIED_SHA256: dict[tuple[str, int, int, str], bool] = {}
_VERIFIED_CACHE_MAX = 32


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_file_sha256(path: Path, expected_sha256: str) -> bool:
    try:
        st = path.stat()
    except OSError:
        return False
    if not path.is_file():
        return False
    expected = expected_sha256.strip().lower()
    key = (str(path), st.st_mtime_ns, st.st_size, expected)
    with _VERIFIED_LOCK:
        if (cached := _VERIFIED_SHA256.get(key)) is not None:
            return cached
    try:
        ok = hmac.compare_digest(_sha256(path), expected)
    except OSError:
        return False
    with _VERIFIED_LOCK:
        if len(_VERIFIED_SHA256) >= _VERIFIED_CACHE_MAX:
            _VERIFIED_SHA256.clear()
        _VERIFIED_SHA256[key] = ok
    return ok


def fx_cache_dir(cache_root: Path | None = None) -> Path:
    if cache_root is not None:
        return cache_root / "fx"
    if override := os.environ.get("CLIO_CODER_CACHE_DIR", "").strip():
        return Path(override).expanduser() / "fx"
    if home := os.environ.get("CLIO_AGENT_HOME", "").strip():
        return Path(home).expanduser() / "cache" / "fx"
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    return base / "clio-coder" / "fx"


def _cached_binary(asset: FxReleaseAsset, cache_root: Path | None) -> Path:
    return fx_cache_dir(cache_root) / asset.version / asset.platform_key / asset.binary_name


def resolve_fx_binary(
    *,
    env: Mapping[str, str] | None = None,
    cache_root: Path | None = None,
    manifest: Mapping[str, FxReleaseAsset] | None = None,
    platform_key: str | None = None,
) -> tuple[Path | None, str]:
    """Resolve ``(binary, source)`` from verified cache or an explicit override."""
    environ = os.environ if env is None else env
    active = FX_RELEASE_MANIFEST if manifest is None else manifest
    key = detect_platform_key() if platform_key is None else platform_key
    asset = active.get(key or "")
    if env_val := environ.get("CLIO_FX_BIN", "").strip():
        override = Path(env_val).expanduser()
        if not override.is_absolute() or not override.is_file():
            return None, "CLIO_FX_BIN requires an absolute path to a pinned binary"
        if asset is None or not verify_file_sha256(override, asset.binary_sha256):
            return None, "CLIO_FX_BIN does not match the pinned release for this platform"
        return override.resolve(), "env:CLIO_FX_BIN"

    if asset is None:
        host = f"{std_platform.system()} {std_platform.machine()}"
        return None, f"fx {FX_RELEASE_VERSION} has no native build for {key or host}"
    cached = _cached_binary(asset, cache_root)
    if cached.is_file():
        if verify_file_sha256(cached, asset.binary_sha256):
            return cached, f"packaged:{asset.version}"
        logger.warning("fx_packaged_checksum_mismatch path=%s", cached)
        return None, "packaged_checksum_mismatch"
    return (
        None,
        f"Pinned fx {FX_RELEASE_VERSION} not installed; run {sys.executable} -m clio_coder.fx_packaging",
    )


def _download(asset: FxReleaseAsset, dest: Path, transport: Any, timeout_s: float) -> None:
    digest = hashlib.sha256()
    try:
        with (
            httpx.Client(
                transport=transport, follow_redirects=True, timeout=timeout_s, verify=tls_context()
            ) as client,
            client.stream("GET", asset.url) as resp,
        ):
            resp.raise_for_status()
            with dest.open("wb") as stream:
                for chunk in resp.iter_bytes():
                    if stream.tell() + len(chunk) > _MAX_BINARY_BYTES:
                        raise CoderError(
                            f"fx archive exceeds {_MAX_BINARY_BYTES} bytes",
                            reason="fx_download_failed",
                            url=asset.url,
                        )
                    digest.update(chunk)
                    stream.write(chunk)
    except (httpx.HTTPError, OSError) as exc:
        raise CoderError(
            f"failed to download fx from {asset.url}: {exc}",
            reason="fx_download_failed",
            url=asset.url,
        ) from exc
    actual = digest.hexdigest()
    if not hmac.compare_digest(actual, asset.sha256):
        raise CoderError(
            f"fx archive SHA-256 mismatch for {asset.platform_key}: expected {asset.sha256}, got {actual}",
            reason="fx_checksum_mismatch",
            expected=asset.sha256,
            actual=actual,
        )


def install_verified_fx_binary(
    cache_root: Path | None = None,
    *,
    platform_key: str | None = None,
    manifest: Mapping[str, FxReleaseAsset] | None = None,
    http_transport: Any = None,
    timeout_s: float | None = None,
) -> Path:
    """Download the pinned fx archive, verify archive and binary SHA-256, and install atomically."""
    active = FX_RELEASE_MANIFEST if manifest is None else manifest
    key = detect_platform_key() if platform_key is None else platform_key
    asset = active.get(key or "")
    if asset is None:
        host = f"{std_platform.system()} {std_platform.machine()}"
        raise CoderError(
            f"fx {FX_RELEASE_VERSION} has no native build for {key or host}",
            reason=UNAVAILABLE_FOR_PLATFORM,
            platform_key=key,
        )
    dest = _cached_binary(asset, cache_root)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".fx-install.") as scratch:
        archive = Path(scratch) / "fx.tar.gz"
        binary = Path(scratch) / asset.binary_name
        _download(
            asset, archive, http_transport, _DOWNLOAD_TIMEOUT_S if timeout_s is None else timeout_s
        )
        with tarfile.open(archive, "r:gz") as tar:
            member = next((m for m in tar.getmembers() if m.name.lstrip("./") == "fx"), None)
            if member is None or not member.isreg() or member.size > _MAX_BINARY_BYTES:
                raise CoderError(
                    f"fx archive for {asset.platform_key} holds no regular fx binary",
                    reason="fx_archive_invalid",
                    url=asset.url,
                )
            source = tar.extractfile(member)
            assert source is not None
            with source, binary.open("wb") as out:
                shutil.copyfileobj(source, out)
        if not verify_file_sha256(binary, asset.binary_sha256):
            raise CoderError(
                f"fx binary SHA-256 mismatch for {asset.platform_key}",
                reason="fx_checksum_mismatch",
                expected=asset.binary_sha256,
                actual=_sha256(binary),
            )
        binary.chmod(0o755)
        os.replace(binary, dest)
    return dest


def main(argv: list[str] | None = None) -> int:
    """Install the pinned fx binary or provision CLIO's pinned WSL2 distro."""
    parser = argparse.ArgumentParser(prog=INSTALL_HINT, description=main.__doc__)
    parser.add_argument("--cache-root", type=Path, default=None)
    parser.add_argument("--if-missing", action="store_true")
    parser.add_argument("--wsl", nargs="?", const="", metavar="DISTRO")
    parser.add_argument("--wsl-import", type=Path, default=None, metavar="INSTALL_DIR")
    parser.add_argument("--distro", default="clio-coder", metavar="NAME")
    parser.add_argument("--rootfs-archive", type=Path, default=None, metavar="TAR_GZ")
    args = parser.parse_args(argv)
    if (
        args.if_missing
        and args.wsl is None
        and args.wsl_import is None
        and (asset := FX_RELEASE_MANIFEST.get(detect_platform_key() or "")) is not None
        and verify_file_sha256(
            cached := _cached_binary(asset, args.cache_root), asset.binary_sha256
        )
    ):
        print(cached)
        return 0
    try:
        if args.wsl_import is not None:
            from clio_coder.wsl import provision_wsl_distro  # noqa: PLC0415

            probe = provision_wsl_distro(
                args.wsl_import,
                distro=args.distro,
                rootfs_archive=args.rootfs_archive,
            )
            installed: str | Path = f"{probe.distro}:{probe.binary} ({probe.git_version})"
        elif args.wsl is not None:
            from clio_coder.wsl import provision_wsl_fx  # noqa: PLC0415

            installed = provision_wsl_fx(args.wsl)
        else:
            installed = install_verified_fx_binary(args.cache_root)
    except CoderError as exc:
        print(f"fx install failed ({exc.reason}): {exc}", file=sys.stderr)
        return 1
    print(installed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
