"""What CLIO's less trusted children may read: a plugin's worker, the documents helper.

An ordinary command reads what the person's read rules allow
(:func:`clio_agent.runtime.read_rules.fence_read_spec`). These children read less, whatever
those rules say, and are passed to :func:`clio_agent.runtime.sandbox.wrap_confined` as its
``read_profile``. A fence that cannot apply one says so (``ConfinedSpawn.reads_enforced``).
"""

from __future__ import annotations

from collections.abc import Sequence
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
    plugin_root: Path | None, command: str, args: Sequence[str], writes: Sequence[Path]
) -> ReadProfile:
    """What a program a plugin brings has in a Windows container (:mod:`.windows_containers`):
    it reads its plugin, itself and what its command line names, and writes ``writes``, which
    leaves out CLIO's shared cache and the temporary folders of the computer."""
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load
    from clio_agent.runtime.session_scratch import system_temp_roots  # noqa: PLC0415

    named = [Path(part) for part in args if Path(part).is_absolute() and Path(part).exists()]
    shared = {paths.user_cache_dir(), *system_temp_roots()}
    return ReadProfile(
        denied=protected_paths(),
        roots=(
            *((plugin_root,) if plugin_root else ()),
            *read_rules.command_read_roots(command, args, path_folders=False),
            *named,
        ),
        contained=True,
        writes=tuple(dict.fromkeys(root for root in writes if root not in shared)),
        line=(command, *args),
    )


def plugin_server_profile(
    plugin_root: Path | None,
    command: str,
    args: Sequence[str],
    *,
    workspace: str,
    own: Sequence[Path],
) -> ReadProfile:
    """What a plugin's MCP server has in a Windows container: :func:`plugin_program_profile`.

    It writes its workspace with the folders granted there, and ``own``: its data. A server of ``clio-kit``'s runs from
    that package's folders, which hold what its servers keep, so it writes those too. The shared
    caches, other plugins and the temporary folders of the computer are not among them.
    """
    from clio_agent.runtime.windows_containers import kit_folders  # noqa: PLC0415
    from clio_agent.tools.file_policy import workspace_allowed_roots  # noqa: PLC0415

    programs = read_rules.command_read_roots(command, args, path_folders=False)
    kit = [path for path in kit_folders() if any(p.is_relative_to(path) for p in programs)]
    writes = (*workspace_allowed_roots(workspace), *own, *kit)
    return plugin_program_profile(plugin_root, command, args, writes)


def documents_helper_profile(
    program: Sequence[Path], fonts: Sequence[Path], input_file: Path, output_dir: Path
) -> ReadProfile:
    """What the documents helper reads: its program, the fonts, one document, its output.

    Always strict: a document is somebody else's input, and converting it needs nothing more.
    """
    return ReadProfile(
        denied=protected_paths(), roots=(*program, *fonts, input_file, output_dir), strict=True
    )


__all__ = [
    "documents_helper_profile",
    "plugin_program_profile",
    "plugin_server_profile",
    "plugin_worker_profile",
    "protected_paths",
    "strict_for_plugin",
]
