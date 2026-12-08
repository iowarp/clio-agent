"""The runtime's interpreter ignores the person's user site-packages.

``install/clio-isolate-user-site.pth`` ships in the bundled runtime's site-packages.
A user ``pip install --user playwright`` sat before the runtime's own packages on
``sys.path`` and the browser tool provisioned Chromium for the wrong Playwright.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PTH = REPO_ROOT / "install" / "clio-isolate-user-site.pth"


def _hook() -> str:
    lines = [line for line in PTH.read_text(encoding="utf-8").splitlines() if line.strip()]
    # site.addpackage executes only lines starting with "import"; the rest are comments.
    assert all(line.startswith(("#", "import ")) for line in lines)
    return next(line for line in lines if line.startswith("import "))


def test_hook_drops_user_site_and_its_pth_paths(tmp_path: Path) -> None:
    user_site = tmp_path / "user-site"
    added = user_site / "from-a-user-pth"
    added.mkdir(parents=True)
    (user_site / "clio_shadow_probe.py").write_text("SHADOW = True\n", encoding="utf-8")
    probe = (
        "import importlib.util, site, sys\n"
        f"site.ENABLE_USER_SITE = True; site.USER_SITE = {str(user_site)!r}\n"
        f"sys.path[:0] = [{str(user_site)!r}, {str(added)!r}]\n"
        "kept = list(sys.path[2:])\n"
        f"exec({_hook()!r})\n"
        "assert sys.path == kept, sys.path\n"
        "assert site.ENABLE_USER_SITE is False\n"
        "assert importlib.util.find_spec('clio_shadow_probe') is None\n"
    )
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_hook_is_a_no_op_without_a_user_site() -> None:
    probe = (
        "import site, sys\n"
        "site.ENABLE_USER_SITE = False\n"
        "before = list(sys.path)\n"
        f"exec({_hook()!r})\n"
        "assert sys.path == before\n"
    )
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_both_runtime_builds_install_the_hook() -> None:
    for script in ("build-gact-runtime.ps1", "build-gact-runtime.sh"):
        assert PTH.name in (REPO_ROOT / "install" / script).read_text(encoding="utf-8")
