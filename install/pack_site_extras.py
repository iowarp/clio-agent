"""Split heavy non-chat-path site-packages into ``<runtime>/optional/site-extras.tar``.

Runs during ``install/build-gact-runtime.ps1`` and ``install/build-gact-runtime.sh``
before ``zip_site_packages.py``. Keeps the foreground runtime copy minimal
(interpreter + stdlib zip + chat-path packages), while moving heavy scientific,
document, browser, and optional SDK packages into a single uncompressed
``<runtime>/optional/site-extras.tar`` bundle.

At runtime, ``bundled_archives.py`` extracts ``optional/site-extras.tar`` in the
background into ``<runtime>/site-extras/`` (keyed by ``.clio-bundle-extracted``
inside the runtime dir, so updates automatically re-unpack). A lightweight
``site-packages/_clio_site_extras.py`` + ``clio_extras.pth`` hook adds
``<runtime>/site-extras`` to ``sys.path`` immediately once extracted, or joins
the single in-flight extraction on demand if a caller imports an extra package
before background extraction finishes.

Usage:
    python -I -B install/pack_site_extras.py --runtime <runtime-dir>
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tarfile
from pathlib import Path

OPTIONAL_DIR = "optional"
BUNDLE_NAME = "site-extras"

# Candidates for deferral after setup, server boot and first chat.
EXTRA_PACKAGES: frozenset[str] = frozenset(
    {
        # Scientific / data / visualization / document stacks
        "numpy",
        "numpy.libs",
        "pandas",
        "pyarrow",
        "matplotlib",
        "mpl_toolkits",
        "pylab.py",
        "scipy",
        "scipy.libs",
        "h5py",
        "h5py.libs",
        "rasterio",
        "rasterio.libs",
        "xarray",
        "numcodecs",
        "zarr",
        # Keep dspy + its eager imports (PIL/pillow.libs, gepa, diskcache) in core
        # site-packages: Copilot model discovery, auto-default LM binding, and first
        # Copilot chat import dspy, so putting them in site-extras.tar forced a ~27 s
        # synchronous extraction of all 12k optional files on first boot.
        "fonttools",
        "lxml",
        "contourpy",
        "kiwisolver",
        "cycler",
        "pyparsing",
        "pytz",
        "tzdata",
        "openpyxl",
        "et_xmlfile",
        "odf",
        "xlsxwriter",
        "reportlab",
        "pdfminer",
        "pdfplumber",
        "pypdf",
        "pypdfium2",
        "pypdfium2_raw",
        "fitz",
        "pymupdf",
        "docx",
        "pptx",
        "shapely",
        "pyproj",
        "fiona",
        "cligj",
        "affine",
        # Browser automation (extracted in background)
        "playwright",
        "playwright_stealth",
        "pyee",
        "greenlet",
        # Non-Copilot AI / cloud / optimizer / DB / SSH / HPC auth SDKs
        "litellm",
        "openai",
        "anthropic",
        "googleapiclient",
        "google",
        "google_auth_httplib2",
        "google_auth_oauthlib",
        "botocore",
        "boto3",
        "s3transfer",
        "jmespath",
        "tokenizers",
        "hf_xet",
        "huggingface_hub",
        "optuna",
        "alembic",
        "sqlalchemy",
        "mako",
        "tiktoken",
        "tiktoken_ext",
        # Keep burner_redis in core site-packages: NativeTools.__aenter__ enters
        # fastmcp_tasks.lifespan.docket_lifespan -> docket._redis_memory on the
        # FastAPI event loop at every boot, so putting it in site-extras.tar
        # froze the entire server for ~30-40 s unpacking optional packages.
        "paramiko",
        "nacl",
        "globus_sdk",
        # Build / docs / syntax highlighting not needed for first chat
        "pywin32.chm",
        "setuptools",
        "pkg_resources",
        "wheel",
        "pip",
    }
)

# Saving an OpenAI-compatible server resolves its accepted parameters through
# LiteLLM. The first turn also preloads NumPy. Keep these with the Windows
# runtime instead of blocking the first bind on all of site-extras.
if sys.platform == "win32":
    EXTRA_PACKAGES = EXTRA_PACKAGES.difference(
        {"litellm", "openai", "tiktoken", "tiktoken_ext", "numpy", "numpy.libs"}
    )

# Normalized dist-info distribution prefixes matching packages in EXTRA_PACKAGES
# whose PyPI distribution name differs from the import name.
EXTRA_DIST_ALIASES: frozenset[str] = frozenset(
    {
        "python_docx",
        "python_pptx",
        "google_api_python_client",
        "google_api_core",
        "google_auth",
        "google_auth_httplib2",
        "google_auth_oauthlib",
        "google_genai",
        "pynacl",
        "pdfminer_six",
        "odfpy",
        "pymupdf",
        "fonttools",
    }
)

# Never move core CLIO packages or serve/Copilot chat essentials.
NEVER_MOVE_PREFIXES: tuple[str, ...] = (
    "clio_",
    "iowarp_",
    "codex_cli_bin",
    "fastapi",
    "starlette",
    "uvicorn",
    "pydantic",
    "anyio",
    "httpx",
    "httpcore",
    "h11",
    "certifi",
    "cryptography",
    "cffi",
    "copilot",
    "github_copilot_sdk",
    "fastmcp",
    "burner_redis",
    "mcp",
    "filelock",
    "psutil",
    "orjson",
    "msgspec",
    "zstandard",
    "lru",
    "sortedcontainers",
    "platformdirs",
    "jinja2",
    "markupsafe",
    "truststore",
    "packaging",
    "typing_extensions",
)


def _norm_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _detect_site_packages(runtime: Path) -> Path:
    for rel in (
        Path("python/Lib/site-packages"),
        Path("venv/Lib/site-packages"),
        Path("Lib/site-packages"),
    ):
        cand = runtime / rel
        if cand.is_dir():
            return cand
    for base in (runtime / "python" / "lib", runtime / "venv" / "lib", runtime / "lib"):
        if base.is_dir():
            for candidate in sorted(base.glob("python*/site-packages")):
                if candidate.is_dir():
                    return candidate
    raise FileNotFoundError(f"site-packages not found under {runtime}")


def _is_extra_entry(entry: Path) -> bool:
    low = entry.name.lower()
    if any(low.startswith(prefix) for prefix in NEVER_MOVE_PREFIXES):
        return False
    if low in EXTRA_PACKAGES:
        return True
    if low.endswith(".libs") or low.endswith(".dylibs"):
        lib_base = _norm_dist_name(low.rsplit(".", 1)[0])
        if lib_base in EXTRA_DIST_ALIASES or lib_base in {
            _norm_dist_name(p.removesuffix(".py")) for p in EXTRA_PACKAGES
        }:
            return True
    if low.endswith(".dist-info"):
        dist_base = low.removesuffix(".dist-info")
        # Split distribution name from version (first '-' followed by a digit).
        m = re.match(r"^([a-z0-9_.-]+?)-\d", dist_base)
        dist_name = _norm_dist_name(m.group(1) if m else dist_base)
        if dist_name in EXTRA_DIST_ALIASES or dist_name in {
            _norm_dist_name(p.removesuffix(".py")) for p in EXTRA_PACKAGES
        }:
            return True
    return False


def _render_hook(top_levels: list[str], packages: list[str]) -> str:
    formatted = ", ".join(repr(t) for t in sorted(set(top_levels)))
    formatted_packages = ", ".join(repr(t) for t in sorted(set(packages)))
    return f'''"""On-demand + ready path hook for ``<runtime>/optional/site-extras.tar``."""

from __future__ import annotations

import importlib
import importlib.machinery
import os
import sys
import threading
from pathlib import Path

_EXTRAS_TOP_LEVELS: frozenset[str] = frozenset({{{formatted}}})
_EXTRAS_PACKAGES: frozenset[str] = frozenset({{{formatted_packages}}})
_EXTRACTED_STAMP = ".clio-bundle-extracted"
# Where a read-only runtime's bundles extract (clio_agent.runtime.bundled_archives).
_EXTRACT_DIR_ENV = "CLIO_BUNDLE_EXTRACT_DIR"


def _runtime_root() -> Path:
    here = Path(__file__).resolve()
    # Windows: <runtime>/python/Lib/site-packages/_clio_site_extras.py (parents[3])
    # POSIX:   <runtime>/python/lib/pythonX.Y/site-packages/_clio_site_extras.py (parents[4])
    for parent in here.parents:
        if (parent / "optional" / "site-extras.tar").is_file() or (
            parent / "site-extras" / _EXTRACTED_STAMP
        ).is_file():
            return parent
    return Path(sys.prefix).resolve().parent


def _ready_extras(runtime: Path) -> Path | None:
    candidates = [runtime / "site-extras"]
    if extracted := os.environ.get(_EXTRACT_DIR_ENV):
        candidates.append(Path(extracted) / "site-extras")
    for candidate in candidates:
        if (candidate / _EXTRACTED_STAMP).is_file():
            return candidate
    return None


def _expose(extras: Path) -> None:
    extras_str = str(extras)
    if extras_str not in sys.path:
        sys.path.append(extras_str)
    importlib.invalidate_caches()


class _DeferredExtrasLoader:
    """Unpacks ``site-extras`` only when a module is loaded, never on ``find_spec``."""

    def __init__(self, finder: "_SiteExtrasFinder", fullname: str, target=None) -> None:
        self._finder = finder
        self._fullname = fullname
        self._target = target
        self._real_spec: importlib.machinery.ModuleSpec | None = None

    def _resolve_real_spec(
        self, spec: importlib.machinery.ModuleSpec
    ) -> importlib.machinery.ModuleSpec:
        real_spec = self._finder._unpack_and_find(self._fullname, self._target)
        # A namespace package, such as ``google``, has no loader but has places to search.
        if real_spec is None or (
            real_spec.loader is None and real_spec.submodule_search_locations is None
        ):
            raise ModuleNotFoundError(
                f"No module named {{self._fullname!r}}", name=self._fullname
            )
        spec.origin = real_spec.origin
        spec.loader = real_spec.loader
        spec.submodule_search_locations = real_spec.submodule_search_locations
        spec.loader_state = real_spec.loader_state
        spec.has_location = real_spec.has_location
        self._real_spec = real_spec
        return real_spec

    def create_module(self, spec: importlib.machinery.ModuleSpec):
        real_spec = self._resolve_real_spec(spec)
        create = getattr(real_spec.loader, "create_module", None)
        return create(real_spec) if callable(create) else None

    def exec_module(self, module) -> None:
        real_spec = self._real_spec
        if real_spec is None:
            real_spec = self._resolve_real_spec(module.__spec__)
        real_spec.loader.exec_module(module)


class _SiteExtrasFinder:
    """Meta_path finder that unpacks site-extras on the first actual import.

    ``find_spec`` returns a deferred spec without unpacking so existence probes
    (``importlib.util.find_spec("numpy")`` inside lazy-import helpers like DSPy's)
    stay instant. Every thread loading an extras package waits for the same
    extraction (its locks live in ``ensure_bundled_archive``).
    """

    def __init__(self, runtime: Path) -> None:
        self._runtime = runtime
        self._local = threading.local()

    def _remove_self(self) -> None:
        try:
            sys.meta_path.remove(self)
        except ValueError:
            pass

    def _unpack_and_find(self, fullname: str, target=None):
        self._local.active = True
        try:
            extras = _ready_extras(self._runtime)
            if extras is None:
                from clio_agent.runtime.bundled_archives import ensure_bundled_archive

                extras = ensure_bundled_archive("site-extras", runtime=self._runtime)
            if extras is None or not extras.is_dir():
                return None
            _expose(extras)
            self._remove_self()
            return importlib.machinery.PathFinder.find_spec(fullname, None, target)
        finally:
            self._local.active = False

    def find_spec(self, fullname: str, path=None, target=None):
        if path is not None or "." in fullname or getattr(self._local, "active", False):
            return None
        top = fullname.split(".", 1)[0].lower()
        if top not in _EXTRAS_TOP_LEVELS:
            return None
        extras = _ready_extras(self._runtime)
        if extras is not None:
            _expose(extras)
            self._remove_self()
            return importlib.machinery.PathFinder.find_spec(fullname, None, target)
        return importlib.machinery.ModuleSpec(
            fullname,
            _DeferredExtrasLoader(self, fullname, target),
            is_package=(top in _EXTRAS_PACKAGES),
        )


def install() -> None:
    runtime = _runtime_root()
    extras = _ready_extras(runtime)
    if extras is not None:
        _expose(extras)
        return
    if (runtime / "optional" / "site-extras.tar").is_file():
        if not any(isinstance(f, _SiteExtrasFinder) for f in sys.meta_path):
            sys.meta_path.append(_SiteExtrasFinder(runtime))
'''


def pack_site_extras(runtime: Path, site_packages: Path | None = None) -> dict[str, object]:
    """Move non-chat packages into ``<runtime>/optional/site-extras.tar``."""
    runtime = runtime.resolve()
    sp = (site_packages or _detect_site_packages(runtime)).resolve()
    entries = sorted((p for p in sp.iterdir() if _is_extra_entry(p)), key=lambda p: p.name.lower())
    if not entries:
        print("[pack-site-extras] no matching extra packages found; skipping", flush=True)
        return {"packed_entries": 0, "file_count": 0, "size_bytes": 0}

    opt_dir = runtime / OPTIONAL_DIR
    opt_dir.mkdir(parents=True, exist_ok=True)
    archive = opt_dir / f"{BUNDLE_NAME}.tar"
    temporary = opt_dir / f".{BUNDLE_NAME}.tar.partial"
    if temporary.exists():
        temporary.unlink()

    file_count = 0
    top_levels: list[str] = []
    packages: list[str] = []
    with tarfile.open(temporary, "w") as tf:
        for entry in entries:
            if entry.is_dir():
                file_count += sum(1 for item in entry.rglob("*") if item.is_file())
                if not entry.name.lower().endswith((".dist-info", ".libs", ".dylibs")):
                    name_low = entry.name.lower()
                    top_levels.append(name_low)
                    packages.append(name_low)
            else:
                file_count += 1
                if entry.suffix.lower() == ".py":
                    top_levels.append(entry.stem.lower())
            tf.add(entry, arcname=f"{BUNDLE_NAME}/{entry.name}")
    temporary.replace(archive)

    for entry in entries:
        if entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()

    (sp / "_clio_site_extras.py").write_text(_render_hook(top_levels, packages), encoding="utf-8")
    (sp / "clio_extras.pth").write_text(
        "import _clio_site_extras; _clio_site_extras.install()\n", encoding="utf-8"
    )

    size_bytes = archive.stat().st_size
    print(
        f"[pack-site-extras] moved {len(entries)} entries ({file_count} files) -> "
        f"{archive.relative_to(runtime)} ({size_bytes / (1024 * 1024):.1f} MB)",
        flush=True,
    )
    return {
        "name": BUNDLE_NAME,
        "archive": f"{OPTIONAL_DIR}/{BUNDLE_NAME}.tar",
        "packed_entries": len(entries),
        "file_count": file_count,
        "size_bytes": size_bytes,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--site-packages", type=Path, default=None)
    args = parser.parse_args()
    info = pack_site_extras(args.runtime, args.site_packages)
    if info.get("file_count"):
        manifest_path = args.runtime.resolve() / OPTIONAL_DIR / "manifest.json"
        existing: list[dict[str, object]] = []
        if manifest_path.is_file():
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
                existing = [
                    b
                    for b in data.get("bundles", [])
                    if isinstance(b, dict) and b.get("name") != BUNDLE_NAME
                ]
            except Exception:
                existing = []
        existing.append(info)
        manifest_path.write_text(
            json.dumps({"bundles": existing}, indent=2) + "\n", encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
