# /// script
# requires-python = ">=3.10"
# dependencies = ["marimo>=0.21.1", "pandas>=2.2,<4", "altair>=5.5,<7"]
# ///
import marimo

__generated_with = "0.26.1"
app = marimo.App(width="full", app_title="Exoplanet Explorer")


@app.cell
def _():
    from pathlib import Path
    import altair as alt
    import marimo as mo
    import pandas as pd

    return Path, alt, mo, pd


@app.cell
def _(Path, mo, pd):
    source = Path(__file__).resolve().with_name("exoplanets.csv")
    mo.stop(not source.is_file(), mo.md("**Missing data:** Place `exoplanets.csv` next to the app file."))
    fields = {
        "Planet mass (Earth masses)": "pl_bmasse",
        "Planet radius (Earth radii)": "pl_rade",
        "Orbital period (days)": "pl_orbper",
        "Insolation (Earth fluxes)": "pl_insol",
        "Equilibrium temperature (K)": "pl_eqt",
        "Distance (pc)": "sy_dist",
    }
    labels = {v: k for k, v in fields.items()}
    data = pd.read_csv(source)
    data["Star class"] = (data["st_spectype"].fillna("").str.strip().str.upper()
        .map(lambda s: s[0] if s and s[0] in "OBAFGKM" else ("Other" if s else "Unknown")))
    bands = ["<10 pc", "10–<50 pc", "50–<100 pc", "100–<500 pc", "500+ pc", "Unknown"]
    data["Distance band"] = pd.cut(data["sy_dist"], [0, 10, 50, 100, 500, float("inf")],
        labels=bands[:-1], right=False).astype("object").fillna("Unknown")
    data["Catalog system size"] = data.groupby("hostname")["pl_name"].transform("size")
    return bands, data, fields, labels


@app.cell
def _(bands, data, mo):
    methods = sorted(data["discoverymethod"].dropna().unique().tolist())
    classes = [x for x in [*"OBAFGKM", "Other", "Unknown"] if x in set(data["Star class"])]

    def controls(method=None):
        return mo.ui.dictionary({
            "methods": mo.ui.multiselect(methods, value=[method] if method else [], label="Discovery methods"),
            "stars": mo.ui.multiselect(classes, label="Host spectral classes"),
            "distance": mo.ui.multiselect(bands, label="Distance bands"),
            "max_pc": mo.ui.text(label="Max distance (pc)", placeholder="No limit", debounce=True, full_width=False),
            "multi": mo.ui.checkbox(label="Multi-planet systems only"),
        })

    def distance_limit(value):
        try:
            limit = float(value)
        except (TypeError, ValueError):
            return None
        return limit if 0 < limit < float("inf") else None

    def filtered(options):
        out = data
        for key, col in [("methods", "discoverymethod"), ("stars", "Star class"), ("distance", "Distance band")]:
            if options[key]:
                out = out[out[col].isin(options[key])]
        limit = distance_limit(options["max_pc"])
        if limit is not None:
            out = out[out["sy_dist"].le(limit)]
        if options["multi"]:
            out = out[out["Catalog system size"].gt(1)]
        return out

    def control_row(widget):
        return mo.vstack([
            mo.hstack([widget[k] for k in ("methods", "stars", "distance", "multi")], justify="start", align="center", wrap=True, gap=1),
            widget["max_pc"].style({"max-width": "245px", "padding-right": "12px"}),
        ], gap=0.5)

    return control_row, controls, filtered


@app.cell
def _(data, mo):
    intro = mo.vstack([
        mo.md("# Exoplanet Explorer\nExplore planet properties, compare catalog subsets, and look up individual worlds and their neighbors."),
        mo.hstack([
            mo.stat(value=f"{len(data):,}", label="Planets", caption="Rows in exoplanets.csv"),
            mo.stat(value=f"{data['hostname'].nunique():,}", label="Host systems", caption="Distinct host names"),
            mo.stat(value=f"{data.loc[data['Catalog system size'].gt(1), 'hostname'].nunique():,}", label="Multi-planet systems", caption="Two or more rows per host"),
        ], justify="start", gap=2, wrap=True),
    ])
    return (intro,)


@app.cell
def _(controls, fields, mo):
    explore_filter = controls()
    x_axis = mo.ui.dropdown(fields, value="Planet radius (Earth radii)", label="X axis")
    y_axis = mo.ui.dropdown(fields, value="Planet mass (Earth masses)", label="Y axis")
    x_log = mo.ui.checkbox(value=True, label="Log X")
    y_log = mo.ui.checkbox(value=True, label="Log Y")
    color_by = mo.ui.dropdown(["Discovery method", "Star class", "Distance band", "None"], value="Discovery method", label="Color by")
    return color_by, explore_filter, x_axis, x_log, y_axis, y_log


@app.cell
def _(alt, bands, color_by, control_row, explore_filter, filtered, labels, mo, x_axis, x_log, y_axis, y_log):
    _subset = filtered(explore_filter.value)
    _x, _y = x_axis.value, y_axis.value
    _needed = list(dict.fromkeys([_x, _y]))
    _plot = _subset.dropna(subset=_needed)
    _missing = len(_subset) - len(_plot)
    if x_log.value:
        _plot = _plot[_plot[_x] > 0]
    if y_log.value:
        _plot = _plot[_plot[_y] > 0]
    _nonpositive = len(_subset) - _missing - len(_plot)
    _axes = mo.hstack([x_axis, y_axis, x_log, y_log, color_by], justify="start", align="center", wrap=True, gap=1)
    _info = mo.md(f"**{len(_plot):,} plotted / {len(_subset):,} matched.** {_missing:,} missing an axis value; {_nonpositive:,} nonpositive on a log axis.")
    _colorcol = {"Discovery method": "discoverymethod", "Star class": "Star class", "Distance band": "Distance band"}.get(color_by.value)
    if _plot.empty:
        _chart = mo.callout(mo.md("No plottable planets. Broaden the filters or switch to a linear scale."), kind="warn")
    else:
        _columns = list(dict.fromkeys(["pl_name", "hostname", "discoverymethod", "Star class", "Distance band", "sy_dist", _x, _y]))
        _tooltips = [alt.Tooltip("pl_name:N", title="Planet"), alt.Tooltip("hostname:N", title="Host"),
            alt.Tooltip("discoverymethod:N", title="Discovery"), alt.Tooltip("Star class:N")]
        _tooltips += [alt.Tooltip(f"{k}:Q", title=labels[k], format=".4~g") for k in dict.fromkeys([_x, _y, "sy_dist"])]
        _spec = alt.Chart(alt.InlineData(values=_plot[_columns].astype(object).where(_plot[_columns].notna(), None).to_dict("records"))).mark_circle(size=37, opacity=.54, clip=True).encode(
            x=alt.X(f"{_x}:Q", title=labels[_x], scale=alt.Scale(type="log" if x_log.value else "linear", zero=False)),
            y=alt.Y(f"{_y}:Q", title=labels[_y], scale=alt.Scale(type="log" if y_log.value else "linear", zero=False)),
            tooltip=_tooltips,
        )
        if _colorcol:
            _spec = _spec.encode(color=alt.Color(f"{_colorcol}:N", title=color_by.value,
                sort=bands if _colorcol == "Distance band" else "ascending", scale=alt.Scale(scheme="tableau20"),
                legend=alt.Legend(orient="bottom", columns=2, symbolLimit=12, labelLimit=145)))
        else:
            _spec = _spec.mark_circle(size=37, opacity=.54, color="#3972c7", clip=True)
        _chart = mo.ui.altair_chart(_spec.properties(width="container", height=355).configure_axis(gridOpacity=0.16), chart_selection=False, legend_selection=False)
    _provenance = []
    if {_x, _y} == {"pl_rade", "pl_bmasse"}:
        _provenance.append(mo.callout(mo.md(
            "**What makes the sharp mass–radius band?** It comes from values calculated by the "
            "[NASA Exoplanet Archive](https://exoplanetarchive.ipac.caltech.edu/docs/pscp_about.html) "
            "using a mass–radius formula when one of the two values was missing, not from independent "
            "measurements of both properties. The CSV does not flag which individual values were calculated."
        ), kind="info"))
    explore_view = mo.vstack([mo.md("## Relationships\nChoose two properties, then hover over a point to identify the planet. Empty filters include all categories."),
        control_row(explore_filter), _axes, *_provenance, _info, _chart])
    return (explore_view,)


@app.cell
def _(controls, fields, mo):
    group_a = controls("Transit")
    group_b = controls("Radial Velocity")
    comparison_metric = mo.ui.dropdown(fields, value="Planet mass (Earth masses)", label="Distribution")
    comparison_log = mo.ui.checkbox(value=True, label="Log scale")
    return comparison_log, comparison_metric, group_a, group_b


@app.cell
def _(alt, comparison_log, comparison_metric, control_row, fields, filtered, group_a, group_b, labels, mo, pd):
    _a, _b = filtered(group_a.value), filtered(group_b.value)
    _metric = comparison_metric.value
    _summaries, _plot_parts, _notes = [], [], []
    for _name, _group in [("A", _a), ("B", _b)]:
        _values = _group[_metric].dropna()
        _plot_values = _values[_values.gt(0)] if comparison_log.value else _values
        _plot_parts.append(pd.DataFrame({"Subset": _name, "Value": _plot_values}))
        _notes.append(f"{_name}: {len(_plot_values):,} plotted, {len(_group) - len(_values):,} missing, {len(_values) - len(_plot_values):,} excluded by scale")
    for _label, _column in fields.items():
        _row = {"Property": _label}
        for _name, _group in [("A", _a), ("B", _b)]:
            _v = _group[_column].dropna()
            _row[f"{_name} n"] = len(_v)
            _row[f"{_name} median [Q1, Q3]"] = (f"{_v.median():.4g} [{_v.quantile(.25):.4g}, {_v.quantile(.75):.4g}]" if len(_v) else "—")
        _summaries.append(_row)
    _plot = pd.concat(_plot_parts, ignore_index=True)
    _chart = mo.md("No values to plot for these filters and scale.")
    if not _plot.empty:
        _spec = alt.Chart(alt.InlineData(values=_plot.to_dict("records"))).mark_boxplot(size=34, extent="min-max").encode(
            x=alt.X("Value:Q", title=labels[_metric], scale=alt.Scale(type="log" if comparison_log.value else "linear", zero=False)),
            y=alt.Y("Subset:N", sort=["A", "B"], scale=alt.Scale(domain=["A", "B"])),
            color=alt.Color("Subset:N", legend=None, scale=alt.Scale(domain=["A", "B"], range=["#3972c7", "#e17c31"])),
        ).properties(width="container", height=150)
        _chart = mo.ui.altair_chart(_spec, chart_selection=False, legend_selection=False)
    compare_view = mo.vstack([mo.md("## Compare subsets\nSet the filters independently. Empty filters include all categories."),
        mo.hstack([mo.vstack([mo.md(f"### A: {len(_a):,} planets"), control_row(group_a)]),
                   mo.vstack([mo.md(f"### B: {len(_b):,} planets"), control_row(group_b)])], widths="equal", wrap=True, gap=2),
        mo.md(f"**Overlap:** {len(_a.index.intersection(_b.index)):,} planets appear in both subsets."),
        mo.hstack([comparison_metric, comparison_log], justify="start", align="center", wrap=True, gap=1),
        _chart, mo.md("; ".join(_notes) + ". Boxes span Q1 to Q3, with a median line and min–max whiskers."),
        mo.md("### Summary across properties\nThe table uses all available values, including zero, regardless of the chart scale."),
        mo.ui.table(pd.DataFrame(_summaries), selection=None, pagination=False)])
    return (compare_view,)


@app.cell
def _(mo):
    world_query = mo.ui.text(value="TRAPPIST-1", label="Planet or host name")
    world_multi = mo.ui.checkbox(label="Multi-planet systems only")
    return world_multi, world_query


@app.cell
def _(data, mo, world_multi, world_query):
    _query = (world_query.value or "").strip()
    _base = data[data["Catalog system size"].gt(1)] if world_multi.value else data
    _hits = _base[_base["pl_name"].str.contains(_query, case=False, regex=False) | _base["hostname"].str.contains(_query, case=False, regex=False)]
    _shown = _hits.sort_values("pl_name")["pl_name"].head(150).tolist()
    _exact = next((n for n in _shown if n.casefold() == _query.casefold()), None)
    world_pick = mo.ui.dropdown(_shown, value=_exact or (_shown[0] if _shown else None), label="Inspect planet", searchable=True)
    match_note = mo.md(f"**{len(_hits):,} matching planets.** Showing the first 150 by name; type a more specific name to narrow the list." if len(_hits) > 150 else f"**{len(_hits):,} matching planets.**")
    return match_note, world_pick


@app.cell
def _(alt, data, fields, match_note, mo, pd, world_multi, world_pick, world_query):
    _controls = mo.hstack([world_query, world_multi, world_pick], justify="start", align="center", wrap=True, gap=1)
    _body = mo.md("No planet selected. Try a different planet or host name.")
    if world_pick.value:
        _planet = data.loc[data["pl_name"].eq(world_pick.value)].iloc[0]
        _host = _planet["hostname"]
        _neighbors = data.loc[data["hostname"].eq(_host)].sort_values("pl_orbper")

        def _show(v):
            return "Not listed" if pd.isna(v) else (f"{v:.5g}" if isinstance(v, float) else str(v))

        _planet_facts = {**fields, "Discovery method": "discoverymethod", "Discovery year": "disc_year", "Facility": "disc_facility",
            "Semimajor axis (AU)": "pl_orbsmax", "Density (g/cm³)": "pl_dens", "Eccentricity": "pl_orbeccen"}
        _host_facts = {"Reported spectral type": "st_spectype", "Grouped class": "Star class", "Effective temperature (K)": "st_teff",
            "Stellar radius (solar radii)": "st_rad", "Stellar mass (solar masses)": "st_mass", "Metallicity (dex)": "st_met",
            "Catalog star count": "sy_snum", "Reported planet count": "sy_pnum"}
        _facts = mo.vstack([mo.vstack([mo.md("#### Planet properties"), mo.ui.table(pd.DataFrame({"Property": list(_planet_facts), "Value": [_show(_planet[k]) for k in _planet_facts.values()]}), selection=None, pagination=False)]),
            mo.vstack([mo.md("#### Host properties (selected planet row)"), mo.ui.table(pd.DataFrame({"Property": list(_host_facts), "Value": [_show(_planet[k]) for k in _host_facts.values()]}), selection=None, pagination=False)])], gap=1)
        _tab_cols = {"pl_name": "Planet", "pl_orbper": "Orbital period (days)", "pl_orbsmax": "Semimajor axis (AU)",
            "pl_bmasse": "Mass (Earth masses)", "pl_rade": "Radius (Earth radii)", "pl_insol": "Insolation (Earth fluxes)", "pl_eqt": "Equilibrium temperature (K)"}
        _chart_rows = _neighbors.loc[_neighbors["pl_orbper"].gt(0), ["pl_name", "pl_orbper"]].assign(
            Role=lambda d: d["pl_name"].eq(world_pick.value).map({True: "Selected", False: "Other planet"}))
        _orbit = mo.md("No positive orbital periods listed.")
        if len(_chart_rows):
            _spec = alt.Chart(_chart_rows).mark_circle(size=130).encode(
                x=alt.X("pl_orbper:Q", title="Orbital period (days, log scale)", scale=alt.Scale(type="log")),
                y=alt.Y("pl_name:N", title=None, sort=alt.EncodingSortField(field="pl_orbper", order="ascending")),
                color=alt.Color("Role:N", legend=None, scale=alt.Scale(domain=["Selected", "Other planet"], range=["#e17c31", "#3972c7"])),
                tooltip=[alt.Tooltip("pl_name:N", title="Planet"), alt.Tooltip("pl_orbper:Q", title="Period (days)", format=".5~g"), "Role:N"],
            ).properties(width="container", height=max(65, 26*len(_chart_rows)))
            _orbit = mo.ui.altair_chart(_spec, chart_selection=False, legend_selection=False)
        _body = mo.vstack([mo.md(f"### {world_pick.value}\nHost: **{_host}**"), _facts,
            mo.md(f"### {_host} system\n**{len(_neighbors)} planets in this file.** Orange marks the selected world. The chart compares periods, not orbit shapes or positions."),
            _orbit, mo.ui.table(_neighbors[list(_tab_cols)].rename(columns=_tab_cols), selection=None, pagination=False)])
    inspect_view = mo.vstack([mo.md("## Inspect a world or system\nSearch by planet or host name. The full system is shown from the catalog, independently of filters in the other tabs."), _controls, match_note, _body])
    return (inspect_view,)


@app.cell
def _(compare_view, explore_view, inspect_view, intro, mo):
    mo.vstack([intro, mo.ui.tabs({"Relationships": explore_view, "Compare": compare_view, "Systems": inspect_view}),
        mo.accordion({"Data and interpretation": mo.md("""
- **Source:** `exoplanets.csv`, one row per planet. Systems are grouped by exact host name. The number of rows per host can differ from the reported planet count.
- **Host class:** first letter of the reported spectral type, after trimming and converting to uppercase. Non-OBAFGKM entries are **Other**; blank values are **Unknown**. Classes are not inferred from temperature, and do not distinguish luminosity classes.
- **Distance:** catalog distance in parsecs. Unknown distances are kept unless filtered out or used as an axis. The distance bands are fixed, not quantiles.
- **Measurements:** mass is the catalog's `pl_bmasse` (best available mass); this file does not identify the measurement or estimation method per value. Blank values are not imputed. Equilibrium temperature is not surface temperature or a habitability verdict.
- **Interpretation:** discovery methods target and detect different planets. Distributions describe this catalog, not occurrence rates. Planets sharing a host are not independent observations.
""")})])
    return


if __name__ == "__main__":
    app.run()
