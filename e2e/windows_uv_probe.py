"""Hosted only: controlled subprocess outcomes at the public provisioning boundary."""

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

base = Path(os.environ["RUNNER_TEMP"]) / "uv-2380"
base.mkdir()
os.environ.update(CLIO_AGENT_HOME=str(base / "home"), CLIO_RUNTIME_STATE_DIR=str(base / "runtime"))
from clio_agent.tools.mcp_config import MCPServerSpec  # noqa: E402
from clio_agent.tools.mcp_prepare import PROVISIONED, PrepareError, provision  # noqa: E402

real_popen = subprocess.Popen
busy = "error: failed to rename file from builds-v0 to archive-v0 (os error 32)"
denied = "error: failed to rename file from builds-v0 to archive-v0 (os error 5)"


def check(errors, expected):
    attempts = []

    def launch(command, **kwargs):
        if command[-3:] != ["python", "-c", "pass"]:
            return real_popen(command, **kwargs)
        attempts.append(command)
        outcome = errors[len(attempts) - 1]
        script = f"import sys; print({outcome!r},file=sys.stderr); sys.exit({2 if outcome else 0})"
        return real_popen([sys.executable, "-B", "-c", script], **kwargs)

    with patch.object(subprocess, "Popen", side_effect=launch):
        spec = MCPServerSpec(
            name="controlled", transport="stdio", command="uvx", args=("controlled",)
        )
        try:
            result = provision("controlled", spec, cwd=str(base))
        except PrepareError as error:
            assert expected and expected in error.detail, error
        else:
            assert not expected and result == PROVISIONED
    assert len(attempts) == len(errors) and attempts[0] == attempts[-1]
    print("Environment-only calls", len(attempts), "terminal", expected or "provisioned")


check([busy, ""], "")
check([busy, busy], busy)
check([denied], denied)
check(["network unavailable"], "network unavailable")
