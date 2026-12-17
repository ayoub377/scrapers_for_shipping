"""Zero-shot Chronos-3 forecast of the Shanghai-Rotterdam WCI, with a rolling-origin backtest.

Run:  cd analysis && uv run python src/chronos_forecast.py [--model amazon/chronos-3-large]
      [--sktime-model amazon/chronos-bolt-small]
      [--compare data/processed/arima_backtest.csv data/processed/chronos-bolt-small_backtest.csv]

--compare takes one or more backtest CSVs from other models (columns origin, h, date, median,
optionally q10, q90) and scores them next to Chronos-3 and the naive baseline on the same forecasts.
If a file named arima*.csv does not exist, an ARIMA backtest on the same origins is run and saved there first.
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


def forecast(pipeline, series, horizon):
    ctx = series.rename("target").reset_index()
    ctx.insert(0, "id", TARGET)
    pred = pipeline.predict_df(
        ctx, prediction_length=horizon, quantile_levels=[0.1, 0.5, 0.9],
        id_column="id", timestamp_column="date", target="target",
    )
    return pred.set_index("date")[["0.1", "0.5", "0.9"]]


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


def arima_backtest(y, chronos_res):
    """ARIMA forecasts for every (origin, horizon) in the Chronos backtest."""
    rows = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for origin, g in chronos_res.groupby("origin"):
            res, order = fit_arima(y.loc[:origin])
            fc = res.get_forecast(len(g))
            ci = fc.conf_int(alpha=0.2)
            for i, (_, r) in enumerate(g.iterrows()):
                rows.append({"origin": origin, "h": r.h, "date": r.date, "median": fc.predicted_mean.iloc[i],
                             "q10": ci.iloc[i, 0], "q90": ci.iloc[i, 1], "order": str(order)})
    return pd.DataFrame(rows)


def sktime_backtest(y, chronos_res, model, device):
    """Rolling evaluation with sktime: one fit per origin, same origins and horizon as Chronos-3."""
    from sktime.forecasting.chronos import ChronosForecaster
    from sktime.split import ExpandingWindowSplitter

    horizon = int(chronos_res.h.max())
    origins = sorted(chronos_res.origin.unique())
    yi = y.interpolate(limit_area="inside")
    cv = ExpandingWindowSplitter(initial_window=yi.index.get_loc(origins[0]) + 1, step_length=1,
                                 fh=list(range(1, horizon + 1)))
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="amazon/chronos-3-large")
    ap.add_argument("--horizon", type=int, default=4)
    ap.add_argument("--origins", type=int, default=52, help="number of weekly forecast origins")
    ap.add_argument("--compare", type=Path, nargs="+", default=[],
                    help="backtest CSV(s) of other models (an arima*.csv that is missing is created)")
    ap.add_argument("--sktime-model", help="e.g. amazon/chronos-bolt-small: rolling evaluation via sktime")
    a = ap.parse_args()

    d = pd.read_csv(IN, parse_dates=["date"]).set_index("date")
    y = d[TARGET]
    scored = ~(d.shanghai_rotterdam_filled | d.week_missing)  # only genuinely observed weeks

    device = "cuda" if torch.cuda.is_available() else "cpu"
    pipe = Chronos3Pipeline.from_pretrained(a.model, device_map=device)

    rows = []
    last = len(y) - a.horizon
    for end in range(last - a.origins + 1, last + 1):  # context = y[:end]
        q = forecast(pipe, y.iloc[:end], a.horizon)
        naive = y.iloc[:end].dropna().iloc[-1]
        for h, (t, r) in enumerate(q.iterrows(), start=1):
            rows.append({"origin": y.index[end - 1], "h": h, "date": t, "q10": r["0.1"], "median": r["0.5"],
                         "q90": r["0.9"], "naive": naive, "actual": y.get(t, np.nan), "scored": bool(scored.get(t, False))})
    res = pd.DataFrame(rows)
    res.to_csv(OUT, index=False)
    print(f"{a.model} on {device}")

    if a.sktime_model:
        path = OUT.with_name(a.sktime_model.split("/")[-1] + "_backtest.csv")
        print(f"sktime rolling evaluation with {a.sktime_model}")
        sktime_backtest(y, res, a.sktime_model, device).to_csv(path, index=False)
        a.compare.append(path)

    others = []
    for path in dict.fromkeys(a.compare):
        if not path.exists():
            if not path.name.startswith("arima"):
                raise SystemExit(f"{path} not found")
            print(f"{path} not found: running ARIMA backtest on the same origins")
            arima_backtest(y, res).to_csv(path, index=False)
        name = path.stem.removesuffix("_backtest")
        other = pd.read_csv(path, parse_dates=["origin", "date"])
        keep = [c for c in ["median", "q10", "q90"] if c in other]
        other = other[["origin", "h", "date", *keep]].rename(columns={c: f"{name}_{c}" for c in keep})
        res = res.merge(other, on=["origin", "h", "date"])
        others.append(name)

    report(res, others, a.horizon)
    print(f"Wrote {OUT}")


if __name__ == "__main__":
    main()
