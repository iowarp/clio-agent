"""Running CLIO's documents helper: a document to PDF, a workbook calculated again, an old file
made into a modern one.

Every conversion the server does goes through here, for a preview, for the agent's tools and
for a comment on a page. One process answers one request
(:mod:`clio_agent.runtime.document_helper_contract`): it reads the document, the fonts offered
for it and its own folder, writes one file in the folder it is given, and reaches no host. The
documents are other people's files, so it reads less than a command of the agent does
(:func:`clio_agent.runtime.read_profiles.documents_helper_profile`).

A run that fails, takes too long or is stopped raises :class:`DocumentHelperError` with a fixed
reason, or :class:`DocumentCancelled`. Nothing else is tried in its place.

    python -m clio_agent.runtime.document_helper FILE FOLDER    converts one file
"""

from __future__ import annotations

import argparse
import logging
import shutil
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from clio_agent.runtime.document_fonts import (
    fonts_for,
    installed_fonts,
    pack_folder,
    read_pack,
)
from clio_agent.runtime.document_helper_contract import (
    ConversionRequest,
    DocumentHelperError,
    DocumentHelperReason,
    DocumentHelperResult,
    HelperFont,
    ModernizationRequest,
    RecalculationRequest,
    helper_command,
    read_answer,
)
from clio_agent.runtime.document_helper_install import installed_node, installed_program
from clio_agent.runtime.document_stack.process import (
    DocumentCancelled,
    DocumentError,
    DocumentTimedOut,
    complete,
)

__all__ = [
    "TIME_LIMIT_S",
    "HelperRun",
    "HelperSandbox",
    "convert",
    "modernize",
    "ready",
    "recalculate",
]

logger = logging.getLogger(__name__)

#: The seconds one run may take. The largest files of the corpus take under a minute on a slow
#: computer; one that takes longer than this is not coming back.
TIME_LIMIT_S = 300.0


@dataclass(frozen=True, slots=True)
class HelperSandbox:
    """How one run was held, as far as this computer's sandbox can hold it.

    Attributes:
        mechanism: The sandbox; ``none`` on a computer without one.
        reads_limited: Whether it could read only its document, its fonts and its own folder.
        network_closed: Whether every connection was refused, and not only asked not to be made.
    """

    mechanism: str
    reads_limited: bool
    network_closed: bool


@dataclass(frozen=True, slots=True)
class HelperRun:
    """What one run made, and how it was held."""

    result: DocumentHelperResult
    sandbox: HelperSandbox


def ready() -> bool:
    """Whether the helper has its Node.js, which comes with the document packages.

    Raises:
        DocumentHelperError: This CLIO has no helper, which preparing the packages does not
            bring.
    """
    installed_program()
    return installed_node() is not None


def convert(source: Path, output_dir: Path) -> HelperRun:
    """Convert one document to PDF.

    The time in the PDF is the one ``source`` was changed, so the same file with the same
    fonts gives the same bytes: a copy made to convert keeps the time of its original.

    Args:
        source: The document. Its extension says what it is.
        output_dir: The folder the PDF goes in, under the document's name.

    Raises:
        DocumentHelperError: There is no PDF, with the reason.
        DocumentCancelled: It was stopped.
    """
    program = installed_program()
    source = source.resolve()
    fonts = fonts_for(source, installed_fonts(), read_pack(pack_folder(program)))
    changed = datetime.fromtimestamp(source.stat().st_mtime, tz=UTC)
    return _run(
        program,
        ConversionRequest(source=source, output_dir=output_dir.resolve(), now=changed, fonts=fonts),
        fonts,
    )


def recalculate(source: Path, output_dir: Path) -> HelperRun:
    """Calculate every formula of a workbook again, in a copy with the workbook's name.

    Args:
        source: The workbook, which is only read.
        output_dir: The folder of the copy, which is not the workbook's own.

    Raises:
        DocumentHelperError: There is no copy, with the reason.
        DocumentCancelled: It was stopped.
    """
    request = RecalculationRequest(
        source=source.resolve(), output_dir=output_dir.resolve(), now=datetime.now(tz=UTC)
    )
    return _run(installed_program(), request, ())


def modernize(source: Path, output_dir: Path) -> HelperRun:
    """Make a modern file of an old one: a ``.docx``, an ``.xlsx`` or a ``.pptx``, and a ``.docm`` or
    an ``.xlsm`` where the old file has macros that can be kept.

    Args:
        source: The old file, which is only read.
        output_dir: The folder the new one goes in, under the old one's name.

    Raises:
        DocumentHelperError: There is no new file, with the reason.
        DocumentCancelled: It was stopped.
    """
    request = ModernizationRequest(
        source=source.resolve(), output_dir=output_dir.resolve(), now=datetime.now(tz=UTC)
    )
    return _run(installed_program(), request, ())


def _run(
    program: Path,
    request: ConversionRequest | RecalculationRequest | ModernizationRequest,
    fonts: tuple[HelperFont, ...],
) -> HelperRun:
    from clio_agent import paths  # noqa: PLC0415
    from clio_agent.runtime import sandbox  # noqa: PLC0415 - heavy, on demand
    from clio_agent.runtime.command_environment import command_environ  # noqa: PLC0415
    from clio_agent.runtime.net_child_hosts import (  # noqa: PLC0415
        release_child_hosts,
        restrict_child_hosts,
    )
    from clio_agent.runtime.read_profiles import documents_helper_profile  # noqa: PLC0415

    if (node := installed_node()) is None:
        raise DocumentHelperError(
            DocumentHelperReason.HELPER_MISSING,
            "The Node.js of the document converter is not installed yet.",
        )
    command = helper_command(node, program)
    output_dir = request.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    # The sandbox gives a folder a child writes a cache of its own; this one is used once. The
    # helper reads a copy of the document there: letting it read the original would leave an
    # access entry of CLIO's on a file of the person's.
    cache = paths.workspace_cache_dir(str(output_dir))
    original, copy = request.source, cache / "source" / request.source.name
    copy.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(original, copy)
    request = replace(request, source=copy)
    try:
        confined = sandbox.wrap_confined(
            command[0],
            command[1:],
            write_roots=(output_dir,),
            net_policy=sandbox.NET_DENY,
            profile=sandbox.PROFILE_SHELL,
            cwd=output_dir,
            read_profile=documents_helper_profile(
                (program.parent, node), _font_folders(fonts), request.source, output_dir
            ),
        )
    except (sandbox.SandboxCompositionError, OSError) as exc:
        raise DocumentHelperError(
            DocumentHelperReason.HELPER_NOT_STARTED,
            f"The document converter's sandbox could not be set up: {exc}",
        ) from exc
    channel = str(confined.result.details.get("net_child_id") or "")
    # Without its proxy a fence only asks a program to stay off the network.
    held = HelperSandbox(
        mechanism=confined.result.mechanism,
        reads_limited=confined.reads_enforced,
        network_closed=bool(channel) and sandbox.no_way_around_proxy(confined.result),
    )
    if not (held.reads_limited and held.network_closed):
        # The helper opens no connection and no other file by itself; what is missing here is
        # what would stop a document that got the better of it.
        logger.info(
            "reason=document_helper_not_confined detail=%s sandbox=%s", confined.result.reason, held
        )
    if channel:
        restrict_child_hosts(channel, ())
    # What tells Node.js to use a proxy or more certificates is no use to a program without a
    # network, and it warns about each.
    env = {
        name: value
        for name, value in confined.launch_env(command_environ(())).items()
        if not name.startswith("NODE_") or name in confined.env_overlay
    }
    try:
        done = complete(
            [confined.command, *confined.args],
            cwd=output_dir,
            env=env,
            timeout=TIME_LIMIT_S,
            text=request.to_json(),
        )
    except DocumentTimedOut as exc:
        raise DocumentHelperError(
            DocumentHelperReason.TIMED_OUT,
            f"Converting {request.source.name} took longer than {TIME_LIMIT_S:.0f} seconds, "
            "so it was stopped.",
        ) from exc
    except DocumentCancelled:
        raise
    except DocumentError as exc:
        raise DocumentHelperError(DocumentHelperReason.HELPER_NOT_STARTED, str(exc)) from exc
    finally:
        release_child_hosts(channel)
        confined.release()
        shutil.rmtree(cache, ignore_errors=True)
    if done.stderr.strip():
        logger.info("document helper source=%s said=%s", request.source.name, done.stderr[-2000:])
    return HelperRun(read_answer(done.stdout, done.returncode, done.stderr), held)


def _font_folders(fonts: tuple[HelperFont, ...]) -> tuple[Path, ...]:
    """The folders of the fonts offered for one file, and of the files their links lead to."""
    files = {font.path for font in fonts}
    return tuple(sorted({folder.parent for file in files for folder in (file, file.resolve())}))


def main() -> None:
    """Convert one file as the server does."""
    from clio_agent.runtime import sandbox  # noqa: PLC0415

    parser = argparse.ArgumentParser(description="Convert one document to PDF.")
    parser.add_argument("source", type=Path)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    sandbox.install_sandbox()
    try:
        print(convert(args.source, args.output_dir).result.output)
    except DocumentHelperError as error:
        raise SystemExit(f"{error.reason}: {error}") from None


if __name__ == "__main__":
    main()
