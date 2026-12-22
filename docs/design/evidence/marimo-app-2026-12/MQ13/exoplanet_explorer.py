# /// script
# requires-python = ">=3.11"
# dependencies = ["marimo>=0.21.1", "pandas>=2.2", "altair>=5.5,<7"]
# ///
import marimo

__generated_with = "0.26.1"
app = marimo.App(width="medium", app_title="Exoplanet Explorer")


@app.cell
def _():
    from pathlib import Path
    import re
    import altair as alt
    import marimo as mo
    import numpy as np
    import pandas as pd

    _ = alt.data_transformers.disable_max_rows()
    return Path, alt, mo, np, pd, re


@app.cell
def _(Path, np, pd, re):
    metrics = {
        "Mass (Earth masses)": "pl_bmasse",
        "Radius (Earth radii)": "pl_rade",
        "Orbital period (days)": "pl_orbper",
        "Insolation (Earth fluxes)": "pl_insol",
        "Equilibrium temperature (K)": "pl_eqt",
        "Distance (pc)": "sy_dist",
    }
    labels = {v: k for k, v in metrics.items()} | {
        "pl_name": "Planet", "hostname": "Host", "discoverymethod": "Discovery method",
        "star_class": "Reported host class", "distance_band": "Distance band",
        "st_spectype": "Spectral type (as reported)", "st_teff": "Stellar effective temperature (K)",
        "disc_year": "Discovery year", "disc_facility": "Discovery facility",
        "sy_pnum": "Reported planets in system", "sy_snum": "Reported stars in system",
        "st_rad": "Stellar radius (solar radii)", "st_mass": "Stellar mass (solar masses)",
        "st_met": "Stellar metallicity [Fe/H] (dex)", "pl_orbsmax": "Semi-major axis (AU)",
        "pl_orbeccen": "Orbital eccentricity", "pl_dens": "Density (g/cm³)",
    }
    catalog = pd.read_csv(Path(__file__).resolve().with_name("exoplanets.csv"))
    for _col in set(labels) - {"pl_name", "hostname", "discoverymethod", "star_class", "distance_band", "st_spectype", "disc_facility"}:
        catalog[_col] = pd.to_numeric(catalog[_col], errors="coerce").replace([np.inf, -np.inf], np.nan)

    def host_class(raw):
        if pd.isna(raw) or not str(raw).strip():
            return "Unreported"
        text = str(raw).strip().upper()
        if text.startswith(("WD", "DA", "DB", "DC", "DO", "DQ", "DZ")):
            return "White dwarf"
        match = re.match(r"^(?:SD\s*)?([OBAFGKMLTY])(?=\d|\s|$)", text)
        return match[1] if match else "Other"

    catalog["star_class"] = catalog["st_spectype"].map(host_class)
    bands = ["<25 pc", "25–<100 pc", "100–<500 pc", "500+ pc", "Unreported"]
    catalog["distance_band"] = pd.cut(catalog["sy_dist"], [-np.inf, 25, 100, 500, np.inf], labels=bands[:-1], right=False).astype("object").fillna("Unreported")
    methods = catalog["discoverymethod"].value_counts().index.tolist()
    stars = [s for s in [*"OBAFGKMLTY", "White dwarf", "Other", "Unreported"] if s in set(catalog["star_class"])]
    colors = ["#2563eb", "#b45309", "#0f766e", "#9333ea", "#db2777", "#6d5811", "#397c19", "#c2410c", "#0284a8", "#5a4996", "#a22e3b", "#586674", "#878fa0"]

    def table_rows(frame, columns):
        return frame[columns].rename(columns=labels)

    def subset(frame, ms, ss, ds):
        return frame.loc[
            (frame["discoverymethod"].isin(ms) if ms else True)
            & (frame["star_class"].isin(ss) if ss else True)
            & (frame["distance_band"].isin(ds) if ds else True)
            & frame["pl_name"].notna()
        ]

    return bands, catalog, colors, labels, methods, metrics, stars, subset, table_rows


@app.cell
def _(bands, catalog, methods, metrics, mo, stars):
    x_axis = mo.ui.dropdown(metrics, value="Radius (Earth radii)", label="X axis")
    y_axis = mo.ui.dropdown(metrics, value="Mass (Earth masses)", label="Y axis")
    x_log = mo.ui.checkbox(value=True, label="Log X")
    y_log = mo.ui.checkbox(value=True, label="Log Y")
    hue = mo.ui.dropdown({"Discovery method": "discoverymethod", "Host class": "star_class", "Distance band": "distance_band"}, value="Discovery method", label="Color by")
    f_method = mo.ui.multiselect(methods, label="Discovery methods")
    f_star = mo.ui.multiselect(stars, label="Host classes")
    f_band = mo.ui.multiselect(bands, label="Distance bands")

    def cohort_controls(name, default):
        return mo.ui.dictionary({
            "methods": mo.ui.multiselect(methods, value=[default], label=f"{name}: methods"),
            "stars": mo.ui.multiselect(stars, label=f"{name}: host classes"),
            "bands": mo.ui.multiselect(bands, label=f"{name}: distance bands"),
        })

    cohort_a = cohort_controls("A", "Transit")
    cohort_b = cohort_controls("B", "Radial Velocity")
    compare_metric = mo.ui.dropdown(metrics, value="Mass (Earth masses)", label="Distribution variable")
    compare_log = mo.ui.checkbox(value=True, label="Log scale")
    planet_picker = mo.ui.dropdown(sorted(catalog["pl_name"].unique()), value="TRAPPIST-1 e", searchable=True, label="Find a planet")
    system_picker = mo.ui.dropdown(sorted(catalog["hostname"].unique()), value="TRAPPIST-1", searchable=True, label="Find a host system")
    multi_only = mo.ui.checkbox(value=True, label="Only hosts with 2+ planets listed")
    return cohort_a, cohort_b, compare_log, compare_metric, f_band, f_method, f_star, hue, multi_only, planet_picker, system_picker, x_axis, x_log, y_axis, y_log


@app.cell
def _(alt, bands, catalog, colors, f_band, f_method, f_star, hue, labels, methods, mo, stars, subset, x_axis, x_log, y_axis, y_log):
    filtered = subset(catalog, f_method.value, f_star.value, f_band.value)
    _x, _y, _group = x_axis.value, y_axis.value, hue.value
    _present = filtered.dropna(subset=[_x, _y])
    plotted = _present.loc[((_present[_x] > 0) if x_log.value else True) & ((_present[_y] > 0) if y_log.value else True) & _present["pl_name"].notna()]
    _controls = mo.vstack([mo.hstack([f_method, f_star, f_band], wrap=True), mo.hstack([x_axis, y_axis, hue], wrap=True), mo.hstack([x_log, y_log], justify="start", gap=1)])
    _caption = mo.md(f"**{len(plotted):,} plotted / {len(filtered):,} matching planets.** Missing either axis: {len(filtered)-len(_present):,}; nonpositive on a log axis: {len(_present)-len(plotted):,}. Hover for details or drag a rectangle to narrow the table below.")
    scatter = None
    if len(plotted):
        _domain = {"discoverymethod": methods, "star_class": stars, "distance_band": bands}[_group]
        _cols = list(dict.fromkeys(["pl_name", "hostname", "discoverymethod", "star_class", "sy_dist", _x, _y, _group]))
        _brush = alt.selection_interval(name="region", clear="dblclick")
        _spec = alt.Chart(plotted[_cols]).mark_circle(size=29).encode(
            x=alt.X(_x, title=labels[_x], scale=alt.Scale(type="log" if x_log.value else "linear", zero=False)),
            y=alt.Y(_y, title=labels[_y], scale=alt.Scale(type="log" if y_log.value else "linear", zero=False)),
            color=alt.Color(_group, title=labels[_group], scale=alt.Scale(domain=_domain, range=colors[:len(_domain)]), legend=None),
            opacity=alt.condition(_brush, alt.value(0.62), alt.value(0.12)),
            tooltip=[alt.Tooltip(c, title=labels[c], format=".4~g") if c.startswith("pl_") and c != "pl_name" or c == "sy_dist" else alt.Tooltip(c, title=labels[c]) for c in _cols],
        ).add_params(_brush).properties(width="container", height=355)
        scatter = mo.ui.altair_chart(_spec, chart_selection=["region"], legend_selection=False)
        _legend = mo.md(" **|** ".join(f'<span style="color:{c}">●</span> {g}' for g, c in zip(_domain, colors) if g in set(plotted[_group])))
        explore_top = mo.vstack([_controls, _caption, _legend, scatter])
    else:
        explore_top = mo.vstack([_controls, _caption, mo.callout(mo.md("No points to plot. Clear a filter or switch an axis to linear."), kind="warn")])
    return explore_top, filtered, plotted, scatter


@app.cell
def _(explore_top, filtered, mo, plotted, scatter, table_rows):
    _selection = None if scatter is None else scatter.value
    _brushed = bool(scatter is not None and scatter.selections.get("region"))
    _rows = plotted.loc[plotted["pl_name"].isin(_selection["pl_name"])] if _brushed and _selection is not None and "pl_name" in _selection else (plotted.iloc[:0] if _brushed else filtered)
    _cols = ["pl_name", "hostname", "discoverymethod", "star_class", "sy_dist", "pl_bmasse", "pl_rade", "pl_orbper", "pl_insol", "pl_eqt"]
    explore_view = mo.vstack([explore_top, mo.md(f"### {'Brushed planets' if _brushed else 'Matching catalog rows'} ({len(_rows):,})\nDouble-click the plot to clear a brush. When unbrushed, this table includes rows omitted from the plot."), mo.ui.table(table_rows(_rows, _cols), selection=None, page_size=10)])
    return (explore_view,)


@app.cell
def _(alt, catalog, cohort_a, cohort_b, compare_log, compare_metric, labels, mo, pd, subset):
    _a, _b = cohort_a.value, cohort_b.value
    _frames = {"A": subset(catalog, _a["methods"], _a["stars"], _a["bands"]), "B": subset(catalog, _b["methods"], _b["stars"], _b["bands"])}
    _details, _ecdfs = [], []
    _v = compare_metric.value
    for _name, _frame in _frames.items():
        _raw = _frame[_v].dropna()
        _vals = _raw[_raw.gt(0)] if compare_log.value else _raw
        _q = _vals.quantile([.25, .5, .75]) if len(_vals) else pd.Series([float("nan")]*3, index=[.25, .5, .75])
        _details.append({"Cohort": _name, "Planets matched": len(_frame), "In distribution": len(_vals), "Missing": len(_frame)-len(_raw), "Nonpositive omitted": len(_raw)-len(_vals), "25th percentile": _q[.25], "Median": _q[.5], "75th percentile": _q[.75]})
        if len(_vals):
            _freq = _vals.value_counts().sort_index()
            _ecdfs.append(pd.DataFrame({"value": _freq.index, "fraction": _freq.cumsum().to_numpy()/len(_vals), "Cohort": _name}))
    _overlap = len(set(_frames["A"]["pl_name"]) & set(_frames["B"]["pl_name"]))
    _chart = mo.md("No eligible values in either cohort. Try broader filters or linear scale.")
    if _ecdfs:
        _base = alt.Chart(pd.concat(_ecdfs, ignore_index=True)).encode(
            x=alt.X("value:Q", title=labels[_v], scale=alt.Scale(type="log" if compare_log.value else "linear", zero=False)),
            y=alt.Y("fraction:Q", title="Share at or below value", axis=alt.Axis(format="%"), scale=alt.Scale(domain=[0, 1])),
            color=alt.Color("Cohort:N", scale=alt.Scale(domain=["A", "B"], range=["#2563eb", "#b45309"]), legend=alt.Legend(orient="top")),
            tooltip=["Cohort:N", alt.Tooltip("value:Q", title=labels[_v], format=".4~g"), alt.Tooltip("fraction:Q", title="Share at or below", format=".1%")],
        )
        _chart = mo.ui.altair_chart((_base.mark_line(interpolate="step-after") + _base.mark_point(size=12, opacity=.2)).properties(width="container", height=280), chart_selection=False, legend_selection=False)
    compare_view = mo.vstack([
        mo.md("### Compare two cohorts\nSet the cohorts independently. An empty filter means all values; the cohorts can overlap."),
        mo.hstack(list(cohort_a.elements.values()), wrap=True), mo.hstack(list(cohort_b.elements.values()), wrap=True),
        mo.hstack([compare_metric, compare_log], wrap=True),
        mo.md(f"**{_overlap:,} planets match both cohorts.** Each curve is normalized to its own plotted count. Quantiles use the same eligible values as the curves."),
        _chart, mo.ui.table(pd.DataFrame(_details).round(4), selection=None),
    ])
    return (compare_view,)


@app.cell
def _(alt, catalog, labels, mo, multi_only, planet_picker, system_picker, table_rows):
    _row = catalog.loc[catalog["pl_name"].eq(planet_picker.value)].iloc[0]
    _fields = ["hostname", "discoverymethod", "disc_year", "disc_facility", "sy_dist", "pl_bmasse", "pl_rade", "pl_orbper", "pl_insol", "pl_eqt", "pl_orbsmax", "pl_orbeccen", "pl_dens", "star_class", "st_spectype", "st_teff", "st_rad", "st_mass", "st_met", "sy_snum", "sy_pnum"]
    _record = table_rows(_row[_fields].to_frame().T, _fields).T.reset_index()
    _record.columns = ["Property", "Catalog value"]
    _record["Catalog value"] = _record["Catalog value"].fillna("Unreported").astype(str)
    _siblings = catalog.loc[catalog["hostname"].eq(_row["hostname"])].sort_values("pl_orbper")
    _cols = ["pl_name", "pl_orbper", "pl_rade", "pl_bmasse", "pl_insol", "pl_eqt", "discoverymethod"]
    planet_view = mo.vstack([planet_picker, mo.md(f"### {_row['pl_name']}\nHost: **{_row['hostname']}**. {len(_siblings)} planet(s) from this host appear in the CSV."), mo.ui.table(_record, selection=None, pagination=False), mo.md("### Same host, ordered by period"), mo.ui.table(table_rows(_siblings, _cols), selection=None)])

    _system = catalog.loc[catalog["hostname"].eq(system_picker.value)].sort_values("pl_orbper")
    _host_counts = catalog["hostname"].value_counts()
    _index = catalog.groupby("hostname", as_index=False).agg(Listed=("pl_name", "size"), Reported=("sy_pnum", "max"), Distance_pc=("sy_dist", "median"))
    if multi_only.value:
        _index = _index.loc[_index["Listed"].gt(1)]
    _index = _index.sort_values(["Listed", "hostname"], ascending=[False, True]).rename(columns={"hostname": "Host", "Listed": "Planets in CSV", "Reported": "Reported planet count (max)", "Distance_pc": "Distance (pc, median)"})
    _reported = ", ".join(str(int(v)) for v in sorted(_system["sy_pnum"].dropna().unique())) or "unreported"
    _stellar = ", ".join(sorted(_system["st_spectype"].dropna().unique())) or "unreported"
    _orbit = _system.loc[_system["pl_orbper"].gt(0) & _system["pl_rade"].gt(0)]
    _orbit_view = mo.md("No positive period–radius pairs in the selected system.")
    if len(_orbit):
        _orbit_view = mo.ui.altair_chart(alt.Chart(_orbit[_cols]).mark_circle(size=105, color="#2563eb").encode(
            x=alt.X("pl_orbper:Q", title="Orbital period (days, log)", scale=alt.Scale(type="log")),
            y=alt.Y("pl_rade:Q", title=labels["pl_rade"], scale=alt.Scale(zero=False)),
            tooltip=[alt.Tooltip(c, title=labels[c]) for c in _cols],
        ).properties(width="container", height=245), chart_selection=False, legend_selection=False)
    systems_view = mo.vstack([
        system_picker, mo.md(f"### {system_picker.value}\n**{len(_system)} planets in this CSV**; reported system planet count: **{_reported}**. Reported stellar spectral type: **{_stellar}**.\n\n{len(_orbit)} planet(s) plotted; period is a proxy for orbital ordering, not a spatial map."),
        _orbit_view, mo.ui.table(table_rows(_system, _cols), selection=None),
        mo.md("### Host directory\nUse the host picker above to open a system. Directory filters do not change the selected system."), multi_only,
        mo.md(f"{len(_index):,} hosts in the directory; {int(_host_counts.gt(1).sum()):,} hosts have multiple planets listed in the full CSV."),
        mo.ui.table(_index, selection=None, page_size=10),
    ])
    return planet_view, systems_view


@app.cell
def _(catalog, compare_view, explore_view, mo, planet_view, systems_view):
    mo.vstack([
        mo.md("# Exoplanet Explorer\nExplore planet properties, compare catalog subsets, and inspect worlds and their neighbors."),
        mo.hstack([
            mo.stat(value=f"{len(catalog):,}", label="Planets", caption="Rows in exoplanets.csv"),
            mo.stat(value=f"{catalog['hostname'].nunique():,}", label="Hosts", caption="Distinct host names in CSV"),
            mo.stat(value=str(catalog['discoverymethod'].nunique()), label="Discovery methods", caption="Distinct methods in CSV"),
        ], wrap=True),
        mo.ui.tabs({"Explore": explore_view, "Compare": compare_view, "Planets": planet_view, "Systems": systems_view}),
        mo.accordion({"Data and interpretation": mo.md(f"""
**Source:** `exoplanets.csv`, loaded next to the app. One row per planet in this file. `pl_bmasse` is the catalog's mass field; the CSV does not distinguish mass provenance or include per-value uncertainties.

**Host classes:** Taken from the leading spectral class (including subdwarf prefixes); white dwarfs and other types are separate. {int(catalog['star_class'].eq('Unreported').sum()):,} planet rows have no reported type; no class is inferred from stellar temperature. Distance bands are in parsecs and retain an Unreported group.

**Interpretation:** Comparisons describe this catalog, not occurrence rates. Discovery methods have different selection effects, planets sharing a host are not independent, and missing values can shift the displayed distributions. Equilibrium temperature is not measured surface temperature. Zero insolation remains in linear views; log views exclude it and report the exclusion. Reported system counts may differ from the number of rows in this file.
""")}),
    ])
    return


if __name__ == "__main__":
    app.run()
