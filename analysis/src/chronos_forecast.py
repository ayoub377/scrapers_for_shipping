"""Zero-shot Chronos-3 forecast of the Shanghai-Rotterdam WCI, with a rolling-origin backtest.

Run:  cd analysis && uv run python src/chronos_forecast.py [--model amazon/chronos-3-large]
      [--sktime-model amazon/chronos-bolt-small]
      [--compare data/processed/arima_backtest.csv data/processed/chronos-bolt-small_backtest.csv]

--compare takes one or more backtest CSVs from other models (columns origin, h, date, median,
optionally q10, q90) and scores them next to Chronos-3 and the naive baseline on the same forecasts.
If a file named arima*.csv does not exist, an ARIMA backtest on the same origins is run and saved there first.
All backtests use sktime's ExpandingWindowSplitter (make_splitter), so origins and horizons match by construction.
--sktime-model runs a rolling evaluation with sktime's ChronosForecaster (T5 or Bolt checkpoints only; it cannot
load Chronos-3) on the same origins, using sktime's ExpandingWindowSplitter, and saves data/processed/<model>_backtest.csv.
sktime's wrapper rejects NaN, so its context has the holiday weeks linearly interpolated.
ARIMA order is picked by AIC at each origin from d=1, p,q in 0..2 (SARIMAX handles the NaN weeks).

Uses chronos-forecasting directly (sktime's ChronosForecaster cannot load Chronos-3).
Input: data/processed/wci_routes_weekly.csv (run preprocess.py first).
Holiday weeks stay NaN in the context; Chronos treats NaN as missing.
Scoring skips weeks that were interpolated or not published.
"""

import argparse
import itertools
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from chronos import Chronos3Pipeline
from statsmodels.tsa.statespace.sarimax import SARIMAX

ROOT = Path(__file__).resolve().parents[2]
IN = ROOT / "data" / "processed" / "wci_routes_weekly.csv"
OUT = ROOT / "data" / "processed" / "chronos3_backtest.csv"
TARGET = "shanghai_rotterdam"


def forecast(pipeline, series, horizon, covariates=None):
    """Quantile forecast. covariates: optional DataFrame (same weekly index) of PAST covariates, columns beyond the target.

    Only rows up to the last date of `series` are passed, so nothing after the origin can leak in.
    """
    ctx = series.rename("target").to_frame()
    if covariates is not None:
        ctx = ctx.join(covariates.reindex(ctx.index))
    ctx = ctx.reset_index()
    ctx.insert(0, "id", TARGET)
    pred = pipeline.predict_df(
        ctx, prediction_length=horizon, quantile_levels=[0.1, 0.5, 0.9],
        id_column="id", timestamp_column="date", target="target",
    )
    return pred.set_index("date")[["0.1", "0.5", "0.9"]]


def make_splitter(n, horizon, origins):
    """sktime ExpandingWindowSplitter giving `origins` weekly origins whose last test window ends at the series end.

    Fold i trains on y[:initial + i] and tests on the next `horizon` weeks. Every model uses this one splitter.
    """
    from sktime.split import ExpandingWindowSplitter

    return ExpandingWindowSplitter(initial_window=n - horizon - origins + 1, step_length=1,
                                   fh=list(range(1, horizon + 1)))


def chronos_backtest(pipeline, y, scored, horizon, origins, covariates=None):
    """Rolling-origin Chronos backtest on sktime's ExpandingWindowSplitter (context = history up to the origin).

    y: weekly series (NaN = unpublished week). scored: bool Series, True for genuinely observed weeks.
    covariates: optional DataFrame of past covariates indexed like y (see forecast()).
    Returns columns origin, h, date, q10, median, q90, naive, actual, scored.
    """
    rows = []
    for train, _ in make_splitter(len(y), horizon, origins).split(y):
        ctx = y.iloc[train]
        q = forecast(pipeline, ctx, horizon, covariates)
        naive = ctx.dropna().iloc[-1]
        for h, (t, r) in enumerate(q.iterrows(), start=1):
            rows.append({"origin": ctx.index[-1], "h": h, "date": t, "q10": r["0.1"], "median": r["0.5"],
                         "q90": r["0.9"], "naive": naive, "actual": y.get(t, np.nan),
                         "scored": bool(scored.get(t, False))})
    return pd.DataFrame(rows)


def fit_arima(y):
    best = None
    for p, q in itertools.product(range(3), range(3)):
        try:
            r = SARIMAX(y, order=(p, 1, q), enforce_stationarity=False, enforce_invertibility=False).fit(disp=False)
        except Exception:
            continue
        if best is None or r.aic < best[0].aic:
            best = (r, (p, 1, q))
    return best


def arima_backtest(y, horizon, origins):
    """ARIMA forecasts on the same sktime splitter folds as the Chronos backtest (order re-picked by AIC per fold)."""
    rows = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for train, test in make_splitter(len(y), horizon, origins).split(y):
            ctx = y.iloc[train]
            res, order = fit_arima(ctx)
            fc = res.get_forecast(horizon)
            ci = fc.conf_int(alpha=0.2)
            for h in range(1, horizon + 1):
                rows.append({"origin": ctx.index[-1], "h": h, "date": y.index[test[h - 1]],
                             "median": fc.predicted_mean.iloc[h - 1], "q10": ci.iloc[h - 1, 0],
                             "q90": ci.iloc[h - 1, 1], "order": str(order)})
    return pd.DataFrame(rows)


def sktime_backtest(y, chronos_res, model, device):
    """Rolling evaluation with sktime: one fit per origin, same origins and horizon as Chronos-3."""
    from sktime.forecasting.chronos import ChronosForecaster

    horizon = int(chronos_res.h.max())
    origins = sorted(chronos_res.origin.unique())
    yi = y.interpolate(limit_area="inside")
    cv = make_splitter(len(yi), horizon, len(origins))
    forecaster = ChronosForecaster(model, config={"device_map": device})
    rows = []
    for train, test in cv.split(yi):
        origin = yi.index[train[-1]]
        if origin not in origins:
            continue
        forecaster.fit(yi.iloc[train])
        pred = forecaster.predict(fh=list(range(1, horizon + 1)))
        for h, (t, v) in enumerate(pred.items(), start=1):
            rows.append({"origin": origin, "h": h, "date": t, "median": float(v)})
    return pd.DataFrame(rows)


def report(res, others, horizon):
    s = res[res.scored & res.actual.notna()]
    names = ["chronos", *others]
    cols = ["median" if n == "chronos" else f"{n}_median" for n in names] + ["naive"]
    print(f"{s.origin.nunique()} origins, horizon {horizon}, {len(s)} scored forecasts")
    print("h | MAE " + " / ".join(names + ["naive"]) + " | 80% coverage " + " / ".join(names))
    for h, g in s.groupby("h"):
        mae = [(g[c] - g.actual).abs().mean() for c in cols]
        cov = []
        for n in names:
            lo, hi = ("q10", "q90") if n == "chronos" else (f"{n}_q10", f"{n}_q90")
            cov.append(f"{((g.actual >= g[lo]) & (g.actual <= g[hi])).mean():.0%}" if lo in g else "n/a")
        print(f"{h} | " + " / ".join(f"{m:.1f}" for m in mae) + " | " + " / ".join(cov))
    print("overall MAE: " + "  ".join(f"{n} {(s[c] - s.actual).abs().mean():.1f}" for n, c in zip([*names, "naive"], cols)))
    for n in others:
        w = ((s["median"] - s.actual).abs() < (s[f"{n}_median"] - s.actual).abs()).mean()
        print(f"chronos closer than {n} on {w:.0%} of forecasts")
