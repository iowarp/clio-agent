# /// script
# requires-python = ">=3.11"
# dependencies = ["marimo>=0.21.1", "numpy", "scipy", "altair"]
# ///

import marimo

__generated_with = "0.26.1"
app = marimo.App(width="medium", app_title="Oscillator decay")


@app.cell
def _():
    import csv
    from pathlib import Path

    import altair as alt
    import marimo as mo
    import numpy as np
    from scipy.optimize import curve_fit

    return Path, alt, csv, curve_fit, mo, np


@app.cell
def _(Path, csv, mo, np):
    source = Path(__file__).resolve().with_name("oscillator.csv")
    groups = {}
    try:
        with source.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                d, t, y = (float(row[key]) for key in ("damping", "time_s", "amplitude"))
                if not np.isfinite([d, t, y]).all():
                    raise ValueError("Every reading must be finite.")
                groups.setdefault(d, []).append((t, y))
    except (OSError, KeyError, TypeError, ValueError) as exc:
        mo.stop(True, mo.md(f"**Could not read oscillator.csv.** {exc}"))
    mo.stop(not groups, mo.md("**oscillator.csv contains no readings.**"))
    return (groups,)


@app.cell
def _(groups, mo):
    choices = {str(d): d for d in sorted(groups)}
    damping = mo.ui.dropdown(choices, value=next(iter(choices)), label="Damping", full_width=True)
    mo.sidebar([mo.md("## Fitted decay"), damping, mo.md("Choose a recorded setting to refit its amplitude trace.")])
    return (damping,)


@app.cell
def _(curve_fit, np):
    def fit_trace(readings):
        time, amplitude = np.asarray(sorted(readings), dtype=float).T
        if len(np.unique(time)) < 3 or np.ptp(amplitude) <= 0:
            raise ValueError("The offset fit needs varying amplitudes at three or more distinct times.")
        origin = float(time[0])
        initial_offset = float(np.median(amplitude[-max(1, len(time) // 10):]))

        def model(t, scale, rate, offset):
            return offset + scale * np.exp(-rate * (t - origin))

        (scale, rate, offset), _ = curve_fit(
            model, time, amplitude,
            p0=(np.ptp(amplitude), 1 / np.ptp(time), initial_offset),
            bounds=([0, 0, -np.inf], [np.inf, np.inf, np.inf]), max_nfev=5000,
        )
        fitted = model(time, scale, rate, offset)
        sse = np.sum((amplitude - fitted) ** 2)
        sst = np.sum((amplitude - np.mean(amplitude)) ** 2)
        return {
            "time": time, "amplitude": amplitude, "fitted": fitted,
            "scale": float(scale), "rate": float(rate), "offset": float(offset),
            "rmse": float(np.sqrt(sse / len(time))), "r2": float(1 - sse / sst),
        }

    return (fit_trace,)


@app.cell
def _(damping, fit_trace, groups, mo):
    selected = damping.value
    try:
        fit = fit_trace(groups[selected])
    except (RuntimeError, ValueError) as exc:
        mo.stop(True, mo.md(f"**Could not fit damping {selected}.** {exc}"))
    return fit, selected


@app.cell
def _(alt, fit, mo, selected):
    rows = [
        {"time_s": float(t), "amplitude": float(value), "series": series}
        for series, values in (("Measured", fit["amplitude"]), ("Exponential fit", fit["fitted"]))
        for t, value in zip(fit["time"], values)
    ]
    base = alt.Chart(alt.Data(values=rows)).encode(
        x=alt.X("time_s:Q", title="Time (s)"),
        y=alt.Y("amplitude:Q", title="Amplitude"),
        color=alt.Color(
            "series:N", title=None,
            scale=alt.Scale(domain=["Measured", "Exponential fit"], range=["#5689ae", "#e2643b"]),
            legend=alt.Legend(orient="top", columns=2),
        ),
        tooltip=[alt.Tooltip("series:N", title="Series"), alt.Tooltip("time_s:Q", title="Time (s)", format=".1f"), alt.Tooltip("amplitude:Q", title="Amplitude", format=".4f")],
    )
    chart = (
        base.transform_filter(alt.datum.series == "Measured").mark_circle(size=23, opacity=0.68)
        + base.transform_filter(alt.datum.series == "Exponential fit").mark_line(strokeWidth=2.5)
    ).properties(width="container", height=305)
    r2 = "—" if fit["r2"] is None else f"{fit['r2']:.3f}"
    mo.vstack([
        mo.md("# Oscillator decay\nCompare measured amplitudes with an exponential fit that includes a constant offset."),
        mo.md(f"### Fitted decay  \n**{fit['rate']:.4f} s⁻¹** at damping **{selected}**\n\n"
              f"**Fitted offset:** {fit['offset']:.4f} (amplitude units).\n\nComputed now from {len(fit['time'])} readings in `oscillator.csv`."),
        chart,
        mo.md(f"**Fit quality:** RMSE {fit['rmse']:.4f} (amplitude units), R² {r2}.  \n"
              "Least squares in amplitude: A(t) = C + B exp[−k(t − t₀)], where C is the fitted baseline and t₀ is the first recorded time."),
    ], gap=0.4)


if __name__ == "__main__":
    app.run()
