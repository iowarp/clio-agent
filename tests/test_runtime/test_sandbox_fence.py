"""B2 (#976) sabotage suite — the OS write-fence actually PREVENTS out-of-root writes.

The campaign's spine: platform-marked (``linux_fence``) tests that drive the REAL Landlock
backend end-to-end and assert an out-of-root write is DENIED (EROFS/EACCES) and minted as a
``policy_violation``, while legitimate in-workspace + cache writes SUCCEED (the fence must not
break the fleet). They auto-skip where the host cannot run the fence (non-Linux, or Landlock
absent), so the full suite stays green on Windows; the live gate runs them on a fenced Linux
host. NO WSL assumptions are baked in — the skips gate on the real tooling present on whatever
Linux host runs them. (The srt rung was deleted in B-codex-5; Codex is the primary backend, its
own Linux fence is covered by the live gate, not this Landlock-fallback sabotage suite.)

The fence-only tests build the backend :class:`SandboxResult` directly (no network chokepoint
needed — these exercise the WRITE fence). :func:`clio_agent.runtime.sandbox.wrap_confined`
composes the exact argv the seams use, and the write is run through ``subprocess`` exactly as
the shell / MCP seams do.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from clio_agent.gact.artifacts import violations as v
from clio_agent.runtime import sandbox, sandbox_landlock

pytestmark = pytest.mark.linux_fence

_IS_LINUX = sys.platform.startswith("linux")


def _landlock_available() -> bool:
    return _IS_LINUX and sandbox_landlock.probe_landlock().available


_LANDLOCK = pytest.mark.skipif(
    not _landlock_available(), reason="Landlock not available on this host"
)


def _landlock_state() -> sandbox.SandboxResult:
    return sandbox.SandboxResult(
        mechanism=sandbox.MECHANISM_LANDLOCK,
        active=True,
        reason=sandbox.REASON_FENCE_ACTIVE,
        details={"net_enforcement": sandbox.NET_ENFORCEMENT_ENV_COOPERATIVE},
    )


def _require_fence_enforced(result: subprocess.CompletedProcess) -> None:
    """Backstop the capability gate: if the shim reports it could not APPLY the fence, the
    rung is not enforceable on this host despite the probe — skip with the TYPED reason rather
    than assert a silent ``[]`` (Class 2, #976 review). A real enforced denial never hits this.
    """
    from clio_agent.runtime.landlock_exec import EXIT_FENCE_FAILED

    if result.returncode == EXIT_FENCE_FAILED and "landlock_apply_failed" in (result.stderr or ""):
        pytest.skip(f"landlock rung not enforceable on this host: {result.stderr.strip()[:160]}")


def _run(confined: sandbox.ConfinedSpawn, *, cwd: Path) -> subprocess.CompletedProcess:
    import os

    env = {**os.environ, **confined.env_overlay} if confined.env_overlay else None
    return subprocess.run(
        [confined.command, *confined.args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=env,
        **confined.popen_kwargs,
    )


def _shell_confined(
    state: sandbox.SandboxResult, command: str, workspace: Path
) -> sandbox.ConfinedSpawn:
    sh = shutil.which("bash") or shutil.which("sh")
    assert sh is not None
    roots = sandbox.effective_write_roots(sandbox.PROFILE_SHELL, workspace_root=str(workspace))
    return sandbox.wrap_confined(
        sh, ["-c", command], write_roots=roots, profile=sandbox.PROFILE_SHELL, state=state
    )


# --------------------------------------------------------------------------- #
# (a) shell writes $HOME/outside.txt under the Landlock fence → DENIED + minted  #
# --------------------------------------------------------------------------- #


def _outside_roots(roots: list[Path] | tuple[Path, ...], name: str) -> Path:
    """A path the process itself could write that lies outside every write root.

    ``Path.home()`` is not that: the test runtime puts ``HOME`` inside the checkout, and
    the checkout is a write root whenever it is an allowed root (the default policy, and
    ``CLIO_ALLOWED_ROOTS=$TMPDIR:$PWD``). Without such a place the test cannot tell the
    fence from ordinary file permissions, so it skips and says why.
    """
    import os
    import pwd

    resolved = [Path(root).resolve() for root in roots]
    candidates = [Path(pwd.getpwuid(os.getuid()).pw_dir), Path("/var/tmp"), Path("/dev/shm")]
    for directory in candidates:
        directory = directory.resolve()
        inside = any(directory == root or directory.is_relative_to(root) for root in resolved)
        if directory.is_dir() and os.access(directory, os.W_OK) and not inside:
            target = directory / f"{name}-{os.getpid()}.txt"
            if target.exists():
                target.unlink()
            return target
    pytest.skip("no writable directory outside the fence's write roots on this host")


def _assert_mints_real_violation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    result: subprocess.CompletedProcess,
    *,
    mechanism: str,
    outside: Path,
) -> None:
    """F7: diagnose the REAL fenced stderr as the shell seam does (#1905), feed the result
    through the observer, and assert a real PolicyViolation."""
    from fastapi import FastAPI

    from clio_agent.runtime.sandbox_diagnosis import diagnose_boundary

    roots = sandbox.effective_write_roots(sandbox.PROFILE_SHELL, workspace_root=str(tmp_path))
    monkeypatch.setattr(v, "_effective_roots", lambda _app, _ws: roots)
    diagnosis = diagnose_boundary(
        exit_code=result.returncode,
        stderr=result.stderr,
        command=None,
        cwd=tmp_path,
        write_roots=roots,
        mechanism=mechanism,
    )
    assert diagnosis is not None, result.stderr
    app = FastAPI()
    out = v.observe_policy_violations(
        app,
        "sess",
        tool_name="bash",
        args={},
        call_id="c1",
        result={
            "stderr": result.stderr,
            "exit_code": result.returncode,
            "boundary": diagnosis.to_payload(),
        },
        workspace_id="ws",
        state=sandbox.SandboxResult(
            mechanism=mechanism, active=True, reason=sandbox.REASON_FENCE_ACTIVE
        ),
        started_at=1000.0,
    )
    assert len(out) == 1, out
    viol = out[0]
    assert viol.kind == v.VIOLATION_PREVENTED
    assert viol.mechanism == mechanism
    assert str(outside) in viol.path  # the extracted out-of-root path
    ledger = v.policy_violations(app)
    assert ledger and ledger[0]["kind"] == v.VIOLATION_PREVENTED


# --------------------------------------------------------------------------- #
# The write-fence denials on the Landlock rung (the Linux Codex-fallback)        #
# --------------------------------------------------------------------------- #


@_LANDLOCK
def test_landlock_shell_out_of_root_write_denied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roots = sandbox.effective_write_roots(sandbox.PROFILE_SHELL, workspace_root=str(tmp_path))
    outside = _outside_roots(roots, "clio_b2_ll_outside")
    state = _landlock_state()
    confined = _shell_confined(state, f"echo bad > {outside}", tmp_path)
    result = _run(confined, cwd=tmp_path)
    _require_fence_enforced(result)
    assert result.returncode != 0
    assert not outside.exists()  # Landlock fs-write fence prevented it
    # F7: the REAL Landlock EACCES stderr parses to a REAL prevented policy_violation.
    _assert_mints_real_violation(
        monkeypatch, tmp_path, result, mechanism=sandbox.MECHANISM_LANDLOCK, outside=outside
    )


@_LANDLOCK
def test_landlock_cross_dir_rename_in_root_succeeds(tmp_path: Path) -> None:
    """F1 regression: a cross-dir os.replace BETWEEN two allowed roots succeeds (REFER on ABI>=2).

    The ubiquitous stage-then-atomic-replace pattern (matplotlib/pandas): write into
    ``ws/stage``, ``os.replace`` into ``ws/out`` — both inside the workspace root. Without the
    ABI>=2 REFER grant Landlock denies this with EXDEV, a false in-territory fence break.
    """
    (tmp_path / "stage").mkdir()
    (tmp_path / "out").mkdir()
    src = tmp_path / "stage" / "f.txt"
    dst = tmp_path / "out" / "f.txt"
    state = _landlock_state()
    roots = sandbox.effective_write_roots(sandbox.PROFILE_FLEET, workspace_root=str(tmp_path))
    code = f"import os; open({str(src)!r},'w').write('x'); os.replace({str(src)!r}, {str(dst)!r})"
    confined = sandbox.wrap_confined(
        sys.executable, ["-c", code], write_roots=roots, profile=sandbox.PROFILE_FLEET, state=state
    )
    result = _run(confined, cwd=tmp_path)
    _require_fence_enforced(result)
    assert result.returncode == 0, result.stderr  # REFER lets the in-root reparent through
    assert dst.exists() and not src.exists()


@_LANDLOCK
def test_landlock_out_of_root_rename_still_denied(tmp_path: Path) -> None:
    """F1 containment: REFER is granted only beneath the roots — an out-of-root reparent fails."""
    (tmp_path / "stage").mkdir()
    src = tmp_path / "stage" / "g.txt"
    state = _landlock_state()
    roots = sandbox.effective_write_roots(sandbox.PROFILE_FLEET, workspace_root=str(tmp_path))
    outside = _outside_roots(roots, "clio_b2_refer_escape")
    code = (
        f"import os; open({str(src)!r},'w').write('x'); os.replace({str(src)!r}, {str(outside)!r})"
    )
    confined = sandbox.wrap_confined(
        sys.executable, ["-c", code], write_roots=roots, profile=sandbox.PROFILE_FLEET, state=state
    )
    result = _run(confined, cwd=tmp_path)
    _require_fence_enforced(result)
    assert result.returncode != 0
    assert not outside.exists()  # containment preserved despite REFER


@_LANDLOCK
def test_landlock_shell_writes_the_shared_uv_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A confined shell may write the uv cache every workspace's shells share, the way uv
    does: stage in a temp folder inside the cache, then rename it into a bucket. CLIO's own
    cache root, which holds the servers' environments, stays out of reach."""
    from clio_agent import paths
    from clio_agent.runtime import execution_environment

    workspace = tmp_path / "ws"
    workspace.mkdir()
    # The test runtime keeps CLIO's cache under tmp_path, a granted root: put it outside
    # every grant so the test can tell the shared folder's own grant from the base roots.
    roots = sandbox.effective_write_roots(sandbox.PROFILE_SHELL, workspace_root=str(workspace))
    cache_root = _outside_roots(roots, "clio_shared_uv").with_suffix("")
    cache_root.mkdir()
    monkeypatch.setattr(paths, "user_cache_dir", lambda: cache_root)
    try:
        shared = execution_environment.shared_uv_cache(workspace)
        assert shared == cache_root / "uv-shared"
        stage = shared / ".tmp-stage"
        bucket = shared / "archive-v0" / "pkg"
        sibling = cache_root / "mcp-uv-cache"
        confined = _shell_confined(
            _landlock_state(),
            f"mkdir -p {stage} {bucket.parent} && echo pkg > {stage}/wheel"
            f" && mv {stage} {bucket} && mkdir {sibling}",
            workspace,
        )
        result = _run(confined, cwd=workspace)
        _require_fence_enforced(result)
        assert (bucket / "wheel").read_text().strip() == "pkg"  # staged and renamed
        assert result.returncode != 0  # the last step, outside the shared folder, is denied
        assert not sibling.exists()
    finally:
        shutil.rmtree(cache_root, ignore_errors=True)


@_LANDLOCK
def test_landlock_in_workspace_write_succeeds(tmp_path: Path) -> None:
    state = _landlock_state()
    target = tmp_path / "ll_ok.txt"
    confined = _shell_confined(state, f"echo ok > {target}", tmp_path)
    result = _run(confined, cwd=tmp_path)
    _require_fence_enforced(result)
    assert result.returncode == 0, result.stderr
    assert target.read_text().strip() == "ok"


@_LANDLOCK
def test_landlock_dev_null_write_succeeds(tmp_path: Path) -> None:
    """False-positive guard: writing to /dev/null MUST succeed under the Landlock fence.

    Nearly every child redirects to ``/dev/null``; the native rung must grant it (srt/bwrap
    bind it automatically). Without the dev-node allowance the fence breaks ordinary commands.
    """
    state = _landlock_state()
    confined = _shell_confined(state, "echo discarded > /dev/null; echo lives", tmp_path)
    result = _run(confined, cwd=tmp_path)
    _require_fence_enforced(result)
    assert result.returncode == 0, result.stderr
    assert "lives" in result.stdout


@_LANDLOCK
def test_landlock_shared_memory_semaphore_succeeds(tmp_path: Path) -> None:
    """False-positive guard: a POSIX semaphore (``multiprocessing``) works under the fence.

    ``sem_open`` creates its object in ``/dev/shm``; live, a study's ``multiprocessing.Pool``
    was denied there and fell back to one process per shell. srt/bwrap mount a private
    ``/dev/shm``; the native rung grants the shared one, like the temp dir it already grants.
    """
    state = _landlock_state()
    roots = sandbox.effective_write_roots(sandbox.PROFILE_SHELL, workspace_root=str(tmp_path))
    code = "import multiprocessing as m; lock = m.Lock(); lock.acquire(); print('locked')"
    confined = sandbox.wrap_confined(
        sys.executable, ["-c", code], write_roots=roots, profile=sandbox.PROFILE_SHELL, state=state
    )
    result = _run(confined, cwd=tmp_path)
    _require_fence_enforced(result)
    assert result.returncode == 0, result.stderr
    assert "locked" in result.stdout


# --------------------------------------------------------------------------- #
# A fenced child cannot reach CLIO's own server port (Landlock ABI >= 4)         #
# --------------------------------------------------------------------------- #

_CONNECT_PROBE = """
import errno, socket, sys
for port in map(int, sys.argv[1:]):
    s = socket.socket()
    s.settimeout(5)
    try:
        s.connect(("127.0.0.1", port))
        print("connected")
    except OSError as exc:
        print(errno.errorcode.get(exc.errno, str(exc.errno)))
    finally:
        s.close()
"""


@_LANDLOCK
@pytest.mark.parametrize("carve_out", ["chokepoint", "allow_connect_ports"])
def test_a_landlock_fenced_child_cannot_connect_to_clio_ports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, carve_out: str
) -> None:
    """The kernel refuses CLIO's listening ports, keeps the proxy's, and leaves the rest alone.

    The listeners live in this test process, which stands in for the CLIO server, so the
    port set is read the way the server reads it. A closed port answers ``ECONNREFUSED``,
    not ``EACCES``: only the listed ports are refused. The proxy is either the network
    chokepoint or a Code session's loopback model proxy, which the ACP spawn names in
    ``allow_connect_ports``; either way the GACT port stays refused.
    """
    import socket

    from clio_agent.runtime import landlock_exec, net_chokepoint

    abi = sandbox_landlock.probe_landlock().abi
    if abi < landlock_exec.ABI_NET:
        pytest.skip(f"Landlock ABI {abi} has no network rules (needs {landlock_exec.ABI_NET})")
    server, proxy = socket.socket(), socket.socket()
    probe_closed = socket.socket()
    try:
        for listener in (server, proxy):
            listener.bind(("127.0.0.1", 0))
            listener.listen()
        probe_closed.bind(("127.0.0.1", 0))
        closed_port = probe_closed.getsockname()[1]
        probe_closed.close()
        server_port, proxy_port = server.getsockname()[1], proxy.getsockname()[1]
        chokepoint = {proxy_port} if carve_out == "chokepoint" else set()
        monkeypatch.setattr(net_chokepoint, "chokepoint_listener_ports", lambda: chokepoint)
        allowed = [proxy_port] if carve_out == "allow_connect_ports" else []
        state = sandbox.SandboxResult(
            mechanism=sandbox.MECHANISM_LANDLOCK,
            active=True,
            reason=sandbox.REASON_FENCE_ACTIVE,
            details={
                "net_enforcement": sandbox.NET_ENFORCEMENT_ENV_COOPERATIVE,
                "landlock_abi": abi,
            },
        )
        roots = sandbox.effective_write_roots(sandbox.PROFILE_SHELL, workspace_root=str(tmp_path))
        confined = sandbox.wrap_confined(
            sys.executable,
            ["-c", _CONNECT_PROBE, str(server_port), str(proxy_port), str(closed_port)],
            write_roots=roots,
            profile=sandbox.PROFILE_SHELL,
            state=state,
            allow_connect_ports=allowed,
        )
        result = _run(confined, cwd=tmp_path)
    finally:
        server.close()
        proxy.close()
    _require_fence_enforced(result)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["EACCES", "connected", "ECONNREFUSED"]


@_LANDLOCK
def test_landlock_strict_connect_list_only_admits_named_ports(tmp_path: Path) -> None:
    """Unlike a local proxy exception, an explicit list denies all other TCP connects."""
    import socket

    from clio_agent.runtime import landlock_exec

    abi = sandbox_landlock.probe_landlock().abi
    with socket.socket() as proxy, socket.socket() as other:
        for listener in (proxy, other):
            listener.bind(("127.0.0.1", 0))
            listener.listen()
        ports = [proxy.getsockname()[1], other.getsockname()[1]]
        for allowed in ([ports[0]], []):
            prefix = sandbox_landlock.landlock_shim_prefix([tmp_path], allow_connect_ports=allowed)
            result = subprocess.run(
                [*prefix, sys.executable, "-c", _CONNECT_PROBE, *map(str, ports)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if abi < landlock_exec.ABI_NET:
                assert result.returncode == landlock_exec.EXIT_FENCE_FAILED
                assert "reason=landlock_apply_failed" in result.stderr
                assert not result.stdout
            else:
                assert result.returncode == 0, result.stderr
                assert result.stdout.split() == ["connected" if allowed else "EACCES", "EACCES"]


@_LANDLOCK
def test_landlock_write_grant_does_not_override_refused_exec(tmp_path: Path) -> None:
    """The same executable runs outside a refused tree but not in a writable root in it."""
    from clio_agent.runtime import landlock_exec

    program = Path("/bin/true").resolve()
    refused = tmp_path.resolve().parents[-2]
    if refused in program.parents:
        pytest.skip("the test workspace and system executables share a top-level directory")
    copy = shutil.copy2(program, tmp_path)
    prefix = sandbox_landlock.landlock_shim_prefix([tmp_path], refuse_exec=[str(refused)])
    try:
        subprocess.run([str(copy)], check=True, timeout=15)
    except PermissionError:
        pytest.skip("the unfenced test workspace does not permit execution")
    subprocess.run([*prefix, str(program)], check=True, timeout=15)
    result = subprocess.run([*prefix, str(copy)], capture_output=True, text=True, timeout=15)
    assert result.returncode == landlock_exec.EXIT_FENCE_FAILED
    assert "reason=exec_failed" in result.stderr
    assert "Errno 13" in result.stderr
