# Writing for clio.iowarp.ai

Rules for every page on the public site: the overview, the docs, and the tutorials.

## Voice

- Write for someone using CLIO, not for the people building it. Lead with what the reader can do.
- Use concrete verbs and familiar nouns. One short paragraph per idea. Put details in commands, examples, and links.
- Do not use superlatives, sales language, or invented outcomes. Avoid "revolutionary", "seamless(ly)", "cutting-edge", "world-class", "unlock", and "powerful".
- Do not narrate development ("we recently", "now supports", "coming soon"). Describe how things work today.
- The website publishes with releases. Never add "Development build", "Development preview", "Next-release", or "in the development build" asides or prose disclaimers on docs pages. Write in the present tense as released, and document per-release history only on `/docs/versions/`.
- Do not use internal vocabulary. Say "the CLIO backend", not "gact server", "ARC keystone", "DSPy", "turn.py", or issue numbers. Say "workspace interface", not "GACT".
- Use American English and sentence-case headings.
- Do not use middots or similar characters as field separators. Use layout: lists, tables, or separate lines.

## Accuracy

- Every command, path, port, flag, environment variable, and provider name must match the repository. Check the source before you write it: `install/` for the launcher and scripts, `src/clio_agent/providers/catalog.py` for models, `src/clio_agent/paths.py` and `conf.py` for configuration, and `docs/` for the design references.
- If you cannot verify a fact, leave it out. Do not guess.
- Platform paths differ. User configuration lives in `~/.config/clio-agent` on Linux, `~/Library/Application Support/clio-agent` on macOS, and under `%LOCALAPPDATA%` on Windows. `CLIO_USER_DIR` overrides all three.

## CLIO from Python

- `docs/python/reference` is generated: edit `scripts/sdk_reference_groups.py` or the docstring, then run `uv run python scripts/gen_sdk_reference.py`.
- A `python` block on a page of that category is an excerpt of a script in `examples/sdk/`, which a journey in `e2e/` runs. A short fragment that shows one argument is a `py` block. `gen_sdk_reference.py --check` checks both, and CI runs it.

## Starlight components

Import them from `@astrojs/starlight/components` in `.mdx` files:

- `<Steps>` for ordered procedures, wrapping a Markdown ordered list.
- `<Tabs syncKey="os">` and `<TabItem label="macOS and Linux">` / `<TabItem label="Windows">` for platform variants. Use `syncKey="os"` everywhere so a reader's choice carries across pages.
- `<Aside type="note|tip|caution|danger">` for one important point. Use at most two per page.
- `<CardGrid>` and `<LinkCard>` for "next steps" at the end of a page.
- `<FileTree>` for directory layouts.

## Tutorials

- A tutorial is a real workflow a reader can repeat end to end. It needs real captures, recorded from a real CLIO session.
- An unfinished tutorial carries `draft: true` in its frontmatter. `pnpm dev` builds drafts, and production builds leave them out. Each draft also lists the captures it still needs, in a `:::note[Captures needed]` block, so whoever records them knows what to take.
- Put tutorial images in `src/assets/tutorials/<slug>/` and reference them with relative Markdown image syntax, so Astro can optimize them.
