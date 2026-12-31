"""Move pure-Python distributions of a Windows runtime into one zip on ``sys.path``.

Windows Defender inspects every file an installation creates, so the runtime pack's
cost is mostly its file count. Distributions made only of Python source are imported
from ``site-packages\\clio-pure.zip`` (zipimport, with precompiled bytecode) instead
of tens of thousands of separate files. Anything that could read its own files by
path stays extracted: native code, data files, namespace packages, ``.pth`` hooks and
the explicit ``KEEP`` list.

    <runtime>\\python\\python.exe -I -B install/zip_site_packages.py \\\\
        --site-packages <runtime>\\python\\Lib\\site-packages
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import os
import shutil
import sys
import zipfile
from pathlib import Path, PurePosixPath

ARCHIVE = "clio-pure.zip"  # clio_agent.runtime.package_overlay.ZIPPED_SITE_PACKAGES
MIXED_ARCHIVE = "clio-mixed.zip"
MIXED_FINDER = "_clio_mixed_zip.py"
SOURCE = {".py", ".pyi"}
# Documentation that ships inside packages but is never read at runtime.
INERT = {".md", ".rst", ".txt", ".keep"}
NATIVE = {".pyd", ".dll", ".exe", ".so", ".lib", ".a", ".dylib"}
# Read their own files by path, patch import machinery, or are imported by tools
# that run outside this interpreter's sys.path.
KEEP = {
    "babel",
    "botocore",
    "certifi",
    "clio",  # CLIO copies it whole for each plugin's own process.
    "clio_agent",
    "clio_schemas",
    "litellm",
    "pip",
    "pkg_resources",
    "setuptools",
    "_distutils_hack",
    "pytz",
    "uv",
    "wheel",
}
# Packages never touched even by the mixed-package pure-module zipper.
KEEP_MIXED = {
    "babel",
    "certifi",
    "clio",  # CLIO copies it whole for each plugin's own process.
    "clio_agent",
    "clio_schemas",
    "litellm",  # Moving its leaves loses implicit namespace parents such as litellm.types.
    "pip",
    "pkg_resources",
    "pytz",
    "setuptools",
    "tzdata",
    "uv",
    "wheel",
    "_distutils_hack",
}

if sys.platform == "win32":
    # Both zip indexes are resident before the first request. Leave the local
    # transport on disk so idle and native-provider sessions don't pay for it.
    KEEP.add("openai")
    KEEP_MIXED.update({"openai", "numpy", "tiktoken"})

_MIXED_FINDER_SOURCE = '''"""MetaPathFinder for pure-Python modules packed out of mixed native packages."""

from __future__ import annotations

import os
import sys
import zipimport


class _ClioMixedZipFinder:
    def __init__(self, archive: str) -> None:
        self._archive = archive
        root_imp = zipimport.zipimporter(archive)
        raw_files = (
            root_imp._get_files()
            if hasattr(root_imp, "_get_files")
            else getattr(root_imp, "_files", {})
        )
        names = {k.replace("\\\\", "/") for k in raw_files}
        self._modules: frozenset[str] = frozenset(
            n[:-4] for n in names if n.endswith(".pyc") and not n.endswith("/__init__.pyc")
        )
        self._packages: frozenset[str] = frozenset(
            n[:-13] for n in names if n.endswith("/__init__.pyc")
        )
        self._importers: dict[str, zipimport.zipimporter] = {"": root_imp}

    def _importer(self, prefix: str) -> zipimport.zipimporter:
        imp = self._importers.get(prefix)
        if imp is None:
            imp = zipimport.zipimporter(f"{self._archive}/{prefix}")
            self._importers[prefix] = imp
        return imp

    def find_spec(self, fullname: str, path=None, target=None):
        rel = fullname.replace(".", "/")
        if rel not in self._modules and rel not in self._packages:
            return None
        parent, _, _ = rel.rpartition("/")
        return self._importer(parent).find_spec(fullname, target)


def _install(sitedir: str | None = None) -> None:
    candidates: list[str] = []
    if sitedir:
        candidates.append(os.path.join(os.path.abspath(sitedir), "clio-mixed.zip"))
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "clio-mixed.zip"))
    for entry in sys.path:
        if entry:
            candidates.append(os.path.join(os.path.abspath(entry), "clio-mixed.zip"))
    seen: set[str] = {
        os.path.normcase(os.path.abspath(getattr(f, "_archive", "")))
        for f in sys.meta_path
        if type(f).__name__ == "_ClioMixedZipFinder" and getattr(f, "_archive", "")
    }
    for archive in candidates:
        norm = os.path.normcase(os.path.abspath(archive))
        if norm in seen or not os.path.isfile(archive):
            continue
        seen.add(norm)
        sys.meta_path.append(_ClioMixedZipFinder(archive))


_install()
'''


def _records(site: Path):
    for info in sorted(site.glob("*.dist-info")):
        record = info / "RECORD"
        if record.is_file():
            with record.open(encoding="utf-8", newline="") as handle:
                yield info, [row[0] for row in csv.reader(handle) if row]


def _eligible(site: Path, info: Path, files: list[str]) -> list[PurePosixPath] | None:
    """The distribution's files under site-packages, if it can be imported from a zip.

    Native code must be extracted to load. Data files can stay in the zip only when no
    module refers to ``__file__``: ``importlib.resources`` and ``pkgutil.get_data``
    read from a zip, a path built from ``__file__`` does not.
    """
    paths = [PurePosixPath(name) for name in files]
    if any(path.is_absolute() for path in paths):
        return None
    # Console scripts (../../Scripts) stay where they are and import from the zip; the
    # runtime build prunes some recorded files (tests), which are skipped.
    paths = [
        path for path in paths if ".." not in path.parts and site.joinpath(*path.parts).is_file()
    ]
    owned = [path for path in paths if not path.parts[0].endswith(".dist-info")]
    if not owned:
        return None
    tops = {path.parts[0] for path in owned}
    if tops & KEEP or any(top.endswith(".pth") for top in tops):
        return None
    data = False
    for path in owned:
        if path.suffix.lower() in NATIVE:
            return None
        if len(path.parts) == 1:
            if path.suffix != ".py":  # a top-level .pth hook or other loose file
                return None
            continue
        if "__pycache__" in path.parts or path.suffix in SOURCE | INERT:
            continue
        if path.name != "py.typed" and "LICENSE" not in path.name.upper():
            data = True
    for top in tops:
        if (site / top).is_dir() and not (site / top / "__init__.py").is_file():
            return None  # PEP 420 portions are shared with other distributions
    if data and any(
        b"__file__" in site.joinpath(*path.parts).read_bytes()
        for path in owned
        if path.suffix == ".py"
    ):
        return None
    return owned


def _bytecode(source: Path, name: str) -> bytes:
    from importlib._bootstrap_external import _code_to_hash_pyc

    data = source.read_bytes()
    code = compile(data, name, "exec", dont_inherit=True, optimize=0)
    return bytes(_code_to_hash_pyc(code, importlib.util.source_hash(data), checked=False))


_MIXED_INERT_SUFFIXES = {".pyi", ".pxd", ".pyx", ".c", ".h", ".hpp", ".md", ".rst"}
_MIXED_INERT_NAMES = {"py.typed"}


def _pack_mixed_packages(site: Path, *, dry_run: bool) -> int:
    """Pack pure ``.py``/``.pyc`` modules from mixed native packages into ``clio-mixed.zip``.

    Native extensions (``.pyd``/``.dll``/``.so``), data files, ``__file__``-referencing
    modules, and ``__init__.py`` files for directories that still remain on disk stay
    extracted. Pure leaf modules and 100%-pure subpackages move into ``clio-mixed.zip``
    and load via ``_clio_mixed_zip.py`` at the end of ``sys.meta_path``.
    """
    mixed_archive = site / MIXED_ARCHIVE
    if mixed_archive.exists():
        return 0

    candidates: list[Path] = []
    removable_dirs: list[Path] = []
    for top in sorted(site.iterdir()):
        if (
            not top.is_dir()
            or top.name in KEEP_MIXED
            or top.name.endswith((".dist-info", ".egg-info", ".libs"))
            or top.name == "__pycache__"
            or not (top / "__init__.py").is_file()
        ):
            continue
        # Bottom-up walk so we know whether every child directory became empty/pure.
        pure_dirs: set[Path] = set()
        for dirpath, dirnames, filenames in os.walk(top, topdown=False):
            current = Path(dirpath)
            file_paths = [current / f for f in filenames]
            has_non_py = False
            py_files: list[Path] = []
            init_file: Path | None = None
            has_file_ref = False
            for fp in file_paths:
                if current.name == "__pycache__":
                    continue
                if fp.suffix == ".py":
                    raw = fp.read_bytes()
                    if b"__file__" in raw:
                        has_file_ref = True
                        continue
                    if fp.name == "__init__.py":
                        init_file = fp
                    else:
                        py_files.append(fp)
                elif fp.name in _MIXED_INERT_NAMES or fp.suffix.lower() in _MIXED_INERT_SUFFIXES:
                    continue
                else:
                    has_non_py = True
            if current.name == "__pycache__":
                continue
            real_subdirs = [current / d for d in dirnames if d != "__pycache__"]
            all_subdirs_pure = all(sd in pure_dirs for sd in real_subdirs)
            # Only pack __init__.py if this is a proper subpackage (never the top-level
            # package root) AND nothing remains on disk under it.
            dir_is_pure = (
                current != top
                and init_file is not None
                and not has_non_py
                and not has_file_ref
                and all_subdirs_pure
            )
            if not has_file_ref:
                candidates.extend(py_files)
            if dir_is_pure and init_file is not None:
                candidates.append(init_file)
                pure_dirs.add(current)
                removable_dirs.append(current)

    if not candidates:
        return 0
    print(
        f"[zip-site] mixed-package pure modules: {len(candidates)} .py files "
        f"({len(removable_dirs)} pure subpackages)",
        flush=True,
    )
    if dry_run:
        return len(candidates)

    packed: list[Path] = []
    temporary = mixed_archive.with_suffix(".partial")
    with zipfile.ZipFile(temporary, "w", zipfile.ZIP_STORED) as bundle:
        for source in sorted(candidates):
            rel = source.relative_to(site).as_posix()
            try:
                pyc = _bytecode(source, rel)
            except (SyntaxError, ValueError, OSError):
                continue
            bundle.write(source, rel)
            bundle.writestr(source.relative_to(site).with_suffix(".pyc").as_posix(), pyc)
            packed.append(source)

    if not packed:
        temporary.unlink(missing_ok=True)
        return 0

    temporary.rename(mixed_archive)
    removed_pyc = 0
    for source in packed:
        source.unlink(missing_ok=True)
        cache_dir = source.parent / "__pycache__"
        if cache_dir.is_dir():
            for pyc_file in cache_dir.glob(f"{source.stem}.*.pyc"):
                pyc_file.unlink(missing_ok=True)
                removed_pyc += 1
            try:
                if not any(cache_dir.iterdir()):
                    cache_dir.rmdir()
            except OSError:
                pass
    for pure_dir in removable_dirs:
        try:
            cache_dir = pure_dir / "__pycache__"
            if cache_dir.is_dir() and not any(cache_dir.iterdir()):
                cache_dir.rmdir()
            if pure_dir.is_dir() and not any(pure_dir.iterdir()):
                pure_dir.rmdir()
        except OSError:
            pass

    finder_path = site / MIXED_FINDER
    finder_path.write_text(_MIXED_FINDER_SOURCE, encoding="utf-8")
    print(
        f"[zip-site] wrote {mixed_archive} ({mixed_archive.stat().st_size // 2**20} MB; "
        f"removed {len(packed)} .py + {removed_pyc} .pyc)",
        flush=True,
    )
    return len(packed) + removed_pyc


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site-packages", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    site = args.site_packages.resolve()
    archive = site / ARCHIVE
    if archive.exists():
        raise SystemExit(f"{archive} already exists")
    chosen: list[tuple[Path, list[PurePosixPath]]] = []
    for info, files in _records(site):
        owned = _eligible(site, info, files)
        if owned is not None:
            chosen.append((info, owned))
    tops = {site / path.parts[0] for _, owned in chosen for path in owned}
    moved = sum(
        sum(1 for item in tree.rglob("*") if item.is_file()) if tree.is_dir() else 1
        for tree in tops | {info for info, _ in chosen}
    )
    names = ", ".join(info.name.split("-")[0] for info, _ in chosen)
    print(f"[zip-site] {len(chosen)} distributions, {moved} files: {names}", flush=True)
    if args.dry_run:
        _pack_mixed_packages(site, dry_run=True)
        return
    temporary = archive.with_suffix(".partial")
    # Stored uncompressed so the outer zstd --long runtime archive compresses
    # across every .py/.pyc file together (cuts ~34 MB on the wire) and
    # zipimport skips per-module zlib inflation at cold boot.
    with zipfile.ZipFile(temporary, "w", zipfile.ZIP_STORED) as bundle:
        for info, owned in chosen:
            for path in owned:
                if "__pycache__" in path.parts:
                    continue
                source = site.joinpath(*path.parts)
                bundle.write(source, path.as_posix())
                if path.suffix == ".py":
                    # zipimport reads legacy-layout bytecode next to its source.
                    bundle.writestr(
                        path.with_suffix(".pyc").as_posix(), _bytecode(source, path.as_posix())
                    )
            for item in sorted(info.rglob("*")):
                if item.is_file():
                    bundle.write(item, item.relative_to(site).as_posix())
    temporary.rename(archive)
    for info, owned in chosen:
        for top in {path.parts[0] for path in owned}:
            target = site / top
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink(missing_ok=True)
        shutil.rmtree(info)
    mixed_count = _pack_mixed_packages(site, dry_run=False)
    # site.py appends each .pth line to sys.path after site-packages itself and
    # executes ``import ...`` lines at startup.
    pth_lines = [ARCHIVE]
    if mixed_count > 0:
        pth_lines.append("import _clio_mixed_zip; _clio_mixed_zip._install(sitedir)")
    (site / "clio-pure.pth").write_text("\n".join(pth_lines) + "\n", encoding="utf-8")
    print(f"[zip-site] wrote {archive} ({archive.stat().st_size // 2**20} MB)", flush=True)


if __name__ == "__main__":
    sys.exit(main())
