#!/usr/bin/env python3
"""Write the website's reference pages of the Python SDK and of plugins, and check the pages.

    uv run python scripts/gen_sdk_reference.py            # write the pages
    uv run python scripts/gen_sdk_reference.py --check    # fail when something is stale (CI)

The page of the SDK is ``site/src/content/docs/docs/python/reference.mdx``. Names, signatures,
arguments and methods come from ``clio``; the order of the sections, and what to say where a
docstring speaks to CLIO's own developers, from ``sdk_reference_groups.py``. The section
"Plugins" has two pages, which ``plugin_pages.py`` makes, one of them from the plugin builder's
own references, where ``page_api_text.py`` writes what the view kit has. ``--check`` fails when

* a public name (``clio.__all__``) has no entry, or an entry has no public name;
* a page is not what the code gives now;
* a ``python`` block of a page of the SDK is not in a script of ``examples/sdk/``
  (each of which a journey in ``e2e/`` runs), or a ``py`` block, which shows a fragment, is
  not Python or imports a name that does not exist;
* code on a page about plugins is in no example plugin (``plugin_pages.stale_blocks``).
"""

from __future__ import annotations

import argparse
import ast
import importlib
import re
import sys
from collections.abc import Iterator
from pathlib import Path

import page_api_text
import plugin_pages
from sdk_reference_groups import SECTIONS
from sdk_reference_text import entry, row, table

REPO = Path(__file__).resolve().parents[1]
PAGES = REPO / "site" / "src" / "content" / "docs" / "docs" / "python"
TARGET = PAGES / "reference.mdx"
EXAMPLES = REPO / "examples" / "sdk"

HEADER = """\
---
title: "Reference"
description: Every public name of the Python module clio, with its arguments, grouped as the pages of this category are.
---

{/* Do not edit: scripts/gen_sdk_reference.py writes this page. */}

Everything here is imported from `clio` unless its section says otherwise. Each section links to the page that explains its names.

Needs CLIO newer than 0.9.7.8.
"""


def _title(link: str) -> str:
    """The title of the page a link goes to."""

    path = PAGES.parents[1] / link.partition("#")[0].strip("/")
    page = next(p for p in (path.with_suffix(".mdx"), path / "index.mdx") if p.is_file())
    found = re.search(r"^title: (.+)$", page.read_text(encoding="utf-8"), re.MULTILINE)
    assert found is not None, page
    return found[1].strip("\"'")


def render() -> str:
    """The whole page."""

    lines = [HEADER]
    for section in SECTIONS:
        module = importlib.import_module(section.module)
        lines += [f"## {section.title}", ""]
        more = f"Explained in [{_title(section.page)}]({section.page})."
        lines += [" ".join(filter(None, [section.intro, more])), ""]
        for name in section.names:
            lines += entry(name, getattr(module, name))
        if section.table:
            rows = [row(section, name, getattr(module, name)) for name in section.table]
            lines += table(section.columns, rows)
    text = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", text).rstrip() + "\n"


# --------------------------------------------------------------------------- #
# checks
# --------------------------------------------------------------------------- #


def unlisted() -> list[str]:
    """What is wrong between ``clio.__all__`` and the sections."""

    import clio  # noqa: PLC0415

    public = set(clio.__all__)
    of_plugins = set(plugin_pages.NAMES)  # on the reference page of plugins
    listed = [n for s in SECTIONS if s.module == "clio" for n in (*s.names, *s.table)]
    elsewhere = {n for s in SECTIONS if s.module != "clio" for n in (*s.names, *s.table)}
    providers = {cls.__name__ for cls in clio.PROVIDER_CLASSES.values()}  # one table
    modules = {"data"}  # a section of its own
    problems = [
        f"clio.{name} is public and has no entry: add it to a section of "
        "scripts/sdk_reference_groups.py"
        for name in sorted(public - set(listed) - elsewhere - providers - modules - of_plugins)
    ]
    problems += [
        f"{name} has an entry and is not in clio.__all__" for name in listed if name not in public
    ]
    problems += [
        f"{name} has two entries" for name in sorted({n for n in listed if listed.count(n) > 1})
    ]
    return problems


def blocks(page: Path, language: str) -> Iterator[str]:
    for match in re.finditer(rf"^```{language}\n(.*?)^```", page.read_text("utf-8"), re.M | re.S):
        yield match[1]


def stale_blocks() -> list[str]:
    """The code of the category's pages that is in no example, or is wrong."""

    examples = [path.read_text(encoding="utf-8") for path in EXAMPLES.glob("*.py")]
    problems = []
    for page in sorted(PAGES.glob("*.mdx")):
        for block in blocks(page, "python"):
            if not any(block in example for example in examples):
                problems.append(f"{page.name}: in no script of examples/sdk/:\n{block}")
        for block in blocks(page, "py"):
            if page != TARGET and (problem := _fragment_problem(block)):
                problems.append(f"{page.name}: {problem}:\n{block}")
    return problems


def _fragment_problem(block: str) -> str:
    try:
        tree = ast.parse(block)
    except SyntaxError as exc:
        return f"not Python ({exc.msg}, line {exc.lineno})"
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").partition(".")[0] == "clio":
            module = importlib.import_module(str(node.module))
            for alias in node.names:
                if not hasattr(module, alias.name):
                    return f"{node.module} has no {alias.name}"
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--check", action="store_true", help="write nothing; fail when stale")
    args = parser.parse_args()
    problems = unlisted()
    problems += plugin_pages.incomplete()
    makers = {}
    if not problems:  # the builder's reference first: a page is made from it
        makers = {page_api_text.VIEW: page_api_text.filled, TARGET: render}
        makers |= plugin_pages.GENERATED
    for page, make in makers.items():
        text = make()
        if not args.check:
            page.write_text(text, encoding="utf-8")
            print(f"wrote {page.relative_to(REPO)}")
        elif not page.is_file() or page.read_text(encoding="utf-8") != text:
            problems.append(
                f"{page.relative_to(REPO)} is stale; run: "
                "uv run python scripts/gen_sdk_reference.py, then "
                "node site/scripts/export-docs-markdown.mjs"
            )
    problems += stale_blocks()
    problems += plugin_pages.stale_blocks(_fragment_problem)
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems and args.check:
        print(
            "the reference pages, and the code on the pages of the SDK and of plugins, match the source"
        )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
