"""The bootstrap must protect data even with a destructive older release installer."""

import os
import shlex
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from clio_agent.gact.infrastructure.clio_agent_deploy import install_command

linux_only = pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("bash") is None,
    reason="the deploy scripts run on the remote Linux host (/proc, ss/lsof)",
)

_FAKE_CURL = textwrap.dedent(
    """\
    #!/bin/sh
    # Stands in for curl: PyPI answers $FAKE_PYPI_CODE; the installer is $FAKE_INSTALLER.
    for arg in "$@"; do
      case "$arg" in
        *pypi.org/pypi/*) printf '%s' "$FAKE_PYPI_CODE"; exit 0 ;;
        *install/install.sh) cat "$FAKE_INSTALLER"; exit 0 ;;
      esac
    done
    exit 22
    """
)


def _install(
    tmp_path: Path,
    *,
    pypi: str,
    installer: str,
    version: str = "0.9.4.18",
    source_commit: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the install step against a stand-in PyPI and release installer."""

    tools = tmp_path / "tools"
    tools.mkdir()
    for name, body in (("curl", _FAKE_CURL), ("uv", "#!/bin/sh\nexit 0\n")):
        (tools / name).write_text(body)
        (tools / name).chmod(0o755)
    (tmp_path / "installer.sh").write_text(installer)
    # Login shells may replace PATH from /etc/profile. Install these test-only
    # shims after that so this regression can never run the network installer.
    bash_env = tmp_path / "bash-env"
    bash_env.write_text(f"export PATH={shlex.quote(str(tools))}:$PATH\n")
    spec = install_command(str(tmp_path / "clio"), version, source_commit=source_commit)
    return subprocess.run(
        [spec.program, *spec.args],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            **os.environ,
            "PATH": f"{tools}:{os.environ['PATH']}",
            "FAKE_PYPI_CODE": pypi,
            "FAKE_INSTALLER": str(tmp_path / "installer.sh"),
            "BASH_ENV": str(bash_env),
        },
    )


@linux_only
@pytest.mark.parametrize("fail", [False, True])
def test_older_installer_cannot_erase_sessions_or_unknown_content(
    tmp_path: Path, fail: bool
) -> None:
    program = tmp_path / "clio" / "clio-agent"
    sessions = program / ".clio" / "agent" / "sessions.json"
    sessions.parent.mkdir(parents=True)
    sessions.write_bytes(b"valuable sessions")
    (program / "my-notebook.txt").write_bytes(b"keep me")
    (program / ".venv").mkdir()
    (program / ".venv" / "old-version").write_bytes(b"old")
    installer = """rm -rf "$CLIO_PREFIX/clio-agent"
mkdir -p "$CLIO_PREFIX/clio-agent/.venv"
echo new > "$CLIO_PREFIX/clio-agent/.venv/new-version"
"""
    result = _install(tmp_path, pypi="200", installer=installer + ("exit 9\n" if fail else ""))
    assert result.returncode == (9 if fail else 0), result.stdout + result.stderr
    assert sessions.read_bytes() == b"valuable sessions"
    assert (program / "my-notebook.txt").read_bytes() == b"keep me"
    assert (program / ".venv" / ("old-version" if fail else "new-version")).is_file()


@linux_only
def test_unpublished_upgrade_does_not_move_existing_data(tmp_path: Path) -> None:
    program = tmp_path / "clio" / "clio-agent"
    program.mkdir(parents=True)
    (program / "keep").write_bytes(b"untouched")
    result = _install(tmp_path, pypi="404", installer="exit 0\n")
    assert result.returncode == 78
    assert (program / "keep").read_bytes() == b"untouched"
    assert not (program.parent / "user/state/install-backups").exists()
