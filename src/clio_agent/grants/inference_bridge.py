"""Fail-closed loopback inference bridge for Slurm jobs and multi-agent swarms.

Allows plain Slurm batch jobs, MPI ranks, or swarms of non-CLIO workers on a
remote cluster (e.g., Ares) to call inference providers using the person's
approved capability grant over ``CLIO_RELAY_ISSUER_SOCK`` without ever seeing
refresh tokens or long-lived API keys:

* ``delegated_token`` providers (ALCF Sophia / Metis): acquires a RAM-coalesced
  short-lived Globus access token on every request from ``RemoteGrantSession``
  and forwards to the ALCF OpenAI-compatible gateway. The millisecond the
  workstation pushes ``grant_revoked``, the bridge wipes RAM and returns HTTP
  403 with CLIO's exact revocation message (zero fallback).
* ``gateway_proxy`` providers (Anthropic, OpenAI, OpenRouter, Gemini, ...):
  delegates to :meth:`RemoteGrantSession.gateway_endpoint_for`, keeping the
  long-lived API key strictly on the workstation and routing every HTTP call
  back through ``clio-relay`` (``clio.issuer.v1`` ``gateway_http``).

CLI usage inside a Slurm job::

    python -m clio_agent.grants.inference_bridge \\
        --provider argonne_sophia \\
        --exec -- python my_inference_job.py
"""

from __future__ import annotations

import argparse
import contextlib
import http.server
import json
import logging
import os
import secrets
import signal
import socketserver
import subprocess
import sys
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from clio_agent.grants.errors import GrantError
from clio_agent.grants.remote_broker import RemoteGrantSession

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_INFERENCE_UPSTREAMS",
    "InferenceUpstreamSpec",
    "RemoteInferenceProxy",
]

_ALCF_GATEWAY_RESOURCE_SERVER = "681c10cc-f684-4540-bcd7-0b4df3bc26ef"
_DEFAULT_HTTP_TIMEOUT_S = 120.0
_STRIPPED_REQUEST_HEADERS = frozenset(
    {
        "authorization",
        "x-api-key",
        "host",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "content-length",
        "accept-encoding",
    }
)
_STRIPPED_RESPONSE_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "content-encoding",
        "content-length",
    }
)


@dataclass(frozen=True)
class InferenceUpstreamSpec:
    """Declarative upstream endpoint for a ``delegated_token`` inference provider."""

    provider_id: str
    display_label: str
    base_url: str
    resource_server: str = ""
    client_path_suffix: str = "/v1"


DEFAULT_INFERENCE_UPSTREAMS: dict[str, InferenceUpstreamSpec] = {
    "argonne": InferenceUpstreamSpec(
        provider_id="argonne",
        display_label="ALCF Sophia",
        base_url="https://inference-api.alcf.anl.gov/resource_server/sophia/vllm",
        resource_server=_ALCF_GATEWAY_RESOURCE_SERVER,
        client_path_suffix="/v1",
    ),
    "argonne_sophia": InferenceUpstreamSpec(
        provider_id="argonne",
        display_label="ALCF Sophia",
        base_url="https://inference-api.alcf.anl.gov/resource_server/sophia/vllm",
        resource_server=_ALCF_GATEWAY_RESOURCE_SERVER,
        client_path_suffix="/v1",
    ),
    "argonne_metis": InferenceUpstreamSpec(
        provider_id="argonne",
        display_label="ALCF Metis",
        base_url="https://inference-api.alcf.anl.gov/resource_server/metis/vllm",
        resource_server=_ALCF_GATEWAY_RESOURCE_SERVER,
        client_path_suffix="/v1",
    ),
}


class _ThreadedLoopbackServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class RemoteInferenceProxy:
    """Loopback fail-closed HTTP proxy for ``delegated_token`` inference on a cluster."""

    def __init__(
        self,
        session: RemoteGrantSession,
        *,
        provider_id: str = "argonne_sophia",
        upstream_base_url: str | None = None,
        timeout_s: float = _DEFAULT_HTTP_TIMEOUT_S,
        upstreams: Mapping[str, InferenceUpstreamSpec] | None = None,
    ) -> None:
        self._session = session
        self._requested_provider = provider_id.strip().lower() or "argonne_sophia"
        registry = dict(DEFAULT_INFERENCE_UPSTREAMS)
        if upstreams:
            registry.update({k.lower(): v for k, v in upstreams.items()})
        self._upstream = registry.get(self._requested_provider) or registry.get(
            session._catalog.canonical_id(self._requested_provider)
        )
        self._upstream_base_override = (upstream_base_url or "").strip().rstrip("/")
        self._timeout_s = max(5.0, float(timeout_s))
        self._loopback_token = f"clio-loopback-{secrets.token_urlsafe(24)}"
        self._lock = threading.Lock()
        self._server: _ThreadedLoopbackServer | None = None
        self._thread: threading.Thread | None = None
        self._client: httpx.Client | None = None

    @property
    def loopback_token(self) -> str:
        """Ephemeral bearer token for local Slurm workers (never the real provider token)."""
        return self._loopback_token

    @property
    def base_url(self) -> str:
        """Return the loopback OpenAI-compatible base URL (with ``/v1`` suffix)."""
        if self._session.is_gateway_proxy(self._requested_provider):
            return self._session.gateway_endpoint_for(self._requested_provider)
        with self._lock:
            srv = self._server
        if srv is None:
            raise RuntimeError("RemoteInferenceProxy has not been started.")
        host, port = srv.server_address[:2]
        host_str = host.decode("ascii") if isinstance(host, (bytes, bytearray)) else str(host)
        suffix = self._upstream.client_path_suffix if self._upstream else "/v1"
        return f"http://{host_str}:{port}{suffix}"

    def start(self) -> str:
        """Start the loopback server (or reuse ``RemoteGatewayHttpProxy`` for ``gateway_proxy``)."""
        if self._session.is_gateway_proxy(self._requested_provider):
            return self._session.gateway_endpoint_for(self._requested_provider)
        if self._upstream is None and not self._upstream_base_override:
            raise GrantError(
                "provider_not_supported",
                f"No delegated inference upstream is configured for '{self._requested_provider}'.",
                detail={"provider_id": self._requested_provider},
            )
        with self._lock:
            if self._server is not None:
                return self.base_url
            self._client = httpx.Client(timeout=self._timeout_s, follow_redirects=False)
            handler_cls = self._make_handler()
            srv = _ThreadedLoopbackServer(("127.0.0.1", 0), handler_cls)
            self._server = srv
            self._thread = threading.Thread(
                target=srv.serve_forever,
                kwargs={"poll_interval": 0.2},
                name="clio-inference-bridge",
                daemon=True,
            )
            self._thread.start()
        return self.base_url

    def stop(self) -> None:
        """Shut down the loopback server and close outbound HTTP connections."""
        with self._lock:
            srv = self._server
            self._server = None
            client = self._client
            self._client = None
        if srv is not None:
            with contextlib.suppress(Exception):
                srv.shutdown()
            with contextlib.suppress(Exception):
                srv.server_close()
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()

    def _resolved_upstream_root(self) -> str:
        if self._upstream_base_override:
            root = self._upstream_base_override
            suffix = self._upstream.client_path_suffix if self._upstream else "/v1"
            if suffix and root.endswith(suffix):
                return root[: -len(suffix)]
            return root
        assert self._upstream is not None
        return self._upstream.base_url.rstrip("/")

    def _display_label(self) -> str:
        if self._upstream is not None:
            return self._upstream.display_label
        return self._requested_provider

    def _make_handler(self) -> type[http.server.BaseHTTPRequestHandler]:
        proxy = self

        class _BridgeHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                logger.debug("inference_bridge: " + format, *args)

            def _send_json(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)

            def _check_loopback_auth(self) -> bool:
                auth = (self.headers.get("Authorization") or "").strip()
                if auth.lower().startswith("bearer "):
                    presented = auth[7:].strip()
                    if secrets.compare_digest(presented, proxy._loopback_token):
                        return True
                x_key = (self.headers.get("x-api-key") or "").strip()
                if x_key and secrets.compare_digest(x_key, proxy._loopback_token):
                    return True
                return False

            def _forward(self) -> None:
                if not self._check_loopback_auth():
                    self._send_json(
                        401,
                        {
                            "error": {
                                "code": "invalid_loopback_token",
                                "message": "Missing or invalid local inference bridge token.",
                                "type": "authentication_error",
                            }
                        },
                    )
                    return

                # Fail closed on every single request if the grant was revoked or expired.
                try:
                    proxy._session.assert_active(proxy._requested_provider)
                    rs = proxy._upstream.resource_server if proxy._upstream else None
                    cred = proxy._session.acquire_provider_credential(
                        proxy._requested_provider,
                        resource_server=rs or None,
                    )
                except GrantError as exc:
                    site = str(
                        exc.detail.get("target_site") or proxy._session.grant.target_site or ""
                    )
                    user_msg = exc.format_user_message(
                        provider_label=proxy._display_label(),
                        target_site=site,
                    )
                    status = 403 if exc.code in {"grant_revoked", "grant_expired"} else 503
                    self._send_json(
                        status,
                        {
                            "error": {
                                "code": exc.code,
                                "message": user_msg,
                                "type": "grant_error",
                                "grant_id": proxy._session.grant.grant_id,
                                "target_site": site,
                                "provider_id": proxy._requested_provider,
                            }
                        },
                    )
                    return

                content_len = int(self.headers.get("Content-Length") or "0")
                body_bytes = self.rfile.read(content_len) if content_len > 0 else b""
                parsed = urlsplit(self.path)
                rel_path = parsed.path if parsed.path.startswith("/") else f"/{parsed.path}"
                target_url = proxy._resolved_upstream_root() + rel_path
                if parsed.query:
                    target_url = f"{target_url}?{parsed.query}"

                fwd_headers: dict[str, str] = {}
                for k, v in self.headers.items():
                    if k.lower() not in _STRIPPED_REQUEST_HEADERS:
                        fwd_headers[k] = v
                fwd_headers["Authorization"] = f"Bearer {cred.credential}"

                client = proxy._client
                if client is None:
                    self._send_json(
                        503,
                        {
                            "error": {
                                "code": "bridge_stopped",
                                "message": "Inference bridge is shutting down.",
                                "type": "server_error",
                            }
                        },
                    )
                    return

                try:
                    upstream_resp = client.request(
                        self.command,
                        target_url,
                        headers=fwd_headers,
                        content=body_bytes if body_bytes else None,
                    )
                except httpx.HTTPError as exc:
                    self._send_json(
                        502,
                        {
                            "error": {
                                "code": "upstream_unreachable",
                                "message": f"{proxy._display_label()}: {exc}",
                                "type": "upstream_error",
                            }
                        },
                    )
                    return

                resp_body = upstream_resp.content
                self.send_response(upstream_resp.status_code)
                for k, v in upstream_resp.headers.items():
                    if k.lower() not in _STRIPPED_RESPONSE_HEADERS:
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(resp_body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if resp_body:
                    self.wfile.write(resp_body)

            def do_GET(self) -> None:  # noqa: N802
                self._forward()

            def do_POST(self) -> None:  # noqa: N802
                self._forward()

            def do_PUT(self) -> None:  # noqa: N802
                self._forward()

            def do_DELETE(self) -> None:  # noqa: N802
                self._forward()

            def do_HEAD(self) -> None:  # noqa: N802
                self._forward()

        return _BridgeHandler


def _build_session(socket_path: str | None, bundle_path: str | None) -> RemoteGrantSession:
    if socket_path:
        os.environ["CLIO_RELAY_ISSUER_SOCK"] = socket_path
    if bundle_path:
        os.environ["CLIO_GRANT_BUNDLE_FILE"] = bundle_path
    session = RemoteGrantSession.from_env()
    if session is None:
        raise GrantError(
            "grant_malformed",
            "CLIO_RELAY_ISSUER_SOCK and CLIO_GRANT_BUNDLE_FILE must be set.",
        )
    return session


def main(argv: list[str] | None = None) -> int:
    """Run the fail-closed inference bridge for a Slurm job or swarm allocation."""
    parser = argparse.ArgumentParser(
        prog="clio-inference-bridge",
        description="Expose a fail-closed loopback inference endpoint backed by a CLIO grant.",
    )
    parser.add_argument("--provider", default="argonne_sophia", help="Provider or preset ID.")
    parser.add_argument("--upstream-url", default="", help="Optional upstream base URL override.")
    parser.add_argument("--socket", default="", help="Override CLIO_RELAY_ISSUER_SOCK.")
    parser.add_argument("--bundle", default="", help="Override CLIO_GRANT_BUNDLE_FILE.")
    parser.add_argument(
        "--env-file",
        default="",
        help="Write OPENAI_BASE_URL / OPENAI_API_KEY env exports to this 0600 file.",
    )
    parser.add_argument(
        "--exec",
        dest="exec_cmd",
        nargs=argparse.REMAINDER,
        help="Run a child command with loopback inference env vars set (pass after --).",
    )
    args = parser.parse_args(argv)

    session = _build_session(args.socket or None, args.bundle or None)
    proxy = RemoteInferenceProxy(
        session,
        provider_id=args.provider,
        upstream_base_url=args.upstream_url or None,
    )
    try:
        endpoint = proxy.start()
        if session.is_gateway_proxy(args.provider):
            ticket_resp = session.acquire_provider_credential(args.provider)
            api_key = ticket_resp.credential
        else:
            api_key = proxy.loopback_token

        env_updates = {
            "OPENAI_BASE_URL": endpoint,
            "OPENAI_API_KEY": api_key,
            "CLIO_INFERENCE_BASE_URL": endpoint,
            "CLIO_INFERENCE_API_KEY": api_key,
            "CLIO_INFERENCE_PROVIDER": args.provider,
        }

        if args.env_file:
            env_path = Path(args.env_file)
            lines = [f"{k}={v}" for k, v in env_updates.items()]
            fd = os.open(str(env_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")

        cmd = list(args.exec_cmd or [])
        if cmd and cmd[0] == "--":
            cmd = cmd[1:]
        if cmd:
            child_env = dict(os.environ)
            child_env.update(env_updates)
            completed = subprocess.run(cmd, env=child_env, check=False)
            return int(completed.returncode)

        # Daemon mode: print JSON coordinates and wait until terminated.
        print(json.dumps({"ok": True, "provider": args.provider, **env_updates}), flush=True)
        stop_event = threading.Event()

        def _handle_sig(_signum: int, _frame: Any) -> None:
            stop_event.set()

        signal.signal(signal.SIGTERM, _handle_sig)
        signal.signal(signal.SIGINT, _handle_sig)
        stop_event.wait()
        return 0
    finally:
        proxy.stop()
        session.close()


if __name__ == "__main__":
    sys.exit(main())
