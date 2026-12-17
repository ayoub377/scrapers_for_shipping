"""Put the WCI series on a regular weekly index and save it to data/processed/.

Run:  python analysis/src/preprocess.py

Only short gaps are interpolated. Longer ones stay empty rather than being invented.
Each route gets an `<route>_interpolated` column so filled values can be told apart.

`prepare_wci_routes()` is the second output, wci_routes_weekly.csv: the composite is dropped,
the Christmas/New Year weeks Drewry does not publish stay empty, and the isolated missing
shanghai_rotterdam weeks are filled with darts' MissingValuesFiller (linear interpolation).
"""

from pathlib import Path

from loading import load_wci_raw
from darts import TimeSeries
from darts.dataprocessing.transformers import MissingValuesFiller

PROCESSED = Path(__file__).resolve().parents[2] / "data" / "processed"
OUT = PROCESSED / "wci_weekly.csv"
OUT_ROUTES = PROCESSED / "wci_routes_weekly.csv"
MAX_GAP = 2  # longest run of missing weeks that gets filled

S
def regularize_wci():
    wci = load_wci_raw().set_index("date").asfreq("W-THU")  # adds the skipped weeks

    for col in list(wci.select_dtypes("number")):
        missing = wci[col].isna()
        run_length = missing.groupby((~missing).cumsum()).transform("sum")
        fill = missing & (run_length <= MAX_GAP)
        filled = wci[col].interpolate(limit_area="inside")
        wci.loc[fill, col] = filled[fill]
        wci[f"{col}_interpolated"] = fill & wci[col].notna()

    return wci.reset_index()


def prepare_wci_routes():
    """Route columns on a full Thursday grid; shanghai_rotterdam gaps filled with darts."""
    raw = load_wci_raw().set_index("date")
    published = raw.index
    wci = raw.drop(columns=["composite", "composite_source"], errors="ignore")
    wci = wci[[c for c in wci if not c.endswith(("_source", "_interpolated"))]]
    wci = wci.asfreq("W-THU")
    wci.index.name = "date"
    wci["week_missing"] = ~wci.index.isin(published)  # no release (Christmas/New Year)
    wci = wci.reset_index()

    original = wci["shanghai_rotterdam"].copy()
    ts = TimeSeries.from_dataframe(wci, time_col="date", value_cols="shanghai_rotterdam", freq="W-THU")
    wci["shanghai_rotterdam"] = MissingValuesFiller(fill="auto").transform(ts).to_series().values
    wci.loc[wci["week_missing"], "shanghai_rotterdam"] = float("nan")  # unpublished: stay empty
    wci["shanghai_rotterdam_filled"] = original.isna() & ~wci["week_missing"]
    return wci


if __name__ == "__main__":
    wci = regularize_wci()
    wci.to_csv(OUT, index=False)
    print(f"Wrote {len(wci)} rows to {OUT}")

    routes = prepare_wci_routes()
    routes.to_csv(OUT_ROUTES, index=False)
    print(f"Wrote {len(routes)} rows to {OUT_ROUTES}")
