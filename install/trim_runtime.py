"""Trim non-runtime files from a built CLIO Python runtime across all OSes.

Runs at runtime-build time (Windows ``build-gact-runtime.ps1`` and macOS/Linux
``build-gact-runtime.sh``) *after* ``zip_site_packages.py`` and ``zip_stdlib.py``
so ``zip_site_packages.py`` can still read ``*.dist-info/RECORD`` first.

Two safe, OS-neutral reductions that shrink file count (and Defender/copy cost):
1. Trim ``*.dist-info`` directories to the files ``importlib.metadata`` actually
   reads (``METADATA``, ``entry_points.txt``, ``top_level.txt``). Keeps
   ``RECORD`` only for ``clio_agent-*.dist-info`` so in-place bytecode repair
   still works, and the public Git origin of a source-built Kit so it can
   retrieve unpublished components from the commit matching its catalogue.
2. Remove non-runtime type stubs, C/Cython sources, and prose docs inside
   third-party ``site-packages`` (``.pyi``, ``.pxd``, ``.pyx``, ``.c``, ``.h``,
   ``.hpp``, ``.md``, ``.rst``, ``py.typed``). Never touches ``clio_agent/``
   or ``python/include``/``python/libs`` (which user venvs may need).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path

# Files inside *.dist-info that importlib.metadata actually reads at runtime.
_KEEP_DIST_INFO_FILES: frozenset[str] = frozenset(
    {
        "METADATA",
        "entry_points.txt",
        "top_level.txt",
    }
)

# File suffixes in third-party site-packages that Python never imports at runtime.
_PRUNE_SUFFIXES: frozenset[str] = frozenset(
    {
        ".pyi",
        ".pxd",
        ".pyx",
        ".c",
        ".h",
        ".hpp",
        ".md",
        ".rst",
    }
)

_PRUNE_FILENAMES: frozenset[str] = frozenset({"py.typed"})

# Top-level directories in site-packages whose .md/.txt/source assets are runtime data.
_PROTECTED_TOP_DIRS: frozenset[str] = frozenset(
    {
        "clio",
        "clio_agent",
        "clio_schemas",
        "clio_skills",
        "clio_relay",
    }
)


def _package_reads_pyi(pkg_dir: Path) -> bool:
    """Return True if any ``.py`` file under ``pkg_dir`` references ``.pyi`` at runtime."""
    for py_file in pkg_dir.rglob("*.py"):
        try:
            if b".pyi" in py_file.read_bytes():
                return True
        except OSError:
            continue
    return False


def _keep_kit_origin(path: Path, *, dry_run: bool) -> bool:
    """Keep only the public Kit repository and exact commit, never raw installer metadata."""
    if not path.is_file() or path.is_symlink():
        return False
    origin = json.loads(path.read_text(encoding="utf-8"))
    repository = "https://github.com/iowarp/clio-kit"
    if not isinstance(origin, dict) or origin.get("url") not in (repository, repository + ".git"):
        return False
    vcs = origin.get("vcs_info")
    if not isinstance(vcs, dict) or vcs.get("vcs") != "git":
        return False
    commit = vcs.get("commit_id")
    if not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit):
        return False
    if not dry_run:
        safe = {"url": origin["url"], "vcs_info": {"vcs": "git", "commit_id": commit}}
        path.write_text(json.dumps(safe) + "\n", encoding="utf-8")
    return True


def trim_site_packages(site: Path, *, dry_run: bool = False) -> tuple[int, int]:
    """Trim ``*.dist-info`` and non-runtime stubs/docs under ``site``.

    Returns ``(dist_info_removed, other_removed)``.
    """
    dist_info_removed = 0
    other_removed = 0

    for entry in sorted(site.iterdir()):
        if entry.is_dir() and entry.name.endswith(".dist-info"):
            keep = set(_KEEP_DIST_INFO_FILES)
            if entry.name.lower().startswith("clio_agent-"):
                keep.add("RECORD")
            elif entry.name.lower().startswith("clio_kit-") and _keep_kit_origin(
                entry / "direct_url.json", dry_run=dry_run
            ):
                keep.add("direct_url.json")
            for child in list(entry.iterdir()):
                if child.is_dir():
                    count = sum(1 for item in child.rglob("*") if item.is_file())
                    dist_info_removed += count
                    if not dry_run:
                        shutil.rmtree(child, ignore_errors=True)
                elif child.name not in keep:
                    dist_info_removed += 1
                    if not dry_run:
                        child.unlink(missing_ok=True)
            continue

        if not entry.is_dir() or entry.name in _PROTECTED_TOP_DIRS:
            continue

        keep_pyi = _package_reads_pyi(entry)
        for path in list(entry.rglob("*")):
            if not path.is_file():
                continue
            suffix = path.suffix.lower()
            if keep_pyi and suffix == ".pyi":
                continue
            if path.name in _PRUNE_FILENAMES or suffix in _PRUNE_SUFFIXES:
                other_removed += 1
                if not dry_run:
                    path.unlink(missing_ok=True)

        if not dry_run:
            # Remove subdirectories left empty after stub/doc pruning.
            for sub in sorted(
                (p for p in entry.rglob("*") if p.is_dir()),
                key=lambda p: len(p.parts),
                reverse=True,
            ):
                try:
                    if not any(sub.iterdir()):
                        sub.rmdir()
                except OSError:
                    pass

    return dist_info_removed, other_removed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site-packages", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    site = args.site_packages.resolve()
    if not site.is_dir():
        raise SystemExit(f"site-packages not found: {site}")
    dist_removed, other_removed = trim_site_packages(site, dry_run=args.dry_run)
    prefix = "[trim-runtime] dry-run:" if args.dry_run else "[trim-runtime] removed:"
    print(
        f"{prefix} {dist_removed} dist-info files + {other_removed} stub/doc/source files "
        f"= {dist_removed + other_removed} files",
        flush=True,
    )
    if not args.dry_run:
        # Pre-write .clio-bytecode-verified for freshly built runtimes so launch
        # never rescans thousands of .pyc files when the installed set is unchanged.
        import hashlib  # noqa: PLC0415

        python_prefix = site.parents[1] if len(site.parents) >= 2 else site.parent
        names = sorted(entry.name for entry in site.glob("*.dist-info"))
        fp = hashlib.sha256("\n".join(names).encode("utf-8")).hexdigest()
        marker = python_prefix / ".clio-bytecode-verified"
        marker.write_text(f"{fp}\n", encoding="utf-8")
        print(f"[trim-runtime] wrote {marker.name} ({len(names)} distributions)", flush=True)


if __name__ == "__main__":
    main()
