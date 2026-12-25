#!/usr/bin/env python3
"""Run an exact clio-agent source checkout inside the reused gact-runtime Python."""
import os
import pathlib
import runpy
import sys

stdout_log = os.environ.get("CLIO_OVERLAY_STDOUT_LOG")
stderr_log = os.environ.get("CLIO_OVERLAY_STDERR_LOG")
if stdout_log:
    pathlib.Path(stdout_log).parent.mkdir(parents=True, exist_ok=True)
    fd_out = os.open(stdout_log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    os.dup2(fd_out, 1)
    os.close(fd_out)
    sys.stdout = open(1, "w", encoding="utf-8", buffering=1, closefd=False)
if stderr_log:
    pathlib.Path(stderr_log).parent.mkdir(parents=True, exist_ok=True)
    fd_err = os.open(stderr_log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    os.dup2(fd_err, 2)
    os.close(fd_err)
    sys.stderr = open(2, "w", encoding="utf-8", buffering=1, closefd=False)

src_dir = pathlib.Path(os.environ["CLIO_AGENT_SRC_DIR"]).resolve()
if not (src_dir / "clio_agent" / "__init__.py").is_file():
    raise RuntimeError(f"Invalid CLIO_AGENT_SRC_DIR: {src_dir}")

sys.path.insert(0, str(src_dir))
import clio_agent  # noqa: E402

resolved = pathlib.Path(clio_agent.__file__).resolve()
if src_dir not in resolved.parents:
    raise RuntimeError(f"Expected clio_agent from {src_dir}, got {resolved}")

print(f"VERIFIED_CLIO_AGENT_SOURCE={resolved}", flush=True)
sys.argv = ["clio_agent.gact", *sys.argv[1:]]
runpy.run_module("clio_agent.gact", run_name="__main__", alter_sys=True)
