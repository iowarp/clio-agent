"""The guide plugin: CLIO's own documentation for the installed version.

Every agent carries it (``Agent.plugins``); an agent delta can drop it. The pages
under ``skills/clio/docs/`` and the captures under ``assets/captures/`` are written by
``site/scripts/export-docs-markdown.mjs``; do not edit them by hand.
"""

from clio import Effects, Plugin, Prefers, PromptFile, Subagent

# The guide's reader for broad questions: many docs pages, read in its own context.
clio_guide = Subagent(
    "clio-guide",
    prompt=PromptFile("prompt/clio-guide.md"),
    description=(
        "Answers a broad question about using CLIO (how to set something up, which "
        "features fit a goal) from the docs of this version, reading as many pages as it "
        "needs. Returns the answer, the pages it used, and the steps and screenshots that "
        "belong in the reply. Give it the person's question in their words."
    ),
    prefers=Prefers(role="guide"),
    effects=Effects.read,
)


class Guide(Plugin):
    """CLIO knows itself: answers how to use CLIO and what it can do from the documentation of
    the installed version, showing steps, screenshots and diagrams when a picture helps."""

    title = "CLIO Guide"
    version = "1.0.0"
    author = "IoWarp Team"
    license = "BSD-3-Clause"
    keywords = ["help", "documentation", "how-to"]
    subagents = [clio_guide]
