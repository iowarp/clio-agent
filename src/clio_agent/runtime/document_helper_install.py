"""Where the documents helper and its Node.js are.

The helper is one Node.js program with its fonts beside it, built in ``tools/document-helper``
and the same file on every system. It is part of CLIO: nothing downloads it. It is found, in
this order:

1. where ``CLIO_DOCUMENT_HELPER`` names it, for work on it;
2. in the installed package, where ``hatch_build.py`` puts the build (a wheel is not made
   without one);
3. in a source checkout that built it, as ``tools/document-helper/dist``.

It runs with the Node.js of the managed document packages, or the one
``CLIO_DOCUMENT_HELPER_NODE`` names. There is no other renderer: without either, a conversion
is refused with ``helper_missing``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from clio_agent.runtime.document_helper_contract import (
    DocumentHelperError,
    DocumentHelperReason,
)

__all__ = ["PROGRAM", "installed_node", "installed_program", "program_version"]

PROGRAM = "document-helper.mjs"
_PACKAGE = Path(__file__).resolve().parents[1]
_SOURCE = _PACKAGE.parents[1] / "tools" / "document-helper"


def _named(variable: str) -> Path | None:
    """The file an environment variable names.

    Raises:
        DocumentHelperError: It names something else.
    """
    value = os.environ.get(variable, "").strip()
    if not value:
        return None
    path = Path(value).expanduser().absolute()
    if not path.is_file():
        raise DocumentHelperError(
            DocumentHelperReason.HELPER_MISSING, f"{variable} names no file: {path}"
        )
    return path


def installed_program() -> Path:
    """The helper of this CLIO.

    Raises:
        DocumentHelperError: It is not there; the message says what to run.
    """
    if (named := _named("CLIO_DOCUMENT_HELPER")) is not None:
        return named
    for folder in (_PACKAGE / "_document_helper", _SOURCE / "dist"):
        if (folder / PROGRAM).is_file():
            return folder / PROGRAM
    if (_SOURCE.parents[1] / "pyproject.toml").is_file():
        message = (
            "This source checkout has not built its document converter. Run `npm ci "
            f"--ignore-scripts` and `node build.mjs` in {_SOURCE}, then open the document again."
        )
    else:
        message = f"The document converter is missing from {_PACKAGE}. Install CLIO again."
    raise DocumentHelperError(DocumentHelperReason.HELPER_MISSING, message)


def program_version(program: Path) -> str:
    """The version its build wrote beside the program, or ``unknown``."""
    try:
        described = json.loads(program.with_suffix(".json").read_text(encoding="utf-8"))
        return str(described["version"])
    except (OSError, ValueError, KeyError):
        return "unknown"


def installed_node() -> Path | None:
    """The Node.js the helper runs with, or ``None`` until the document packages are installed.

    Raises:
        DocumentHelperError: ``CLIO_DOCUMENT_HELPER_NODE`` names no file.
    """
    if (named := _named("CLIO_DOCUMENT_HELPER_NODE")) is not None:
        return named
    from clio_agent.runtime.document_runtime import managed_node  # noqa: PLC0415
    from clio_agent.runtime.runtime_packages.layout import document_python_env  # noqa: PLC0415

    return managed_node(document_python_env())
