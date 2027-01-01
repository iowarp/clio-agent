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
    "plugin_worker_profile",
    "protected_paths",
    "strict_for_plugin",
]
