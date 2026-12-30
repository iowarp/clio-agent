"""A tool: the same computation every time, with nothing to rewrite."""

from clio import Plugin, tool


@tool(read_only=True, title="Measure a beam profile")
def beam_profile_fwhm(positions: list[float], intensities: list[float]) -> dict:
    """Full width at half maximum of a beam profile, from positions and intensities."""
    if len(positions) != len(intensities) or len(positions) < 3:
        raise ValueError("positions and intensities must be the same length, at least 3")
    peak = max(intensities)
    above = [x for x, y in zip(positions, intensities, strict=True) if y >= peak / 2]
    return {"peak": peak, "fwhm": max(above) - min(above)}


class BeamProfile(Plugin):
    """Measures a beam profile the same way every time."""

    tools = [beam_profile_fwhm]
