"""Create local extensions without modifying their installed upstream sources."""

from __future__ import annotations

import io
import json
import shutil
import stat
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from clio.versions import valid_plugin_id
from clio_agent.plugins.manifest import NAMESPACE, PLUGIN_SCHEMA
from clio_agent.plugins.marketplace import NATIVE_INDEX, read_marketplace
from clio_agent.plugins.store import PluginStore
from clio_agent.plugins.upload_files import MAX_BYTES, MAX_FILES, relative_path

PRIVATE_MARKETPLACE = "private-local"


def archive_files(raw: bytes) -> dict[str, str]:
    """Read a bounded UTF-8 extension archive, rejecting links and unsafe paths."""
    if len(raw) > MAX_BYTES:
        raise ValueError("Upload a ZIP smaller than 2 MiB, or install its repository")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = [row for row in archive.infolist() if not row.is_dir()]
            if len(entries) > MAX_FILES or sum(row.file_size for row in entries) > MAX_BYTES:
                raise ValueError("The uncompressed extension exceeds 128 files or 2 MiB")
            if any(stat.S_ISLNK(row.external_attr >> 16) for row in entries):
                raise ValueError("Extension archives cannot contain symbolic links")
            files = {}
            seen: set[str] = set()
            for row in entries:
                key = relative_path(row.orig_filename)
                if key.casefold() in seen:
                    raise ValueError("The archive contains duplicate file paths")
                seen.add(key.casefold())
                files[key] = archive.read(row).decode("utf-8")
    except (zipfile.BadZipFile, UnicodeDecodeError, RuntimeError) as exc:
        raise ValueError(
            "Upload a valid ZIP of UTF-8 source files, or install its repository"
        ) from exc
    # Common downloaded skill archives contain one enclosing folder.
    roots = {PurePosixPath(key).parts[0] for key in files}
    if len(roots) == 1 and all(len(PurePosixPath(key).parts) > 1 for key in files):
        files = {
            str(PurePosixPath(*PurePosixPath(key).parts[1:])): value for key, value in files.items()
        }
    return files


def _normalize_manifest(text: str, manifest_key: str, name: str) -> str:
    manifest = json.loads(text)
    if not isinstance(manifest, dict):
        raise ValueError(f"{manifest_key} must contain a plugin object")
    if manifest.get("name") == name:
        return text
    manifest["name"] = name
    serialized = json.dumps(manifest, indent=2, ensure_ascii=False)
    if "\r\n" in text:
        serialized = serialized.replace("\n", "\r\n")
    if text.endswith("\r\n"):
        serialized += "\r\n"
    elif text.endswith("\n"):
        serialized += "\n"
    return serialized


def create_local(store: PluginStore, body: dict[str, Any]) -> dict[str, Any]:
    """Install a new user-owned extension through the ordinary store and trust lifecycle."""
    name = body.get("name")
    if not isinstance(name, str) or not valid_plugin_id(name):
        raise ValueError("Choose a lowercase name using letters, numbers, dots or hyphens")
    relative_path(name)
    files = body.get("files")
    if files is None:
        manifest = {
            "$schema": PLUGIN_SCHEMA,
            "name": name,
            "version": "1.0.0",
            "description": str(body.get("description") or ""),
            "extensions": {
                NAMESPACE: {
                    "requires": body.get("requires") or [],
                    "connections": body.get("connections") or {},
                }
            },
        }
        files = {"plugin.json": json.dumps(manifest, indent=2, ensure_ascii=False)}
        if body.get("skill"):
            files[f"skills/{name}/SKILL.md"] = str(body["skill"])
    if not isinstance(files, dict) or not files or len(files) > MAX_FILES:
        raise ValueError("Provide between 1 and 128 source files")
    clean: dict[str, str] = {}
    seen: set[str] = set()
    for key, value in files.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError("Source files must have text paths and UTF-8 text contents")
        relative = relative_path(key)
        if relative.casefold() in seen:
            raise ValueError("Source files must have unique portable paths")
        seen.add(relative.casefold())
        clean[relative] = value
    if sum(len(value.encode("utf-8")) for value in clean.values()) > MAX_BYTES:
        raise ValueError("Local extensions must be smaller than 2 MiB")
    for manifest_key in ("plugin.json", ".claude-plugin/plugin.json"):
        if manifest_key in clean:
            clean[manifest_key] = _normalize_manifest(clean[manifest_key], manifest_key, name)
    with store.lock:
        root = store.root / "local" / PRIVATE_MARKETPLACE
        folder = root / "plugins" / name
        existing = store.marketplaces().get(PRIVATE_MARKETPLACE)
        if existing and Path(str(existing.get("source", ""))).resolve() != root.resolve():
            raise ValueError("The private-local marketplace name belongs to another source")
        if folder.exists() or (store.root / "local" / name).exists():
            raise ValueError("That name already exists. Save this as a new variation instead")
        try:
            for relative, text in clean.items():
                target = folder / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(text.encode("utf-8"))
            contents = read_marketplace(folder, trusted=False, name_hint=PRIVATE_MARKETPLACE)
            errors = [row.message for row in contents.diagnostics if row.severity == "error"]
            if errors:
                raise ValueError("; ".join(errors))
            if len(contents.plugins) != 1:
                raise ValueError("Upload one complete skill or plugin folder")
            index = root / NATIVE_INDEX
            index.parent.mkdir(parents=True, exist_ok=True)
            index.write_bytes(
                json.dumps(
                    {
                        "name": PRIVATE_MARKETPLACE,
                        "description": "Your private local skills and plugins",
                    }
                ).encode("utf-8")
            )
            return store.install(str(root), name=PRIVATE_MARKETPLACE)
        except Exception:
            # Only this call's newly created directory is owned by the operation.
            if folder.resolve().is_relative_to((store.root / "local").resolve()):
                shutil.rmtree(folder, ignore_errors=True)
            raise
