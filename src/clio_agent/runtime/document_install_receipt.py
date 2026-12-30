"""Reuse installation checks while the verified package files remain unchanged.

This is a package cache, not a sandbox qualification. Protected execution is
checked separately on every startup. File metadata detects ordinary updates,
missing files and damaged caches without launching every converter again.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import stat
import sys
from pathlib import Path
from typing import Any

from filelock import FileLock

from clio_agent.platform_paths import win_extended_path
from clio_agent.runtime.document_runtime import (
    STACK_ROOT,
    _fingerprint,
    document_runtime_cache_root,
    office_runtime_root,
)
from clio_agent.runtime.document_stack.process import office_profile_template, scratch_root

logger = logging.getLogger(__name__)

# PATH reaches an installation only through the executables it resolves. The
# desktop and its installer start the check with different PATH spellings for
# the same tools; that alone must not force a full re-verification.
_PATH_TOOLS = (
    "node",
    "soffice",
    "libreoffice",
    "pandoc",
    "pdftoppm",
    "pdftotext",
    "tesseract",
    "typst",
)


def _resolved_tools() -> dict[str, str | None]:
    return {name: shutil.which(name) for name in _PATH_TOOLS}


def _path_identity(path: Path) -> str:
    """Identify one location consistently for ordinary and extended Windows paths."""
    return os.path.normcase(win_extended_path(path.resolve()))


def _receipt_path(cache_root: Path | None, runtime_id: str | None = None) -> Path:
    return (
        document_runtime_cache_root(cache_root) / (runtime_id or _fingerprint()) / "installed.json"
    )


def _prepared_path(cache_root: Path | None, runtime_id: str | None = None) -> Path:
    return _receipt_path(cache_root, runtime_id).with_name("prepared.json")


def _roots(result: dict[str, Any], *, interpreter: bool = True) -> list[Path]:
    javascript = Path(result["javascript"]["workspace"])
    office = Path(result["native_tools"]["soffice"]["path"])
    private_office = office_runtime_root().resolve()
    roots = [
        STACK_ROOT,
        Path(__file__),
        Path(__file__).with_name("document_install.py"),
        Path(__file__).with_name("document_runtime.py"),
        Path(__file__).with_name("document_venv.py"),
        Path(__file__).with_name("uv_environments.py"),
        *([Path(sys.executable)] if interpreter else []),
        Path(result["python"]).parent.parent,
        Path(result["uv"]),
        javascript / "node_modules",
        javascript / "package.json",
        javascript / "pnpm-lock.yaml",
        *(
            [Path(result["javascript"]["pnpm_argv"][1]).parent.parent]
            if result["javascript"].get("pnpm_argv")
            else []
        ),
        private_office if office.resolve().is_relative_to(private_office) else office.parent,
        Path(result["native_tools"]["gh"]["path"]),
    ]
    if result.get("helper"):
        roots.append(Path(result["helper"]))
    # A removed seeded profile changes the roots, so prepare seeds it again.
    if result.get("office_profiles") and (
        template := office_profile_template(office, Path(result["office_profiles"]))
    ):
        roots.append(template)
    roots.extend(
        Path(tool["path"])
        for tool in result["native_tools"].values()
        if tool.get("path") and tool.get("status") == "available"
    )
    roots.extend(Path(font) for font in result.get("font_files", []))
    # Detect added/removed fonts as well as edits to the fonts used by inventory.
    roots.extend(
        root
        for root in (Path("/usr/share/fonts"), Path("/Library/Fonts"), Path("C:/Windows/Fonts"))
        if root.is_dir()
    )
    return sorted({Path(_path_identity(root)) for root in roots}, key=str)


def _tree_metadata(root: Path) -> str:
    digest = hashlib.sha256()

    def record(path: Path, relative: str, info: os.stat_result) -> None:
        metadata: list[Any] = [relative, info.st_mode, info.st_dev, info.st_ino]
        if not stat.S_ISDIR(info.st_mode):
            metadata.extend((info.st_size, info.st_mtime_ns, info.st_ctime_ns))
        if stat.S_ISLNK(info.st_mode):
            target = path.stat()
            metadata.extend((os.readlink(path), target.st_size, target.st_mtime_ns))
        digest.update(json.dumps(metadata).encode())

    info = root.lstat()
    record(root, ".", info)
    directories = [(root, "")] if stat.S_ISDIR(info.st_mode) else []
    while directories:
        directory, parent_relative = directories.pop()
        with os.scandir(directory) as scan:
            for entry in sorted(scan, key=lambda item: item.name):
                if entry.name == "__pycache__" or entry.name.endswith((".pyc", ".pyo")):
                    continue
                path = Path(entry.path)
                relative = os.path.join(parent_relative, entry.name)
                # Windows directory enumeration already supplies these attributes;
                # retain DirEntry's cached stat instead of restatting every file.
                info = entry.stat(follow_symlinks=False)
                record(path, relative, info)
                if stat.S_ISDIR(info.st_mode):
                    directories.append((path, relative))
    return digest.hexdigest()


def _identity(workspace: Path, result: dict[str, Any], *, interpreter: bool = True) -> str:
    expected_output = scratch_root(workspace, create=False) / "output"
    if _path_identity(Path(result["output_directory"])) != _path_identity(expected_output):
        raise ValueError("Installation belongs to a different workspace")
    if result["status"] != "ready" or result["javascript"]["status"] != "ready":
        raise ValueError("Installation is incomplete")
    if result["runtime_id"] != _fingerprint():
        raise ValueError("Installation package locks changed")
    context = {
        "workspace": _path_identity(workspace),
        "interpreter": sys.version if interpreter else None,
        "runtime_id": _fingerprint(),
        "office_root": _path_identity(office_runtime_root()),
        "environment": {
            name: (
                _path_identity(Path(value))
                if name in {"GACT_BUNDLED_RUNTIME_DIR", "CLIO_DOCUMENT_OFFICE_ROOT"}
                else value
            )
            for name, value in os.environ.items()
            if name == "GACT_BUNDLED_RUNTIME_DIR" or name.startswith("CLIO_DOCUMENT_")
        },
        "path_tools": _resolved_tools(),
        "inventory": result,
        "files": [
            (str(root), _tree_metadata(root)) for root in _roots(result, interpreter=interpreter)
        ],
    }
    return hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()


def save_install_receipt(
    workspace: Path, result: dict[str, Any], *, cache_root: Path | None = None
) -> None:
    """Atomically record completed installation and its package-file identities."""
    receipt = _receipt_path(cache_root, result["runtime_id"])
    receipt.parent.mkdir(parents=True, exist_ok=True)
    # Nonstandard callers can return a smaller inventory. Retain their result,
    # but never mark it reusable without the actual managed files.
    try:
        identity = _identity(workspace, result)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
        logger.debug("Installation cannot be reused: %s", error)
        identity = None
    payload = {**result, "installation_check": {"format": 1, "identity": identity}}
    with FileLock(str(receipt.with_suffix(".lock")), timeout=240):
        temporary = receipt.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temporary.replace(receipt)


def reuse_install_receipt(
    workspace: Path, *, cache_root: Path | None = None
) -> dict[str, Any] | None:
    """Return the verified inventory only if its runtime, workspace and files still match."""
    receipt = _receipt_path(cache_root)
    try:
        result = json.loads(receipt.read_text(encoding="utf-8"))
        proof = result.pop("installation_check")
        if proof["format"] != 1 or not isinstance(proof["identity"], str):
            return None
        if proof["identity"] != _identity(workspace, result):
            return None
        return result
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
        logger.debug("Installation requires full preparation: %s", error)
        return None


def save_prepared_receipt(
    workspace: Path, result: dict[str, Any], *, cache_root: Path | None = None
) -> None:
    """Hand packages prepared by the source installer's side worker to its main step.

    The worker runs from its own small environment, so the interpreter is left out of
    this identity; the main step still checks every package file it names.
    """
    receipt = _prepared_path(cache_root, result["runtime_id"])
    identity = _identity(workspace, result, interpreter=False)
    temporary = receipt.with_suffix(".tmp")
    temporary.write_text(
        json.dumps({**result, "installation_check": {"format": 1, "identity": identity}}),
        encoding="utf-8",
    )
    temporary.replace(receipt)


def take_prepared_receipt(
    workspace: Path, *, cache_root: Path | None = None
) -> dict[str, Any] | None:
    """Consume the side worker's hand-off: its inventory if every package file is unchanged."""
    receipt = _prepared_path(cache_root)
    try:
        payload = receipt.read_text(encoding="utf-8")
    except OSError:
        return None
    receipt.unlink(missing_ok=True)
    try:
        result = json.loads(payload)
        proof = result.pop("installation_check")
        if proof["format"] != 1 or proof["identity"] != _identity(
            workspace, result, interpreter=False
        ):
            return None
        return result
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
        logger.debug("Prepared packages require full preparation: %s", error)
        return None
