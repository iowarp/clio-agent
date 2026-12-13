"""Paths, overlay wiring, and pinned defaults catalog for CLIO's runtime packages."""

from __future__ import annotations

import json
import os
import sys
import sysconfig
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from clio_agent import paths
from clio_agent.runtime.document_wheels import locked_document_packages
from clio_agent.runtime.package_preparation import document_runtime_cache_root
from clio_agent.runtime.runtime_packages.models import EcosystemId
from clio_agent.runtime.runtime_packages.validation import canonical_name

PTH_FILENAME = "clio_runtime_additions.pth"

_PYTHON_DEFAULT_IMPACTS: dict[str, str] = {
    "pymupdf": "Reading, rendering, and extracting text from PDF documents will stop working.",
    "pypdf": "Reading, splitting, and merging PDF documents will stop working.",
    "pdfplumber": "Extracting tables and structured text from PDF documents will stop working.",
    "reportlab": "Generating PDF documents from Python will stop working.",
    "python-docx": "Reading and creating Word (.docx) documents in Python will stop working.",
    "python-pptx": "Reading and creating PowerPoint (.pptx) presentations in Python will stop working.",
    "openpyxl": "Reading, editing, and recalculating Excel (.xlsx) spreadsheets will stop working.",
    "odfpy": "Reading OpenDocument (.odt, .ods, .odp) files will stop working.",
    "pillow": "Opening, converting, and resizing images in Python will stop working.",
    "numpy": "Numerical computation and scientific array processing in Python will stop working.",
    "pandas": "Data tables, CSV/Excel analysis, and dataframe processing in Python will stop working.",
    "matplotlib": "Generating charts and plots in Python will stop working.",
    "lxml": "Reading and writing XML-based Office and scientific files will stop working.",
    "defusedxml": "Safely parsing XML inside Office documents will stop working.",
    "nodejs-wheel-binaries": "CLIO's built-in Node.js runtime and npm package manager will stop working.",
    "filelock": "Safe coordination of CLIO's managed Python environment will stop working.",
    "truststore": "Using your computer's trusted TLS certificates in Python will stop working.",
    "zstandard": "Decompressing zstd-compressed runtime archives will stop working.",
    "psutil": "Inspecting system and process health from Python will stop working.",
}

_NPM_DEFAULT_IMPACTS: dict[str, str] = {
    "docx": "Creating and editing Word (.docx) documents will stop working.",
    "pptxgenjs": "Creating PowerPoint (.pptx) presentations will stop working.",
    "sharp": "Converting and resizing images in document tools will stop working.",
    "tsx": "Running TypeScript document scripts will stop working.",
}

BROWSER_CHROMIUM_IMPACT = (
    "Opening web pages, reading live websites, and taking browser screenshots will stop working."
)

PYTHON_DEFAULT_IMPACT_KEY = "runtime_packages.impact.python.default"
NPM_DEFAULT_IMPACT_KEY = "runtime_packages.impact.npm.default"
BROWSER_CHROMIUM_IMPACT_KEY = "runtime_packages.impact.browser.chromium"
REQUIRED_BY_IMPACT_KEY = "runtime_packages.impact.required_by"


def _impact_key_slug(canonical: str) -> str:
    return canonical.lstrip("@").replace("/", "_").replace("-", "_").replace(".", "_")


@dataclass(frozen=True)
class DefaultPackageSpec:
    """One pinned default package shipped in CLIO's runtime stack."""

    ecosystem: EcosystemId
    name: str
    version: str
    direct: bool
    impact: str
    impact_key: str


def document_stack_root() -> Path:
    """Canonical ``document_stack`` directory shipped with ``clio_agent``."""
    return Path(__file__).resolve().parents[1] / "document_stack"


def python_additions_dir() -> Path:
    """Persistent Python additions overlay directory under ``user_data_dir``.

    Keyed by interpreter cache tag and platform so additions survive document-stack
    resyncs, repairs, and lock updates without drifting.
    """
    tag = f"{sys.implementation.cache_tag}-{sysconfig.get_platform()}"
    return paths.user_data_dir() / "runtime-packages" / "python" / tag


def npm_additions_dir() -> Path:
    """CLIO-wide npm additions prefix under ``user_data_dir``."""
    return paths.user_data_dir() / "runtime-packages" / "npm"


def ledger_path() -> Path:
    """Append-only JSONL provenance and history ledger under ``CLIO_AGENT_HOME``."""
    return paths.user_config_dir() / "runtime-packages-ledger.jsonl"


def ecosystem_lock_path(ecosystem: EcosystemId) -> Path:
    """Per-ecosystem cross-process lock file under ``user_state_dir``."""
    return paths.user_state_dir() / "runtime-packages" / f"{ecosystem}.lock"


def venv_site_packages(environment: Path) -> Path | None:
    """Locate ``site-packages`` for a managed venv without starting Python."""
    base = str(environment)
    try:
        purelib = sysconfig.get_path("purelib", "venv", vars={"base": base, "platbase": base})
    except KeyError:
        return None
    return Path(purelib)


def ensure_python_additions_pth(environment: Path) -> Path | None:
    """Write ``clio_runtime_additions.pth`` into ``environment``'s ``site-packages``.

    Called after every ``_python_runtime`` prepare/resync/repair and after any Python
    addition install so additions in :func:`python_additions_dir` stay importable even
    when ``uv pip sync`` rebuilds the base environment.
    """
    site_packages = venv_site_packages(environment)
    if site_packages is None or not site_packages.is_dir():
        return None
    additions = python_additions_dir()
    additions.mkdir(parents=True, exist_ok=True)
    pth = site_packages / PTH_FILENAME
    desired = f"{additions}\n"
    try:
        if pth.is_file() and pth.read_text(encoding="utf-8") == desired:
            return pth
        pth.write_text(desired, encoding="utf-8")
    except OSError:
        return None
    return pth


def document_python_env() -> Path:
    """Path to the managed document Python venv (may not exist yet)."""
    from clio_agent.runtime.document_runtime import _fingerprint  # noqa: PLC0415

    return document_runtime_cache_root() / _fingerprint() / "py"


def document_python_executable(env_dir: Path | None = None) -> Path:
    """Python executable inside the managed document venv."""
    root = env_dir or document_python_env()
    return root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def document_js_workspace() -> Path:
    """Default workspace's managed Node.js document stack directory."""
    from clio_agent.runtime.document_stack.process import scratch_root  # noqa: PLC0415
    from clio_agent.runtime.managed_packages_bg import default_workspace  # noqa: PLC0415

    return scratch_root(default_workspace(), create=False) / "javascript"


def npm_cache_dir() -> Path:
    """CLIO-owned npm cache directory inside ``user_cache_dir``."""
    return document_runtime_cache_root() / "nc"


def uv_cache_dir() -> Path:
    """CLIO-owned uv cache directory inside ``user_cache_dir``."""
    return document_runtime_cache_root() / "uv"


def _direct_python_default_names(stack: Path) -> set[str]:
    pyproject = tomllib.loads((stack / "pyproject.toml").read_text(encoding="utf-8"))
    deps = pyproject.get("project", {}).get("dependencies", [])
    names: set[str] = set()
    for raw in deps:
        head = str(raw).split(";", 1)[0].strip()
        for sep in ("==", ">=", "<=", "~=", "!=", ">", "<", "["):
            head = head.split(sep, 1)[0].strip()
        if head:
            names.add(canonical_name("python", head))
    return names


@lru_cache(maxsize=2)
def _cached_defaults_catalog(stack: Path) -> dict[tuple[EcosystemId, str], DefaultPackageSpec]:
    direct_py = _direct_python_default_names(stack)
    catalog: dict[tuple[EcosystemId, str], DefaultPackageSpec] = {}

    for pkg in locked_document_packages(stack):
        name = str(pkg["name"])
        version = str(pkg.get("version") or "")
        key = canonical_name("python", name)
        if key in _PYTHON_DEFAULT_IMPACTS:
            impact = _PYTHON_DEFAULT_IMPACTS[key]
            impact_key = f"runtime_packages.impact.python.{_impact_key_slug(key)}"
        else:
            impact = "Part of CLIO's default Python runtime; removing it may break built-in document tools."
            impact_key = PYTHON_DEFAULT_IMPACT_KEY
        catalog[("python", key)] = DefaultPackageSpec(
            ecosystem="python",
            name=name,
            version=version,
            direct=key in direct_py,
            impact=impact,
            impact_key=impact_key,
        )

    pkg_json = json.loads((stack / "package.json").read_text(encoding="utf-8"))
    for name, version in (pkg_json.get("dependencies") or {}).items():
        key = canonical_name("npm", str(name))
        if key in _NPM_DEFAULT_IMPACTS:
            impact = _NPM_DEFAULT_IMPACTS[key]
            impact_key = f"runtime_packages.impact.npm.{_impact_key_slug(key)}"
        else:
            impact = "Part of CLIO's default Node.js document stack; removing it may break document generation."
            impact_key = NPM_DEFAULT_IMPACT_KEY
        catalog[("npm", key)] = DefaultPackageSpec(
            ecosystem="npm",
            name=str(name),
            version=str(version),
            direct=True,
            impact=impact,
            impact_key=impact_key,
        )

    revision = ""
    try:
        from clio_agent.gact.browser import install as browser_install  # noqa: PLC0415

        revision = browser_install.chromium_revision()
    except Exception:
        revision = ""
    catalog[("browser", "chromium")] = DefaultPackageSpec(
        ecosystem="browser",
        name="chromium",
        version=revision,
        direct=True,
        impact=BROWSER_CHROMIUM_IMPACT,
        impact_key=BROWSER_CHROMIUM_IMPACT_KEY,
    )
    return catalog


def defaults_catalog() -> dict[tuple[EcosystemId, str], DefaultPackageSpec]:
    """Return every pinned default across Python, npm, and browser, keyed by ``(eco, canonical)``."""
    return dict(_cached_defaults_catalog(document_stack_root()))
