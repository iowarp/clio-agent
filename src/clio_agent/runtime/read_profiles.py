"""What CLIO's less trusted children may read: a plugin's worker, the documents helper.

An ordinary command reads what the person's read rules allow
(:func:`clio_agent.runtime.read_rules.fence_read_spec`). These children read less, whatever
those rules say, and are passed to :func:`clio_agent.runtime.sandbox.wrap_confined` as its
``read_profile``. A fence that cannot apply one says so (``ConfinedSpawn.reads_enforced``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from clio_agent.runtime import read_rules
from clio_agent.runtime.protected_folders import clio_folders
from clio_agent.runtime.read_rules import ReadProfile
from clio_agent.runtime.sign_ins import person_folders, ssh_agent


def protected_paths() -> tuple[Path, ...]:
    """What no plugin reads: stored sign-ins, CLIO's own folders, the person's keys and
    the agent that signs in with them."""
    agent = ssh_agent()
    found = (
        *read_rules.secret_roots(),
        *clio_folders(),
        *person_folders(),
        *((agent,) if agent is not None else ()),
    )
    return tuple(dict.fromkeys(found))


def strict_for_plugin(plugin_id: str) -> bool:
    """Whether this plugin's worker reads only what is listed for it.

    ``sandbox.strict_reads`` says so for all, ``sandbox.strict_reads_plugins`` for the plugins
    it names. An organization locks either in a managed policy.
    """
    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

    if read_rules.strict_reads():
        return True
    nobody: list[str] = []
    named = conf.resolve(
        "sandbox.strict_reads_plugins",
        env="CLIO_SANDBOX_STRICT_READS_PLUGINS",
        default=nobody,
        cast=conf.as_csv,
    )
    return bool(plugin_id) and plugin_id in named


def plugin_worker_profile(
    plugin_root: Path,
    env_root: Path | None,
    data_root: Path,
    *,
    folders: Sequence[Path] = (),
    plugin_id: str = "",
) -> ReadProfile:
    """What a plugin's worker reads: everything but :func:`protected_paths`, and its own parts.

    Its own parts are ``plugin_root``, the environment of its requirements when it has one,
    and its data folder. The folders the worker writes are always readable to it, so
    ``folders`` is for what it reads without writing: a conversation's folders for the
    read-only worker, the open file and its companions for a view. Under the strict policy
    the worker reads these and what Python needs to start, and nothing else.
    """
    own = (plugin_root, *((env_root,) if env_root is not None else ()), data_root)
    return ReadProfile(
        denied=protected_paths(),
        roots=(*own, *folders),
        strict=strict_for_plugin(plugin_id),
        contained=True,
    )


def plugin_program_profile(
    plugin_root: Path | None,
    command: str,
    args: Sequence[str],
    writes: Sequence[Path],
    prepared: Sequence[Path] = (),
) -> ReadProfile:
    """What a program a plugin brings has in a Windows container (:mod:`.windows_containers`):
    it reads its plugin, itself and what its command line names, and writes ``writes``, which
    leaves out CLIO's shared cache and the temporary folders of the computer.

    The plugin wrote that line, so naming one of :func:`protected_paths` opens nothing.
    ``prepared`` are the folders of packages CLIO had made for it, which are CLIO's own."""
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load
    from clio_agent.runtime.session_scratch import system_temp_roots  # noqa: PLC0415
    from clio_agent.tools.npx_launch import packages_folder  # noqa: PLC0415 - import cycle

    program = read_rules.command_read_roots(command, path_folders=False)
    brought = tuple(folder for folder in (plugin_root, *prepared) if folder is not None)
    own = (*brought, *program, *writes)
    closed = [path.resolve() for path in protected_paths()]
    inside = [folder.resolve() for folder in own]

    def may_be_named(path: Path) -> bool:
        """Whether the nearest folder around ``path`` that is its own or closed is its own."""
        real = path.resolve()
        mine, shut = (
            max((len(f.parts) for f in folders if real.is_relative_to(f)), default=0)
            for folders in (inside, closed)
        )
        return mine >= shut

    named: list[Path] = []
    for part in args:
        path = Path(part)
        if path.is_absolute() and path.exists():
            if not may_be_named(path):
                continue
            named.append(path)
            modules = packages_folder(path)  # a Node script loads from all over it
            if modules is not None and may_be_named(modules):
                named.append(modules)
        # The folder of a script, with what it loads from beside it; not one like the person's
        # home, which holds closed places.
        for folder in read_rules.command_read_roots(part, path_folders=False):
            if may_be_named(folder) and not any(c.is_relative_to(folder.resolve()) for c in closed):
                named.append(folder)
    shared = {paths.user_cache_dir(), *system_temp_roots()}
    return ReadProfile(
        denied=protected_paths(),
        roots=(
            *brought,
            *program,
            *named,
        ),
        contained=True,
        writes=tuple(dict.fromkeys(root for root in writes if root not in shared)),
        line=(command, *args),
    )


def plugin_hook_profile(
    plugin_root: Path | None,
    argv: Sequence[str],
    writes: Sequence[Path],
    project: Path,
    prepared: Sequence[Path] = (),
) -> ReadProfile:
    """What a plugin's hook command has in a Windows container: :func:`plugin_program_profile`.

    It reads the ``project`` it is about, also where it may not write there."""
    profile = plugin_program_profile(plugin_root, argv[0], argv[1:], writes, prepared)
    return replace(profile, roots=(*profile.roots, project))


def plugin_server_profile(
    plugin_root: Path | None,
    command: str,
    args: Sequence[str],
    *,
    workspace: str,
    own: Sequence[Path],
    kit: bool = False,
    prepared: Sequence[Path] = (),
) -> ReadProfile:
    """What a plugin's MCP server has in a Windows container: :func:`plugin_program_profile`.

    It writes its workspace with the folders granted there, and ``own``: its data. ``kit`` is a
    server of ``clio-kit``'s, whose package keeps what its servers write in folders of its own,
    and which writes those too. The shared caches, other plugins and the temporary folders of the
    computer are not among them.
    """
    from clio_agent.runtime.windows_containers import kit_folders  # noqa: PLC0415
    from clio_agent.tools.file_policy import workspace_allowed_roots  # noqa: PLC0415

    writes = (*workspace_allowed_roots(workspace), *own, *(kit_folders() if kit else ()))
    return plugin_program_profile(plugin_root, command, args, writes, prepared)


def documents_helper_profile(
    program: Sequence[Path], fonts: Sequence[Path], input_file: Path, output_dir: Path
) -> ReadProfile:
    """What the documents helper reads: its program, the fonts, one document, its output.

    Always strict: a document is somebody else's input, and converting it needs nothing more.
    """
    return ReadProfile(
        denied=protected_paths(),
        roots=(*program, *fonts, input_file, output_dir),
        strict=True,
        contained=True,
    )


__all__ = [
    "documents_helper_profile",
    "plugin_hook_profile",
    "plugin_program_profile",
    "plugin_server_profile",
    "plugin_worker_profile",
    "protected_paths",
    "strict_for_plugin",
]
