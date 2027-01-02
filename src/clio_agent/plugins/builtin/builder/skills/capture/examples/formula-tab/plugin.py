"""A tab whose page imports a library from npm."""

from clio import Plugin, Tab


class FormulaTab(Plugin):
    """Sets a formula written in TeX as a textbook does."""

    title = "Formula"
    tabs = [Tab("formula", title="Formula", icon="calculator", page="views/formula.html")]
    npm_requirements = ["katex@0.16.11"]
