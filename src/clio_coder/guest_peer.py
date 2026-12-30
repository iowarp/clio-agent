"""Single-session Linux owner for the protected CLIO coding runtime."""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import secrets
import ssl
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any
from uuid import uuid4

from clio_coder.guest_transport import splice


def _filesystem(config: dict[str, Any], fx: Path) -> tuple[list[str], Any]:
    """Translate the final host policy, retaining nested read-only and denied mounts."""
    from clio_agent.runtime.read_rules import ReadProfile

    home = Path(config["env"]["FX_HOME"])
    expected = Path.home() / ".local/state/clio-coder/sessions"
    if home.resolve(strict=True).parent != expected or home.is_symlink():
        raise RuntimeError("Unowned guest session directory")
    reads = [Path(sys.prefix), fx.parent]
    denied = [
        path
        for name in ("/run/WSL", "/mnt/wsl", "/mnt/wslg", "/init")
        if (path := Path(name)).exists()
    ]
    writes = [str(home)]
    if config.get("probe"):
        return writes, ReadProfile(tuple(denied), tuple(reads), strict=True)
    for raw, mode in config["filesystem"].items():
        if raw == ":root" and mode == "read":
            reads.extend(p for p in Path("/mnt").glob("[a-z]") if p.is_mount())
            continue
        if raw == ":minimal" and mode == "read":
            continue
        path = Path(raw)
        if (
            len(path.parts) < 3
            or path.parts[1] != "mnt"
            or len(path.parts[2]) != 1
            or not Path("/mnt", path.parts[2]).is_mount()
            or path.resolve(strict=True) != path
        ):
            raise RuntimeError(f"Cannot project Windows {mode} path into the coding guest: {path}")
        if mode == "deny":
            denied.append(path)
        elif mode == "read":
            reads.append(path)
        elif mode == "write":
            writes.append(str(path))
        else:
            raise RuntimeError("Unknown Windows file grant")
    if config["cwd"] not in writes:
        raise RuntimeError("The coding worktree is not writable")
    return writes, ReadProfile(tuple(denied), tuple(reads), strict=True)


def _missing_masks(writes: list[str]) -> list[Path]:
    """Codex may create empty mask directories in each writable Git namespace."""
    return [
        path
        for root in writes
        for name in (".git", ".agents", ".codex", ".aws")
        if not (path := Path(root, name)).exists() and not path.is_symlink()
    ]


def _clear_masks(paths: list[Path]) -> None:
    for path in paths:
        try:
            if stat.S_ISDIR(path.lstat().st_mode) and path.parent.resolve() == path.parent:
                path.rmdir()
        except FileNotFoundError:
            continue


def _identity() -> tuple[ssl.SSLContext, str]:
    """Use a launch-specific TLS identity pinned on the private bootstrap pipe."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=2))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with tempfile.TemporaryDirectory() as folder:
        pem = Path(folder) / "peer.pem"
        pem.write_bytes(
            certificate
            + key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        context.load_cert_chain(pem)
    return context, certificate.decode()


Stream = tuple[asyncio.StreamReader, asyncio.StreamWriter]


class Peer:
    """Accept a single authenticated ACP stream and its per-child egress streams."""

    def __init__(self) -> None:
        self.bearer = secrets.token_urlsafe(32)
        self.session: asyncio.Future[Stream] = asyncio.get_running_loop().create_future()
        self.network: asyncio.Queue[Stream] = asyncio.Queue(maxsize=1)
        self.masks: list[Path] = []

    async def accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), 5)
            role, _, token = line.rstrip().partition(b" ")
            if secrets.compare_digest(token, self.bearer.encode()):
                if role == b"acp" and not self.session.done():
                    writer.write(b"OK\n")
                    self.session.set_result((reader, writer))
                    return
                if role == b"egress" and self.session.done() and not self.network.full():
                    writer.write(b"OK\n")
                    self.network.put_nowait((reader, writer))
                    return
        except (OSError, TimeoutError, ValueError):
            writer.close()
            return
        writer.close()

    async def upstream(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            stream = await asyncio.wait_for(self.network.get(), 10)
            stream[1].write(b"+")
            await splice((reader, writer), stream)
        finally:
            writer.close()

    async def run(self, config: dict[str, Any]) -> None:
        from clio_agent.runtime import sandbox

        state = sandbox.install_sandbox()
        if not (
            state.active
            and state.mechanism == sandbox.MECHANISM_CODEX
            and state.details.get("codex_net", {}).get("isolated") is True
        ):
            raise RuntimeError(f"Guest sandbox not verified: {state.reason}")
        context, certificate = _identity()
        server = await asyncio.start_server(
            self.accept, "127.0.0.1", 0, ssl=context, ssl_handshake_timeout=5
        )
        proxy = await asyncio.start_server(self.upstream, "127.0.0.1", 0)
        group = Path("/sys/fs/cgroup") / ("clio-coder-" + secrets.token_hex(12))
        async with server, proxy:
            group.mkdir()
            try:
                if not os.access(group / "cgroup.kill", os.W_OK):
                    raise RuntimeError("WSL2 cgroup lifetime control is unavailable")
                print(
                    json.dumps(
                        {
                            "certificate": certificate,
                            "bearer": self.bearer,
                            "port": server.sockets[0].getsockname()[1],
                        }
                    ),
                    flush=True,
                )
                stream = await asyncio.wait_for(self.session, 25)
                await self.workload(config, stream, group, proxy.sockets[0].getsockname()[1])
            finally:
                if (group / "cgroup.procs").read_text().strip():
                    (group / "cgroup.kill").write_text("1")
                for _ in range(50):
                    if "populated 0" in (group / "cgroup.events").read_text():
                        break
                    await asyncio.sleep(0.05)
                group.rmdir()
                _clear_masks(self.masks)

    async def workload(
        self, config: dict[str, Any], stream: Stream, group: Path, port: int
    ) -> None:
        from clio_agent.runtime import sandbox, sandbox_net
        from clio_coder.fx_packaging import resolve_fx_binary

        fx, reason = resolve_fx_binary()
        if not fx:
            raise RuntimeError(reason)
        writes, reads = _filesystem(config, fx)
        self.masks = _missing_masks(writes)
        plan = sandbox.wrap_confined(
            sys.executable,
            ["-I", "-B", "-m", "clio_coder", "acp", "--session", config["sid"]],
            write_roots=writes,
            read_profile=reads,
            cwd=config["cwd"],
            profile=sandbox.PROFILE_SHELL,
        )
        try:
            if not plan.result.active or plan.result.details.get("net_enforcement") != "proxy":
                raise RuntimeError("Missing guest network fence")
            if not plan.reads_enforced:
                raise RuntimeError("Missing guest read fence")
            env = plan.launch_env(
                {
                    **config["env"],
                    "CLIO_FX_BIN": str(fx),
                    "PATH": "/usr/bin:/bin",
                    "HOME": str(Path(config["env"]["FX_HOME"]).parent),
                }
            )
            env.update(sandbox_net._proxy_overlay(f"http://127.0.0.1:{port}"))
            child = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-S",
                "-c",
                "import os,sys,pathlib;pathlib.Path(sys.argv[1]).write_text('0');"
                "os.execv(sys.argv[2],sys.argv[2:])",
                str(group / "cgroup.procs"),
                plan.command,
                *plan.args,
                cwd=config["cwd"],
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                **plan.popen_kwargs,
            )
            assert child.stdin and child.stdout
            try:
                await splice(stream, (child.stdout, child.stdin))
            finally:
                child.stdin.close()
                try:
                    await asyncio.wait_for(child.wait(), 5)
                except TimeoutError:
                    (group / "cgroup.kill").write_text("1")
                    await child.wait()
            if child.returncode:
                raise RuntimeError(f"Guest coding worker exited {child.returncode}")
        finally:
            plan.release()


async def main() -> None:
    """Retire the entire workload if the provisioning owner goes away."""
    owner = asyncio.StreamReader(limit=1024 * 1024)
    loop = asyncio.get_running_loop()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(owner), sys.stdin.buffer)
    config = json.loads(await asyncio.wait_for(owner.readline(), 10))
    from clio_coder.fx_home import prepare_fx_home

    sessions = Path.home() / ".local/state/clio-coder/sessions"
    sessions.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=sessions) as scratch:
        if not config:
            sid = uuid4().hex
            _, env = prepare_fx_home(
                sid, base_url="https://probe.invalid", model_id="probe", home_override=Path(scratch)
            )
            config = {
                "probe": True,
                "sid": sid,
                "cwd": scratch,
                "env": {**env, "CLIO_CODER_WORKSPACE": "{}"},
            }
        async with asyncio.TaskGroup() as group:
            run = group.create_task(Peer().run(config))
            closed = group.create_task(owner.read(1))
            await asyncio.wait((run, closed), return_when=asyncio.FIRST_COMPLETED)
            closed.cancel()
            run.cancel()


if __name__ == "__main__":
    asyncio.run(main())
