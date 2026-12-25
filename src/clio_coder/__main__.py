"""Run clio-coder directly, without importing or starting the CLIO application."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from clio_coder import git_ops
from clio_coder.acp import serve
from clio_coder.fx_home import default_state_root, prepare_fx_home
from clio_coder.fx_packaging import resolve_fx_binary
from clio_coder.profile import profile_cli
from clio_coder.types import CoderError


def main() -> int:
    """Serve ACP over stdio or execute a single brief in a new Git worktree."""
    parser = argparse.ArgumentParser(prog="clio-coder", description=__doc__)
    parser.add_argument("--model", default="", help="Model ID on the selected server")
    parser.add_argument(
        "--local-url",
        help="Unauthenticated loopback OpenAI API base (e.g. http://127.0.0.1:1234/v1)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("guest-connect", help="Connect to a protected CLIO coding peer")
    acp = commands.add_parser("acp", help="Serve an ACP client on stdin/stdout")
    acp.add_argument("--session", required=True, help="Stable local state key for this ACP client")
    ask = commands.add_parser("ask", help="Run a coding request on a new isolated branch")
    ask.add_argument("prompt")
    profile = commands.add_parser("profile", help="Manage an isolated thread profile")
    profile.add_argument("args", nargs=argparse.REMAINDER)
    check = commands.add_parser("check-wsl", help="Check a WSL2 guest as the current process")
    check.add_argument("--distro", required=True)
    args = parser.parse_args()
    if args.command == "guest-connect":
        import asyncio

        from clio_coder.guest_transport import client

        asyncio.run(client())
        return 0
    if args.command == "check-wsl":
        from clio_coder.wsl import probe_wsl_fx

        if not args.distro.strip():
            parser.error("Supply a WSL2 distribution name")
        probe = probe_wsl_fx(args.distro)
        print(
            json.dumps(
                {
                    "available": probe.available,
                    "distro": probe.distro,
                    "fence": probe.fence,
                    "reason": probe.reason,
                    "message": probe.message,
                }
            )
        )
        return 0 if probe.available else 1
    if args.command == "profile":
        return profile_cli(args.args)
    if args.command == "acp" and "CLIO_CODER_WORKSPACE" in os.environ:
        workspace = json.loads(os.environ.pop("CLIO_CODER_WORKSPACE"))
        binary, source = resolve_fx_binary()
        if binary is None:
            parser.error(source)
        engine = [str(binary), "acp"]
        return serve(engine, args.session, workspace, model=os.environ["FX_MODEL"])
    if not args.model.strip():
        parser.error("--model must not be empty")
    if args.command == "ask" and not args.prompt.strip():
        parser.error("Supply a non-empty prompt")
    url = args.local_url
    if not url:
        parser.error("Supply --local-url for standalone use")
    try:
        endpoint = urlsplit(url)
        if (
            endpoint.scheme != "http"
            or endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}
            or not endpoint.port
            or endpoint.username is not None
            or endpoint.query
            or endpoint.fragment
        ):
            parser.error("Use a loopback HTTP API base with an explicit port and no credentials")
    except ValueError as exc:
        parser.error(f"Invalid model server address: {exc}")

    binary, source = resolve_fx_binary()
    if binary is None:
        parser.error(source)
    try:
        session = args.session if args.command == "acp" else uuid4().hex
        root = default_state_root().resolve()
        _, settings = prepare_fx_home(
            session,
            base_url=url,
            model_id=args.model,
            state_root=root / "standalone",
        )
        env = os.environ.copy()
        for key in tuple(env):
            if key.startswith(("CLIO_MODEL_PROXY_", "CLIO_CODER_PROVIDER_")):
                del env[key]
        env.update(settings)
        cwd = Path.cwd()
        if args.command == "acp":
            return serve([str(binary), "acp"], session, {}, env=env, model=args.model)
        tree = git_ops.create_worktree(cwd, root / "worktrees")
        cwd = tree.worktree_path
        print(f"{tree.branch}: {cwd}", file=sys.stderr, flush=True)
        command = [str(binary), "ask", "--prompt-permissions", "--", args.prompt]
        if os.name == "posix":
            os.chdir(cwd)
            os.execve(binary, command, env)
        return subprocess.run(command, cwd=cwd, env=env, check=False).returncode
    except (CoderError, OSError) as exc:
        print(f"clio-coder: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
