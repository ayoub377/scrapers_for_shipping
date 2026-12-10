"""Put the WCI series on a regular weekly index and save it to data/processed/.

Run:  python analysis/src/preprocess.py

Only short gaps are interpolated. Longer ones stay empty rather than being invented.
Each route gets an `<route>_interpolated` column so filled values can be told apart.
"""

from pathlib import Path

from loading import load_wci_raw

OUT = Path(__file__).resolve().parents[2] / "data" / "processed" / "wci_weekly.csv"
MAX_GAP = 2  # longest run of missing weeks that gets filled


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


if __name__ == "__main__":
    wci = regularize_wci()
    wci.to_csv(OUT, index=False)
    print(f"Wrote {len(wci)} rows to {OUT}")
