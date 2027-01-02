"""A tab and a tool that each need a package: KaTeX from npm, and periodictable for Python."""

from clio import Plugin, PluginHost, Tab, tool, view_data


def work_out(formula: str) -> dict:
    import periodictable

    compound = periodictable.formula(formula)
    shares = {str(element): share for element, share in compound.mass_fraction.items()}
    return {"formula": formula, "g_per_mol": compound.mass, "mass_fraction": shares}


@tool(read_only=True, title="Work out a molar mass")
def molar_mass(formula: str) -> dict:
    """The molar mass of a compound in g/mol, and its share of each element by mass.

    Write the formula as text, such as "CuSO4(H2O)5".
    """
    return work_out(formula)


@view_data("mass")
async def mass(request: dict, host: PluginHost) -> dict:
    """The same for the tab."""
    return work_out(request["formula"])


class FormulaSheet(Plugin):
    """Sets a chemical formula as a textbook does, and works out its molar mass."""

    title = "Formula sheet"
    tabs = [Tab("sheet", title="Formula sheet", icon="calculator", page="views/sheet.html")]
    tools = [molar_mass]
    data = [mass]
    requirements = ["periodictable>=2.0"]
    npm_requirements = ["katex@0.16.11"]
