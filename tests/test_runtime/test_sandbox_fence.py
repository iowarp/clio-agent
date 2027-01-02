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
from clio_agent.runtime.sandbox_diagnosis import BoundaryDiagnosis, diagnose_boundary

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


def test_only_a_path_named_by_the_denial_can_support_a_folder_request(tmp_path: Path) -> None:
    target = tmp_path / "data.csv"
    command = f"python - '{target}' <<'PY'\nvalue = math.exp(-10)*10**i/math.factorial(i)\nPY"

    def diagnose(stderr: str) -> BoundaryDiagnosis:
        diagnosis = diagnose_boundary(
            exit_code=1,
            stderr=stderr,
            command=command,
            cwd=tmp_path,
            write_roots=[tmp_path / "output"],
            mechanism="codex",
        )
        assert diagnosis is not None
        return diagnosis

    generic = diagnose("cannot create temp file for here document: Permission denied")
    assert generic.confidence == "possible"
    assert not generic.paths and not generic.request_roots

    specific = diagnose(f"PermissionError: [Errno 13] Permission denied: '{target}'")
    assert specific.confidence == "confirmed"
    assert specific.paths == (str(target),)
    assert specific.request_roots == (str(tmp_path.resolve()),)


_LAYER = "clio-sb-03e93593-7932.config.toml"
_RUNTIME = Path(sandbox.__file__).parent


@pytest.mark.parametrize(
    ("mechanism", "said", "reason"),
    [
        ("codex", "Error: Failed to read config file {codex}/{layer}: {gone}", "configuration"),
        ("codex", "Error: {codex}/{layer}:2:11: invalid basic string", "configuration"),
        ("codex", "Error: default_permissions requires a `[permissions]` table", "configuration"),
        ("codex", "Error: {codex}/config.toml:1:8: unclosed array, expected `]`", "configuration"),
        ("codex", "bwrap: Can't mount tmpfs on /newroot{codex}: Permission denied", "setup"),
        ("codex", "error building bubblewrap command: Not a directory (os error 20)", "setup"),
        ("landlock", "landlock_exec reason=landlock_apply_failed detail=[Errno 1]", "setup"),
        ("codex", "python: can't open file '{runtime}/net_github.py': {gone}", "helper"),
    ],
)
def test_a_fence_that_did_not_start_is_no_blocked_file(
    mechanism: str,
    said: str,
    reason: str,
    person_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The person's Codex folder is there and closed, which is what a refused read looks like."""
    monkeypatch.setenv("HOME", str(person_folder))
    codex = person_folder / ".codex"
    codex.mkdir()
    for name in (_LAYER, "config.toml"):
        (codex / name).write_text("", encoding="utf-8")
    gone = "No such file or directory (os error 2)"
    line = said.format(codex=codex, layer=_LAYER, gone=gone, runtime=_RUNTIME)
    aside = "WARNING: proceeding, even though we could not create PATH aliases: Permission denied"

    def diagnose(stderr: str, **given: object) -> BoundaryDiagnosis | None:
        call = {"exit_code": 1, "command": "echo hi", "cwd": person_folder, **given}
        return diagnose_boundary(stderr=stderr, write_roots=[], mechanism=mechanism, **call)  # type: ignore[arg-type]

    found = diagnose(f"{aside}\n{line}\n")
    assert found is not None and (found.kind, found.confidence) == (
        "fence_start_failed",
        "confirmed",
    )
    assert found.signature.startswith(f"fence_{reason}_") and line in found.message
    assert not found.paths and not found.request_roots
    assert BoundaryDiagnosis.from_payload(found.to_payload()) == found

    # A program that ran says it of itself, and a read it was refused is still one.
    ran = diagnose(line, stdout="hi\n")
    assert ran is None or ran.kind != "fence_start_failed"
    config = codex / "config.toml"
    read = diagnose(f"cat: {config}: {gone}", command=f"cat {config}")
    assert read is not None and (read.kind, read.confidence) == ("read_denied", "confirmed")


@pytest.mark.parametrize(
    "said",
    [
        "clio: gh and Git have no GitHub account here (github_forwarder_unavailable): "
        "[Errno 13] Permission denied: '/tmp/x/.clio-gh/a'",
        "clio: could not reach example.org:22 through the sandbox proxy: [Errno 13]",
        "CLIO loopback publishing unavailable: [Errno 1] Operation not permitted",
    ],
)
def test_what_clios_helpers_say_of_themselves_is_no_denial(said: str, tmp_path: Path) -> None:
    found = diagnose_boundary(
        exit_code=1,
        stderr=f"{said}\nno such option: --frob\n",
        command="tool --frob",
        cwd=tmp_path,
        write_roots=[tmp_path],
        mechanism="codex",
    )
    assert found is None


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
# A fenced child reaches no other computer past its proxy (seccomp beside Landlock) #
# --------------------------------------------------------------------------- #

_CONNECT_PROBE = """
import errno, os, socket, sys
def attempt(open_one):
    try:
        open_one()
        print("connected")
    except OSError as exc:
        print(errno.errorcode.get(exc.errno, str(exc.errno)))
def to(address, family=socket.AF_INET):
    with socket.socket(family) as s:
        s.settimeout(5)
        s.connect(address)
attempt(lambda: to(("192.0.2.1", 9)))
attempt(lambda: to(("127.0.0.53", 53)))
attempt(lambda: to(("127.0.0.1", int(sys.argv[1]))))
attempt(lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
attempt(lambda: to(sys.argv[2], socket.AF_UNIX))
attempt(lambda: to(sys.argv[3], socket.AF_UNIX))
attempt(lambda: to("\\0" + sys.argv[4], socket.AF_UNIX))
own = socket.socket(socket.AF_UNIX)
own.bind("\\0own" + sys.argv[4])
own.listen()
attempt(lambda: to("\\0own" + sys.argv[4], socket.AF_UNIX))
sys.exit(7)
"""


@_LANDLOCK
def test_a_landlock_fenced_child_leaves_this_computer_only_through_its_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Loopback and its own sockets work; another computer, the name service, UDP and the
    sockets that control something outside the fence do not. The exit code is the child's."""
    import socket

    from clio_agent.runtime import sandbox_codex_profile

    state = sandbox.landlock_state(sandbox_landlock.probe_landlock(), {"platform": sys.platform})
    if not sandbox.no_way_around_proxy(state):
        pytest.skip(str(state.details["landlock_net"]))
    control, free = tmp_path / "control" / "s", tmp_path / "s"
    control.parent.mkdir()
    monkeypatch.setattr(
        sandbox_codex_profile, "linux_control_socket_masks", lambda _roots: [str(control.parent)]
    )
    outside = f"outside-{tmp_path.name}"
    listeners = [socket.create_server(("127.0.0.1", 0))]
    monkeypatch.chdir(tmp_path)  # a Unix socket's own path may be too long
    for name in ("control/s", "s", f"\0{outside}"):
        listeners.append(socket.socket(socket.AF_UNIX))
        listeners[-1].bind(name)
        listeners[-1].listen()
    port = str(listeners[0].getsockname()[1])
    try:
        confined = sandbox.wrap_confined(
            sys.executable,
            ["-c", _CONNECT_PROBE, port, "control/s", "s", outside],
            write_roots=[tmp_path],
            profile=sandbox.PROFILE_SHELL,
            state=state,
        )
        result = _run(confined, cwd=tmp_path)
    finally:
        for listener in listeners:
            listener.close()
    _require_fence_enforced(result)
    assert free.exists()
    assert result.returncode == 7, result.stderr
    assert result.stdout.split() == [
        *("EACCES", "EACCES", "connected", "EACCES"),
        *("EACCES", "connected", "EACCES", "connected"),
    ]
