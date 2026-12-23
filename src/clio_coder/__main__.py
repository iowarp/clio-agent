"""Run clio-coder directly, without importing or starting the CLIO application."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from clio_coder import git_ops
from clio_coder.fx_home import PROXY_TOKEN_ENV, default_state_root, prepare_fx_home
from clio_coder.fx_packaging import resolve_fx_binary
from clio_coder.types import CoderError


def main() -> int:
    """Serve ACP over stdio or execute a single brief in a new Git worktree."""
    parser = argparse.ArgumentParser(prog="clio-coder", description=__doc__)
    parser.add_argument("--model", required=True, help="Model ID on the selected server")
    parser.add_argument(
        "--local-url",
        help="Unauthenticated loopback OpenAI API base (e.g. http://127.0.0.1:1234/v1)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    acp = commands.add_parser("acp", help="Serve an ACP client on stdin/stdout")
    acp.add_argument("--session", required=True, help="Stable local state key for this ACP client")
    ask = commands.add_parser("ask", help="Run a coding request on a new isolated branch")
    ask.add_argument("prompt")
    args = parser.parse_args()
    if not args.model.strip():
        parser.error("--model must not be empty")
    if args.command == "ask" and not args.prompt.strip():
        parser.error("Supply a non-empty prompt")
    token = os.environ.get(PROXY_TOKEN_ENV) if args.local_url is None else None
    url = os.environ.get("CLIO_MODEL_PROXY_URL", "") if args.local_url is None else args.local_url
    if args.local_url is None and (not token or not url):
        parser.error("A CLIO model proxy grant is required unless --local-url is supplied")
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
            proxy_url=url,
            proxy_token=token,
            model_id=args.model,
            protocol=os.environ.get("CLIO_MODEL_PROXY_PROTOCOL", "openai-chat-completions")
            if token
            else "openai-chat-completions",
            state_root=root / "standalone",
        )
        env = os.environ.copy()
        env.pop(PROXY_TOKEN_ENV, None)
        env.update(settings)
        cwd = Path.cwd()
        command = [str(binary), "acp"]
        if args.command == "ask":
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
