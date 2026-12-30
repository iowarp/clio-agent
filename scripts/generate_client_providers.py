"""Write ``src/clio_agent/client/providers.py``: one class per catalog provider.

The provider catalog (``clio_agent.providers.catalog``) is the one place a provider is
declared. This writes the classes a script names providers by (``ClaudeCode``,
``Anthropic``, ...) from it, so editors and type checkers see them, and
``tests/test_client/test_providers.py`` fails when the file and the catalog disagree.

    uv run python scripts/generate_client_providers.py
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path
from typing import Any

SRC = Path(__file__).resolve().parents[1] / "src"
TARGET = SRC / "clio_agent" / "client" / "providers.py"
NAMES_TARGET = SRC / "clio" / "_provider_names.py"

HEADER = '''"""One class per CLIO model provider, generated from the provider catalog.

Do not edit: ``scripts/generate_client_providers.py`` writes this file from
``clio_agent/providers/catalog.py`` (each entry's ``sdk_name``), and
``tests/test_client/test_providers.py`` fails when they disagree.

Example:
    >>> from clio import ClaudeCode, ClioClient, ClioOptions
    >>> options = ClioOptions(provider=ClaudeCode(model="claude-sonnet-5-5"))
"""

from __future__ import annotations

from clio_agent.client.provider import Provider
from clio_agent.client.secret import Secret
'''

NAMES_HEADER = '''"""The names of the provider classes ``clio`` exports, which load only when one is used.

Do not edit: ``scripts/generate_client_providers.py`` writes this file from
``clio_agent/providers/catalog.py``, with ``clio_agent/client/providers.py``.
"""
'''


def _wrap(text: str, indent: str = "    ") -> str:
    return textwrap.fill(
        " ".join(text.split()), width=92, initial_indent=indent, subsequent_indent=indent
    )


def _signs_in(entry: Any) -> str:
    """How the provider authenticates, in one sentence."""

    if entry.requires_api_key:
        env = entry.api_key_env or "CLIO_LM_API_KEY"
        return f"Key: ``api_key=``, else ``{env}`` in the environment."
    if entry.auth_method == "subscription":
        return "Signs in with the account signed in to it on this machine; no key."
    if entry.auth_method == "oauth":
        return f"Signs in with {entry.auth_label or 'its own sign-in'}; no key."
    if entry.host_credentials == "google_cloud":
        return "Signs in with this machine's Google Cloud credentials; no key."
    if entry.host_credentials == "aws":
        return "Signs in with this machine's AWS credentials; no key."
    return f"No key: a server at ``api_base`` (default ``{entry.api_base}``)."


def _class(entry: Any) -> str:
    keyed = bool(entry.requires_api_key)
    movable = entry.auth_method not in ("subscription", "oauth")
    params = ["self", "model: str"]
    if keyed or movable:
        params.append("*")
    if keyed:
        params.append("api_key: str | Secret | None = None")
    if movable:
        params.append("api_base: str | None = None")
    args = [f'"{entry.id}"', "model"]
    if keyed:
        args.append("api_key=api_key")
    if movable:
        args.append("api_base=api_base")
    signature = f"    def __init__({', '.join(params)}) -> None:"
    if len(signature) > 100:
        inner = "".join(f"        {param},\n" for param in params)
        signature = f"    def __init__(\n{inner}    ) -> None:"
    doc = "\n\n".join(
        [
            _wrap(f"{entry.label} (``{entry.id}``). {entry.description}"),
            _wrap(_signs_in(entry)),
        ]
    )
    return (
        f"\n\nclass {entry.sdk_name}(Provider):\n"
        f'    """{doc.lstrip()}\n    """\n\n'
        f"{signature}\n"
        f"        super().__init__({', '.join(args)})\n"
    )


def _catalog() -> tuple[list[Any], list[str]]:
    """The catalog's entries, and every name the module of their classes exports."""

    from clio_agent.providers.catalog import iter_providers  # noqa: PLC0415

    entries = list(iter_providers())
    missing = [entry.id for entry in entries if not entry.sdk_name.isidentifier()]
    if missing:
        raise SystemExit(f"catalog providers without a valid sdk_name: {missing}")
    names = sorted(entry.sdk_name for entry in entries)
    if len(set(names)) != len(names):
        raise SystemExit("two catalog providers share an sdk_name")
    return entries, ["PROVIDER_CLASSES", *names]


def render() -> str:
    """The module text for the current catalog."""

    entries, names = _catalog()
    body = "".join(_class(entry) for entry in entries)
    by_id = "".join(f'    "{entry.id}": {entry.sdk_name},\n' for entry in entries)
    exported = "".join(f'    "{name}",\n' for name in names)
    return (
        HEADER
        + body
        + "\n\n#: Each provider class by its catalog id.\n"
        + f"PROVIDER_CLASSES: dict[str, type[Provider]] = {{\n{by_id}}}\n"
        + f"\n__all__ = [\n{exported}]\n"
    )


def render_names() -> str:
    """The text of the module that lists the names alone, for ``clio``."""

    names = "".join(f'    "{name}",\n' for name in _catalog()[1])
    return f"{NAMES_HEADER}\nPROVIDER_NAMES = (\n{names})\n"


def main() -> int:
    for target, text in ((TARGET, render()), (NAMES_TARGET, render_names())):
        target.write_text(text, encoding="utf-8")
        print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
