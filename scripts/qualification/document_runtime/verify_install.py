"""Exercise installed tools through uv, pnpm and the real workspace shell."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

from helper_chain import explain
from strict_starts import check as strict_starts

from clio_agent.runtime import sandbox
from clio_agent.runtime.document_runtime import (
    STACK_ROOT,
    prepare_document_runtime,
    run_document_action,
)
from clio_agent.tools.servers.shell_server import _shell_argv


def _convert(runtime: dict[str, Any], action: str, source: Path, root: Path) -> None:
    """Convert a file as the agent's document tool does, and stop when it fails."""
    done = run_document_action(runtime, action, source, [], cwd=root)
    if done["status"] != "complete" or (action == "recalculate" and done["formula_count"] != 1):
        if done.get("reason") in ("helper_not_started", "helper_stopped"):
            explain(source, root / "smoke" / "helper-chain")
        raise SystemExit(f"{action} of {source.name} failed: {json.dumps(done, indent=2)}")
    print(f"{action} of {source.name}: {done.get('converter')}, sandbox {done.get('sandbox')}")


def main() -> None:
    """Verify a provisioned execution host and create/render the four document formats."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--shell-only", action="store_true")
    args = parser.parse_args()
    root = args.workspace.resolve()
    result = prepare_document_runtime(root)
    environment = {**os.environ, **result["shell_environment"]}
    (root / "runtime-verified.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    if not args.shell_only:
        subprocess.run(
            [*result["python_argv"], str(STACK_ROOT / "smoke.py"), str(root / "smoke")],
            cwd=root,
            env=environment,
            check=True,
        )
        sandbox.install_sandbox()
        made = json.loads((root / "smoke" / "smoke.json").read_text(encoding="utf-8"))["convert"]
        for source in map(Path, made):
            _convert(result, "render", source, root)
            if source.suffix == ".xlsx":
                _convert(result, "recalculate", source, root)
        if sys.platform == "darwin":
            strict_starts(root / "smoke" / "strict starts")
    script = Path(result["javascript"]["workspace"]) / "verify-installed.cjs"
    script.write_text(
        "require('docx'); require('pptxgenjs'); require('sharp'); "
        f"require('assert').strictEqual(require('os').tmpdir(), {json.dumps(result['scratch_directory'])}); "
        "console.log('managed imports and workspace scratch ready');",
        encoding="utf-8",
    )
    subprocess.run(
        [*result["javascript"]["script_argv"], str(script)], cwd=root, env=environment, check=True
    )
    python = root / "verify-python.py"
    python.write_text(
        "import sys, tempfile, reportlab\n"
        "from pathlib import Path\n"
        "assert Path(tempfile.gettempdir()).is_relative_to(Path(__file__).parent / '.tmp')\n"
        "print(sys.executable)\nprint('Python workspace scratch ready')\n",
        encoding="utf-8",
    )
    commands = (
        [f'python "{python}"', "pnpm --version", "node --version"]
        if os.name == "nt"
        else [f"python {shlex.quote(str(python))}", "pnpm --version", "node --version"]
    )
    for command in commands:
        shell = _shell_argv(command, cwd=root, prepared_environment=environment)
        subprocess.run(shell, cwd=root, env=environment, check=True)


if __name__ == "__main__":
    main()
