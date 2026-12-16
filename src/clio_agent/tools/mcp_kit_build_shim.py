"""The script that builds an older clio-kit server's environment without starting it.

:mod:`clio_agent.tools.mcp_prepare` runs :data:`_KIT_BUILD_SHIM` in the launcher's own
interpreter when a clio-kit lacks ``mcp-server --prepare`` and builds run outside the
fence. Its exit status and repair-failure marker are the contract that module reads.
"""

from __future__ import annotations

from clio_agent.tools.mcp_environment_repair import LOCKS_DIRNAME as _ENVIRONMENT_LOCKS_DIRNAME

#: Exit status of :data:`_KIT_BUILD_SHIM` when this clio-kit lacks what it drives.
_KIT_SHIM_UNSUPPORTED = 97

#: Written by :data:`_KIT_BUILD_SHIM` when it could not replace an invalid environment.
_ENVIRONMENT_REPAIR_FAILED = "clio environment repair failed"

#: Builds a clio-kit server's environment without starting the server, for a clio-kit
#: without ``mcp-server --prepare``. It runs ``clio-kit mcp-server <args>`` in the
#: launcher's own interpreter with the final launch replaced by a no-op, so the build
#: (materialize, ``uv sync --frozen``, cache upkeep) is exactly the one that the server's
#: start would do; that start then finds the environment built.
#:
#: An environment that is not complete (absent, the empty directory clio-kit creates, or
#: one an interrupted build or removal left without its interpreter) is built atomically:
#: into a relocatable sibling ``.<name>.build-<pid>`` (``uv venv --relocatable``, then the
#: same ``uv sync``), which is renamed into place under the environment's cross-process
#: lock (:func:`clio_agent.tools.mcp_environment_repair.environment_lock`; the checks
#: mirror :func:`~clio_agent.tools.mcp_environment_repair.environment_problem`). A crash
#: leaves only the hidden sibling, never a half-built environment under the live name.
#: A complete environment is synced in place (uv locks it itself). Where uv cannot build
#: a relocatable environment, the invalid one is removed and built in place as before.
_KIT_BUILD_SHIM = (
    r"""
import inspect, os, shutil, subprocess, sys, time
from pathlib import Path
try:
    import clio_kit as kit
    group, build = kit.main, kit._build_locked_environment
    kit._run_child_command
except (ImportError, AttributeError) as exc:
    sys.stderr.write(f'clio-kit cannot build without starting: {exc!r}\n')
    sys.exit(@UNSUPPORTED@)
NT = os.name == 'nt'
def problem(env):
    try:
        if not env.is_dir() or not any(env.iterdir()):
            return None
    except OSError:
        return None
    if not (env / 'pyvenv.cfg').is_file():
        return 'no_pyvenv_cfg'
    python = env / ('Scripts/python.exe' if NT else 'bin/python')
    if not python.exists():
        return 'no_interpreter'
    if NT:
        try:
            with python.open('rb') as handle:
                if handle.read(2) != b'MZ':
                    return 'corrupt_interpreter'
        except OSError:
            return 'corrupt_interpreter'
    return None
def complete(env):
    return (env / 'pyvenv.cfg').is_file() and problem(env) is None
def relocatable(env):
    try:
        text = (env / 'pyvenv.cfg').read_text(encoding='utf-8', errors='replace')
    except OSError:
        return False
    return any(line.replace(' ', '').lower() == 'relocatable=true' for line in text.splitlines())
def lock(env, timeout=120.0):
    root = env.parent.parent / '@LOCKS@'
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root / (env.name + '.lock'), os.O_RDWR | os.O_CREAT)
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            if NT:
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            if time.monotonic() >= deadline:
                os.close(fd)
                raise OSError('lock busy for %.0fs: %s' % (timeout, env.name))
            time.sleep(0.05)
def unlock(fd):
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        if NT:
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
def clear(env):
    if not os.path.lexists(env):
        return
    try:
        env.rmdir()
        return
    except OSError:
        pass
    aside = env.with_name('.%s.removed-%d-%d' % (env.name, os.getpid(), time.monotonic_ns()))
    os.replace(env, aside)
    shutil.rmtree(aside, ignore_errors=True)
def place(staging, final):
    for attempt in range(20):
        try:
            if complete(final):
                shutil.rmtree(staging, ignore_errors=True)
                return 'kept'
            clear(final)
            os.replace(staging, final)
            return 'renamed'
        except OSError:
            if attempt == 19:
                raise
            time.sleep(0.5)
PARAMS = list(inspect.signature(build).parameters)
def atomic(*args, **kwargs):
    # clio-kit releases differ: (runtime, runtime_project, entry_command, child_environment)
    # or (uv, runtime_project, child_environment). Bind by name to serve both.
    bound = {**dict(zip(PARAMS, args)), **kwargs}
    env, project = bound.get('child_environment'), bound.get('runtime_project')
    target = ''
    if isinstance(env, dict) and project is not None and bound.get('runtime', 'python') == 'python':
        target = env.get('UV_PROJECT_ENVIRONMENT', '')
    if not target:
        return build(*args, **kwargs)
    final = Path(target)
    if complete(final):
        return build(*args, **kwargs)
    why = problem(final) or ('empty' if final.is_dir() else 'absent')
    staging = final.with_name('.%s.build-%d' % (final.name, os.getpid()))
    shutil.rmtree(staging, ignore_errors=True)
    uv = bound.get('uv') or getattr(kit, 'uv_command', lambda: 'uv')()
    venv_env = {k: v for k, v in env.items() if k != 'UV_PROJECT_ENVIRONMENT'}
    made = subprocess.run(
        [uv, 'venv', '--relocatable', '--quiet', '--project', str(project), str(staging)],
        env=venv_env, capture_output=True,
    )
    if made.returncode == 0:
        ok = build(**{**bound, 'child_environment': {**env, 'UV_PROJECT_ENVIRONMENT': str(staging)}})
        if not ok:
            shutil.rmtree(staging, ignore_errors=True)
            return False
        if complete(staging) and relocatable(staging):
            try:
                fd = lock(final)
                try:
                    outcome = place(staging, final)
                finally:
                    unlock(fd)
            except OSError as exc:
                shutil.rmtree(staging, ignore_errors=True)
                sys.stderr.write('@REPAIR_FAILED@: %s (%s): %r\n' % (final, why, exc))
                return False
            sys.stderr.write('clio environment %s atomically: %s (was %s)\n'
                             % (outcome, final.name, why))
            return True
    shutil.rmtree(staging, ignore_errors=True)
    try:
        fd = lock(final)
        try:
            if problem(final):
                clear(final)
        finally:
            unlock(fd)
    except OSError as exc:
        sys.stderr.write('@REPAIR_FAILED@: %s (%s): %r\n' % (final, why, exc))
        return False
    return build(*args, **kwargs)
built = []
def _build(*args, **kwargs):
    ok = atomic(*args, **kwargs)
    built.append(bool(ok))
    return ok
kit._build_locked_environment = _build
kit._run_child_command = lambda *args, **kwargs: None
try:
    group.main(args=['mcp-server', *sys.argv[1:]], prog_name='clio-kit', standalone_mode=False)
except SystemExit as exc:
    if exc.code not in (0, None):
        raise
except Exception as exc:
    sys.stderr.write(f'{exc}\n')
    sys.exit(1)
if False in built:
    sys.stderr.write('clio-kit failed to build the server environment\n')
    sys.exit(3)
""".replace("@UNSUPPORTED@", str(_KIT_SHIM_UNSUPPORTED))
    .replace("@LOCKS@", _ENVIRONMENT_LOCKS_DIRNAME)
    .replace("@REPAIR_FAILED@", _ENVIRONMENT_REPAIR_FAILED)
)
