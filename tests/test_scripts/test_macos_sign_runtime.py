"""Tests for scripts/macos_sign_runtime.py bundle discovery."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "macos_sign_runtime.py"


def _load_module() -> ModuleType:
    """Import the script as a module (scripts/ is not a package)."""
    spec = importlib.util.spec_from_file_location("macos_sign_runtime", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


msr = _load_module()


def test_inventory_ignores_non_bundle_plugin_dirs(tmp_path: Path) -> None:
    """A plain `.plugin` folder should not be treated as a macOS code bundle."""
    runtime = tmp_path / "gact-runtime"
    runtime.mkdir()
    fake_plugin = runtime / "prebuilds" / "darwin-arm64" / "plugins" / "browser-use" / ".plugin"
    fake_plugin.mkdir(parents=True)

    real_plugin = runtime / "Example.plugin" / "Contents"
    real_plugin.mkdir(parents=True)
    (real_plugin / "Info.plist").write_text(
        '<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict/></plist>',
        encoding="utf-8",
    )

    found = msr.inventory(runtime)

    assert fake_plugin not in found.bundles
    assert real_plugin.parent in found.bundles
