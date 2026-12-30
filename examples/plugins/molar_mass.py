"""A tool that needs a Python package, which CLIO installs for this plugin alone."""

from clio import Plugin, tool


@tool(read_only=True, title="Work out a molar mass")
def molar_mass(formula: str) -> dict:
    """The molar mass of a compound in g/mol, and its share of each element by mass.

    Write the formula as text, such as "CuSO4(H2O)5".
    """
    import periodictable

    compound = periodictable.formula(formula)
    shares = {str(element): share for element, share in compound.mass_fraction.items()}
    return {"formula": formula, "g_per_mol": compound.mass, "mass_fraction": shares}


class MolarMass(Plugin):
    """Works out molar masses from a table of the elements."""

    tools = [molar_mass]
    requirements = ["periodictable>=2.0"]
